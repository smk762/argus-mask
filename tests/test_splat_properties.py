"""Property tests for LAM splat archives (#291): :func:`inspect_splat` reads a zip it does not control, so whatever
the archive holds it answers with a report or a :class:`FaceError`, and a report means the archive is exactly one
plain folder of the format's own members.

The archives are written here byte by byte (``zipfile`` will not write most of what an archive from outside can hold):
every header field is the test's to set. Each starts as a valid head and is then changed a few times, so most of
them get past the first check and many are accepted.
"""

from __future__ import annotations

import posixpath
import re
import stat
import struct
import tempfile
import zlib
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

import pytest
from hypothesis import assume, event, example, given
from hypothesis import strategies as st

from argus_mask.faces import SPLAT_MAX_MEMBERS, SPLAT_OPTIONAL, SPLAT_REQUIRED, FaceError, _member_name, inspect_splat
from tests.helpers import make_glb, splat_members

# The test's own copy of the contract, not the code's constants: the members a LAM head has, and a plain folder name.
REQUIRED = {"skin.glb", "offset.ply", "animation.glb", "vertex_order.json"}
ALLOWED = REQUIRED | {"iris_occlusion.json"}
PLAIN_FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,127}")
STORED, DEFLATED = 0, 8
ENCRYPTED = 0x1
GOOD = splat_members() | {"iris_occlusion.json": b'{"left_iris": [[1, 2]]}'}


@dataclass(frozen=True)
class Entry:
    """One member as it is written: what it holds, and what its headers claim."""

    name: str
    data: bytes = b""
    method: int = DEFLATED
    mode: int = 0  # the Unix mode in the external attributes: its file-type bits say link, fifo, device
    flags: int = 0
    size_off: int = 0  # added to the unpacked size the headers claim
    packed_off: int = 0  # added to the packed size the headers claim
    crc_xor: int = 0
    local_name: str | None = None  # the name in the local header, when it is not the directory's

    def __repr__(self) -> str:  # a failing archive is printed whole: say a model's bytes by their length
        shown = {k: v for k, v in vars(self).items() if k == "name" or v != type(self).__dataclass_fields__[k].default}
        if len(self.data) > 64:
            shown["data"] = f"<{len(self.data)} bytes>"
        return f"Entry({', '.join(f'{k}={v!r}' for k, v in shown.items())})"


def _packed(entry: Entry) -> bytes:
    if entry.method == DEFLATED:
        deflate = zlib.compressobj(6, zlib.DEFLATED, -15)
        return deflate.compress(entry.data) + deflate.flush()
    return entry.data  # stored; or a method this reader does not take, whose bytes it never reads


def write_zip(path: Path, entries: list[Entry]) -> Path:
    """A zip archive holding *entries* as given, true or not."""
    body, directory = bytearray(), bytearray()
    for entry in entries:
        name = entry.name.encode("utf-8")
        local = name if entry.local_name is None else entry.local_name.encode("utf-8")
        packed = _packed(entry)
        flags = entry.flags | (0 if entry.name.isascii() else 0x800)
        crc = (zlib.crc32(entry.data) ^ entry.crc_xor) & 0xFFFFFFFF
        sizes = (max(0, len(packed) + entry.packed_off), max(0, len(entry.data) + entry.size_off))
        offset = len(body)
        body += struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, flags, entry.method, 0, 0x21, crc, *sizes, len(local), 0)
        body += local + packed
        directory += struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50,
            (3 << 8) | 20,  # made on Unix, so the external attributes carry a mode
            20,
            flags,
            entry.method,
            0,
            0x21,
            crc,
            *sizes,
            len(name),
            0,
            0,
            0,
            0,
            (entry.mode & 0xFFFF) << 16,
            offset,
        )
        directory += name
    end = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries), len(directory), len(body), 0)
    path.write_bytes(bytes(body) + bytes(directory) + end)
    return path


