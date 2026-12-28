"""Consent records: the record that decides whether a real person's face or voice may be used, and for what.

A ``consented`` face (its :class:`~argus_mask.models.Provenance`) or voice (its ``voice.json``) names a signed
release by its sha256. The :class:`~argus_cortex.consent.ConsentRecord` for that release says what the person agreed
to: their face, their voice (and which deliveries), which uses, until when, and whether it has been revoked. It holds
hashes of the release and of the reference images and recordings taken at the signing, never the documents or the
media, and never any copy of the ID the person's age was checked against.

The record, :func:`~argus_cortex.consent.consent_valid` and :func:`~argus_cortex.consent.consent_matches` are
argus-cortex's (``argus_cortex.consent``, from the definition on argus-mask#26), so mask, curator and darkroom
refuse for the same reasons in the same words. Mask owns what the fields mean; change them there together with
argus-mask#26. This module keeps what is mask's own:

- :class:`ConsentStore`: the records as ``<assets>/.consent/<release_sha256>.json`` (hidden, so the face store never
  takes the folder for a face), written once by ``consent new`` and changed only by ``consent revoke``, and mask's
  write-side rules on top of cortex's (:func:`check_new`: delivery names the Voices page can use, bounded text);
- :func:`consent_holds`: whether a record holds for a likeness at all, whatever the use (making a voice, Try);
- the face and voice checks, with mask's own reasons (no record, another person) beside cortex's verdicts;
- :func:`withdraw`, which is ``consent revoke``, and :func:`outstanding` and :func:`finish`: the voices it could not
  delete from their TTS service, and trying one again.

The checks are pure: the caller passes the time. Cortex reads a record's dates as UTC days, so mask's own "today"
(a revocation's default day, whether one is in effect yet) is the UTC day too: :func:`utc_today`.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import itertools
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from argus_cortex.consent import CONSENT_USES as CONSENT_USES
from argus_cortex.consent import AgeCheck as AgeCheck
from argus_cortex.consent import ConsentRecord, ConsentUse, ConsentVerdict, Likeness, Revocation, consent_valid
from argus_cortex.consent import consent_matches as consent_matches
from argus_cortex.provenance import Provenance as CortexProvenance
from pydantic import ValidationError

from argus_mask.models import FACE_DISCLOSURE as FACE_DISCLOSURE  # the labels, beside Provenance which carries one
from argus_mask.models import SHA256_PATTERN, Provenance
from argus_mask.models import VOICE_DISCLOSURE as VOICE_DISCLOSURE

# Mask's own, for records it writes: a delivery is named as the Voices page names it, so a record and a voice.json
# say it the same way (a "Warm" in the record would never match a voice's "warm").
DELIVERY_PATTERN = r"^[a-z][a-z0-9-]{0,31}$"
MAX_NAME = 120  # subject, collector, age checker, revoker
MAX_NOTES = 2000

CONSENT_DIR = ".consent"


def utc_today(at: datetime) -> date:
    """*at*'s calendar day in UTC: the day cortex compares a record's dates with."""
    return at.astimezone(UTC).date()


def uses_of(record: ConsentRecord) -> list[str]:
    """The record's uses, in the stable order cortex writes them."""
    return [u for u in CONSENT_USES if u in record.uses]


def check_new(record: ConsentRecord) -> None:
    """Mask's rules for a record it writes, beyond cortex's: :class:`ConsentError` if one fails."""
    if bad := [d for d in record.deliveries if not re.fullmatch(DELIVERY_PATTERN, d)]:
        raise ConsentError(f"not a delivery name (lower case, as the Voices page names them): {', '.join(bad)}")
    names = {"subject": record.subject, "collected_by": record.collected_by, "age_check": record.age_check.checked_by}
    if long := [k for k, v in names.items() if len(v) > MAX_NAME]:
        raise ConsentError(f"at most {MAX_NAME} characters: {', '.join(long)}")
    if len(record.notes) > MAX_NOTES:
        raise ConsentError(f"notes: at most {MAX_NOTES} characters")


