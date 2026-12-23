from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from argus_mask.faces import FaceStore, build_manifest
from argus_mask.models import FaceManifest
from tests.helpers import STOCK, make_glb, make_splat_zip

_SPEC = importlib.util.spec_from_file_location(
    "fetch_stock_head", Path(__file__).resolve().parent.parent / "scripts" / "fetch_stock_head.py"
)
fetch_stock_head = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fetch_stock_head)


@pytest.fixture
def published(tmp_path, monkeypatch):
    """A lock directory for one head, and a stand-in for the download that serves *served* bytes."""
    model = make_glb()
    source = tmp_path / "built" / "head.glb"
    source.parent.mkdir()
    source.write_bytes(model)
    manifest = build_manifest(source, face_id="stock-test", name="Test head", provenance=STOCK)
    locks = tmp_path / "locks"
    locks.mkdir()
    url = "https://example.invalid/stock-test.glb"
    (locks / "stock-test.lock.json").write_text(
        json.dumps({"url": url, "size": len(model), "manifest": manifest.model_dump(mode="json")})
    )
    served = {"body": model, "calls": 0}

    class Reply:
        def __init__(self) -> None:
            self._rest = served["body"]

        def read(self, n: int) -> bytes:
            block, self._rest = self._rest[:n], self._rest[n:]
            return block

        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            pass

    def urlopen(requested: str, timeout: float):
        assert requested == url
        served["calls"] += 1
        return Reply()

    monkeypatch.setattr(fetch_stock_head._OPENER, "open", urlopen)
    return locks, served


def test_a_fetched_head_is_one_the_server_will_serve(tmp_path, published) -> None:
    locks, served = published
    directory, downloaded = fetch_stock_head.fetch("stock-test", tmp_path / "assets", lock_dir=locks)
    assert downloaded and directory == tmp_path / "assets" / "stock-test"
    manifest, model = FaceStore(tmp_path / "assets").load("stock-test")
    assert manifest.provenance.kind == "stock" and model.read_bytes() == served["body"]
    # A second run finds the same file and downloads nothing.
    assert fetch_stock_head.fetch("stock-test", tmp_path / "assets", lock_dir=locks) == (directory, False)
    assert served["calls"] == 1


@pytest.mark.parametrize(
    ("tamper", "pattern"),
    [
        ("changed", r"sha256 is .*, the lock expects"),
        ("truncated", r"got \d+ bytes, the lock expects"),
        ("padded", r"more than the \d+ bytes the lock expects"),
    ],
)
def test_a_download_that_does_not_match_the_lock_leaves_nothing(tmp_path, published, tamper: str, pattern: str) -> None:
    locks, served = published
    body = served["body"]
    served["body"] = {"changed": body[:-1] + bytes([body[-1] ^ 1]), "truncated": body[:-10], "padded": body + b"extra"}[
        tamper
    ]
    with pytest.raises(fetch_stock_head.FetchError, match=pattern):
        fetch_stock_head.fetch("stock-test", tmp_path / "assets", lock_dir=locks)
    assert not (tmp_path / "assets" / "stock-test" / "manifest.json").exists()
    assert list((tmp_path / "assets").rglob("*.glb")) == [] and list((tmp_path / "assets").rglob("*.part")) == []


def test_an_existing_different_model_is_kept_unless_forced(tmp_path, published) -> None:
    locks, served = published
    mine = tmp_path / "assets" / "stock-test" / "head.glb"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(make_glb(["jawOpen"]))
    with pytest.raises(fetch_stock_head.FetchError, match="different file"):
        fetch_stock_head.fetch("stock-test", tmp_path / "assets", lock_dir=locks)
    assert mine.read_bytes() == make_glb(["jawOpen"])
    fetch_stock_head.fetch("stock-test", tmp_path / "assets", force=True, lock_dir=locks)
    assert mine.read_bytes() != make_glb(["jawOpen"])
    assert mine.read_bytes() == served["body"]
    FaceStore(tmp_path / "assets").load("stock-test")


def test_only_https_and_only_known_ids(tmp_path, published) -> None:
    locks, _ = published
    with pytest.raises(fetch_stock_head.FetchError, match="only https"):
        fetch_stock_head.download("http://example.invalid/x.glb", 1, "0" * 64, tmp_path / "x.glb")
    with pytest.raises(fetch_stock_head.FetchError, match="known heads: stock-test"):
        fetch_stock_head.fetch("nobody", tmp_path / "assets", lock_dir=locks)
    with pytest.raises(fetch_stock_head.FetchError, match="not a face id"):
        fetch_stock_head.fetch("../escape", tmp_path / "assets", lock_dir=locks)