def head(folder: str = "avatar", members: dict[str, bytes] | None = None) -> list[Entry]:
    files = GOOD if members is None else members
    return [Entry(f"{folder}/"), *(Entry(f"{folder}/{name}", data) for name, data in files.items())]


def _inspect(entries: list[Entry]):
    with tempfile.TemporaryDirectory(prefix="splat-prop-") as folder:
        return inspect_splat(write_zip(Path(folder) / "head.zip", entries))


# ---- generated archives ------------------------------------------------------------------------

GOOD_FOLDERS = st.sampled_from(["avatar", "A head.v2", "c-101_x"])
BAD_FOLDERS = st.sampled_from([".hidden", "", "..", ".", "é", "x" * 129, "a\\b", "C:"])
FOLDERS = st.one_of(*[GOOD_FOLDERS] * 5, BAD_FOLDERS)  # mostly a good folder: a bad one is refused at once
PARTS = st.sampled_from(["{F}", "skin.glb", "offset.ply", "notes.txt", "sub", "..", ".", "", "C:", "a\\b", "\x00"])
MEMBERS = st.sampled_from(sorted(ALLOWED))
# A name to give a member: "{F}" stands for the head's own folder, so most of these are one step from a good name.
NEAR = st.sampled_from(
    [
        *("{F}/notes.txt", "{F}/.DS_Store", "{F}/sub/", "{F}", "{F}//", "readme.txt", "__MACOSX/", "{F}/Skin.glb"),
        *("{F}/{M}", "{F}/sub/{M}", "{F}/./{M}", "{F}/../{F}/{M}", "{F}//{M}", "{F}\\{M}", "{M}", "{F}/{M}\x00.txt"),
        *("other/{M}", "other/", "/{F}/{M}", "C:/{F}/{M}", "{F}/{M}/"),
    ]
).flatmap(lambda shape: MEMBERS.map(lambda member: shape.replace("{M}", member)))
WILD = st.lists(PARTS, min_size=1, max_size=4).map("/".join)
NAMES = st.one_of(NEAR, NEAR, NEAR, WILD, WILD.map(lambda name: "/" + name))
MODES = st.sampled_from(
    [
        stat.S_IFLNK | 0o777,
        stat.S_IFIFO | 0o644,
        stat.S_IFCHR | 0o600,
        stat.S_IFBLK | 0o600,
        stat.S_IFSOCK | 0o600,
        stat.S_IFDIR | 0o755,
        stat.S_IFREG | 0o644,
        0o644,
    ]
)
CONTENTS = st.one_of(
    st.binary(max_size=64),
    st.sampled_from(
        [
            b"ply\nend_header\n",
            b"ply\nelement vertex " + b"9" * 40 + b"\nend_header\n",
            b"[" * 100_000,
            b"[1, 2",
            b"glTF but not really",
            make_glb(["jawOpen", "myOwnShape"]),
            make_glb(()),
            bytes(200_000),  # packs to far under a hundredth of its size
        ]
    ),
)
slots = st.integers(0, 12)
CHANGES = st.one_of(
    st.tuples(st.just("rename"), slots, NAMES),
    st.tuples(st.just("add"), NAMES, CONTENTS),
    st.tuples(st.just("add"), NAMES, CONTENTS),  # twice: a member too many is most of what a careless zip holds
    st.tuples(st.just("drop"), slots),
    st.tuples(st.just("again"), slots),
    st.tuples(st.just("mode"), slots, MODES),
    st.tuples(st.just("flags"), slots, st.sampled_from([ENCRYPTED, 0x8, 0x20, 0x40, 0x800])),
    st.tuples(st.just("method"), slots, st.sampled_from([STORED, DEFLATED, 9, 12, 14, 93, 99])),
    st.tuples(st.just("size"), slots, st.sampled_from([-1, 1, -1000, 1 << 20, 1 << 27, 1 << 31])),
    st.tuples(st.just("packed"), slots, st.sampled_from([-1, 1, -1000, 1000])),
    st.tuples(st.just("crc"), slots, st.integers(1, 0xFFFFFFFF)),
    st.tuples(st.just("content"), slots, CONTENTS),
    st.tuples(st.just("local"), slots, NAMES),
)