def consent_holds(
    record: ConsentRecord, *, likeness: Likeness, at: datetime, delivery: str | None = None
) -> ConsentVerdict:
    """Whether *record* holds for *likeness* at all, whatever the use: for making a voice.

    A line that is spoken or tried names its use (``speech``). This check does not.

    Cortex's :func:`consent_valid` always names a use. Every check but the use's is the same for every use, and a
    use the record lists passes the use's check, so asking for any one of the record's own uses answers this.
    """
    return consent_valid(record, use=uses_of(record)[0], likeness=likeness, at=at, delivery=delivery)


def _verdict(
    record: ConsentRecord, *, use: ConsentUse | None, likeness: Likeness, at: datetime, delivery: str | None = None
) -> ConsentVerdict:
    if use is None:
        return consent_holds(record, likeness=likeness, at=at, delivery=delivery)
    return consent_valid(record, use=use, likeness=likeness, at=at, delivery=delivery)


# ── Mask's store and checks ───────────────────────────────────────────────────


class ConsentError(ValueError):
    """A record that cannot be read or written, with the reason."""


class ConsentStore:
    """The consent records under one assets root: ``<assets>/.consent/<release_sha256>.json``."""

    def __init__(self, assets_dir: str | Path) -> None:
        self.dir = Path(assets_dir) / CONSENT_DIR

    def path(self, release_sha256: str) -> Path:
        if not re.fullmatch(SHA256_PATTERN, release_sha256):
            raise ConsentError(f"{release_sha256!r} is not a release's sha256")
        return self.dir / f"{release_sha256}.json"

    def get(self, release_sha256: str) -> ConsentRecord | None:
        """The record for a release, None if there is none. A record that does not read is :class:`ConsentError`."""
        path = self.path(release_sha256)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ConsentError(f"the consent record cannot be read: {exc}") from exc
        try:
            record = ConsentRecord.model_validate_json(raw)
        except ValidationError as exc:
            raise ConsentError(f"the consent record is not valid: {exc.errors()[0]['msg']}") from exc
        if record.release_sha256 != release_sha256:
            raise ConsentError("the consent record is filed under another release's hash")
        return record

    def all(self) -> tuple[list[ConsentRecord], dict[str, str]]:
        """Every record that reads, and for each file that does not, why."""
        found: list[ConsentRecord] = []
        broken: dict[str, str] = {}
        if not self.dir.is_dir():
            return found, broken
        for path in sorted(self.dir.glob("*.json")):
            try:
                record = self.get(path.stem)
            except ConsentError as exc:
                broken[path.name] = str(exc)
                continue
            if record is not None:
                found.append(record)
        return found, broken

    def find(self, prefix: str) -> ConsentRecord:
        """The one record whose release hash starts with *prefix* (at least 8 hex characters)."""
        prefix = prefix.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{8,64}", prefix):
            raise ConsentError("name a release by its sha256, or at least its first 8 characters")
        matches = [r for r in self.all()[0] if r.release_sha256.startswith(prefix)]
        if not matches:
            raise ConsentError(f"no consent record for a release starting {prefix}")
        if len(matches) > 1:
            raise ConsentError(f"{len(matches)} releases start {prefix}: give more of the hash")
        return matches[0]

    def _write(self, record: ConsentRecord, *, new: bool) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.path(record.release_sha256)
        text = record.model_dump_json(indent=2) + "\n"
        if new:
            # Written whole to a private file, then linked into place: link fails if a record exists, and a write
            # that fails or dies part-way leaves no truncated record to block the release or be read half-written.
            fd, name = tempfile.mkstemp(dir=self.dir, prefix=f".{record.release_sha256}.", suffix=".part")
            tmp = Path(name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as out:
                    out.write(text)
                    out.flush()
                    os.fsync(out.fileno())
                try:
                    os.link(tmp, path)
                except FileExistsError as exc:
                    raise ConsentError(
                        "there is already a record for this release: a re-signed release has a new hash"
                    ) from exc
            finally:
                tmp.unlink(missing_ok=True)
            return
        # A private file of this write's own (mkstemp: 0600, a unique name), then replaced into place.
        fd, name = tempfile.mkstemp(dir=self.dir, prefix=f".{record.release_sha256}.", suffix=".part")
        tmp = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(text)
                out.flush()
                os.fsync(out.fileno())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """One change at a time, across threads and processes: an exclusive lock on ``.lock`` in the folder."""
        self.dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.dir / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing releases the lock

    def create(self, record: ConsentRecord) -> None:
        """Write a new record. A release has one record: writing a second for the same hash is refused."""
        if record.revocation is not None:
            raise ConsentError("a new record is not revoked: write it, then revoke it")
        check_new(record)
        self._write(record, new=True)

    def revoke(self, release_sha256: str, revocation: Revocation) -> ConsentRecord:
        """Mark a record revoked. Revoking a revoked record keeps the first revocation, and returns it unchanged."""
        self.path(release_sha256)  # a bad hash is refused before the folder is made for the lock
        if self.get(release_sha256) is None:
            raise ConsentError(f"no consent record for release {release_sha256}")
        with self._locked():  # read again under the lock: a revocation that landed meanwhile is the first
            record = self.get(release_sha256)
            if record is None:
                raise ConsentError(f"no consent record for release {release_sha256}")
            if record.revocation is not None:
                return record
            if len(revocation.by) > MAX_NAME:
                raise ConsentError(f"by: at most {MAX_NAME} characters")
            # Validated again with the revocation, so cortex's checks run (model_copy would skip them).
            try:
                revoked = ConsentRecord.model_validate(record.model_dump() | {"revocation": revocation.model_dump()})
            except ValidationError as exc:
                raise ConsentError(f"cannot revoke: {exc.errors()[0]['msg'].removeprefix('Value error, ')}") from exc
            self._write(revoked, new=False)
            return revoked

    # -- checks with mask's own reasons on top of consent_valid's --

    def check_face(self, provenance: Provenance, *, use: ConsentUse | None, at: datetime) -> ConsentVerdict | str:
        """Whether a consented face may be used: the verdict, or (a string) why there is nothing to check."""
        if provenance.release_sha256 is None:
            return "a consented face names its release"
        try:
            record = self.get(provenance.release_sha256)
        except ConsentError as exc:
            return str(exc)
        if record is None:
            return "no consent record for its release (argus-mask consent new)"
        if not consent_matches(record, provenance):  # type: ignore[arg-type] - mask's Provenance has the same fields
            return "its subject is not the person its release's consent record names"
        return _verdict(record, use=use, likeness="face", at=at)

    def check_voice(self, source: dict, *, delivery: str, use: ConsentUse | None, at: datetime) -> ConsentVerdict | str:
        """The same for a consented voice, from its ``voice.json`` source (``speaker``, ``release_sha256``)."""
        release = str(source.get("release_sha256") or "")
        if not re.fullmatch(SHA256_PATTERN, release):
            return "a consented voice names its release"
        try:
            record = self.get(release)
        except ConsentError as exc:
            return str(exc)
        if record is None:
            return "no consent record for its release (argus-mask consent new)"
        if not _speaker_matches(record, str(source.get("speaker") or "")):
            return "its speaker is not the person its release's consent record names"
        if not delivery:
            return "its record names no delivery"
        return _verdict(record, use=use, likeness="voice", at=at, delivery=delivery)


def _speaker_matches(record: ConsentRecord, speaker: str) -> bool:
    """A voice's speaker is the record's subject by cortex's own rule: its consent_matches, on the voice's source."""
    try:
        source = CortexProvenance(
            kind="consented",
            source="a voice made on the Voices page",
            license="per the release",
            subject=speaker,
            release_sha256=record.release_sha256,
        )
    except ValidationError:  # no speaker named
        return False
    return consent_matches(record, source)


def refusal(found: ConsentVerdict | str) -> str | None:
    """Why a check refuses, in words, or None if it allows."""
    if isinstance(found, str):
        return found
    return None if found.ok else found.detail


# ── Voices made on the Voices page ────────────────────────────────────────────

VOICE_ID = r"^[a-z0-9][a-z0-9-]{0,62}$"


def service_voice_id(record: dict) -> str:
    """The id the TTS service knows a voice made here by: the ``companion_id`` its ``/clone-voice`` answered with
    (echo's contract; Miso's ``voice_clone_id`` is a file path, not an id), else ours.

    A service may choose its own (argus-echo's grok engine takes xAI's id and keeps ours as the name), so deleting
    and revoking a voice go by this, never by the folder name alone.
    """
    service = record.get("service")
    made = service.get("companion_id") if isinstance(service, dict) else None
    return str(made) if isinstance(made, str) and made.strip() else str(record.get("id") or "")


def voice_record(voices_dir: str | Path, voice: str) -> dict | None:
    """The ``voice.json`` behind a voice name (``holly`` or ``clone:holly``), if it was made on the Voices page here:
    by our id, or by the id the service gave it (``service.companion_id``), which is how its voice list names it.

    A service's own speaker (a number, ``speaker:<name>``) or a clone made elsewhere has none: None.
    """
    name = voice.strip().removeprefix("clone:")
    if not name or name.startswith("speaker:") or name.isdigit():
        return None
    folder = Path(voices_dir)
    if re.fullmatch(VOICE_ID, name):
        record = _voice_json(folder / name / "voice.json")
        if record is not None:
            return record
    for path in sorted(folder.glob("*/voice.json")) if folder.is_dir() else []:
        record = _voice_json(path)
        if record is not None and record.get("service", {}).get("companion_id") == name:
            return record
    return None


def _voice_json(path: Path) -> dict | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or not isinstance(record.get("service", {}), dict):
        return None
    return record


def voice_of(body: dict, default: str, *, wyoming: bool = False) -> str:
    """The voice a TTS request will speak in: one its fields name (``-p voice_clone_id=…``), else *default*.

    As :func:`argus_mask.client.voiced` reads them: over HTTP a ``speaker`` is itself the voice (one of the
    service's own, never a clone made here); on Wyoming it picks a speaker of the named or default voice.
    """
    for key in ("voice_clone_id", "voice", "name"):
        if isinstance(body.get(key), str) and body[key].strip():
            return body[key]
    speaker = body.get("speaker")
    if not wyoming and isinstance(speaker, (str, int)) and str(speaker).strip():
        return f"speaker:{speaker}"
    return default


def voice_refusal(
    voices_dir: str | Path, consents: ConsentStore, voice: str, *, use: ConsentUse | None, at: datetime
) -> str | None:
    """Why *voice* may not be spoken for *use*, or None if it may (or is not a consented voice made here)."""
    record = voice_record(voices_dir, voice)
    if record is None:
        return None
    source = record.get("source")
    if not isinstance(source, dict) or source.get("kind") != "consented":
        return None
    why = refusal(consents.check_voice(source, delivery=str(record.get("delivery") or ""), use=use, at=at))
    return None if why is None else f"the voice {record.get('id', voice)} may not be used: {why}"


def voice_disclosed(voices_dir: str | Path, voice: str) -> bool:
    """Whether *voice* is a real, consenting person's (made here), so what it says carries the disclosure label."""
    record = voice_record(voices_dir, voice)
    source = record.get("source") if record else None
    return isinstance(source, dict) and source.get("kind") == "consented"


# ── Revocation: what ``consent revoke`` does ──────────────────────────────────


@dataclass
class Withdrawal:
    """What revoking a release did: the record, and what was removed, kept or still to do."""

    record: ConsentRecord
    pending: bool = False  # the revocation takes effect later: nothing removed yet
    voices_removed: list[str] = field(default_factory=list)
    voices_failed: dict[str, str] = field(default_factory=dict)  # voice id -> why it is still here
    faces_trashed: list[str] = field(default_factory=list)
    faces_failed: dict[str, str] = field(default_factory=dict)  # face id -> why its folder is still here
    # A voice.json or manifest.json that could not be read: whether it was made under this release cannot be told,
    # so it is neither removed nor passed over in silence (folder -> why).
    unreadable: dict[str, str] = field(default_factory=dict)


def _check_no_escaping_symlinks(folder: Path) -> None:
    """Refuse a symlink inside *folder* whose target lies outside *folder*, so a bin copy cannot keep reaching
    external data after ``rmtree(folder)``."""
    root = folder.resolve()
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        parent = Path(dirpath)
        for name in (*dirnames, *filenames):
            entry = parent / name
            if not entry.is_symlink():
                continue
            raw = os.readlink(entry)
            try:
                target = entry.resolve()
                inside = not os.path.isabs(raw) and target.is_relative_to(root)
            except (OSError, RuntimeError):
                inside = False
            if not inside:
                raise OSError(
                    errno.ELOOP,
                    f"{entry} is a link to {raw}, outside {folder}: a revocation moves the folder's own files. "
                    "Replace the link with the file or folder it points at, then run the revocation again",
                )


def _copy_then_delete(folder: Path, to: Path) -> None:
    """Move *folder* onto the reserved, empty *to* across filesystems. A copy that fails leaves nothing in the bin
    (the folder is untouched); a delete that fails says the folder is only partly gone, and where the whole copy is,
    rather than passing for a revocation done."""
    try:
        _check_no_escaping_symlinks(folder)
        shutil.copytree(folder, to, symlinks=True, dirs_exist_ok=True)
    except BaseException:
        shutil.rmtree(to, ignore_errors=True)
        raise
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        raise OSError(
            exc.errno,
            f"{folder} was copied to the bin ({to}) but only partly removed ({exc}): remove what is left of it, "
            "then run the revocation again",
        ) from exc


def _trash(folder: Path, bin_: Path, stamp: str) -> None:
    """Move *folder* into *bin_*: a rename where they share a filesystem, else a copy then a delete (a bin mounted
    on its own volume), so a revocation never fails on where the bin lives. Always to a name of its own, never into
    an entry already there (where nobody would look for it): the name is reserved by creating it, which only one
    caller can do, and the folder is renamed onto that empty directory, which replaces it rather than going inside.

    A *folder* that is a link is refused: moving the link would leave the person's files where it points, and
    copying through it could not then remove them, so neither would be a revocation done."""
    if folder.is_symlink():
        raise OSError(
            errno.ELOOP,
            f"{folder} is a link to {os.readlink(folder)}, not a folder: a revocation moves the folder itself. Replace "
            "the link with the folder it points at, then run the revocation again",
        )
    _check_no_escaping_symlinks(folder)
    bin_.mkdir(parents=True, exist_ok=True)
    for n in itertools.count(1):
        to = bin_ / (f"{folder.name}-{stamp}" if n == 1 else f"{folder.name}-{stamp}-{n}")
        try:
            to.mkdir()
        except FileExistsError:
            continue  # taken (a directory, file or link): the next name
        try:
            os.rename(folder, to)
        except OSError as exc:
            if exc.errno == errno.EXDEV:  # the bin is on another filesystem: copy into the reserved name, then delete
                _copy_then_delete(folder, to)
                return
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST) and _taken(to):
                continue  # something was put in the reserved name meanwhile: leave it, take the next
            with contextlib.suppress(OSError):
                to.rmdir()
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):  # still the empty reservation: no rename can replace it
                raise OSError(
                    exc.errno,
                    f"{folder} could not be renamed onto the empty folder reserved for it in the bin ({exc}): this "
                    f"filesystem does not let a rename replace a folder. Move {folder} into {bin_} by hand, then run "
                    "the revocation again",
                ) from exc
            raise
        return


