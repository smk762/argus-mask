"""MakeHuman community asset packs: the catalogue the editor browses, and installing one into MPFB's data.

The catalogue (``asset_catalogue.json``, written by ``scripts/make_asset_catalogue.py`` and
reviewed like code) lists each pack's zip, its sha256 and its assets. A pack is installed by its id
alone: the request never names a URL or a path. The zip comes only from a URL in the catalogue, on a
host in :data:`HOSTS`, and is refused unless its hash matches. Every member is fenced under the data
directory (no absolute paths, no ``..``, no links) and the whole is capped in size.

A pack never overwrites a file already installed: a face built from an installed asset must build
the same tomorrow. A file the pack shares with what is installed is skipped if it is the same, and
the install is refused before anything is written if it differs. The pack's own index
(``packs/<id>.json``, where :class:`~argus_mask.editor.library.AssetLibrary` reads each asset's
licence) must be in the zip, or its assets would have no licence and the editor would not offer them.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.client
import json
import os
import re
import shutil
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import structlog
from argus_cortex.fs import PathRefused, safe_join, safe_name

from argus_mask.editor.jobs import JOBS_KEEP
from argus_mask.models import is_safe_name
from argus_mask.web import http_opener, open_http

log = structlog.get_logger(__name__)

CATALOGUE = Path(__file__).with_name("asset_catalogue.json")
HOSTS = ("files.makehumancommunity.org", "files2.makehumancommunity.org")
PACK_ID = r"^[a-z0-9][a-z0-9_]{0,63}$"
_PACK_ID = re.compile(PACK_ID)
# Licences a pack may carry to be offered: what the editor can credit. As the pack pages state them.
LICENCES = {"CC0", "CC-BY"}
MAX_UNPACKED = 8 * 2**30  # a pack unpacked; the largest are a few hundred MB
MAX_MEMBERS = 20_000
DOWNLOAD_SLACK = 1.05  # a download may run this much over the catalogued size before it is cut
TIMEOUT_S = 60
MAX_THUMB_URL = 500
AGENT = "argus-mask editor (+https://github.com/smk762/argus-mask)"
_STAGING = ".argus-mask-staging"  # under the data directory, so the final moves stay on one file system


class PackError(ValueError):
    """A pack that cannot be installed: unknown, not pinned, a bad download or an unsafe zip."""


class Busy(PackError):
    """A pack is already being installed."""


class Stopped(PackError):
    """An install stopped before it unpacked anything: the editor is shutting down."""


@dataclass(frozen=True)
class Pack:
    id: str
    description: str
    license: str
    urls: tuple[str, ...]
    bytes: int | None
    sha256: str | None
    page: str
    assets: tuple[dict, ...]

    @property
    def licences(self) -> set[str]:
        return {p.strip() for p in self.license.split(" AND ") if p.strip()}

    def why_not(self) -> str | None:
        """Why this pack cannot be installed from here, or None."""
        if not self.sha256:
            return "not pinned: the catalogue has no hash for it (run scripts/make_asset_catalogue.py)"
        if not self.licences or not self.licences <= LICENCES:
            return f"licence {self.license or 'not stated'}: only {', '.join(sorted(LICENCES))} packs are offered"
        return None

    def public(self, installed: bool) -> dict:
        why = self.why_not()
        return {
            "id": self.id,
            "description": self.description,
            "license": self.license,
            "bytes": self.bytes,
            "page": self.page,
            "installed": installed,
            "installable": why is None and not installed,
            "reason": None if installed else why,
            "assets": list(self.assets),
        }


def _asset(raw: object) -> dict | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
        return None
    out = {k: str(raw.get(k) or "")[:200] for k in ("name", "type", "author", "license")}
    thumb = raw.get("thumb")
    # A thumbnail is shown by the browser, straight from the community's site: an https URL there, or none.
    if isinstance(thumb, str) and (safe := _community_url(thumb)):
        out["thumb"] = safe
    return out


def _community_url(thumb: str) -> str | None:
    """*thumb* rebuilt from its parts if it is an https URL on the community's site, else None. Used for what the
    browser loads or links to: a pack's thumbnails and its page (never ``javascript:`` or another site).

    The browser parses what is stored, not Python: a backslash (``https://evil\\@x.makehumancommunity.org``
    is evil's to a browser), userinfo, a port, spaces or control characters would let the two disagree on the host.
    """
    if len(thumb) > MAX_THUMB_URL or "\\" in thumb or any(c.isspace() or not c.isprintable() for c in thumb):
        return None
    try:
        parts = urllib.parse.urlsplit(thumb)
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.username or parts.password or port is not None:
        return None
    if not host.endswith(".makehumancommunity.org") or parts.netloc.lower() != host:
        return None
    return urllib.parse.urlunsplit(("https", host, parts.path, parts.query, ""))


def _list(value: object) -> list:
    """*value* if it is a list, else empty: a malformed field drops its entries, not the catalogue."""
    return value if isinstance(value, list) else []


def load_catalogue(path: Path = CATALOGUE) -> dict[str, Pack]:
    """The catalogue's packs by id. Entries that are not well formed, or point anywhere but :data:`HOSTS`, are dropped."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    packs: dict[str, Pack] = {}
    for raw in _list(doc.get("packs") if isinstance(doc, dict) else None):
        if not isinstance(raw, dict) or not is_safe_name(raw.get("id"), _PACK_ID):
            continue
        urls = tuple(u for u in _list(raw.get("urls")) if isinstance(u, str) and _on_hosts(u))
        if not urls:
            continue
        sha = raw.get("sha256")
        size = raw.get("bytes")
        packs[raw["id"]] = Pack(
            id=raw["id"],
            description=str(raw.get("description") or "")[:1000],
            license=str(raw.get("license") or ""),
            urls=urls,
            bytes=size if isinstance(size, int) and size > 0 else None,
            sha256=sha if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha) else None,
            page=(_community_url(page) or "") if isinstance(page := raw.get("page"), str) else "",
            assets=tuple(a for a in map(_asset, _list(raw.get("assets"))) if a is not None),
        )
    return packs