def test_every_committed_lock_is_a_valid_manifest() -> None:
    locks = sorted(fetch_stock_head.LOCK_DIR.glob("*.lock.json"))
    assert locks, "the repo should lock at least one stock head"
    for path in locks:
        lock = fetch_stock_head.read_lock(path.name.removesuffix(".lock.json"))
        manifest = FaceManifest.model_validate(lock["manifest"])
        assert manifest.provenance.kind in ("stock", "synthetic")
        assert lock["url"].startswith("https://github.com/smk762/argus-mask/releases/download/")


def _framed_lock(tmp_path: Path, monkeypatch, *, waist_served: bytes | None = None) -> Path:
    """A lock for a head with a waist-up model, and a download that serves both (the waist's bytes overridable)."""
    import hashlib  # noqa: PLC0415

    head, waist = make_glb(), make_glb(("jawOpen", "mouthClose"))
    built = tmp_path / "built"
    built.mkdir()
    (built / "head.glb").write_bytes(head)
    manifest = build_manifest(built / "head.glb", face_id="stock-test", name="Test head", provenance=STOCK)
    body = manifest.model_dump(mode="json")
    body["framings"] = {
        "waist": {
            "model": {"file": "waist.glb", "sha256": hashlib.sha256(waist).hexdigest()},
            "framing": {"distance": 1.9, "height": -0.3, "fov": 30},
        }
    }
    urls = {"https://example.invalid/head.glb": head, "https://example.invalid/waist.glb": waist_served or waist}
    locks = tmp_path / "locks"
    locks.mkdir()
    lock = {
        "url": "https://example.invalid/head.glb",
        "size": len(head),
        "framings": {"waist": {"url": "https://example.invalid/waist.glb", "size": len(waist)}},
        "manifest": body,
    }
    (locks / "stock-test.lock.json").write_text(json.dumps(lock))

    class Reply:
        def __init__(self, data: bytes) -> None:
            self._rest = data

        def read(self, n: int) -> bytes:
            block, self._rest = self._rest[:n], self._rest[n:]
            return block

        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            pass

    monkeypatch.setattr(fetch_stock_head._OPENER, "open", lambda url, timeout: Reply(urls[url]))
    return locks


def test_a_head_with_a_waist_framing_fetches_both_models(tmp_path, monkeypatch) -> None:
    locks = _framed_lock(tmp_path, monkeypatch)
    directory, downloaded = fetch_stock_head.fetch("stock-test", tmp_path / "assets", lock_dir=locks)
    assert downloaded and sorted(p.name for p in directory.iterdir()) == ["head.glb", "manifest.json", "waist.glb"]
    manifest = FaceStore(tmp_path / "assets").load("stock-test")[0]
    assert manifest.framings["waist"].model.file == "waist.glb"


def test_a_waist_download_that_does_not_match_writes_nothing_of_it(tmp_path, monkeypatch) -> None:
    locks = _framed_lock(tmp_path, monkeypatch, waist_served=make_glb(("jawOpen",)))
    with pytest.raises(fetch_stock_head.FetchError, match="waist.glb"):
        fetch_stock_head.fetch("stock-test", tmp_path / "assets", lock_dir=locks)
    assert not (tmp_path / "assets" / "stock-test" / "waist.glb").exists()


@pytest.mark.parametrize(
    ("where", "value"),
    [("manifest", ["waist"]), ("lock", ["waist"])],
    ids=["manifest-list", "lock-list"],
)
def test_a_framing_that_is_not_an_object_is_not_a_usable_lock(tmp_path, monkeypatch, where: str, value: object) -> None:
    locks = _framed_lock(tmp_path, monkeypatch)
    path = locks / "stock-test.lock.json"
    lock = json.loads(path.read_text())
    if where == "manifest":
        lock["manifest"]["framings"] = value
    else:
        lock["framings"] = value
    path.write_text(json.dumps(lock))
    with pytest.raises(fetch_stock_head.FetchError, match="not a usable lock file"):
        fetch_stock_head.read_lock("stock-test", locks)


def test_a_framing_the_lock_cannot_fetch_is_refused(tmp_path, monkeypatch) -> None:
    locks = _framed_lock(tmp_path, monkeypatch)
    path = locks / "stock-test.lock.json"
    lock = json.loads(path.read_text())
    del lock["framings"]
    path.write_text(json.dumps(lock))
    with pytest.raises(fetch_stock_head.FetchError, match="nowhere to get it"):
        fetch_stock_head.read_lock("stock-test", locks)


