"""lam/'s checked pipeline, without LAM or a GPU (#136): the preflight's refusals, our FLAME core against a small
synthetic FLAME, and `overrides.verify()` against stand-ins for LAM's and VHAP's modules.

The preflight needs only numpy. The rest needs torch, which mask does not depend on: CI's `lam` job installs a CPU
build and sets ``ARGUS_MASK_LAM_TESTS=1``, so there a missing torch fails instead of skipping.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import itertools
import os
import sys
import types
from pathlib import Path

import numpy as np
import pytest

LAM = Path(__file__).resolve().parent.parent / "lam"
# lam/'s modules, imported at top level as make_head.py does from /argus, and the LAM and VHAP modules the tests
# register: taken out again after each test. Nothing else is: torch, for one, can be imported only once.
LAM_NAMES = {"flame_core", "overrides", "preflight", "landmarks", "fit_shape", "fit_rest", "likeness", "portraits",
             "refine_gaussians", "lam", "vhap"}  # fmt: skip


@pytest.fixture
def lam(monkeypatch):
    """lam/ on the path, as make_head.py has it; every module imported or registered here is gone afterwards."""
    monkeypatch.syspath_prepend(str(LAM))
    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        if name.split(".")[0] in LAM_NAMES:
            del sys.modules[name]
    for name in [n for n in sys.modules if n.split(".")[0] in {"lam", "vhap"}]:
        del sys.modules[name]  # registered by a test, under a name that was there before


def torch_or_skip():
    if os.environ.get("ARGUS_MASK_LAM_TESTS") == "1":
        import torch  # noqa: PLC0415 - CI's lam job installs it; a missing torch must fail there

        return torch
    return pytest.importorskip("torch", reason="lam/'s FLAME code needs torch (CI's lam job installs it)")


# -- the preflight: FLAME 2023 Open by sha256, our landmark embedding ---------------------------------------------


def _checkout(root: Path, flame: bytes, embedding_of) -> None:
    """A LAM checkout's model files: *flame* at each FLAME path, *embedding_of(path)* writing each embedding."""
    import preflight  # noqa: PLC0415 - from lam/, on the path by the fixture

    for rel in preflight.FLAME_PATHS:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(flame)
    for rel in preflight.EMBEDDING_PATHS:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        embedding_of(root / rel)


def _ours(path: Path) -> None:
    from landmarks import embedding  # noqa: PLC0415

    np.save(path, embedding.load(), allow_pickle=True)


def test_the_preflight_passes_flame_open_and_our_embedding(lam, tmp_path) -> None:
    import preflight  # noqa: PLC0415

    model = b"stands in for flame2023_Open.pkl"
    _checkout(tmp_path, model, _ours)
    assert preflight.problems(tmp_path, flame_sha256=hashlib.sha256(model).hexdigest()) == []


def test_the_preflight_refuses_a_flame_model_that_is_not_flame_open(lam, tmp_path) -> None:
    import preflight  # noqa: PLC0415

    _checkout(tmp_path, b"the academic FLAME 2023, or anything else", _ours)
    refused = preflight.problems(tmp_path)
    assert len(refused) == 2 and all("is not FLAME 2023 Open" in r for r in refused), refused
    (tmp_path / preflight.FLAME_PATHS[0]).unlink()
    assert any("is missing" in r for r in preflight.problems(tmp_path))


class _Planted:
    """A pickle that runs code as it loads: what an unchecked FLAME file could hold."""

    def __init__(self, marker: Path) -> None:
        self.marker = marker

    def __reduce__(self):  # noqa: ANN204
        return (Path.write_text, (self.marker, "ran"))


def test_only_flame_open_itself_is_ever_unpickled(lam, tmp_path) -> None:
    """landmarks/measure.py loads FLAME through load_flame_open: a file whose sha256 is not FLAME 2023 Open's is
    refused before pickle sees it, so nothing in it runs."""
    import pickle  # noqa: PLC0415

    import preflight  # noqa: PLC0415

    marker = tmp_path / "ran"
    planted = tmp_path / "flame2023.pkl"
    planted.write_bytes(pickle.dumps({"v_template": _Planted(marker)}))
    with pytest.raises(ValueError, match="is not FLAME 2023 Open"):
        preflight.load_flame_open(planted)
    assert not marker.exists()
    model = tmp_path / "flame.pkl"
    model.write_bytes(pickle.dumps({"v_template": [[0.0, 0.0, 0.0]]}, protocol=2))
    digest = hashlib.sha256(model.read_bytes()).hexdigest()
    assert preflight.load_flame_open(model, flame_sha256=digest) == {"v_template": [[0.0, 0.0, 0.0]]}
    assert "pickle.load" not in (LAM / "landmarks" / "measure.py").read_text(encoding="utf-8")


def test_a_file_swapped_after_its_check_is_never_unpickled(lam, tmp_path, monkeypatch) -> None:
    """The bytes unpickled are the bytes hashed: a file replaced between the check and the load does not run."""
    import pickle  # noqa: PLC0415

    import preflight  # noqa: PLC0415

    marker = tmp_path / "ran"
    model = tmp_path / "flame.pkl"
    model.write_bytes(pickle.dumps({"v_template": [[0.0, 0.0, 0.0]]}, protocol=2))
    digest = hashlib.sha256(model.read_bytes()).hexdigest()
    planted = pickle.dumps({"v_template": _Planted(marker)})
    swaps: list[bytes] = []

    class SwapOnHash:
        """preflight's hashlib: the moment the check hashes, the file on disk is replaced by a planted pickle."""

        def __getattr__(self, name: str) -> object:
            return getattr(hashlib, name)

        @staticmethod
        def sha256(data: bytes = b"") -> object:
            if data:
                model.write_bytes(planted)
                swaps.append(data)
            return hashlib.sha256(data)

    monkeypatch.setattr(preflight, "hashlib", SwapOnHash())
    assert preflight.load_flame_open(model, flame_sha256=digest) == {"v_template": [[0.0, 0.0, 0.0]]}
    assert swaps, "the check never hashed: the swap this test is about did not happen"
    assert model.read_bytes() == planted  # swapped between the check and the load, and still not run
    assert not marker.exists()


def _shifted(path: Path) -> None:
    from landmarks import embedding  # noqa: PLC0415

    theirs = embedding.load()
    theirs["full_lmk_bary_coords"] = theirs["full_lmk_bary_coords"] + 1e-3
    np.save(path, theirs, allow_pickle=True)


def _pickled(path: Path, pickle: bytes) -> None:
    """An object-array `.npy` whose pickle is *pickle*, as np.save would frame it."""
    np.save(path, np.array(None, dtype=object), allow_pickle=True)
    data = path.read_bytes()
    end = data.index(b"\n") + 1  # the header ends the first line
    path.write_bytes(data[:end] + pickle)


def test_the_preflight_never_runs_what_it_checks(lam, tmp_path) -> None:
    """A pickle that would run code on load is refused unrun: the check that vets the embedding must not execute it."""
    import preflight  # noqa: PLC0415

    ran = tmp_path / "ran"
    model = b"stands in for flame2023_Open.pkl"
    payload = f"cos\nsystem\n(Vtouch {ran}\ntR.".encode()
    _checkout(tmp_path, model, lambda path: _pickled(path, payload))
    refused = preflight.problems(tmp_path, flame_sha256=hashlib.sha256(model).hexdigest())
    assert len(refused) == 2 and all("not argus-mask's landmark embedding" in r for r in refused), refused
    assert not ran.exists()


