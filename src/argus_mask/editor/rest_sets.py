"""The editor's rest sets: ``argus_mask.expressions.Expressions``, each change made under a lock other processes take.

``scripts/fetch_stock_head.py`` adds a stock head's rest set to the same ``expressions.json``. Each writer reads the
file, changes it and replaces it whole, so both hold an exclusive ``flock`` on ``<assets>/.expressions.lock`` from the
read to the replace: a set or choice one writes while the other is mid-change is never lost. (The store's own
threading lock covers only the editor's threads; the server only reads the file.)
"""

from __future__ import annotations

import contextlib
import fcntl
import os
from collections.abc import Iterator

from argus_mask.expressions import Expressions
from argus_mask.models import RestSet

EXPRESSIONS_LOCK = ".expressions.lock"  # scripts/fetch_stock_head.py takes the same lock


class LockedExpressions(Expressions):
    """Expressions whose every read-modify-write holds the assets' expressions lock."""

    @contextlib.contextmanager
    def _held(self) -> Iterator[None]:
        fd = os.open(self.path.with_name(EXPRESSIONS_LOCK), os.O_RDWR | os.O_CREAT, 0o666)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def choose(self, face_id: str, name: str | None) -> None:
        with self._held():
            super().choose(face_id, name)

    def define(self, rest: RestSet) -> None:
        with self._held():
            super().define(rest)

    def remove(self, name: str) -> bool:
        with self._held():
            return super().remove(name)

    def repoint(self, old: str, new: str | None) -> None:
        with self._held():
            super().repoint(old, new)