def _splat_lock(tmp_path: Path, monkeypatch, *, file: str | None = None, rest: object = None) -> tuple[Path, bytes]:
    """A lock for a LAM splat head (#126): a .zip model, its manifest's format lam-splat."""
    built = tmp_path / "built"
    built.mkdir()
    model = make_splat_zip(built / "splat-test.zip").read_bytes()
    manifest = build_manifest(built / "splat-test.zip", face_id="splat-test", name="Splat", provenance=STOCK)
    body = manifest.model_dump(mode="json")
    if file is not None:
        body["model"]["file"] = file
    locks = tmp_path / "locks"
    locks.mkdir()
    url = "https://example.invalid/splat-test.zip"
    lock = {"url": url, "size": len(model), "manifest": body}
    if rest is not None:
        lock["rest"] = rest
    (locks / "splat-test.lock.json").write_text(json.dumps(lock))

    class Reply:
        def __init__(self) -> None:
            self._rest = model

        def read(self, n: int) -> bytes:
            block, self._rest = self._rest[:n], self._rest[n:]
            return block

        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            pass

    monkeypatch.setattr(fetch_stock_head._OPENER, "open", lambda requested, timeout: Reply())
    return locks, model


def test_a_fetched_splat_head_is_one_the_server_will_serve(tmp_path, monkeypatch) -> None:
    locks, model = _splat_lock(tmp_path, monkeypatch)
    directory, downloaded = fetch_stock_head.fetch("splat-test", tmp_path / "assets", lock_dir=locks)
    assert downloaded
    manifest, served = FaceStore(tmp_path / "assets").load("splat-test")
    assert manifest.model.format == "lam-splat" and served.suffix == ".zip" and served.read_bytes() == model


def test_a_splat_lock_must_name_a_zip(tmp_path, monkeypatch) -> None:
    locks, _ = _splat_lock(tmp_path, monkeypatch, file="splat-test.glb")
    with pytest.raises(fetch_stock_head.FetchError, match=r"plain \.zip name"):
        fetch_stock_head.read_lock("splat-test", locks)


def test_a_fetched_head_gets_the_usual_file_mode_not_mkstemps(tmp_path, published) -> None:
    """mkstemp makes the download 0600; another user (a service, a container) must still read the head."""
    import os  # noqa: PLC0415
    import stat  # noqa: PLC0415

    locks, _ = published
    old = os.umask(0o022)
    try:
        directory, _ = fetch_stock_head.fetch("stock-test", tmp_path / "assets", lock_dir=locks)
    finally:
        os.umask(old)
    model = next(directory.glob("*.glb"))
    assert stat.S_IMODE(model.stat().st_mode) == 0o644


def test_a_fetched_head_is_on_disk_before_its_name_is(tmp_path, published, monkeypatch) -> None:
    """The download is synced before it is renamed onto the target, and the folder after: a crash right after the
    rename cannot leave the target's name over a file with none of its bytes."""
    import os  # noqa: PLC0415
    import stat  # noqa: PLC0415

    locks, _ = published
    events: list[str] = []
    fsync, replace = os.fsync, os.replace

    def synced(fd: int) -> None:
        events.append("sync folder" if stat.S_ISDIR(os.fstat(fd).st_mode) else "sync file")
        fsync(fd)

    def renamed(src: object, dst: object) -> None:
        events.append(f"rename {Path(str(dst)).suffix}")
        replace(src, dst)

    monkeypatch.setattr(fetch_stock_head.os, "fsync", synced)
    monkeypatch.setattr(fetch_stock_head.os, "replace", renamed)
    fetch_stock_head.fetch("stock-test", tmp_path / "assets", lock_dir=locks)
    model = events.index("rename .glb")
    assert events[model - 1] == "sync file" and events[model + 1] == "sync folder"


REST = {"name": "fit-splat-test", "weights": {"mouthSmileLeft": 0.2, "mouthSmileRight": 0.2, "eyeWideLeft": 0.1}}


