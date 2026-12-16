"""Property tests for the places a path from outside is kept under a root (#291): a pack's members under the data
directory, a guided build's work files under its own directory, a face's model file in the face's directory.

Each root here holds links as well as folders. Whatever path is asked for, the answer is a refusal in the module's
own words or a place that is really inside: the path resolved until it stops changing, worked out here one link at
a time by no library call the code under test uses.

And the other half, so the refusals are not a check that refuses everything: a path that really is a new file inside
its root, by no link where none is allowed, is taken.
"""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st

from argus_mask.editor.guided import GUIDED_DIR, GuidedError, GuidedStore
from argus_mask.editor.packs import PackError, plan, unpack
from argus_mask.faces import FaceError, FaceStore
from argus_mask.models import ModelFile

SECRET = b"outside the root"


def really(path: Path) -> Path | None:
    """Where *path* leads, following each link in turn; None if it never settles, goes on past a file or back
    up from a folder that is not there. A path need not exist."""
    # Not os.path.abspath: it drops ".." by the text alone, before the link it follows is read.
    todo = list(reversed(Path(os.getcwd(), path).parts[1:]))
    at = Path("/")
    hops = 0
    while todo:
        if at.is_file():  # a file has nothing under it, and no way back up through it
            return None
        part = todo.pop()
        if part == ".":
            continue
        if part == "..":
            if not at.is_dir():  # there is no way back up from a folder that is not there
                return None
            at = at.parent
            continue
        step = at / part
        if step.is_symlink():
            hops += 1
            if hops > 40:
                return None
            target = os.readlink(step)
            if target.startswith("/"):
                at = Path("/")
            todo.extend(reversed([p for p in target.split("/") if p]))
            continue
        at = step
    return at