def _taken(to: Path) -> bool:
    """Whether someone else put something in the reserved name *to* (the next name is the answer), rather than it
    still being the empty folder reserved, which a rename here cannot replace."""
    try:
        return to.is_symlink() or not to.is_dir() or any(to.iterdir())
    except OSError:
        return True


def _voice_files(voices: Path) -> list[Path]:
    return sorted(voices.glob("*/voice.json")) if voices.is_dir() else []


def _json_object(path: Path) -> dict:
    """The JSON object at *path*: ``OSError`` or ``ValueError`` if there is none to read. Any other JSON (``null``, a
    list) is no record either, so what it was made under cannot be told."""
    found = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(found, dict):
        raise ValueError(f"it holds a JSON {type(found).__name__}, not an object")
    return found


def _release_of(voice: object) -> str | None:
    """The release a ``voice.json`` names, or None (no release, or not a voice's record at all)."""
    source = voice.get("source") if isinstance(voice, dict) else None
    release = source.get("release_sha256") if isinstance(source, dict) else None
    return release if isinstance(release, str) else None


def _remove_voice(path: Path, voice: dict, *, stamp: str, delete_clone: Callable[[str, str], object]) -> str | None:
    """Delete a revoked voice (*path* is its ``voice.json``) from its TTS service, then move its folder to the
    voices' ``.trash/``. None once both are done, else why the voice is still here."""
    folder, voice_id = path.parent, path.parent.name
    made_on = voice.get("tts")
    clone = service_voice_id({**voice, "id": voice_id})
    if not isinstance(made_on, str) or not made_on:
        # Every voice made here names its service. Without one the clone cannot be deleted, and trashing the
        # record would lose the only trace of it: it stays, revoked and refused, for the person to finish.
        return (
            f"its voice.json names no TTS service, so the clone {clone!r} could not be deleted: delete it on the "
            f"service it was made on, then remove {folder}"
        )
    try:
        # by the service's own id: a 404 for ours would read as "gone" and leave the voice on the service
        delete_clone(f"{made_on}/synthesise", clone)
    except Exception as exc:  # noqa: BLE001 - every failure is reported, and the voice kept for a re-run
        if getattr(exc, "status", None) != 404:  # gone already: the record still goes
            return f"not deleted from {made_on}: {exc}"
    try:
        _trash(folder, folder.parent / ".trash", stamp)
    except OSError as exc:
        if not folder.exists() and not folder.is_symlink():
            return None  # another run (the editor's retry beside `consent revoke`) moved it meanwhile
        # One folder that will not move must not abandon the rest: they stay served until this is run again.
        return f"not moved to the trash ({exc}): it is revoked and refused; remove {folder}, then run it again"
    return None