@pytest.mark.parametrize(
    "embedding_of",
    [
        _shifted,  # another embedding: MPI's, or ours re-measured and not committed
        lambda path: path.write_bytes(b"not an array"),
        lambda path: np.save(path, np.zeros(3)),
        lambda path: _pickled(path, b"cchumpy.ch\nCh\n)\x81."),  # a class not importable here (chumpy's)
    ],
    ids=["another", "garbage", "not-a-dict", "foreign-class"],
)
def test_the_preflight_refuses_an_embedding_that_is_not_ours(lam, tmp_path, embedding_of) -> None:
    import preflight  # noqa: PLC0415

    model = b"stands in for flame2023_Open.pkl"
    _checkout(tmp_path, model, embedding_of)
    refused = preflight.problems(tmp_path, flame_sha256=hashlib.sha256(model).hexdigest())
    assert len(refused) == 2 and all("not argus-mask's landmark embedding" in r for r in refused), refused


def test_the_preflight_says_an_embedding_that_is_not_mounted_is_missing(lam, tmp_path) -> None:
    """An empty path is not a wrong file: the operator is told to mount one there, not over one."""
    import preflight  # noqa: PLC0415

    model = b"stands in for flame2023_Open.pkl"
    _checkout(tmp_path, model, lambda path: None)
    refused = preflight.problems(tmp_path, flame_sha256=hashlib.sha256(model).hexdigest())
    assert refused == [
        f"{rel} is missing: mount the one embedding.py writes there" for rel in preflight.EMBEDDING_PATHS
    ]


def test_a_format_3_npy_keeps_unicode_field_names(lam, tmp_path) -> None:
    """Format 3.0 encodes the header as UTF-8. The 2.0 reader would latin1-decode a non-ASCII field name."""
    import preflight  # noqa: PLC0415

    values = np.zeros(1, dtype=np.dtype([("café", "<f8")]))
    values["café"] = 1.25
    path = tmp_path / "embedding.npy"
    with path.open("wb") as handle:
        np.lib.format.write_array(handle, values, version=(3, 0))
    loaded = preflight._load_embedding(path)
    assert loaded.dtype.names == ("café",) and loaded["café"][0] == 1.25


def test_a_fortran_ordered_npy_loads_unscrambled(lam, tmp_path) -> None:
    import preflight  # noqa: PLC0415

    values = np.asfortranarray(np.arange(6).reshape(2, 3))
    path = tmp_path / "embedding.npy"
    np.save(path, values)
    loaded = preflight._load_embedding(path)
    assert loaded.shape == values.shape and np.array_equal(loaded, values)


@pytest.mark.parametrize(("shape", "data"), [((2**50,), b"\x00" * 8), ((4,), b"\x00" * 8), ((1,), b"\x00" * 16)])
def test_an_npy_whose_header_disagrees_with_its_size_is_refused_before_allocating(lam, tmp_path, shape, data) -> None:
    """The shape comes from the file: a tiny file claiming 2**50 floats is refused, not allocated (or half-read)."""
    import preflight  # noqa: PLC0415

    path = tmp_path / "embedding.npy"
    with path.open("wb") as handle:
        np.lib.format.write_array_header_1_0(handle, {"descr": "<f8", "fortran_order": False, "shape": shape})
        handle.write(data)
    with pytest.raises(ValueError, match="its header says"):
        preflight._load_embedding(path)


def test_an_npy_with_trailing_bytes_is_refused(lam, tmp_path) -> None:
    """Stricter than np.load, which ignores bytes after the header's count: trailing data is not the embedding."""
    import preflight  # noqa: PLC0415

    path = tmp_path / "embedding.npy"
    np.save(path, np.arange(4, dtype=np.float64))
    path.write_bytes(path.read_bytes() + b"extra")
    with pytest.raises(ValueError, match="its header says"):
        preflight._load_embedding(path)
    assert "Trailing bytes" in (preflight._load_embedding.__doc__ or "")


def test_an_unknown_npy_version_is_refused(lam, tmp_path) -> None:
    import preflight  # noqa: PLC0415

    path = tmp_path / "embedding.npy"
    path.write_bytes(b"\x93NUMPY\x04\x00" + b"\x00" * 8)
    with pytest.raises(ValueError, match="not supported"):
        preflight._load_embedding(path)


def test_make_head_refuses_before_any_lam_code_runs() -> None:
    """The preflight sits between overrides.install() and the first import from LAM: nothing of LAM's runs first."""
    lines = (LAM / "make_head.py").read_text(encoding="utf-8").splitlines()
    check = next(i for i, line in enumerate(lines) if line.startswith("if refused := preflight.problems()"))
    first_lam = next(i for i, line in enumerate(lines) if line.startswith(("from app_lam", "from lam.", "from tools.")))
    assert check < first_lam


# -- flame_core against a small synthetic FLAME ---------------------------------------------------------------------

PARENTS = [-1, 0, 1, 1, 1]  # FLAME's chain: global, neck, jaw, two eyes


def _quaternion_rotation(v: np.ndarray) -> np.ndarray:
    """Axis-angle to a rotation matrix through the unit quaternion: a route independent of Rodrigues' formula."""
    theta = np.linalg.norm(v)
    if theta < 1e-12:
        return np.eye(3)
    w, (x, y, z) = np.cos(theta / 2), np.sin(theta / 2) * v / theta
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )


def _synthetic_flame(seed: int = 0, vertices: int = 24, betas: int = 4) -> dict:
    rng = np.random.default_rng(seed)
    joints = len(PARENTS)
    weights = rng.random((vertices, joints)) ** 3
    regressor = rng.random((joints, vertices))
    return {
        "template": rng.normal(size=(vertices, 3)),
        "shapedirs": rng.normal(scale=0.1, size=(vertices, 3, betas)),
        "posedirs": rng.normal(scale=0.01, size=((joints - 1) * 9, vertices * 3)),
        "J_regressor": regressor / regressor.sum(axis=1, keepdims=True),
        "weights": weights / weights.sum(axis=1, keepdims=True),
        "betas": rng.normal(size=(2, betas)),
        "pose": rng.normal(scale=0.4, size=(2, joints * 3)),
    }