def changed(folder: str, members: dict[str, bytes], changes: list[tuple]) -> list[Entry]:
    """A head in *folder*, then each of *changes* made to it in turn."""
    out = head(folder, members)
    for kind, *rest in changes:
        if kind == "add":
            out.append(Entry(rest[0].replace("{F}", folder), rest[1]))
            continue
        if not out:
            continue
        at = rest[0] % len(out)
        old = out[at]
        if kind == "drop":
            del out[at]
        elif kind == "again":
            out.append(old)
        elif kind == "rename":
            out[at] = replace(old, name=rest[1].replace("{F}", folder))
        elif kind == "local":
            out[at] = replace(old, local_name=rest[1].replace("{F}", folder))
        elif kind == "flags":
            out[at] = replace(old, flags=old.flags | rest[1])
        else:
            field = {"mode": "mode", "method": "method", "size": "size_off", "packed": "packed_off", "crc": "crc_xor"}
            out[at] = replace(old, **{field.get(kind, "data"): rest[1]})
    return out


archives = st.builds(changed, FOLDERS, st.sampled_from([GOOD, splat_members()]), st.lists(CHANGES, max_size=3))


def _holds_to_the_contract(entries: list[Entry], report) -> None:
    """What an accepted archive is, said without the reader: one plain folder, the format's members, nothing else."""
    names = [entry.name for entry in entries]
    assert len(names) <= SPLAT_MAX_MEMBERS and len(set(names)) == len(names)
    tops = {name.split("/")[0] for name in names}
    assert tops == {report.folder} and PLAIN_FOLDER.fullmatch(report.folder)
    files: dict[str, Entry] = {}
    for entry in entries:
        assert not entry.flags & ENCRYPTED and entry.method in (STORED, DEFLATED), entry.name
        kind = stat.S_IFMT(entry.mode)
        if entry.name == f"{report.folder}/" or entry.name.endswith("/"):
            assert entry.name.rstrip("/") == report.folder, entry.name  # the folder itself, and no folder inside it
            assert kind in (0, stat.S_IFDIR), entry.name
            continue
        top, _, member = entry.name.partition("/")
        assert top == report.folder and member in ALLOWED, entry.name  # directly in it, and a member of the format
        assert kind in (0, stat.S_IFREG), entry.name
        files[member] = entry
    assert set(files) >= REQUIRED
    assert set(report.members) == set(files)
    for member, entry in files.items():
        claimed = len(entry.data) + entry.size_off
        assert report.members[member] <= claimed, member  # never more than the archive said it holds
        if not entry.size_off and not entry.crc_xor:
            assert report.members[member] == len(entry.data), member
    assert report.skin.present and not report.skin.extra


