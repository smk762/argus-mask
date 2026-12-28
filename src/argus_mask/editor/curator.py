"""argus-curator's face_source preset for a guided portrait (#168).

Upload → scan → ``POST /scan/{id}/select`` with ``face_source``. Each image left out names which check failed
(``face-source:<check>``). Mask maps those reasons onto the portrait step's checks; it does not re-implement them.

Curator requires a service token on every write route (cortex ADR-0012): the client sends the suite-wide
``ARGUS_CURATOR_API_TOKEN`` (the environment, then the suite file) through argus-cortex's ``peers.peer_auth_headers``,
which keeps it back over plain http to a host that is neither loopback nor in ``ARGUS_PLAIN_HTTP_KEY_HOSTS``. A
redirect is followed only to the same host, and never from https to http, so the token goes nowhere else.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from http.client import HTTPException
from typing import Any
from urllib import error, parse, request

import structlog
from argus_cortex.peers import PLAIN_HTTP_KEY_HOSTS_VAR, peer_auth_headers, peer_token

from argus_mask.declared import CURATOR_API_TOKEN
from argus_mask.web import http_opener

log = structlog.get_logger(__name__)

DELETE_BATCH = 200  # curator's own cap on one delete
TOKEN_VAR = CURATOR_API_TOKEN.name  # ARGUS_CURATOR_API_TOKEN: curator's server checks it, mask sends it
_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8\xff"
_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


def _image_content_type(image: bytes) -> str:
    """The Content-Type for *image*, from its magic bytes: PNG, JPEG or WEBP. Anything else is refused."""
    if image.startswith(_PNG):
        return "image/png"
    if image.startswith(_JPEG):
        return "image/jpeg"
    if len(image) >= 12 and image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        return "image/webp"
    raise CuratorError("curator needs a PNG, JPEG or WEBP image")


class CuratorError(Exception):
    """Curator could not run face_source, with the reason."""


class _SameHostRedirects(request.HTTPRedirectHandler):
    """Follow a redirect only to http(s) on the host asked, and never from https to http: urllib's own carries the
    request's headers, the curator token among them, to wherever the redirect points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201, PLR0913 - urllib's
        asked, told = parse.urlsplit(req.full_url), parse.urlsplit(newurl)
        downgraded = asked.scheme == "https" and told.scheme != "https"
        if told.scheme not in ("http", "https") or told.hostname != asked.hostname or downgraded:
            raise CuratorError(
                f"curator at {req.full_url} redirected to {newurl}, another host or scheme, which is not followed: "
                "set ARGUS_MASK_CURATOR_URL to curator's own address"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = http_opener(_SameHostRedirects())


@dataclass(frozen=True)
class FaceSourceRow:
    """One image under a face_source select: kept (empty reason) or left out with why."""

    name: str  # the file stem we uploaded (a candidate id)
    keep_reason: str
    rank: int | None = None


@dataclass(frozen=True)
class AgeReading:
    """Apparent age from curator's ``POST /faces`` (MiVOLO), for one image."""

    years: float
    source: str  # e.g. mivolo
    faces: int


@dataclass
class CuratorClient:
    """The few curator routes a guided portrait / age step needs. *opener* is injectable for tests."""

    url: str
    timeout: float = 120.0
    opener: Any = _OPENER.open  # noqa: ANN401 - an http(s)-only, same-host urllib opener, or a test double
    _auth: dict[str, str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Read once, as the client is made: the header, or {} when no token is set or it would go out in cleartext.
        self._auth = peer_auth_headers("curator", self.url)

    def age(self, image: bytes) -> AgeReading:
        """Apparent age of the primary face in *image* (``POST /faces``, memory only)."""
        if not self.url.startswith(("http://", "https://")):
            raise CuratorError(f"ARGUS_MASK_CURATOR_URL {self.url!r}: must be an http(s) URL")
        if not image:
            raise CuratorError("no image for age")
        payload = self._call("POST", "/faces", image, content_type=_image_content_type(image))
        data = _object(payload, "/faces")
        faces = data.get("faces")
        if not isinstance(faces, list) or not faces:
            raise CuratorError("curator found no face to age")
        source = str(data.get("source") or "mivolo")
        # Largest face by bbox area is the primary (curator may return several).
        best: dict | None = None
        best_area = -1.0
        for face in faces:
            if not isinstance(face, dict):
                continue
            years = face.get("age_estimate_years")
            if not isinstance(years, (int, float)):
                continue
            bbox = face.get("bbox") or [0, 0, 0, 0]
            try:
                x, y, w, h = (float(bbox[i]) for i in range(4))
                area = abs(w * h)
            except (TypeError, ValueError, LookupError):  # LookupError: a short list, or a bbox sent as an object
                area = 0.0
            if area >= best_area:
                best_area = area
                best = face
        if best is None:
            raise CuratorError("curator returned faces with no age")
        return AgeReading(years=float(best["age_estimate_years"]), source=source, faces=len(faces))

    def face_source(self, images: dict[str, bytes], *, folder: str | None = None) -> list[FaceSourceRow]:
        """Run face_source on *images* (name → PNG/JPEG bytes). Returns one row per name."""
        if not images:
            return []
        if not self.url.startswith(("http://", "https://")):
            raise CuratorError(f"ARGUS_MASK_CURATOR_URL {self.url!r}: must be an http(s) URL")
        # Names and the folder go into the upload's headers and curator's paths.
        for name in images:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
                raise CuratorError(f"{name!r} is not a name to upload an image under")
        if folder is not None and not re.fullmatch(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*", folder):
            raise CuratorError(f"{folder!r} is not a folder to upload to")
        # Under the extension of what each holds, asked before anything is sent: an image of no known kind goes nowhere.
        files = {name: f"{name}.{_EXTENSIONS[_image_content_type(data)]}" for name, data in images.items()}
        # A folder of this run's own: curator never overwrites, so a name uploaded before would be scored as it was.
        folder = f"{folder or 'mask-guided'}/{uuid.uuid4().hex[:12]}"
        scan_id: str | None = None
        rows: list[dict] = []
        try:
            self._upload(folder, {files[name]: data for name, data in images.items()})
            scan_id = self._scan(folder)
            rows = self._select(scan_id)
        except CuratorError as exc:
            if scan_id is not None:
                raise
            # Curator deletes only by scan, and no scan ran: the portraits stay on it. Say where in the error, which
            # the step keeps in its record, so they can still be found and removed.
            raise CuratorError(
                f"{exc}; any portraits uploaded for this check are left on curator in {folder!r} (curator deletes "
                "only by scan): delete that folder from curator's library"
            ) from exc
        finally:
            # Every image uploaded, by the path curator gave it; one curator did not list goes by the name it was
            # uploaded under, or it would stay there with no scan left to delete it by.
            listed = {Path_stem(r["rel_path"]) for r in rows}
            paths = [r["rel_path"] for r in rows] + [file for name, file in files.items() if name not in listed]
            self._remove(scan_id, paths, folder)
        by_stem = {Path_stem(r["rel_path"]): r for r in rows}
        out: list[FaceSourceRow] = []
        for name in images:
            found = by_stem.get(name)
            if found is None:
                out.append(FaceSourceRow(name=name, keep_reason="face-source:missing"))
            else:
                out.append(
                    FaceSourceRow(
                        name=name,
                        keep_reason=str(found.get("keep_reason") or ""),
                        rank=found.get("rank") if isinstance(found.get("rank"), int) else None,
                    )
                )
        return out

    def _upload(self, folder: str, images: dict[str, bytes]) -> None:
        """Send *images* (file name → bytes) into *folder*."""
        boundary = f"----mask{uuid.uuid4().hex}"
        parts: list[bytes] = []
        for filename, data in images.items():
            parts.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="files"; filename="{filename}"\r\n'
                    f"Content-Type: {_image_content_type(data)}\r\n\r\n"
                ).encode()
                + data
                + b"\r\n"
            )
        parts.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="folder"\r\n\r\n{folder}\r\n--{boundary}--\r\n'
            ).encode()
        )
        body = b"".join(parts)
        self._call(
            "POST",
            "/upload",
            body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )

    def _scan(self, folder: str) -> str:
        payload = self._call("POST", "/scan/folder", json.dumps({"path": folder}).encode())
        data = _object(payload, "scan")
        scan_id = data.get("scan_id") or data.get("id")
        if not isinstance(scan_id, str) or not scan_id:
            raise CuratorError("curator scan returned no scan_id")
        return scan_id

    def _select(self, scan_id: str) -> list[dict]:
        body = json.dumps({"face_source": {}, "rank": "identity", "min_score": 0.0}).encode()
        payload = self._call("POST", f"/scan/{parse.quote(scan_id, safe='')}/select", body)
        data = _object(payload, "select")
        rows = data.get("rows")
        if not isinstance(rows, list):
            raise CuratorError("curator select returned no rows")
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("rel_path"), str)]

    def _remove(self, scan_id: str | None, paths: list[str], folder: str) -> None:
        """Take the uploaded portraits off curator again: the images, then the scan's record. Curator deletes images
        only where it is allowed to (``CURATOR_ALLOW_DELETE``); what stays is logged, and never fails the check."""
        if scan_id is None:
            log.warning(
                "curator_images_left", folder=folder, reason="the scan did not run, and curator deletes by scan"
            )
            return
        scan = f"/scan/{parse.quote(scan_id, safe='')}"
        # One batch failing used to skip every later batch and the scan delete, so those portraits and the scan
        # record that named them both stayed. Try every batch, then the scan, and name whatever is still there.
        left: list[str] = []
        reasons: list[str] = []
        for at in range(0, len(paths), DELETE_BATCH):
            batch = paths[at : at + DELETE_BATCH]
            body = json.dumps({"rel_paths": batch}).encode()
            try:
                self._call("POST", f"{scan}/delete", body)
            except CuratorError as exc:
                left.extend(batch)
                reasons.append(str(exc))
        try:
            self._call("DELETE", scan, b"")
        except CuratorError as exc:
            reasons.append(str(exc))
        if reasons:
            log.warning("curator_images_left", folder=folder, reason="; ".join(reasons), paths=left)

    def _call(self, method: str, path: str, body: bytes, *, content_type: str = "application/json") -> bytes:
        url = f"{self.url.rstrip('/')}{path}"
        if parse.urlsplit(url).scheme not in ("http", "https"):  # urllib also opens file:, ftp: and data:
            raise CuratorError(f"curator {self.url!r} is not an http(s) URL: set ARGUS_MASK_CURATOR_URL to its address")
        req = request.Request(  # noqa: S310 - http(s) only, checked above
            url,
            data=body,
            method=method,
            headers={"Content-Type": content_type, **self._auth},
        )
        try:
            with self.opener(req, timeout=self.timeout) as reply:
                return reply.read()
        except error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            exc.close()
            raise CuratorError(f"curator {method} {path}: {exc.code} {detail}{self._why(exc.code)}") from exc
        except (OSError, HTTPException) as exc:  # HTTPException: a reply cut short or malformed (IncompleteRead, ...)
            raise CuratorError(f"curator is unreachable at {self.url}: {type(exc).__name__}: {exc}") from exc

    def _why(self, code: int) -> str:
        """What to do about a 401 or 503 from curator's token check: name the variable, never the value."""
        if code == 401:
            if self._auth:
                return f" ({TOKEN_VAR} was refused: set it to the token curator has)"
            if peer_token("curator"):
                return (
                    f" ({TOKEN_VAR} was not sent: {self.url} is plain http to a host that is neither loopback nor in "
                    f"{PLAIN_HTTP_KEY_HOSTS_VAR}; use https, or list the host there)"
                )
            return f" ({TOKEN_VAR} is not set: set it to the token curator has, in the environment or the suite file)"
        if code == 503 and not self._auth:
            return f" (a curator with no {TOKEN_VAR} of its own refuses every write unless it binds loopback)"
        return ""