def _reference_lbs(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """FLAME posed by the textbook, one vertex and one joint at a time: (vertices (B, V, 3), joints (B, J, 3))."""
    out_v, out_j = [], []
    for betas, pose in zip(m["betas"], m["pose"], strict=True):
        shaped = m["template"] + np.einsum("vck,k->vc", m["shapedirs"], betas)
        rest = m["J_regressor"] @ shaped
        rots = [_quaternion_rotation(pose[3 * j : 3 * j + 3]) for j in range(len(PARENTS))]
        feature = np.concatenate([(r - np.eye(3)).ravel() for r in rots[1:]])
        posed = shaped + (feature @ m["posedirs"]).reshape(-1, 3)
        world = []
        for j, parent in enumerate(PARENTS):
            local = np.eye(4)
            local[:3, :3] = rots[j]
            local[:3, 3] = rest[j] - (rest[parent] if parent >= 0 else 0)
            world.append(local if parent < 0 else world[parent] @ local)
        skin = []
        for j, w in enumerate(world):
            unbind = np.eye(4)
            unbind[:3, 3] = -rest[j]
            skin.append(w @ unbind)
        verts = []
        for v, weights in zip(posed, m["weights"], strict=True):
            t = sum(wt * s for wt, s in zip(weights, skin, strict=True))
            verts.append((t @ np.append(v, 1.0))[:3])
        out_v.append(verts)
        out_j.append([w[:3, 3] for w in world])
    return np.array(out_v), np.array(out_j)


def _tensors(torch, m: dict) -> dict:
    return {k: torch.as_tensor(v, dtype=torch.float64) for k, v in m.items()}


def test_rodrigues_agrees_with_the_quaternion_route(lam) -> None:
    torch = torch_or_skip()
    import flame_core  # noqa: PLC0415

    vecs = np.random.default_rng(1).normal(size=(16, 3))
    vecs[0] = 0  # the identity, whatever the axis
    got = flame_core.batch_rodrigues(torch.as_tensor(vecs), dtype=torch.float64).numpy()
    want = np.stack([_quaternion_rotation(v) for v in vecs])
    assert np.allclose(got, want, atol=1e-7)


def test_lbs_poses_a_synthetic_flame_as_the_textbook_does(lam) -> None:
    torch = torch_or_skip()
    import flame_core  # noqa: PLC0415

    m = _synthetic_flame()
    t = _tensors(torch, m)
    shaped = t["template"] + flame_core.blend_shapes(t["betas"], t["shapedirs"])
    parents = torch.tensor(PARENTS)
    verts, joints, neck = flame_core.lbs(
        t["pose"], shaped, t["posedirs"], t["J_regressor"], parents, t["weights"], dtype=torch.float64
    )
    want_v, want_j = _reference_lbs(m)
    assert np.allclose(verts.numpy(), want_v, atol=1e-6)
    assert np.allclose(joints.numpy(), want_j, atol=1e-6)
    assert neck.shape == (2, 4, 4)


def test_skinning_is_undone_by_inverse_skinning(lam) -> None:
    torch = torch_or_skip()
    import flame_core  # noqa: PLC0415

    t = _tensors(torch, _synthetic_flame(seed=2))
    shaped = t["template"].expand(2, -1, -1)
    transforms, _ = flame_core.transforms_for_pose(
        t["pose"], shaped, torch.tensor(PARENTS), t["J_regressor"], dtype=torch.float64
    )
    posed = flame_core.skinning(shaped, transforms, t["weights"])
    assert not torch.allclose(posed, shaped)
    assert torch.allclose(flame_core.inverse_skinning(posed, transforms, t["weights"]), shaped, atol=1e-9)


def test_landmarks_are_barycentric_points_on_their_faces(lam) -> None:
    torch = torch_or_skip()
    import flame_core  # noqa: PLC0415

    vertices = torch.as_tensor(np.random.default_rng(3).normal(size=(2, 6, 3)))
    faces = torch.tensor([[0, 1, 2], [3, 4, 5]])
    idx, bary = torch.tensor([1, 0]), torch.tensor([[0.2, 0.3, 0.5], [1.0, 0.0, 0.0]], dtype=torch.float64)
    got = flame_core.vertices2landmarks(vertices, faces, idx, bary)
    want = torch.stack([0.2 * vertices[:, 3] + 0.3 * vertices[:, 4] + 0.5 * vertices[:, 5], vertices[:, 0]], dim=1)
    assert torch.allclose(got, want)


# -- overrides: every Max-Planck-noticed name replaced, or verify() says which is left ------------------------------


def _stand_ins(torch) -> dict[str, types.ModuleType]:
    """LAM's and VHAP's FLAME modules as overrides.py sees them: their own helpers, skinning and texture."""

    def theirs(*args, **kwargs):  # any of LAM's own functions
        raise AssertionError("LAM's code ran")

    class FlameMask:
        def process_vertex_mask(self, flame_parts_path=None):
            theirs()

        def create_custom_mask(self):
            self.custom = True

    class BufferContainer(torch.nn.Module):
        pass

    class FlameHeadSubdivided:
        get_transformed_mat = skinning = inverse_skinning = theirs

    class FlameTexPainted:
        pass

    modules = {}
    for name in (
        "lam.models.rendering.flame_model.flame",
        "lam.models.rendering.flame_model.flame_arkit",
        "vhap.model.flame",
        "vhap.model.tracker",
    ):
        module = types.ModuleType(name)
        if name != "vhap.model.tracker":
            # Each its own class, so each stand-in's FlameMask says it comes from its own module.
            module.FlameMask = type("FlameMask", (FlameMask,), {"__module__": name})
            module.BufferContainer = BufferContainer
            for fn in ("to_tensor", "to_np", "Struct", "lbs", "vertices2landmarks", "batch_rodrigues"):
                setattr(module, fn, theirs)
        if name.endswith("flame_model.flame"):
            module.FlameHeadSubdivided = FlameHeadSubdivided
        if name.startswith("vhap."):
            module.FlameTexPainted = FlameTexPainted
        modules[name] = module
    return modules


def test_verify_names_what_is_still_lams_until_patch_replaces_it(lam, tmp_path, monkeypatch) -> None:
    torch = torch_or_skip()
    import flame_core  # noqa: PLC0415
    import overrides  # noqa: PLC0415

    overrides.install()
    for name, module in _stand_ins(torch).items():
        sys.modules[name] = module
    before = overrides.verify()
    assert "vhap.model.flame.lbs" in before and "vhap.model.tracker.FlameTexPainted" in before
    assert "lam.models.rendering.flame_model.flame.FlameHeadSubdivided.skinning" in before

    config = tmp_path / overrides.TRACKING_CONFIG
    config.parent.mkdir(parents=True)
    config.write_text("photometric: false\n")
    monkeypatch.chdir(tmp_path)
    overrides.patch()
    assert overrides.verify() == []
    mask = sys.modules["vhap.model.flame"].FlameMask()
    mask.process_vertex_mask()  # placeholders, and no file read
    assert mask.custom and all(getattr(mask.v, r).numel() == 1 for r in overrides.MASK_REGIONS)

    sys.modules["vhap.model.flame"].to_np = lambda *a: None  # one name back to LAM's
    assert overrides.verify() == ["vhap.model.flame.to_np"]
    assert sys.modules["vhap.model.lbs"] is flame_core


def test_install_refuses_once_lams_skinning_is_imported(lam, monkeypatch) -> None:
    torch_or_skip()
    import overrides  # noqa: PLC0415

    monkeypatch.setitem(sys.modules, "vhap.model.lbs", types.ModuleType("vhap.model.lbs"))
    with pytest.raises(RuntimeError, match="before overrides.install"):
        overrides.install()


def test_photometric_tracking_is_refused(lam, tmp_path) -> None:
    torch_or_skip()
    import overrides  # noqa: PLC0415

    config = tmp_path / "tracking.yaml"
    config.write_text("photometric: true\n")
    with pytest.raises(RuntimeError, match="photometric tracking must be off"):
        overrides.check_photometric_off(str(config))


def test_a_portrait_darkroom_did_not_pass_or_made_with_a_lora_is_not_a_cleared_source(lam) -> None:
    """lam/portraits.py (#151) keeps a portrait only with a record that shows it synthetic: passed, and no LoRA."""
    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    try:
        assert portraits.seeds("501-503,507") == [501, 502, 503, 507]
        assert portraits.refusal({"outcome": "passed", "request": {"loras": []}}) is None
        assert "refused" in portraits.refusal({"outcome": "refused", "outcome_reason": "unchecked"})
        assert "no record" in portraits.refusal({})
        assert "LoRA" in portraits.refusal({"outcome": "passed", "request": {"loras": [{"name": "a-character"}]}})
        stream = [b"event: progress\n", b'data: {"step": 1}\n', b"\n", b'data: {"record": {"id": "r1"}}\n']
        assert portraits.last_event(stream) == {"record": {"id": "r1"}}
        assert portraits.last_event([]) == {}
        assert "{subject}" in portraits.TEMPLATE and "not smiling" in portraits.TEMPLATE
    finally:
        sys.modules.pop("portraits", None)


def test_a_bare_data_line_after_the_record_does_not_lose_it(lam) -> None:
    """A keepalive or terminator (``data:`` with nothing after it) is no event: the record before it stands."""
    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    stream = [b'data: {"record": {"id": "r1"}}\n', b"data:\n", b"data:   \n", b"\n"]
    assert portraits.last_event(stream) == {"record": {"id": "r1"}}


@pytest.mark.parametrize("tail", [b"data: [DONE]\n", b'data: {"record": {"id": "r2"\n', b"data: 42\n"])
def test_a_last_event_that_is_not_a_json_object_does_not_lose_the_record(lam, tail: bytes) -> None:
    """A sentinel, a cut-short event or a bare value after the record is no event that carries one."""
    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    stream = [b'data: {"record": {"id": "r1"}}\n', b"\n", tail, b"\n"]
    assert portraits.last_event(stream) == {"record": {"id": "r1"}}


def test_an_event_that_is_not_utf8_is_skipped_not_fatal(lam) -> None:
    """A line that does not decode breaks its own event only: the record before it, and one after it, still stand."""
    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    bad = b'data: {"step": "\xff\xfe"}\n'
    assert portraits.last_event([b'data: {"record": {"id": "r1"}}\n', b"\n", bad, b"\n"]) == {"record": {"id": "r1"}}
    stream = [bad, b"\n", b'data: {"record": {"id": "r2"}}\n', b"\n"]
    assert portraits.last_event(stream) == {"record": {"id": "r2"}}


def test_a_record_sent_over_several_data_lines_is_read_whole(lam) -> None:
    """Server-sent events join an event's ``data:`` lines: a record split across them is one event, not its tail."""
    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    stream = [b'data: {"record":\n', b'data: {"id": "r1"}}\n', b"\n", b"data:\n"]
    assert portraits.last_event(stream) == {"record": {"id": "r1"}}


@pytest.mark.parametrize(
    ("stream", "why"),
    [
        ([b"event: error\n", b'data: {"detail": "refused by policy"}\n', b"\n"], "refused by policy"),
        ([b'data: {"step": 3}\n', b"\n"], "cut short"),
        ([], "cut short"),
    ],
)
def test_a_stream_with_no_record_is_an_error_not_an_empty_record(lam, monkeypatch, stream, why: str) -> None:
    """A failed, refused or truncated generation says why; it never comes back as an empty record."""
    import contextlib  # noqa: PLC0415

    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    monkeypatch.setattr(portraits, "open_http", lambda url, timeout, **_: contextlib.nullcontext(iter(stream)))
    with pytest.raises(portraits.DarkroomError, match=why):
        portraits.generate("http://darkroom:8106", "a prompt", 1, 64, 64, "default")


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://darkroom", "localhost:8106"])
def test_portraits_hand_urllib_only_darkroom_s_http_url(lam, url: str) -> None:
    import argparse  # noqa: PLC0415

    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    with pytest.raises(argparse.ArgumentTypeError, match="http"):
        portraits.generate(url, "a prompt", 1, 64, 64, "default")
    assert portraits.darkroom_base("HTTPS://darkroom:8106/") == "HTTPS://darkroom:8106"


@pytest.mark.parametrize("body", [b"", b"\x89PNG\r\n\x1a\n half an ima"], ids=["empty", "cut-short"])
def test_a_portrait_download_cut_short_is_refused_and_writes_nothing(lam, monkeypatch, tmp_path, body: bytes) -> None:
    """A body with no Content-Length that drops early reads as complete: the record's sha256 is what says it is not."""
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415

    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    whole = b"\x89PNG\r\n\x1a\n the whole image"
    record = {"id": "r1", "image": {"sha256": hashlib.sha256(whole).hexdigest()}}
    reply = [body]
    monkeypatch.setattr(portraits, "open_http", lambda url, timeout: contextlib.nullcontext(io.BytesIO(reply[0])))
    with pytest.raises(portraits.DarkroomError, match="not the image darkroom recorded"):
        portraits.save("http://darkroom:8106", 7, record, tmp_path)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(portraits.DarkroomError, match="no image sha256"):
        portraits.save("http://darkroom:8106", 7, {"id": "r1"}, tmp_path)
    reply[0] = whole
    assert portraits.save("http://darkroom:8106", 7, record, tmp_path).read_bytes() == whole
    assert sorted(p.name for p in tmp_path.iterdir()) == ["7.generation.json", "7.png"]


def test_a_stream_that_trickles_past_its_budget_is_given_up(lam, monkeypatch) -> None:
    """urlopen's timeout bounds one read: a darkroom that keeps sending keepalives still ends at the stream budget."""
    import contextlib  # noqa: PLC0415

    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    clock = itertools.count(0, 600)  # each keepalive arrives ten minutes after the last
    monkeypatch.setattr(portraits.time, "monotonic", lambda: float(next(clock)))
    keepalives = itertools.repeat(b"data:\n", 100)  # finite, so a reader with no budget ends ("cut short") not hangs
    monkeypatch.setattr(portraits, "open_http", lambda url, timeout, **_: contextlib.nullcontext(keepalives))
    with pytest.raises(portraits.DarkroomError, match="time budget"):
        portraits.generate("http://darkroom:8106", "a prompt", 1, 64, 64, "default")


def test_every_portrait_style_frames_the_subject_square_on_and_neutral(lam) -> None:
    """Each --style (#151) is a text prompt around the subject, asking for what LAM needs: square on, neutral, lit flat."""
    import portraits  # noqa: PLC0415 - lam/ is on the path only inside the fixture

    assert set(portraits.TEMPLATES) == {"photo", "stylised", "semireal", "character"}
    for template in portraits.TEMPLATES.values():
        assert template.count("{subject}") == 1
        assert "facing the camera squarely" in template and "neutral expression" in template
        assert "lighting" in template and "background" in template


# -- fitting a head to its portrait (#151): pure numpy, the renders handed in --------------------------------------


def _face(rng: np.random.Generator) -> np.ndarray:
    """478 MediaPipe-like points in pixels, the iris points placed so the ratios are defined."""
    points = rng.uniform(100, 400, (478, 2))
    points[469], points[471], points[474], points[476] = (200, 250), (220, 250), (300, 250), (320, 250)
    points[159], points[145], points[386], points[374] = (210, 242), (210, 258), (310, 242), (310, 258)
    return points


def test_a_render_that_lands_on_the_portrait_scores_zero_and_a_moved_outline_scores_most(lam) -> None:
    import fit_shape  # noqa: PLC0415

    rng = np.random.default_rng(0)
    ref = np.c_[rng.random((478, 2)), np.zeros(478)]
    assert fit_shape.misfit(ref, ref.copy())["total"] == 0.0
    assert fit_shape.misfit(ref, None)["total"] == float("inf")
    assert fit_shape.misfit(ref, np.full_like(ref, np.nan))["total"] == float("inf")
    oval, lips = ref.copy(), ref.copy()
    oval[fit_shape.OVAL, 0] += 0.01
    lips[fit_shape.LIPS, 0] += 0.01
    assert fit_shape.misfit(ref, oval)["total"] > fit_shape.misfit(ref, lips)["total"] > 0


def test_the_search_is_seeded_finds_a_better_shape_and_never_returns_a_worse_one(lam) -> None:
    import fit_shape  # noqa: PLC0415

    target = np.r_[np.linspace(1, -1, 20), np.zeros(80)]

    def score(shapes):
        return [float(((s[:20] - target[:20]) ** 2).sum()) for s in shapes]

    start = np.zeros(100)
    first = fit_shape.search(start, score, log=lambda _: None)
    again = fit_shape.search(start, score, log=lambda _: None)
    assert np.array_equal(first[0], again[0]) and first[1] == again[1]
    assert first[1] < 0.5 * score([start])[0]
    assert np.array_equal(first[0][20:], start[20:])  # only the first `dims` components move
    assert first[1] <= min(h["best"] for h in first[2])

    def worse_everywhere(shapes):
        return [0.0 if np.array_equal(s, start) else 1.0 for s in shapes]

    assert np.array_equal(fit_shape.search(start, worse_everywhere, log=lambda _: None)[0], start)


def test_a_failed_rest_fit_closes_its_detector(lam, monkeypatch, tmp_path):
    """MediaPipe left open prints a traceback at exit, which would bury the reason the editor shows."""
    playwright = types.ModuleType("playwright.async_api")
    playwright.async_playwright = None  # never reached: the portrait has no face
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", playwright)
    import fit_rest  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    closed = []

    class NoFace:
        def __init__(self, model: str) -> None: ...
        def __call__(self, rgb: np.ndarray) -> None: ...
        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(fit_rest, "Detector", NoFace)
    Image.new("RGB", (4, 4)).save(tmp_path / "p.png")
    with pytest.raises(SystemExit, match="no face"):
        asyncio.run(fit_rest.fit(argparse.Namespace(model="m", portrait=str(tmp_path / "p.png"))))
    assert closed == [True]


def test_a_rest_fit_is_scored_after_aligning_the_face_and_reads_the_lids_and_lips(lam) -> None:
    import fit_rest  # noqa: PLC0415

    rng = np.random.default_rng(1)
    points = _face(rng)
    scores = {k: 0.2 for k in fit_rest.SCORES}
    ref = {"points": points, "scores": scores}
    # The same face moved, turned and scaled on the screen: the alignment takes all of it out.
    angle = np.radians(7)
    rot = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    moved = {"points": 1.3 * points @ rot.T + (40, -25), "scores": dict(scores)}
    assert fit_rest.misfit(ref, moved)["total"] < 1e-9
    assert fit_rest.misfit(ref, None)["total"] == float("inf")
    # Lids lower over the iris: the aperture reads it, and the score rises.
    hooded = {"points": points.copy(), "scores": dict(scores)}
    hooded["points"][[159, 386], 1] += 4
    result = fit_rest.misfit(ref, hooded)
    assert result["aperture"] == pytest.approx(0.25)
    assert result["total"] > 0.25 * fit_rest.RATIO_WEIGHT
    # Lips thinned: the lip ratio reads it, as the lids' aperture does.
    thin = {"points": points.copy(), "scores": dict(scores)}
    thin["points"][13, 1] -= 3
    thin["points"][14, 1] += 3
    lips = fit_rest.misfit(ref, thin)
    assert lips["lip_ratio"] > 0
    assert lips["total"] > 0


def test_a_reference_with_its_eyes_shut_still_ranks_the_candidates(lam) -> None:
    """A ratio the reference measures as 0 (lids shut) is no division by zero: candidates still compare."""
    import fit_rest  # noqa: PLC0415

    rng = np.random.default_rng(2)
    points = _face(rng)
    scores = {k: 0.2 for k in fit_rest.SCORES}
    shut = points.copy()
    shut[[159, 386], 1] = shut[[145, 374], 1]
    ref = {"points": shut, "scores": scores}
    nearly = shut.copy()  # not the reference itself, which would score 0 whatever the ratio did
    nearly[[159, 386], 1] += 0.1 * (points - shut)[[159, 386], 1]
    with np.errstate(divide="raise", invalid="raise"):
        closing = fit_rest.misfit(ref, {"points": nearly, "scores": dict(scores)})
        open_ = fit_rest.misfit(ref, {"points": points, "scores": dict(scores)})
    assert np.isfinite(closing["total"]) and np.isfinite(open_["total"])
    assert 0 < closing["aperture"] < open_["aperture"]
    assert 0 < closing["total"] < open_["total"]


def test_a_picture_placed_where_it_is_comes_back_to_its_last_row_and_column(lam) -> None:
    """Sampled on the picture's own pixels, it is the picture: the last column and row are not the ones before them."""
    import likeness  # noqa: PLC0415

    image = np.random.default_rng(3).random((5, 6, 3))
    out = likeness.placed(image, 1.0, np.eye(2), np.zeros(2), size=5)
    np.testing.assert_allclose(out, image[:, :5])


def test_a_rest_fit_gives_a_symmetric_rest_set_inside_the_wire_limits(lam) -> None:
    import fit_rest  # noqa: PLC0415

    from argus_mask.arkit import ARKIT_52
    from argus_mask.expressions import BUILTIN
    from argus_mask.models import RestSet

    weights = fit_rest.weights(np.array([-0.5, 2.0, *[0.25] * (len(fit_rest.PARAMS) - 2)]), min_smile=0.0)
    assert weights["eyeWideLeft"] == weights["eyeWideRight"] == 0.0
    assert weights["eyeBlinkLeft"] == weights["eyeBlinkRight"] == 1.0
    assert weights["browInnerUp"] == 0.25  # one shape, no sides
    assert weights["mouthUpperUpLeft"] == 0.25 <= fit_rest.OPENERS["mouthUpperUp"]
    assert fit_rest.weights(np.ones(len(fit_rest.PARAMS)))["mouthUpperUpLeft"] == fit_rest.OPENERS["mouthUpperUp"]
    # A face rests with at least a slight smile, whatever the search found.
    none = fit_rest.weights(np.zeros(len(fit_rest.PARAMS)))
    assert none["mouthSmileLeft"] == none["mouthSmileRight"] == fit_rest.MIN_SMILE
    assert fit_rest.weights(np.zeros(len(fit_rest.PARAMS)), min_smile=0.0)["mouthSmileLeft"] == 0.0
    assert all(name in ARKIT_52 for name in weights)
    RestSet(name="fit-a-face", weights=weights)  # valid on the wire
    # It starts from the built-in warm set.
    warm = BUILTIN["warm"].weights
    start = fit_rest.weights(np.array(list(fit_rest.PARAMS.values())))
    assert {k: v for k, v in start.items() if v} == warm


# -- how like its portrait a head looks (#169): pure numpy, the pictures and landmarks handed in --------------------

SKIN, LIPS, IRIS, HAIR = (0.86, 0.66, 0.56), (0.70, 0.27, 0.27), (0.30, 0.45, 0.32), (0.27, 0.16, 0.10)


def _ring(centre, radii, count: int, start: float, turn: int) -> np.ndarray:
    """*count* points round an ellipse, from *start* degrees (y down: 90 is the bottom), clockwise for turn 1."""
    angles = np.radians(start + turn * 360 * np.arange(count) / count)
    return np.asarray(centre) + np.asarray(radii) * np.stack([np.cos(angles), np.sin(angles)], axis=1)


def _drawn_face(
    lk,  # noqa: ANN001 - lam/likeness.py
    size: int = 512,
    eye: float = 120.0,
    at: tuple[float, float] = (256, 250),
    turned: float = 0.0,
    lips: tuple[float, float, float] = LIPS,
    lids: float = 1.0,
    grain: float = 0.0,
    soft: float = 0.0,
    seed: int = 3,
) -> tuple[np.ndarray, np.ndarray]:
    """A face as a child draws one, on white, with MediaPipe's landmarks where it was drawn: (picture, points).

    *eye* is the outer eye corners' spacing; *lids* how far the eyes are open (1 open, 0 shut); *grain* fine
    texture on the skin, the same for the same *seed*; *soft* a blur over the whole picture.
    """
    points = np.tile(np.array([0.0, 0.1 * eye]), (478, 1))
    points[lk.OVAL] = _ring((0, 0.15 * eye), (0.78 * eye, 1.05 * eye), 36, -90, 1)
    points[lk.EYE_RINGS[0]] = _ring((-0.28 * eye, -0.2 * eye), (0.22 * eye, 0.09 * eye * lids), 16, 180, -1)
    points[lk.EYE_RINGS[1]] = _ring((0.28 * eye, -0.2 * eye), (0.22 * eye, 0.09 * eye * lids), 16, 0, 1)
    for (centre, rim), x in zip(lk.IRISES, (-0.28 * eye, 0.28 * eye), strict=True):
        points[centre] = (x, -0.2 * eye)
        points[rim] = _ring((x, -0.2 * eye), (0.1 * eye, 0.1 * eye), 4, 0, -1)
    points[lk.LIPS_OUTER] = _ring((0, 0.62 * eye), (0.3 * eye, 0.1 * eye), 20, 180, -1)
    points[lk.LIPS_INNER] = _ring((0, 0.62 * eye), (0.24 * eye, 0.012 * eye), 20, 180, -1)
    points[lk.fit_shape.BROWS] = _ring((0, -0.42 * eye), (0.5 * eye, 0.03 * eye), 20, 180, 1)
    points[lk.fit_shape.NOSE] = _ring((0, 0.2 * eye), (0.14 * eye, 0.2 * eye), 14, -90, 1)
    angle = np.radians(turned)
    points = points @ np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]).T + at

    picture = np.ones((size, size, 3))
    picture[lk.inside(lk.grown(points[lk.OVAL], 1.25), size)] = HAIR
    face = lk.inside(points[lk.OVAL], size)
    picture[face] = SKIN
    if grain:
        noise = np.random.default_rng(seed).normal(0, grain, (size, size, 1))
        picture[face] = np.clip(picture + noise, 0, 1)[face]
    ys, xs = np.mgrid[0:size, 0:size]
    for (centre, rim), ring in zip(lk.IRISES, lk.EYE_RINGS, strict=True):
        opening = lk.inside(points[ring], size)
        picture[opening] = (0.95, 0.95, 0.95)
        away = np.hypot(xs + 0.5 - points[centre, 0], ys + 0.5 - points[centre, 1])
        radius = np.linalg.norm(points[rim[0]] - points[centre])
        picture[opening & (away < radius)] = IRIS
        picture[opening & (away < 0.4 * radius)] = (0.05, 0.05, 0.05)
    picture[lk.inside(points[lk.LIPS_OUTER], size)] = lips
    return (lk.blur(picture, soft) if soft else picture), points