def installed(data_dir: Path | None) -> set[str]:
    """The packs whose index is in the data directory: what MPFB, and the editor's library, read."""
    packs = data_dir / "packs" if data_dir is not None else None
    if packs is None or not packs.is_dir():
        return set()
    return {p.stem for p in packs.glob("*.json")}


# ---- the zip ---------------------------------------------------------------------------------------


def _member_path(info: zipfile.ZipInfo) -> PurePosixPath | None:
    """A member's path inside the data directory, None for a directory, or :class:`PackError` if it would escape."""
    name = info.filename
    if "\\" in name or "\x00" in name:
        raise PackError(f"the zip has a member with an unsafe name: {name!r}")
    mode = info.external_attr >> 16
    if stat.S_ISLNK(mode):
        raise PackError(f"the zip has a link: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or (path.parts and ":" in path.parts[0]):
        raise PackError(f"the zip has a member outside the pack: {name!r}")
    if info.is_dir():
        return None
    if not path.parts:
        raise PackError(f"the zip has a member with no name: {name!r}")
    return path


def _same(path: Path, zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bool:
    if path.stat().st_size != info.file_size:
        return False
    a, b = hashlib.sha256(), hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            a.update(chunk)
    with zf.open(info) as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            b.update(chunk)
    return a.digest() == b.digest()


def _plan(zf: zipfile.ZipFile, data_dir: Path, pack_id: str) -> tuple[list[tuple[zipfile.ZipInfo, PurePosixPath]], int]:
    """Plan an unpack against an already-open *zf* so planning and extraction read the same archive."""
    infos = zf.infolist()
    if len(infos) > MAX_MEMBERS:
        raise PackError(f"the zip has {len(infos)} members; more than {MAX_MEMBERS} is not a pack")
    if sum(i.file_size for i in infos) > MAX_UNPACKED:
        raise PackError(f"the zip unpacks to more than {MAX_UNPACKED // 2**30} GB")
    root = data_dir.resolve()
    todo: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
    skipped = 0
    conflicts: list[str] = []
    names: set[str] = set()
    dirs: set[str] = set()
    for info in infos:
        rel = _member_path(info)
        if rel is None:
            continue
        # cortex's safe_join: the member's path resolved until it stops changing, then checked against the root.
        try:
            target = safe_join(root, str(rel), label="member")
        except PathRefused as exc:
            raise PackError(f"the zip has a member outside the pack: {info.filename!r}") from exc
        # Resolving follows links, so look for them on the path as named: an installed link is never written through.
        if (root / rel) != target:
            raise PackError(f"{rel} would be written through a link in the data directory; nothing was installed")
        rel_str = str(rel)
        if rel_str in names:
            raise PackError(f"the zip has {info.filename!r} twice")
        if rel_str in dirs:
            raise PackError(f"the zip has {info.filename!r} as both a file and a directory; nothing was installed")
        for parent in rel.parents:
            if not parent.parts:
                break
            p_str = str(parent)
            if p_str in names:
                raise PackError(f"the zip has {p_str!r} as both a file and a directory; nothing was installed")
            dirs.add(p_str)
        names.add(rel_str)
        ancestor = target.parent
        blocked_parent = False
        while ancestor != root:
            if ancestor.exists() and not ancestor.is_dir():
                anc = str(ancestor.relative_to(root))
                if anc not in conflicts:
                    conflicts.append(anc)
                blocked_parent = True
                break
            ancestor = ancestor.parent
        if blocked_parent:
            continue
        if target.exists():
            if target.is_file() and _same(target, zf, info):
                skipped += 1
                continue
            conflicts.append(str(rel))
            continue
        todo.append((info, rel))
    if f"packs/{pack_id}.json" not in names:
        raise PackError(
            f"the zip has no packs/{pack_id}.json: its assets would have no stated licence, so none would be offered"
        )
    if conflicts:
        shown = ", ".join(conflicts[:5]) + (f" and {len(conflicts) - 5} more" if len(conflicts) > 5 else "")
        raise PackError(f"the pack would replace installed files that differ ({shown}); nothing was installed")
    return todo, skipped


def plan(zip_path: Path, data_dir: Path, pack_id: str) -> tuple[list[tuple[zipfile.ZipInfo, PurePosixPath]], int]:
    """What unpacking *zip_path* would write, and how many files it would skip as already there and the same.

    Refused (:class:`PackError`) if any member would land outside *data_dir*, is a link, the whole is
    too big, the pack's own index is missing, or a file it would write is already installed and differs.
    """
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise PackError(f"not a zip file: {exc}") from exc
    with zf:
        return _plan(zf, data_dir, pack_id)


def unpack(zip_path: Path, data_dir: Path, pack_id: str) -> dict:
    """Unpack a checked zip into *data_dir*, all or nothing: staged beside it, then moved in, the pack's index last.

    The index last: until it is in place the library offers none of the pack's assets, so a half-moved
    pack is never offered.
    """
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise PackError(f"not a zip file: {exc}") from exc
    root = data_dir.resolve()
    staging: Path | None = None
    moved: list[Path] = []
    try:
        with zf:
            todo, skipped = _plan(zf, data_dir, pack_id)
            staging = root / _STAGING / uuid.uuid4().hex[:12]
            staging.mkdir(parents=True)
            written_total = 0
            for info, rel in todo:
                out = staging / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                written_member = 0
                with zf.open(info) as src, out.open("xb") as dst:
                    while True:
                        remaining = min(info.file_size - written_member, MAX_UNPACKED - written_total)
                        chunk = src.read(min(1 << 20, remaining + 1))
                        if not chunk:
                            break
                        written_member += len(chunk)
                        written_total += len(chunk)
                        if written_member > info.file_size:
                            raise PackError(f"{rel} unpacked to more bytes than its header declared")
                        if written_total > MAX_UNPACKED:
                            raise PackError(f"the zip unpacks to more than {MAX_UNPACKED // 2**30} GB")
                        dst.write(chunk)
        index = PurePosixPath("packs", f"{pack_id}.json")
        for _, rel in sorted(todo, key=lambda t: t[1] == index):
            target = root / rel  # nosemgrep: inter-path-join plan() held each member under root with safe_join
            target.parent.mkdir(parents=True, exist_ok=True)
            try:  # a link fails if the target exists, so a file that appeared since the plan is never replaced
                os.link(staging / rel, target)
            except FileExistsError:
                raise PackError(f"{rel} appeared while installing; nothing more was installed") from None
            moved.append(target)
    except BaseException:
        for path in moved:  # all or nothing
            with contextlib.suppress(OSError):
                path.unlink()
        raise
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
            with contextlib.suppress(OSError):
                (root / _STAGING).rmdir()
    return {"files": len(todo), "skipped": skipped}


# ---- the download ----------------------------------------------------------------------------------


Opener = Callable[[str], object]  # url -> a response with .read(n); the tests pass their own


def _on_hosts(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
        return parts.scheme == "https" and parts.hostname in HOSTS
    except ValueError:  # an unbalanced IPv6 bracket, say: not on the hosts
        return False


class _FencedRedirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to https on :data:`HOSTS`: the catalogue's fence holds on every hop, not just the first."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201 - urllib's signature
        if not _on_hosts(newurl):
            raise urllib.error.HTTPError(newurl, code, f"redirected off the catalogue's hosts ({msg})", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = http_opener(_FencedRedirects())


def _open(url: str) -> object:
    if not _on_hosts(url):
        raise PackError(f"{url!r} is not https on the catalogue's hosts")
    return open_http(url, headers={"User-Agent": AGENT}, timeout=TIMEOUT_S, opener=_OPENER)


def download(pack: Pack, dest: Path, progress: Callable[[int], None], opener: Opener = _open) -> str:
    """Fetch *pack*'s zip to *dest*, trying each catalogued URL in turn. Returns the URL it came from.

    Cut at the catalogued size plus a little, and refused unless its sha256 is the catalogue's.
    """
    if pack.sha256 is None:
        raise PackError(f"{pack.id} is not pinned")
    limit = int((pack.bytes or MAX_UNPACKED) * DOWNLOAD_SLACK)
    reported = 0
    errors = []
    for url in pack.urls:
        host = urllib.parse.urlsplit(url).hostname
        if urllib.parse.urlsplit(url).scheme != "https" or host not in HOSTS:
            continue
        digest, size = hashlib.sha256(), 0
        try:
            reply = opener(url)
            try:
                with dest.open("wb") as out:
                    while chunk := reply.read(1 << 20):  # type: ignore[attr-defined]
                        size += len(chunk)
                        if size > limit:
                            raise PackError(f"{host} sent more than the catalogued {pack.bytes} bytes")
                        digest.update(chunk)
                        out.write(chunk)
                        shown = min(size, pack.bytes) if pack.bytes else size
                        reported = max(reported, shown)
                        progress(reported)
            finally:
                with contextlib.suppress(Exception):
                    reply.close()  # type: ignore[attr-defined]
        except Stopped:
            dest.unlink(missing_ok=True)
            raise
        except (urllib.error.URLError, http.client.HTTPException, OSError, PackError) as exc:
            errors.append(f"{host}: {getattr(exc, 'reason', exc)}")
            continue
        if digest.hexdigest() != pack.sha256:
            errors.append(f"{host}: the download's sha256 is not the catalogue's")
            continue
        return url
    dest.unlink(missing_ok=True)
    raise PackError("; ".join(errors) or "no URL to download from")


# ---- jobs ------------------------------------------------------------------------------------------


@dataclass
class Install:
    id: str
    pack: str
    state: str = "downloading"  # downloading, unpacking, done, failed
    done_bytes: int = 0
    total_bytes: int | None = None
    error: str | None = None
    result: dict | None = None
    started: float = field(default_factory=time.monotonic)
    ended: float | None = None
    task: asyncio.Task | None = None
    stop: threading.Event = field(default_factory=threading.Event)  # the worker thread checks it between chunks

    @property
    def running(self) -> bool:
        return self.state in ("downloading", "unpacking")

    def public(self) -> dict:
        return {
            "id": self.id,
            "pack": self.pack,
            "state": self.state,
            "done_bytes": self.done_bytes,
            "total_bytes": self.total_bytes,
            "error": self.error,
            "result": self.result,
            "seconds": round((self.ended or time.monotonic()) - self.started, 1),
        }


class Installs:
    """Pack installs, one at a time, into one MPFB data directory."""

    def __init__(self, data_dir: Path | None, catalogue: dict[str, Pack], opener: Opener = _open) -> None:
        self.data_dir = data_dir
        self.catalogue = catalogue
        self.opener = opener
        self.jobs: dict[str, Install] = {}

    @property
    def ready(self) -> bool:
        """Whether MPFB's data directory is set and exists: where a pack would install."""
        return self.data_dir is not None and self.data_dir.is_dir()

    def listing(self) -> list[dict]:
        have = installed(self.data_dir)
        return [p.public(p.id in have) for p in self.catalogue.values()]

    def start(self, pack_id: str) -> Install:
        pack = self.catalogue.get(pack_id)
        if pack is None:
            raise PackError(f"no pack {pack_id!r} in the catalogue")
        if self.data_dir is None or not self.ready:
            raise PackError("MPFB's data directory is not set or does not exist (set ARGUS_MASK_BLENDER_USER)")
        if pack_id in installed(self.data_dir):
            raise PackError(f"{pack_id} is already installed")
        if (why := pack.why_not()) is not None:
            raise PackError(f"{pack_id}: {why}")
        if any(j.running for j in self.jobs.values()):
            raise Busy("a pack is already being installed: one at a time")
        job = Install(id=uuid.uuid4().hex[:12], pack=pack_id, total_bytes=pack.bytes)
        self.jobs[job.id] = job
        for old in [j for j in self.jobs.values() if not j.running][:-JOBS_KEEP]:
            self.jobs.pop(old.id, None)
        data_dir = self.data_dir

        def work() -> dict:
            downloads = data_dir / _STAGING
            downloads.mkdir(exist_ok=True)
            zip_path = downloads / safe_name(f"{pack_id}-{job.id}.zip", label="download")
            try:

                def progress(n: int) -> None:
                    if job.stop.is_set():
                        raise Stopped("stopped: the editor is shutting down")
                    job.done_bytes = n

                url = download(pack, zip_path, progress, self.opener)
                if job.stop.is_set():
                    raise Stopped("stopped: the editor is shutting down")
                job.state = "unpacking"
                out = unpack(zip_path, data_dir, pack_id)
            finally:
                zip_path.unlink(missing_ok=True)
                with contextlib.suppress(OSError):
                    downloads.rmdir()
            return out | {"from": urllib.parse.urlsplit(url).hostname}

        async def run() -> None:
            try:
                job.result = await asyncio.to_thread(work)
                job.state = "done"
                log.info("pack_installed", pack=pack_id, **job.result)
            except PackError as exc:
                job.state, job.error = "failed", str(exc)
                log.warning("pack_install_failed", pack=pack_id, reason=str(exc))
            except Exception as exc:  # noqa: BLE001 - the page must hear of it
                job.state, job.error = "failed", f"{type(exc).__name__}: {exc}"
                log.warning("pack_install_failed", pack=pack_id, reason=str(exc))
            finally:
                job.ended = time.monotonic()

        job.task = asyncio.create_task(run())
        return job

    async def stop_all(self) -> None:
        """Stop every running install and wait for it to end.

        Cancelling the task would not stop its thread (``asyncio.to_thread`` cannot be cancelled), which
        would go on downloading, and unpacking, after shutdown. The thread stops at its next chunk instead;
        an unpack already under way finishes, all or nothing.
        """
        running = [j for j in self.jobs.values() if j.task is not None and not j.task.done()]
        for job in running:
            job.stop.set()
        await asyncio.gather(*(j.task for j in running), return_exceptions=True)