def test_a_fetched_head_rests_with_the_set_its_lock_carries(tmp_path, monkeypatch) -> None:
    """A splat head's rest set is fitted to its portrait (#151): fetched without it, the head would rest on warm."""
    from argus_mask.expressions import Expressions

    locks, _ = _splat_lock(tmp_path, monkeypatch, rest=REST)
    assets = tmp_path / "assets"
    fetch_stock_head.fetch("splat-test", assets, lock_dir=locks)
    shown = Expressions(assets).for_face("splat-test")
    assert shown.name == "fit-splat-test" and shown.weights == REST["weights"] and shown.life == 1.0
    assert oct((assets / "expressions.json").stat().st_mode & 0o777) != oct(0o600)
    fetch_stock_head.fetch("splat-test", assets, lock_dir=locks)  # again: nothing changes
    assert Expressions(assets).for_face("splat-test").name == "fit-splat-test"


def test_a_fetch_never_replaces_a_rest_set_or_a_choice_already_made(tmp_path, monkeypatch) -> None:
    from argus_mask.expressions import Expressions

    locks, _ = _splat_lock(tmp_path, monkeypatch, rest=REST)
    assets = tmp_path / "assets"
    assets.mkdir()
    mine = {"weights": {"mouthSmileLeft": 0.5}, "life": 1.0}
    (assets / "expressions.json").write_text(json.dumps({"sets": {"fit-splat-test": mine}, "faces": {}}))
    fetch_stock_head.fetch("splat-test", assets, lock_dir=locks)
    assert json.loads((assets / "expressions.json").read_text())["sets"]["fit-splat-test"] == mine
    assert Expressions(assets).for_face("splat-test").name == "warm"  # not chosen: the set there is not the lock's

    (assets / "expressions.json").write_text(json.dumps({"sets": {}, "faces": {"splat-test": "calm"}}))
    fetch_stock_head.fetch("splat-test", assets, lock_dir=locks)
    raw = json.loads((assets / "expressions.json").read_text())
    assert raw["faces"]["splat-test"] == "calm" and "fit-splat-test" in raw["sets"]


@pytest.mark.parametrize(
    "rest",
    [
        {"name": "Not An Id", "weights": {}},
        {"name": "fit-x", "weights": {"mouthSmileLeft": 1.5}},
        {"name": "fit-x", "weights": {"../x": 0.1}},
        {"name": "fit-x", "weights": {}, "life": 3},
        ["not", "an", "object"],
    ],
)
def test_a_lock_with_a_bad_rest_set_is_refused(tmp_path, monkeypatch, rest) -> None:
    locks, _ = _splat_lock(tmp_path, monkeypatch, rest=rest)
    with pytest.raises(fetch_stock_head.FetchError, match="rest set"):
        fetch_stock_head.read_lock("splat-test", locks)


def test_installing_a_rest_set_does_not_change_the_process_umask(tmp_path, monkeypatch) -> None:
    """The mode is set on the file. umask is the whole process: another thread could create a file while it is 0."""
    assets = tmp_path / "assets"
    assets.mkdir()

    def refuse_umask(*_args: object) -> int:
        raise AssertionError("umask is process-wide")

    monkeypatch.setattr(fetch_stock_head.os, "umask", refuse_umask)
    note = fetch_stock_head.install_rest(assets, "splat-test", REST)
    path = assets / "expressions.json"
    assert note == "rest set fit-splat-test chosen for splat-test"
    assert path.stat().st_mode & 0o777 == 0o644