def test_a_head_that_is_its_portrait_scores_no_difference(lam) -> None:
    import likeness as lk  # noqa: PLC0415

    picture, points = _drawn_face(lk, grain=0.05)
    found = lk.compare(picture, points, picture, points)
    assert found["geometry"]["total"] == pytest.approx(0, abs=1e-9)
    assert found["geometry"]["aperture"] == pytest.approx(0, abs=1e-12)
    assert found["geometry"]["lip_ratio"] == pytest.approx(0, abs=1e-12)
    assert set(found["colour"]) == {"skin", "lips", "iris", "hair", "mean"}
    assert all(value == pytest.approx(0, abs=1e-9) for value in found["colour"].values())
    assert found["detail"]["kept"] == pytest.approx(1.0) and found["detail"]["same"] == pytest.approx(1.0)
    assert found["frames"]["portrait"].shape == (lk.FRAME, lk.FRAME, 3)


def test_the_two_pictures_need_not_share_a_camera(lam) -> None:
    """The head's picture is the viewer's and the portrait's is LAM's crop: another size, another place in the
    frame, a head a little tipped. Laid over by its outline, the same face scores as the same face."""
    import likeness as lk  # noqa: PLC0415

    portrait, at = _drawn_face(lk, size=512, eye=120)
    head, seen = _drawn_face(lk, size=720, eye=170, at=(380, 330), turned=6)
    found = lk.compare(portrait, at, head, seen)
    assert found["geometry"]["total"] < 1e-6 and abs(found["geometry"]["aperture"]) < 1e-6
    assert found["colour"]["mean"] < 0.5  # CIELAB: far under what an eye sees
    assert found["detail"]["same"] > 0.95
    # In the frame they are compared in, both faces' eyes are level and the same way apart.
    for frame in found["frames"].values():
        skin = np.abs(frame - SKIN).sum(axis=-1) < 0.05
        assert skin[int(lk.FRAME * 0.62), lk.FRAME // 2] and not skin[5, 5]


def test_each_colour_is_read_where_it_is(lam) -> None:
    import likeness as lk  # noqa: PLC0415

    portrait, points = _drawn_face(lk)
    paler, _ = _drawn_face(lk, lips=(0.80, 0.55, 0.52))
    found = lk.compare(portrait, points, paler, points)["colour"]
    assert found["lips"] > 20 and found["skin"] == found["iris"] == found["hair"] == 0
    assert found["mean"] == pytest.approx(found["lips"] / 4)
    # A region a picture does not show has no colour and no score: shut eyes show no iris.
    shut, shut_points = _drawn_face(lk, lids=0.0)
    assert "iris" not in lk.compare(portrait, points, shut, shut_points)["colour"]
    # The backdrop is never read as hair.
    bald = portrait.copy()
    bald[lk.inside(lk.grown(points[lk.OVAL], 1.25), 512) & ~lk.inside(points[lk.OVAL], 512)] = 1.0
    assert "hair" not in lk.compare(portrait, points, bald, points)["colour"]


def test_detail_is_what_the_head_keeps_of_the_portraits_fine_structure(lam) -> None:
    import likeness as lk  # noqa: PLC0415

    portrait, points = _drawn_face(lk, grain=0.06)
    kept = {soft: lk.compare(portrait, points, _drawn_face(lk, grain=0.06, soft=soft)[0], points)["detail"]["kept"]
            for soft in (0.0, 0.8, 2.0)}  # fmt: skip
    assert kept[0.0] == pytest.approx(1.0)
    assert kept[0.0] > kept[0.8] > kept[2.0] > 0
    # A head sharper than its portrait keeps all of it: never more than 1.
    smooth, _ = _drawn_face(lk)
    assert lk.compare(smooth, points, portrait, points)["detail"]["kept"] == 1.0


def test_the_same_features_in_the_same_places_read_as_the_same(lam) -> None:
    import likeness as lk  # noqa: PLC0415

    portrait, points = _drawn_face(lk)
    softened, _ = _drawn_face(lk, soft=1.5)
    # Softening keeps the features where they were; shifting them on the face does not.
    shifted = np.roll(portrait, 40, axis=0)
    same = lk.compare(portrait, points, softened, points)["detail"]["same"]
    other = lk.compare(portrait, points, shifted, points)["detail"]["same"]
    assert same > 0.95 > other
    # The lids show less of the iris: the aperture reads it.
    hooded, hooded_points = _drawn_face(lk, lids=0.45)
    assert lk.compare(portrait, points, hooded, hooded_points)["geometry"]["aperture"] == pytest.approx(-0.55, abs=0.01)


def test_the_rasteriser_and_cielab_are_right(lam) -> None:
    import likeness as lk  # noqa: PLC0415

    square = lk.inside(np.array([(2, 2), (6, 2), (6, 5), (2, 5)], dtype=float), 8)
    assert square.sum() == 12 and square[2:5, 2:6].all()
    assert lk.lab(np.array([1.0, 1.0, 1.0])) == pytest.approx([100, 0, 0], abs=0.01)
    assert lk.lab(np.array([1.0, 0.0, 0.0])) == pytest.approx([53.24, 80.09, 67.20], abs=0.02)  # sRGB red
    flat = np.full((16, 16, 3), 0.4)
    assert lk.blur(flat, 2.0) == pytest.approx(flat)


def test_the_calibrated_scores_are_the_ones_the_record_keeps(lam) -> None:
    """Colour, identity, lids, lips and the camera misfit; detail is left out (#169)."""
    import likeness as lk  # noqa: PLC0415

    found = lk.scores_for_record(
        {
            "colour": {"skin": 1.0, "lips": 2.0, "iris": 3.0, "hair": 1.5, "mean": 1.875},
            "shape": {"total": 0.03, "aperture": -0.1, "lip_ratio": 0.2, "oval": 0.02},
            "identity": 0.94,
            "detail": {"kept": 0.8, "same": 0.7},
        }
    )
    assert found == {
        "colour_skin": 1.0,
        "colour_lips": 2.0,
        "colour_iris": 3.0,
        "colour_hair": 1.5,
        "colour_mean": 1.875,
        "aperture": -0.1,
        "lip_ratio": 0.2,
        "shape_misfit": 0.03,
        "identity": 0.94,
    }
    assert "kept" not in found and "same" not in found and "oval" not in found


def test_refine_ply_round_trip_keeps_count_order_and_floats(lam) -> None:
    """#173: offset.ply layout is fixed; read→write must not reorder or requantise."""
    import refine_gaussians as rg  # noqa: PLC0415

    from tests.helpers import make_ply  # noqa: PLC0415

    names, attrs = rg.read_ply(make_ply(5))
    out = rg.write_ply(names, attrs)
    names2, attrs2 = rg.read_ply(out)
    assert names2 == names and len(attrs2[names2[0]]) == 5
    assert all(np.array_equal(attrs[n], attrs2[n]) for n in names)
    again = rg.ply_round_trip(out)
    assert all(np.array_equal(rg.read_ply(again)[1][n], attrs2[n]) for n in names2)


def test_refine_aims_so_the_head_s_bounding_sphere_fits_the_frame(lam) -> None:
    """A sphere of radius r subtends asin(r / d): the camera stands at FRAME_MARGIN * r / sin(fov/2), never closer
    (tan(fov/2) would put the sphere's edge past the frame before the margin)."""
    import math  # noqa: PLC0415

    import refine_gaussians as rg  # noqa: PLC0415

    turns = np.linspace(0, 2 * np.pi, 64, endpoint=False)
    centre, r = np.array([0.1, -0.2, 0.3]), 0.12
    ring = np.stack([np.cos(turns), np.sin(turns), np.zeros_like(turns)], axis=1) * r + centre
    attrs = {"x": ring[:, 0], "y": ring[:, 1], "z": ring[:, 2]}
    got, distance = rg._aim_from_attrs(attrs)
    assert np.allclose(got, centre, atol=1e-6)
    half_fov = math.radians(rg.FOV_DEG) / 2
    assert math.isclose(distance, rg.FRAME_MARGIN * r / math.sin(half_fov), rel_tol=1e-6)
    assert math.asin(r / distance) <= half_fov


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_refine_refuses_to_aim_at_a_head_with_a_non_finite_position(lam, bad) -> None:
    """A diverged Gaussian would make the camera distance NaN without a word (builtin max keeps NaN): refused."""
    import refine_gaussians as rg  # noqa: PLC0415

    attrs = {"x": np.array([0.0, 0.1, bad]), "y": np.zeros(3), "z": np.zeros(3)}
    with pytest.raises(ValueError, match="1 of 3 Gaussians have a NaN or infinite position"):
        rg._aim_from_attrs(attrs)


def test_refine_refuses_to_save_a_render_with_nan_pixels(lam, tmp_path) -> None:
    """clamp keeps NaN and NaN cast to uint8 is arbitrary: a diverged render is refused, not written as an image."""
    import refine_gaussians as rg  # noqa: PLC0415

    class Tensor:
        """Just what save_render asks of a torch tensor, over numpy: the test needs no torch."""

        def __init__(self, a: np.ndarray) -> None:
            self.a = a

        def detach(self) -> Tensor:
            return self

        def cpu(self) -> Tensor:
            return self

        def permute(self, *axes: int) -> Tensor:
            return Tensor(self.a.transpose(axes))

        def numpy(self) -> np.ndarray:
            return self.a

    rgb = np.full((3, 4, 4), 0.5, dtype=np.float32)
    rgb[0, 1, 1] = np.nan
    with pytest.raises(ValueError, match="NaN or infinite pixels"):
        rg.save_render(Tensor(rgb), tmp_path / "best.png")
    assert not (tmp_path / "best.png").exists()
    rg.save_render(Tensor(np.full((3, 4, 4), 0.5, dtype=np.float32)), tmp_path / "best.png")
    assert (tmp_path / "best.png").is_file()


def test_refine_reads_a_portrait_upright_whatever_its_exif_orientation(lam, tmp_path) -> None:
    """Phones store the pixels sideways with an orientation flag: the refine compares against the face as shown."""
    import refine_gaussians as rg  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    stored = Image.new("RGB", (40, 20), (0, 0, 255))
    stored.paste((255, 0, 0), (0, 0, 40, 10))  # red on top as stored
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90° clockwise to show
    path = tmp_path / "portrait.jpg"
    stored.save(path, exif=exif, quality=95)
    pixels = rg.portrait_pixels(path, 16)
    assert pixels.shape == (16, 16, 3) and pixels.dtype == np.float32
    right, left = pixels[8, 13], pixels[8, 2]
    assert right[0] > 0.8 > right[2] and left[2] > 0.8 > left[0], "the top as stored is the right as shown"


def test_a_render_is_rounded_to_the_nearest_level_not_truncated(lam) -> None:
    import refine_gaussians as rg  # noqa: PLC0415

    levels = rg.to_bytes(np.array([[[0.5, 0.999, 1 / 255 - 1e-4]], [[-0.2, 1.3, 254.6 / 255]]], dtype=np.float32))
    assert levels.dtype == np.uint8
    assert levels.tolist() == [[[128, 255, 1]], [[0, 255, 255]]]


def test_refine_colour_gradient_flows_past_the_clamp(lam) -> None:
    """A Gaussian whose colour is past 0..1 still gets a gradient (a hard clamp's is zero), and the raster sees 0..1."""
    torch = torch_or_skip()
    import refine_gaussians as rg  # noqa: PLC0415

    f_dc = torch.tensor([[5.0, -5.0, 0.0]], requires_grad=True)
    shown = rg.shown_colours(f_dc)
    assert shown.min() >= 0 and shown.max() <= 1
    shown.sum().backward()
    assert torch.all(f_dc.grad != 0)


def test_refine_pull_and_zero_steps_leave_attrs_alone(lam) -> None:
    """#173: infinite pull / zero motion keeps LAM's attributes (numpy helpers, no CUDA)."""
    import refine_gaussians as rg  # noqa: PLC0415

    start = {k: np.arange(4, dtype=np.float32) * (i + 1) for i, k in enumerate(("f_dc_0", "f_dc_1", "opacity"))}
    same = {k: v.copy() for k, v in start.items()}
    assert rg.pull_loss(same, start, ("f_dc_0", "f_dc_1", "opacity")) == 0.0
    moved = {k: v + 1.0 for k, v in start.items()}
    assert rg.pull_loss(moved, start, ("f_dc_0",)) > 0.0


def test_a_render_with_no_face_ranks_last_and_is_null_in_the_report(lam) -> None:
    """MediaPipe finds no face: NaN points. The search never picks that shape, and fit.json stays JSON."""
    import json  # noqa: PLC0415

    import fit_shape  # noqa: PLC0415

    reference = np.random.default_rng(0).random((478, 3))
    lost = fit_shape.misfit(reference, np.full((478, 3), np.nan))
    assert lost == {"total": float("inf")}
    start = np.zeros(4)
    best, value, _ = fit_shape.search(
        start, lambda shapes: [1.0 if not s.any() else float("inf") for s in shapes], dims=2, generations=2, log=str
    )
    assert value == 1.0 and not best.any()
    report = {"start": lost, "best": {"total": 0.5}, "history": [{"best": float("nan"), "generation": 1}]}
    assert json.loads(json.dumps(fit_shape.plain(report), allow_nan=False)) == {
        "start": {"total": None},
        "best": {"total": 0.5},
        "history": [{"best": None, "generation": 1}],
    }


def _head_zip(path: Path, member: str = "head/offset.ply") -> Path:
    import zipfile  # noqa: PLC0415

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, b"old")
        archive.writestr("head/skin.glb", b"skin")
    return path