def _object(payload: bytes, what: str) -> dict:
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise CuratorError(f"curator {what} returned non-JSON") from exc
    if not isinstance(data, dict):
        raise CuratorError(f"curator {what} returned {type(data).__name__}, not an object")
    return data


def Path_stem(rel_path: str) -> str:
    """``a/b/c1.png`` → ``c1``."""
    name = rel_path.rsplit("/", 1)[-1]
    if "." in name:
        return name.rsplit(".", 1)[0]
    return name


# face_source keep_reason → (check name, verdict). Hard failures refuse; pose/quality advise.
FACE_SOURCE_CHECKS: dict[str, tuple[str, str]] = {
    "face-source:no-face": ("identity", "refused"),
    "face-source:faces": ("identity", "refused"),
    "face-source:age": ("adult", "refused"),
    "face-source:no-age": ("adult", "refused"),
    "face-source:face-size": ("framing", "refused"),
    "face-source:yaw": ("frontal", "advisory"),
    "face-source:pitch": ("frontal", "advisory"),
    "face-source:roll": ("frontal", "advisory"),
    "face-source:face-sharpness": ("sharpness", "advisory"),
    "face-source:eyes": ("eyes", "advisory"),
    "face-source:mouth": ("eyes", "advisory"),  # mouth-open sits with eyes/pose quality from curator
    "face-source:identity": ("identity", "advisory"),
    "face-source:identity-distance": ("identity", "advisory"),
    "face-source:missing": ("identity", "refused"),
}

CURATOR_CHECK_NAMES = ("identity", "adult", "frontal", "sharpness", "eyes")
