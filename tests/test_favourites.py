"""The starred faces' file: changes take turns, and a file that cannot be read is never written over."""

from __future__ import annotations

import json
import threading

import pytest

from argus_mask.editor import favourites as module
from argus_mask.editor.favourites import Favourites


def test_two_stars_set_at_once_are_both_kept(tmp_path, monkeypatch) -> None:
    stars = Favourites(tmp_path)
    writing, go = threading.Event(), threading.Event()

    class SlowFirstWrite:
        """json, whose first dumps waits: the first change is held between its read and its write."""

        loads = staticmethod(json.loads)

        @staticmethod
        def dumps(value):
            if not writing.is_set():
                writing.set()
                assert go.wait(10)
            return json.dumps(value)

    monkeypatch.setattr(module, "json", SlowFirstWrite)
    first = threading.Thread(target=stars.set, args=("stock-01", True))
    second = threading.Thread(target=stars.set, args=("stock-02", True))
    first.start()
    assert writing.wait(10)
    second.start()
    second.join(0.5)  # without turns it reads the empty list here, and the first write then drops its star
    go.set()
    first.join(10)
    second.join(10)
    assert stars.all() == {"stock-01", "stock-02"}


def test_a_renamed_face_keeps_its_star_and_an_unstarred_one_gains_none(tmp_path) -> None:
    stars = Favourites(tmp_path)
    stars.set("stock-01", True)
    stars.repoint("stock-01", "stock-09")
    stars.repoint("stock-02", "stock-03")  # never starred: its new name is not either
    assert stars.all() == {"stock-09"}
    stars.repoint("stock-09", None)
    assert stars.all() == set() and [p.name for p in tmp_path.iterdir()] == ["favourites.json"]


@pytest.mark.parametrize("kept", ['["stock-01", "stock-02"', '{"stock-01": true}'], ids=["cut short", "not a list"])
def test_a_file_that_cannot_be_read_is_not_written_over(tmp_path, kept) -> None:
    stars = Favourites(tmp_path)
    stars.path.write_text(kept)
    assert stars.all() == set()  # the page still lists the faces, with no stars
    with pytest.raises(OSError, match="fix it, or remove it"):
        stars.set("stock-03", True)
    with pytest.raises(OSError, match="fix it, or remove it"):
        stars.repoint("stock-01", None)
    assert stars.path.read_text() == kept
    assert [p.name for p in tmp_path.iterdir()] == ["favourites.json"]