def test_refine_repack_never_writes_over_the_archive_it_reads(lam, tmp_path: Path) -> None:
    import refine_gaussians as rg  # noqa: PLC0415

    src = _head_zip(tmp_path / "face.zip")
    before = src.read_bytes()
    with pytest.raises(ValueError, match="being refined"):
        rg.repack_zip(src, "head/offset.ply", b"new", tmp_path / "x" / ".." / "face.zip")
    assert src.read_bytes() == before
    with pytest.raises(SystemExit):
        rg.main(["--zip", str(src), "--portrait", "p.png", "--out", str(tmp_path), "--repack"])
    assert src.read_bytes() == before


def test_refine_repack_refuses_an_archive_without_the_ply(lam, tmp_path: Path) -> None:
    import zipfile  # noqa: PLC0415

    import refine_gaussians as rg  # noqa: PLC0415

    src, dest = _head_zip(tmp_path / "face.zip"), tmp_path / "out" / "face.zip"
    with pytest.raises(ValueError, match="no offset.ply"):
        rg.repack_zip(src, "offset.ply", b"new", dest)
    assert not list(dest.parent.iterdir())
    rg.repack_zip(src, "head/offset.ply", b"new", dest)
    with zipfile.ZipFile(dest) as archive:
        assert archive.read("head/offset.ply") == b"new" and archive.read("head/skin.glb") == b"skin"


