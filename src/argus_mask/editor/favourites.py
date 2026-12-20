"""The faces starred on the Broadcast page, kept in the assets root so every device shows the same ones."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

FILE_NAME = "favourites.json"


class Favourites:
    def __init__(self, assets_dir: Path) -> None:
        self.path = assets_dir / FILE_NAME

    def all(self) -> set[str]:
        """The starred ids. A missing or unreadable file stars nothing: the faces are still listed."""
        try:
            ids = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        return {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()

    def set(self, face_id: str, on: bool) -> None:
        ids = self.all()
        ids = ids | {face_id} if on else ids - {face_id}
        part = self.path.with_name(f".{uuid.uuid4().hex}.part")
        part.write_text(json.dumps(sorted(ids)) + "\n", encoding="utf-8")
        part.replace(self.path)

    def repoint(self, face_id: str, new_id: str | None) -> None:
        """A star follows a renamed face, and goes with a deleted one (*new_id* None)."""
        if face_id not in self.all():
            return
        self.set(face_id, False)
        if new_id is not None:
            self.set(new_id, True)
