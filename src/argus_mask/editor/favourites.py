"""The faces starred on the Broadcast page, kept in the assets root so every device shows the same ones."""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path

FILE_NAME = "favourites.json"

# One editor process serves every page, and its routes run on several threads: a change reads the whole list and
# writes it back, so two changes at once must take turns or the second write drops the first.
_CHANGING = threading.Lock()


class Favourites:
    def __init__(self, assets_dir: Path) -> None:
        self.path = assets_dir / FILE_NAME

    def all(self) -> set[str]:
        """The starred ids. A missing or unreadable file stars nothing: the faces are still listed."""
        try:
            return self._stored()
        except OSError:
            return set()

    def _stored(self) -> set[str]:
        """The starred ids to change and write back: none when there is no file yet, and an `OSError` when the file
        is there but cannot be read as a list, so a change never writes over stars it could not see."""
        try:
            ids = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return set()
        except ValueError as exc:
            raise OSError(f"{self.path} is not JSON ({exc}): fix it, or remove it to start with no stars") from exc
        if not isinstance(ids, list):
            raise OSError(f"{self.path} is not a list of face ids: fix it, or remove it to start with no stars")
        return {i for i in ids if isinstance(i, str)}

    def _change(self, off: str | None, on: str | None, *, only_if_starred: bool = False) -> None:
        with _CHANGING:
            ids = self._stored()
            if only_if_starred and off not in ids:
                return
            ids = (ids - {off}) | ({on} if on is not None else set())
            part = self.path.with_name(f".{uuid.uuid4().hex}.part")
            try:
                part.write_text(json.dumps(sorted(ids)) + "\n", encoding="utf-8")
                part.replace(self.path)
            finally:
                part.unlink(missing_ok=True)

    def set(self, face_id: str, on: bool) -> None:
        self._change(None if on else face_id, face_id if on else None)

    def repoint(self, face_id: str, new_id: str | None) -> None:
        """A star follows a renamed face, and goes with a deleted one (*new_id* None): one read and one write."""
        self._change(face_id, new_id, only_if_starred=True)
