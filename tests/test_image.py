"""The image runs unprivileged."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from argus_mask.editor.scripts import MEDIAPIPE

ROOT = Path(__file__).resolve().parent.parent


def test_the_image_ends_on_a_non_root_user() -> None:
    text = (ROOT / "Dockerfile").read_text()
    users = re.findall(r"^USER\s+(\S+)", text, flags=re.MULTILINE)
    assert users, "the Dockerfile sets no USER, so the image runs as root"
    assert users[-1].split(":")[0] not in ("root", "0"), f"the image ends on USER {users[-1]}"
    assert users[-1] == "mask"
    assert re.search(r"useradd --uid 1000 --gid mask ", text)
    # USER comes after the install, so pip's writes to the system site-packages still run as root.
    assert _installs_before_user(text)


def _installs_before_user(dockerfile: str) -> bool:
    """Whether the final stage, the one that ships, runs every system install before its first USER."""
    stage = re.split(r"(?im)^[ \t]*FROM[ \t]", re.sub(r"(?m)^[ \t]*#.*\n?", "", dockerfile))[-1]
    installs = [m.start() for m in re.finditer(r"uv pip install --system", stage)]
    user = re.search(r"(?im)^[ \t]*USER[ \t]", stage)
    return bool(installs and user and installs[-1] < user.start())


def test_the_install_order_is_read_from_the_final_stage_alone() -> None:
    build = "FROM a AS build\nRUN uv pip install --system x\nUSER mask\n"
    assert _installs_before_user(build + "FROM b\nRUN uv pip install --system y\nUSER mask\n")
    assert not _installs_before_user(build + "FROM b\nUSER mask\nRUN uv pip install --system y\n")
    assert not _installs_before_user(
        "FROM b\nRUN uv pip install --system x\nUSER mask\nRUN uv pip install --system y\n"
    )
    assert not _installs_before_user("FROM b\n# RUN uv pip install --system x\nUSER mask\n")


def test_the_lam_images_end_on_a_non_root_user() -> None:
    base = (ROOT / "lam" / "Dockerfile.base").read_text()
    image = (ROOT / "lam" / "Dockerfile").read_text()
    for name, text in (("Dockerfile.base", base), ("Dockerfile", image)):
        users = re.findall(r"^USER\s+(\S+)", text, flags=re.MULTILINE)
        assert users, f"lam/{name} sets no USER, so the image runs as root"
        assert users[-1].split(":")[0] not in ("root", "0"), f"lam/{name} ends on USER {users[-1]}"
        assert users[-1] == "lam"
    assert "useradd --uid 10001" in base
    # The base drops to lam. The runtime image installs with apt, so it returns to root first.
    assert image.index("USER root") < image.index("apt-get") < image.rindex("USER lam")


def test_compose_does_not_override_the_image_user() -> None:
    services = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]
    assert "user" not in services["mask"], f"compose runs mask as {services['mask'].get('user')}"
    assert "8120" in services["mask"]["group_add"], "mask must stay in the argus group to read the suite file"


def _instructions(dockerfile: str) -> list[str]:
    """Each instruction of *dockerfile* on one line: comments dropped, continued lines joined."""
    lines = [line for line in dockerfile.splitlines() if not line.lstrip().startswith("#")]
    return [line.strip() for line in re.sub(r"\\\n", " ", "\n".join(lines)).splitlines() if line.strip()]


def _keeps_the_fbx_wheel(dockerfile: str) -> list[str]:
    """The instructions that leave the FBX SDK wheel in a layer: any that names it (or its build context), but for a
    RUN that mounts the context for itself and copies nothing out of it."""
    naming = [i for i in _instructions(dockerfile) if re.search(r"\bfbx\b", i, re.I)]
    mounted = re.compile(r"RUN --mount=type=bind,from=fbx,target=(/\S+) +pip install \1/fbx-\S+\.whl", re.I)
    return [i for i in naming if not mounted.fullmatch(i)]


def test_the_lam_base_does_not_keep_the_fbx_sdk_wheel() -> None:
    """The FBX SDK is not redistributable: the wheel is mounted for the RUN that installs it, so no layer holds it."""
    base = (ROOT / "lam" / "Dockerfile.base").read_text()
    assert any("pip install /fbx/fbx-" in i for i in _instructions(base)), "the FBX SDK is not installed"
    assert _keeps_the_fbx_wheel(base) == []


@pytest.mark.parametrize(
    "dockerfile",
    [
        "COPY --from=fbx fbx-1.whl /tmp/\nRUN pip install /tmp/fbx-1.whl \\\n && rm -f /tmp/fbx-1.whl\n",
        "RUN curl -O https://x/fbx-1.whl && pip install /tmp/fbx-1.whl\nRUN rm -f /tmp/fbx-1.whl\n",
        "ADD https://x/fbx-1.whl /tmp/\n",
        "RUN --mount=type=bind,from=fbx,target=/fbx \\\n    cp /fbx/fbx-1.whl /tmp/ && pip install /tmp/fbx-1.whl\n",
    ],
    ids=["copied, then deleted", "deleted in another RUN", "added", "copied out of the mount"],
)
def test_a_wheel_left_in_a_layer_is_found(dockerfile: str) -> None:
    assert _keeps_the_fbx_wheel(dockerfile)


def test_the_lam_base_starts_from_an_image_pinned_by_digest() -> None:
    """A tag can be pushed again: what the build runs on as root is the image the digest names."""
    base = (ROOT / "lam" / "Dockerfile.base").read_text()
    images = re.findall(r"(?im)^[ \t]*FROM[ \t]+(\S+)", base)
    assert images and all(re.search(r":[^/@]+@sha256:[0-9a-f]{64}$", i) for i in images), images


def test_the_lam_base_builds_its_git_sources_from_commits() -> None:
    """A branch or tag can move: what is compiled as root into the image is the commit it was tested with."""
    base = (ROOT / "lam" / "Dockerfile.base").read_text()
    sources = re.findall(r"git\+(https://\S+?)\"", base)
    assert len(sources) == 4, sources
    loose = [s for s in sources if not re.search(r"@[0-9a-f]{40}$", s)]
    assert loose == [], f"lam/Dockerfile.base builds from refs that can move: {loose}"


def test_the_lam_image_imports_what_it_installs_without_deps() -> None:
    """--no-deps leaves timm's and kornia's own requirements unchecked: the build imports them, so a missing one
    fails the build instead of the first head build. MediaPipe's own environment is imported too."""
    image = (ROOT / "lam" / "Dockerfile").read_text()
    step = next(s for s in image.split("\nRUN ") if s.startswith("pip install --no-deps"))
    imported = re.search(r'python -c "import (einops[^"]+)"', step)
    assert imported, "the --no-deps step imports nothing"
    assert {m.strip() for m in imported[1].split(",")} >= {"einops", "kornia.filters", "timm.layers", "transformers"}
    # The RUN that installs MediaPipe imports it, as one of its own commands: not a comment, nor another step.
    runs = [_instruction(image, m.start()) for m in re.finditer(r"(?m)^RUN ", image)]
    step = next(r for r in runs if "/opt/mediapipe/bin/pip install" in r)
    commands = [c.strip() for c in step.split("&&")]
    assert '/opt/mediapipe/bin/python -c "import mediapipe"' in commands, commands