def test_refine_repack_refuses_a_member_over_the_cap(lam, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A member is read only up to the cap. Past it, the repack is refused and nothing is left behind."""
    import zipfile  # noqa: PLC0415

    import refine_gaussians as rg  # noqa: PLC0415

    cap = 8
    if hasattr(rg, "MEMBER_MAX_BYTES"):
        monkeypatch.setattr(rg, "MEMBER_MAX_BYTES", cap)
    src = _head_zip(tmp_path / "face.zip")
    with zipfile.ZipFile(src, "a") as archive:
        archive.writestr("head/extra.bin", b"x" * (cap + 1))
    dest = tmp_path / "out" / "face.zip"
    with pytest.raises(ValueError, match="unpacks to more than"):
        rg.repack_zip(src, "head/offset.ply", b"new", dest)
    assert not dest.exists()


def test_refine_records_the_steps_it_runs(lam) -> None:
    import refine_gaussians as rg  # noqa: PLC0415

    assert [rg.stage_steps(30, scale) for scale in (0.001, 0.5, 1.0)] == [1, 15, 30]
    text = (LAM / "refine_gaussians.py").read_text(encoding="utf-8")
    assert text.count("stage_steps(") == 3  # the one rule: defined, run and recorded


def test_refine_puts_the_background_on_the_attributes_device(lam) -> None:
    """A hard-coded cuda:0 background fails when the Gaussians live on another device."""
    text = (LAM / "refine_gaussians.py").read_text(encoding="utf-8")
    assert "bg=torch.tensor(bg, dtype=torch.float32, device=means3D.device)" in text
    assert 'bg=torch.tensor(bg, dtype=torch.float32, device="cuda")' not in text


def test_refine_keeps_the_parameters_a_loss_is_of(lam) -> None:
    """The snapshot is taken before the optimiser moves them (the refine itself needs a GPU)."""
    text = (LAM / "refine_gaussians.py").read_text(encoding="utf-8")
    loop = text[text.index("for step in range(steps)") :]
    assert loop.index("best_snap = ") < loop.index("optim.step()")
    assert loop.count("best_snap = ") == 1


def test_refine_reads_the_offset_ply_under_the_member_ceiling(lam, tmp_path, monkeypatch) -> None:
    """The zip header's size is the archive's own claim: the unpacked bytes are counted, and a member past the
    ceiling is refused."""
    import zipfile  # noqa: PLC0415

    import refine_gaussians as rg  # noqa: PLC0415

    archive = tmp_path / "head.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("head/offset.ply", b"x" * 100)
    assert rg.extract_offset_ply(archive)[1] == b"x" * 100
    monkeypatch.setattr(rg, "MEMBER_MAX_BYTES", 50)
    with pytest.raises(ValueError, match="unpacks to more than 50 bytes"):
        rg.extract_offset_ply(archive)


def test_last_event_keeps_final_event_when_deadline_expires_after_eof(lam, monkeypatch) -> None:
    """A final event fully received before the deadline must not be dropped when flushing at EOF."""
    import portraits  # noqa: PLC0415

    clock = [0.0]

    def lines():  # noqa: ANN202
        yield b'data: {"record": {"id": "r1"}}\n'
        clock[0] = 10.0  # expires right as EOF arrives

    monkeypatch.setattr(portraits.time, "monotonic", lambda: clock[0])
    assert portraits.last_event(lines(), deadline=5.0) == {"record": {"id": "r1"}}


def test_run_refine_spike_records_run_config_and_isolates_summaries(tmp_path: Path) -> None:
    """Distinct spike runs write separate summary files and record steps_scale, seed and image on each row."""
    import json  # noqa: PLC0415
    import os  # noqa: PLC0415
    import shutil  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    if shutil.which("bash") is None:
        pytest.skip("needs bash")

    script_dir = tmp_path / "lam"
    script_dir.mkdir()
    script = script_dir / "run_refine_spike.sh"
    shutil.copy2(LAM / "run_refine_spike.sh", script)
    for face in ("splat-01", "lam-s622", "lam-c1022"):
        face_dir = tmp_path / "assets" / face
        face_dir.mkdir(parents=True)
        (face_dir / "head.zip").write_bytes(b"zip")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_docker = bin_dir / "docker"
    fake_docker.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
out_host=""
out_arg=""
prev=""
for arg in "$@"; do
  if [[ "$prev" == "-v" && "$arg" == *:/out ]]; then out_host="${arg%%:/out}"; fi
  if [[ "$prev" == "--out" ]]; then out_arg="$arg"; fi
  prev="$arg"
done
face="${out_arg#/out/}"
mkdir -p "$out_host/$face"
cat > "$out_host/$face/refine.json" <<'JSON'
{"history":[{"stage":"colour","step":1,"photo":0.4},{"stage":"colour","step":2,"photo":0.3}],"final_pull":0.1,"ply_sha256":"0123456789abcdef0123","gaussian_count":42}
JSON
""",
        encoding="utf-8",
    )
    fake_docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    subprocess.run(
        ["bash", str(script), "--steps-scale", "0.5", "--seed", "7", "--image", "img:a"],
        check=True,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    subprocess.run(
        ["bash", str(script), "--steps-scale", "1", "--seed", "9", "--image", "img:b"],
        check=True,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    summaries = sorted((tmp_path / "work" / "refine-spike").rglob("summary.json"))
    assert len(summaries) == 2
    by_seed = {}
    for summary in summaries:
        rows = json.loads(summary.read_text(encoding="utf-8"))
        assert len(rows) == 3
        by_seed[rows[0]["seed"]] = rows
    assert all(r["steps_scale"] == 0.5 and r["seed"] == 7 and r["image"] == "img:a" for r in by_seed[7])
    assert all(r["steps_scale"] == 1.0 and r["seed"] == 9 and r["image"] == "img:b" for r in by_seed[9])


def test_run_refine_spike_reports_missing_colour_step_1_clearly(tmp_path: Path) -> None:
    """When refine.json lacks colour step 1, the summary exits with a clear message instead of StopIteration."""
    import os  # noqa: PLC0415
    import shutil  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    if shutil.which("bash") is None:
        pytest.skip("needs bash")

    script_dir = tmp_path / "lam"
    script_dir.mkdir()
    script = script_dir / "run_refine_spike.sh"
    shutil.copy2(LAM / "run_refine_spike.sh", script)
    for face in ("splat-01", "lam-s622", "lam-c1022"):
        face_dir = tmp_path / "assets" / face
        face_dir.mkdir(parents=True)
        (face_dir / "head.zip").write_bytes(b"zip")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_docker = bin_dir / "docker"
    fake_docker.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
out_host=""
out_arg=""
prev=""
for arg in "$@"; do
  if [[ "$prev" == "-v" && "$arg" == *:/out ]]; then out_host="${arg%%:/out}"; fi
  if [[ "$prev" == "--out" ]]; then out_arg="$arg"; fi
  prev="$arg"
done
face="${out_arg#/out/}"
mkdir -p "$out_host/$face"
cat > "$out_host/$face/refine.json" <<'JSON'
{"history":[{"stage":"xyz","step":2,"photo":0.3}],"final_pull":0.1,"ply_sha256":"0123456789abcdef0123","gaussian_count":42}
JSON
""",
        encoding="utf-8",
    )
    fake_docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    res = subprocess.run(
        ["bash", str(script), "--steps-scale", "1", "--seed", "0", "--image", "img"],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode != 0
    assert "no colour step 1" in res.stderr and "StopIteration" not in res.stderr