def test_a_rest_set_waits_for_the_editors_lock_and_loses_no_change_made_meanwhile(tmp_path) -> None:
    """The editor writes expressions.json too: a set it adds while a fetch installs one must survive both writes."""
    import fcntl  # noqa: PLC0415
    import os  # noqa: PLC0415
    import threading  # noqa: PLC0415

    assets = tmp_path / "assets"
    assets.mkdir()
    path = assets / "expressions.json"
    path.write_text(json.dumps({"sets": {}, "faces": {}}))
    mine = {"weights": {"mouthSmileLeft": 0.5}, "life": 1.0}
    done: list[str] = []
    installer = threading.Thread(target=lambda: done.append(fetch_stock_head.install_rest(assets, "splat-test", REST)))
    held = os.open(assets / ".expressions.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)  # the editor, between its read and its replace
        installer.start()
        installer.join(0.5)
        assert installer.is_alive(), "install_rest read and replaced the file while the editor held the lock"
        path.write_text(json.dumps({"sets": {"mine": mine}, "faces": {}}))  # the editor's write
    finally:
        os.close(held)
    installer.join(5)
    assert done == ["rest set fit-splat-test chosen for splat-test"]
    raw = json.loads(path.read_text())
    assert raw["sets"] == {"mine": mine, "fit-splat-test": {"weights": REST["weights"], "life": 1.0}}
    assert raw["faces"] == {"splat-test": "fit-splat-test"}


def test_a_fetch_can_leave_the_rest_set_out(tmp_path, monkeypatch) -> None:
    """The demo's build fetches into its site, which no server reads: each clip carries its own rest set."""
    locks, _ = _splat_lock(tmp_path, monkeypatch, rest=REST)
    fetch_stock_head.fetch("splat-test", tmp_path / "site", lock_dir=locks, rest=False)
    assert not (tmp_path / "site" / "expressions.json").exists()


@pytest.mark.parametrize("scheme", ["file", "ftp", "data"])
def test_the_head_opener_opens_nothing_but_https(scheme: str, tmp_path: Path) -> None:
    """urlopen follows a redirect to ftp: and reads file: and data:; the head download opens https alone."""
    import urllib.error  # noqa: PLC0415

    secret = tmp_path / "secret"
    secret.write_text("not a head")
    url = {"file": secret.as_uri(), "ftp": "ftp://127.0.0.1:9/head.zip", "data": "data:,not-a-head"}[scheme]
    with pytest.raises(urllib.error.URLError, match="unknown url type"):
        fetch_stock_head._OPENER.open(url, timeout=1)


def _serve_https(monkeypatch: pytest.MonkeyPatch, routes: dict[str, tuple[int, str, bytes]]) -> None:
    """Stand in for the network under the script's real opener: each https URL answers (status, Location, body)."""
    import email.message
    import io
    import urllib.response

    def https_open(self, req):  # noqa: ANN001, ANN202
        status, location, body = routes[req.full_url]
        headers = email.message.Message()
        headers["Content-Length"] = str(len(body))
        if location:
            headers["Location"] = location
        reply = urllib.response.addinfourl(io.BytesIO(body), headers, req.full_url, status)
        reply.msg = "Found" if location else "OK"
        return reply

    monkeypatch.setattr(fetch_stock_head.urllib.request.HTTPSHandler, "https_open", https_open)


def test_a_redirect_to_https_is_followed(tmp_path, monkeypatch) -> None:
    # A release asset is served this way: github.com answers 302 to its asset store.
    body = b"model bytes"
    _serve_https(
        monkeypatch,
        {
            "https://example.invalid/head.zip": (302, "https://assets.example.invalid/head.zip", b""),
            "https://assets.example.invalid/head.zip": (200, "", body),
        },
    )
    target = tmp_path / "head.zip"
    fetch_stock_head.download(
        "https://example.invalid/head.zip", len(body), fetch_stock_head.hashlib.sha256(body).hexdigest(), target
    )
    assert target.read_bytes() == body


@pytest.mark.parametrize(
    "elsewhere", ["http://assets.example.invalid/head.zip", "ftp://assets.example.invalid/head.zip"]
)
def test_a_redirect_off_https_is_refused(tmp_path, monkeypatch, elsewhere: str) -> None:
    _serve_https(monkeypatch, {"https://example.invalid/head.zip": (302, elsewhere, b"")})
    with pytest.raises(fetch_stock_head.FetchError, match="https only"):
        fetch_stock_head.download("https://example.invalid/head.zip", 1, "0" * 64, tmp_path / "head.zip")
    assert list(tmp_path.iterdir()) == []


def test_a_download_cut_short_mid_body_is_a_fetch_error(tmp_path, monkeypatch) -> None:
    """The connection dropping partway is http.client.IncompleteRead, not an OSError: still a FetchError, and no
    file is left."""
    import http.client  # noqa: PLC0415

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def read(self, n: int) -> bytes:
            raise http.client.IncompleteRead(b"half", 4)

    url = "https://github.com/smk762/argus-mask/releases/download/stock-heads/head.glb"
    monkeypatch.setattr(fetch_stock_head._OPENER, "open", lambda requested, timeout: Reply())
    with pytest.raises(fetch_stock_head.FetchError, match="IncompleteRead"):
        fetch_stock_head.download(url, 8, "0" * 64, tmp_path / "head.glb")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("bad", [{"weights": {}}, {"name": "calm"}])
def test_install_rest_rejects_missing_required_keys_before_touching_state(tmp_path: Path, bad: dict) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    with pytest.raises(fetch_stock_head.FetchError, match="the head is in place, its rest set is not"):
        fetch_stock_head.install_rest(assets, "splat-test", bad)
    assert list(assets.iterdir()) == []