def test_the_lam_image_and_the_editor_install_the_same_mediapipe() -> None:
    """A head is fitted to one MediaPipe's landmarks and its rest and speech are scored by them: one exact version."""
    image = (ROOT / "lam" / "Dockerfile").read_text()
    lock = (ROOT / "lam" / "mediapipe-requirements.txt").read_text()
    pinned = re.findall(r"(?m)^mediapipe==([0-9.]+)", lock)
    assert re.fullmatch(r"mediapipe==[0-9.]+", MEDIAPIPE)
    assert pinned == [MEDIAPIPE.split("==", 1)[1]]
    assert "--require-hashes" in image and "mediapipe-requirements.txt" in image
    assert "--hash=sha256:" in lock


def test_the_lam_image_keeps_models_and_mediapipe_read_only_for_runtime_user() -> None:
    """Verified models and /opt/mediapipe must not be owned or writable by the runtime lam user."""
    image = (ROOT / "lam" / "Dockerfile").read_text()
    assert "chown -R lam:lam /opt/argus-models /opt/mediapipe" not in image
    assert "chown -R root:root /opt/argus-models /opt/mediapipe" in image
    assert "chmod -R a+rX,go-w /opt/argus-models /opt/mediapipe" in image


def _instruction(dockerfile: str, start: int) -> str:
    """The instruction at *start*, its continuation lines joined: up to the first line not ending in a backslash."""
    lines: list[str] = []
    for line in dockerfile[start:].splitlines():
        lines.append(line.rstrip().removesuffix("\\"))
        if not line.rstrip().endswith("\\"):
            break
    return " ".join(lines)