@given(entries=archives)
@example(entries=head())
@example(entries=head(members=splat_members()))
@example(entries=[Entry("avatar/skin.glb", GOOD["skin.glb"])])
@example(entries=[*head(), Entry("avatar/../evil.glb", b"x")])
@example(entries=[*head(), Entry("/etc/evil", b"x")])
@example(entries=[*head(), Entry("C:/evil", b"x")])
@example(entries=[*head(), Entry("avatar\\evil.json", b"x")])
@example(entries=[*head(), replace(head()[1], name="avatar/skin.glb")])
@example(entries=[*head(), Entry("avatar/notes.txt", b"hello")])
@example(entries=[*head(), Entry("other/skin.glb", GOOD["skin.glb"])])
@example(entries=[*head(), Entry("avatar/sub/")])
@example(entries=[*head()[:2], *(replace(e, name=e.name.replace("/", "/sub/")) for e in head()[2:])])
@example(entries=[replace(e, mode=stat.S_IFLNK | 0o777) if e.name.endswith(".ply") else e for e in head()])
@example(entries=[replace(e, flags=ENCRYPTED) if e.name.endswith(".ply") else e for e in head()])
@example(entries=[replace(e, method=14) if e.name.endswith(".ply") else e for e in head()])
@example(entries=[replace(e, crc_xor=1) if e.name.endswith(".ply") else e for e in head()])
@example(entries=[replace(e, size_off=-1) if e.name.endswith(".ply") else e for e in head()])
@example(entries=[replace(e, size_off=1 << 31) if e.name.endswith(".ply") else e for e in head()])
# Found by this test, and pinned: a member's name is now checked as the archive wrote it.
@example(entries=[replace(e, name=e.name + "\x00.txt") if e.name.endswith(".ply") else e for e in head()])
@example(entries=[replace(head()[0], name="avatar/\x00"), *head()[1:]])
def test_an_archive_is_reported_or_refused_and_a_report_means_the_contract_holds(entries: list[Entry]) -> None:
    try:
        report = _inspect(entries)
    except FaceError as exc:
        event("refused: " + re.sub(r"^.*head\.zip: ", "", str(exc))[:24])
        return
    event("accepted")
    _holds_to_the_contract(entries, report)


@given(folder=FOLDERS, optional=st.booleans(), stored=st.booleans(), order=st.randoms(use_true_random=False))
def test_a_head_that_keeps_the_contract_is_accepted(folder: str, optional: bool, stored: bool, order) -> None:
    """The other half: the refusals above are not a reader that refuses everything."""
    assume(PLAIN_FOLDER.fullmatch(folder))
    entries = head(folder, GOOD if optional else splat_members())
    order.shuffle(entries)
    if stored:
        entries = [replace(entry, method=STORED) for entry in entries]
    report = _inspect(entries)
    assert report.folder == folder
    assert report.members == {e.name.partition("/")[2]: len(e.data) for e in entries if not e.name.endswith("/")}


# ---- member names ------------------------------------------------------------------------------

NAME_PARTS = st.sampled_from(["a", "b.glb", "..", ".", "", "...", ".hidden", "C:", "c:x", "a\\b", "\x00", " "])
member_names = st.one_of(
    st.lists(NAME_PARTS, max_size=5).map("/".join),
    st.lists(NAME_PARTS, max_size=4).map(lambda parts: "/" + "/".join(parts)),
    st.text(st.sampled_from("ab./\\:\x00 C"), max_size=8),
    st.text(max_size=12),
)


@given(name=member_names)
@example(name="a/")
@example(name="a//")  # a folder's trailing slashes are dropped, as normpath drops them
@example(name="a/./b")
@example(name="a/../b")
@example(name="..")
@example(name="c:x")
def test_member_name_agrees_with_normpath(name: str) -> None:
    """Compared with ``posixpath.normpath``: a name is taken only if normalising it changes nothing (bar a folder's
    trailing slash) and it stays inside, and then it is taken as that same path."""
    want = posixpath.normpath(name) if name else ""
    inside = bool(name) and want not in (".", "..") and not want.startswith(("/", "../"))
    plain = "\\" not in name and "\x00" not in name and not re.match(r"[A-Za-z]:", name)
    if inside and plain and want == name.rstrip("/"):
        got = _member_name(name, "head.zip")
        assert got == PurePosixPath(want) and str(got) == want
        assert not got.is_absolute() and all(part not in ("", ".", "..") for part in got.parts)
    else:
        with pytest.raises(FaceError):
            _member_name(name, "head.zip")


def test_the_contract_here_is_the_readers() -> None:
    """The test's own copy of the member list is still the reader's: a format change is made in both, on purpose."""
    assert set(SPLAT_REQUIRED) == REQUIRED and set(SPLAT_REQUIRED + SPLAT_OPTIONAL) == ALLOWED