@dataclass(frozen=True)
class Outstanding:
    """A voice still here although its release is revoked: its clone may still be on its TTS service."""

    voice_id: str
    tts: str  # the service it was made on; "" if its record names none
    release_sha256: str
    effective_on: date


def outstanding(assets_dir: str | Path, voices_dir: str | Path, *, today: date) -> list[Outstanding]:
    """The voices whose revocation is in effect but whose clone no TTS service has confirmed deleted.

    Nothing is kept to say so: :func:`withdraw` moves a voice to the trash only once its service confirms, so a
    voice of a revoked release that is still in *voices_dir* is the outstanding deletion, and no list can disagree
    with it. A voice.json or a consent record that cannot be read is left out: ``consent revoke`` reports the first,
    ``consent list`` the second, and neither is spoken.
    """
    store = ConsentStore(assets_dir)
    found = []
    for path in _voice_files(Path(voices_dir)):
        voice = _voice_json(path)
        release = _release_of(voice)
        if voice is None or release is None or not re.fullmatch(SHA256_PATTERN, release):
            continue
        try:
            record = store.get(release)
        except ConsentError:
            continue
        if record is None or record.revocation is None or today < record.revocation.effective_on:
            continue
        made_on = voice.get("tts")
        found.append(
            Outstanding(
                voice_id=path.parent.name,
                tts=made_on if isinstance(made_on, str) else "",
                release_sha256=release,
                effective_on=record.revocation.effective_on,
            )
        )
    return found