def tree(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def plant_links(root: Path, outside: Path) -> None:
    """The links under test, in *root*."""
    (root / "loop").symlink_to("loop")
    (root / "out").symlink_to(outside, target_is_directory=True)
    (root / "via").symlink_to("loop/../out")
    (root / "sub").mkdir()
    (root / "near").symlink_to("sub", target_is_directory=True)  # a link that stays inside


@contextmanager
def a_root() -> Iterator[tuple[Path, Path]]:
    """A folder to make a root in, and a folder beside it that nothing under test may touch."""
    with tempfile.TemporaryDirectory(prefix="contain-prop-") as folder:
        outside = Path(folder).resolve() / "outside"
        outside.mkdir()
        (outside / "x.bin").write_bytes(SECRET)
        yield Path(folder).resolve(), outside


PARTS = st.sampled_from(["sub", "loop", "out", "via", "near", "x.bin", "new.bin", "packs"])
paths = st.lists(PARTS, min_size=1, max_size=4).map("/".join)


# ---- a pack's members -----------------------------------------------------------------------------


@given(names=st.lists(paths, min_size=1, max_size=4, unique=True))
# Found by this test on Python 3.11 and 3.12, and pinned: a member's path is now resolved until it stops changing,
# and one that never does is refused as a pack is.
@example(names=["loop/x.bin"])
@example(names=["loop"])
@example(names=["via/x.bin"])
@example(names=["via/new.bin"])
@example(names=["out/new.bin"])
@example(names=["near/new.bin"])
@example(names=["sub/new.bin"])
@example(names=["new.bin", "packs/x.bin", "sub/sub/x.bin"])  # nothing in the way: installed
def test_a_pack_is_refused_or_lands_inside_the_data_directory(names: list[str]) -> None:
    with a_root() as (folder, outside):
        data = folder / "data"
        data.mkdir()
        plant_links(data, outside)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("packs/hair09.json", "{}")
            for name in names:
                archive.writestr(name, b"from the pack")
        (folder / "pack.zip").write_bytes(buf.getvalue())
        before = tree(data)
        # A pack to install, said without the code: every member a new file of the data directory by no link, and
        # none of them a folder another is in.
        files = ["packs/hair09.json", *names]
        sound = all(really(data / name) == data / name and not (data / name).is_dir() for name in names)
        sound = sound and not any(other.startswith(name + "/") for name in files for other in files)
        try:
            todo, _ = plan(folder / "pack.zip", data, "hair09")
        except PackError:
            assert not sound, names
            assert tree(data) == before and tree(outside) == {"x.bin": SECRET}
            return
        for _, rel in todo:
            assert really(data / rel) is not None and really(data / rel).is_relative_to(data), rel
        try:
            unpack(folder / "pack.zip", data, "hair09")
        except (PackError, OSError):  # a name that is a file and a folder at once: the install fails whole
            assert not sound, names
            assert tree(data) == before
        else:
            for name in names:  # installed: each member is a file of the data directory itself, by no link
                assert (data / name).read_bytes() == b"from the pack" and really(data / name) == data / name
        assert tree(outside) == {"x.bin": SECRET}


# ---- a guided build's work files -------------------------------------------------------------------


@given(file=paths, data=st.binary(max_size=8))
@example(file="loop/x.bin", data=b"")
@example(file="via/x.bin", data=b"")
@example(file="via/new.bin", data=b"")
@example(file="out/x.bin", data=b"")
@example(file="near/new.bin", data=b"")
@example(file="sub/new.bin", data=b"kept")  # nothing in the way: kept
@example(file="sub", data=b"")  # a folder already: refused in the store's words
def test_a_builds_file_is_refused_or_kept_inside_the_build(file: str, data: bytes) -> None:
    with a_root() as (folder, outside):
        store = GuidedStore(folder)
        store.create("guide")
        build = folder / GUIDED_DIR / "guide"
        plant_links(build, outside)
        # A file to keep, said without the code: it leads to a place in the build that is not a folder already.
        leads = really(build / file)
        sound = leads is not None and leads != build and leads.is_relative_to(build) and not leads.is_dir()
        try:
            path = store.path("guide", file)
        except GuidedError:
            path = None
        else:
            assert really(path) is not None and really(path).is_relative_to(build), file
        try:
            store.keep("guide", "made", file, data)
        except GuidedError:
            assert not sound, file
        else:
            assert path is not None and really(path).read_bytes() == data
            assert sound and really(path) == leads, file
        assert tree(outside) == {"x.bin": SECRET}


# ---- a face's model file ----------------------------------------------------------------------------

TARGETS = st.one_of(
    st.sampled_from(
        ["real.glb", "sub/real.glb", "out/x.bin", "via/x.bin", "loop/../out/x.bin", "loop", "near/real.glb"]
    ),
    st.lists(
        st.sampled_from(["sub", "loop", "out", "via", "near", "..", ".", "real.glb", "x.bin"]), min_size=1, max_size=5
    ).map("/".join),
)


@given(target=st.none() | TARGETS, absolute=st.booleans())
@example(target="loop/../out/x.bin", absolute=False)
@example(target="via/x.bin", absolute=False)
@example(target="out/x.bin", absolute=True)
@example(target="real.glb", absolute=False)
@example(target="sub/../real.glb", absolute=True)
@example(target=None, absolute=False)
def test_a_model_file_is_refused_or_is_in_the_faces_directory(target: str | None, absolute: bool) -> None:
    """The model's name is one plain segment; what it is may be a link, to anywhere. Every file it could lead to
    holds the same bytes, so only where it is decides."""
    with a_root() as (folder, outside):
        face = folder / "face"
        face.mkdir()
        plant_links(face, outside)
        for real in (face / "real.glb", face / "sub" / "real.glb", face / "sub" / "x.bin"):
            real.write_bytes(SECRET)
        if target is None:
            (face / "head.glb").write_bytes(SECRET)
        else:
            (face / "head.glb").symlink_to(str(face / target) if absolute else target)
        model = ModelFile(file="head.glb", sha256=hashlib.sha256(SECRET).hexdigest())
        leads = really(face / "head.glb")
        sound = leads is not None and leads.is_file() and leads.parent == face
        try:
            path = FaceStore(folder)._model(face, model, "the model")
        except FaceError:
            assert not sound, target  # a file of the face's own directory, plain or by a link, is taken
            return
        assert sound and really(path) == leads, target


def test_really_follows_a_link_before_going_back_up_from_it(tmp_path: Path) -> None:
    """The checker the properties trust: ".." after a link is the target's parent, not the link's."""
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "link").symlink_to(tmp_path / "a" / "b")
    assert really(tmp_path / "root" / "link" / ".." / "x") == tmp_path.resolve() / "a" / "x"