def finish(
    voices_dir: str | Path, left: Outstanding, *, stamp: str, delete_clone: Callable[[str, str], object]
) -> str | None:
    """Try an outstanding deletion again, as ``consent revoke`` would. None once it is done, else why not."""
    path = Path(voices_dir) / left.voice_id / "voice.json"
    voice = _voice_json(path)
    if voice is None:
        return None if not path.parent.exists() else f"{path} could not be read: fix it, or remove {path.parent}"
    if _release_of(voice) != left.release_sha256:
        return None  # another voice has taken the name since: not the one that was revoked
    return _remove_voice(path, voice, stamp=stamp, delete_clone=delete_clone)


def withdraw(
    assets_dir: str | Path,
    voices_dir: str | Path,
    release_sha256: str,
    revocation: Revocation,
    *,
    today: date,
    stamp: str,
    delete_clone: Callable[[str, str], object],
) -> Withdrawal:
    """Revoke a release and remove what was made under it (argus-mask#26 § 3).

    The record is marked revoked first, so from its effective day nothing under it is served or spoken, whatever
    else fails. Then, once it is in effect: each voice made under it is deleted from the TTS service it was made
    on (*delete_clone(tts_url, voice_id)*, the Voices page's Delete) and its record and clips go to the voices'
    ``.trash/``; each face goes to the assets' ``.trash/``. A voice whose service cannot be reached stays, revoked
    and refused, and is reported: it is :func:`outstanding` until a re-run, or the editor's retry (:func:`finish`),
    gets the service's confirmation. So does one whose record names no service: it is deleted
    by hand. Running it again is safe: the first revocation stands.
    """
    store = ConsentStore(assets_dir)
    record = store.revoke(release_sha256, revocation)
    assert record.revocation is not None
    done = Withdrawal(record=record)
    if today < record.revocation.effective_on:
        done.pending = True
        return done
    voices = Path(voices_dir)
    for path in _voice_files(voices):
        try:
            voice = _json_object(path)
        except (OSError, ValueError) as exc:
            done.unreadable[str(path.parent)] = f"voice.json could not be read ({exc})"
            continue
        if _release_of(voice) != record.release_sha256:
            continue
        why = _remove_voice(path, voice, stamp=stamp, delete_clone=delete_clone)
        if why is None:
            done.voices_removed.append(path.parent.name)
        else:
            done.voices_failed[path.parent.name] = why
    assets = Path(assets_dir)
    for path in sorted(assets.glob("*/manifest.json")):
        if path.parent.name.startswith("."):
            continue
        try:
            manifest = _json_object(path)
        except (OSError, ValueError) as exc:
            done.unreadable[str(path.parent)] = f"manifest.json could not be read ({exc})"
            continue
        provenance = manifest.get("provenance")
        if isinstance(provenance, dict) and provenance.get("release_sha256") == record.release_sha256:
            try:
                _trash(path.parent, assets / ".trash", stamp)
            except OSError as exc:
                # A removal that failed, not a manifest that could not be read: this face is known to be revoked.
                done.faces_failed[path.parent.name] = (
                    f"not moved to the trash ({exc}): it is revoked and refused; remove {path.parent}, "
                    "then run it again"
                )
                continue
            done.faces_trashed.append(path.parent.name)
    return done
