"""The published image reports its tag's version, not whatever git inside the build makes of the tree.

argus-scout's v0.1.0 image reported ``0.1.1.dev0+g<sha>.d<date>``: ``.dockerignore`` left the tracked ``.github`` out
of the build context, so hatch-vcs saw a dirty tree. The release now passes the tag in as ``VERSION``, checks that the
built image reports it before pushing, and the build context leaves out nothing git tracks.
"""

from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = ROOT / "Dockerfile"


def _image_steps() -> list[dict]:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())
    return workflow["jobs"]["publish-image"]["steps"]


def _build_step() -> dict:
    [step] = [s for s in _image_steps() if str(s.get("uses", "")).startswith("docker/build-push-action")]
    return step


def test_release_passes_the_tag_version_as_a_build_arg() -> None:
    build = _build_step()["with"]
    args = dict(line.split("=", 1) for line in str(build.get("build-args", "")).split("\n") if "=" in line)
    # metadata-action's version is the tag without the v; on a cortex dispatch the tag is the newest release's.
    assert args.get("VERSION", "").strip() == "${{ steps.meta.outputs.version }}", build.get("build-args")
    meta = next(s for s in _image_steps() if s.get("id") == "meta")
    assert "value=${{ needs.release-tag.outputs.tag }}" in meta["with"]["tags"]


def test_dockerfile_builds_the_wheel_with_the_version_arg() -> None:
    text = re.sub(r"\\\n", " ", DOCKERFILE.read_text())
    lines = text.splitlines()
    arg = next((i for i, line in enumerate(lines) if re.match(r"\s*ARG\s+VERSION(=|\s|$)", line)), None)
    assert arg is not None, "the Dockerfile declares no ARG VERSION"
    build = next((i for i, line in enumerate(lines) if re.match(r"\s*RUN\s", line) and "uv build" in line), None)
    assert build is not None and build > arg, "the wheel must be built after ARG VERSION"
    assert re.search(r'SETUPTOOLS_SCM_PRETEND_VERSION="\$\{?VERSION', lines[build]), "the build must hand VERSION on"
    # As an ENV it would persist in the image and version dependencies built from source too.
    assert not any(re.match(r"\s*ENV\s.*SETUPTOOLS_SCM_PRETEND_VERSION", line) for line in lines)


def _is_push_step(step: dict) -> bool:
    """Whether *step* runs a Docker push: ``docker push``, ``docker image push``, with global flags,
    ``docker compose push``, ``docker manifest push``, a build or bake with ``--push`` / ``type=registry`` /
    ``push=true``, or inside ``sh -c`` / ``bash -c`` / ``eval`` strings."""
    run = str(step.get("run", "")).replace("\\\n", " ")

    def _has_push(text: str) -> bool:
        def bare(found: re.Match[str]) -> str:
            token = found[0]
            if token[1:].startswith("type="):  # a quoted --output spec is an argument, not prose
                return token[1:-1]
            # Double quotes still run what is in $( ) or backticks.
            return token.strip('"') if token.startswith('"') and ("$(" in token or "`" in token) else ""

        # One pass, so a # inside quotes starts no comment and a quote inside a comment opens no string.
        code = re.sub(r"""(?m)(?<!\S)#.*$|'[^']*'|"(?:\\.|[^"\\])*\"""", bare, text)
        flags = r"(?:[ \t]+--?[\w-]+(?:[ \t=]+[^\s;&|]+)?)*"
        docker = r"(?<![\w.-])docker(?:-compose)?" + flags
        compose = rf"(?:compose{flags}[ \t]+)?"
        push = re.search(rf"{docker}[ \t]+(?:(?:image|manifest)[ \t]+|{compose})push\b", code)
        build_and_push = re.search(
            rf"{docker}[ \t]+(?:buildx[ \t]+(?:build|bake)|(?:image[ \t]+)?build|{compose}build)\b"
            r"[^\n;&|]*(?:--push\b|type=registry\b|\bpush=(?:true|1)\b)",
            code,
        )
        return bool(push or build_and_push)

    if _has_push(run):
        return True
    # Also scan quoted bodies handed to sh -c / bash -c / eval.
    for match in re.finditer(
        r"""\b(?:(?:ba|z|da)?sh[ \t]+(?:-[a-zA-Z]*c\b)|eval\b)[ \t]+('[^']*'|"(?:\\.|[^"\\])*")""", run
    ):
        inner = match.group(1)[1:-1]
        if _has_push(inner):
            return True
    return False


@pytest.mark.parametrize(
    ("run", "pushes"),
    [
        ('docker push "$TAG"', True),
        ('for tag in $TAGS; do docker push "$tag"; done', True),
        ('if [ -n "$TAG" ]; then docker push "$TAG"; fi', True),
        ("sudo docker push app", True),
        ("(docker push app)", True),
        ('id="$(docker push app)"', True),
        ("xargs -n1 docker push < tags", True),
        ("docker \\\n  push app", True),
        ('docker tag app "app #1" && docker push app', True),
        ("# don't wait\ndocker push app", True),
        ('docker image push "$TAG"', True),
        ('docker --context prod push "$TAG"', True),
        ('docker buildx build --push -t "$TAG" .', True),
        ('sh -c "docker push app"', True),
        ("bash -c 'docker image push app'", True),
        ('eval "docker push app"', True),
        ("docker buildx build --output type=image,name=app,push=true .", True),
        ('docker buildx build --output="type=image,push=true" .', True),
        ("docker buildx build -o 'type=image,push=1' .", True),
        ("docker buildx bake --push", True),
        ("docker build --push -t app .", True),
        ("docker compose push", True),
        ("docker compose -f compose.yml push app", True),
        ("docker-compose push", True),
        ("docker compose build --push", True),
        ("docker manifest push app:latest", True),
        ("docker buildx build --output type=image,push=false .", False),
        ("docker compose pull && git push", False),
        ("# docker push app", False),
        ("docker build . # then docker push app", False),
        ('echo "docker push happens later"', False),
        ("echo 'docker push happens later'", False),
        ("docker pull app", False),
    ],
)
def test_a_push_is_seen_wherever_the_shell_would_run_it(run: str, pushes: bool) -> None:
    assert _is_push_step({"run": run}) is pushes


def _version_check_gates_push(steps: list[dict], build_index: int) -> None:
    check = next(i for i, s in enumerate(steps) if s.get("id") == "version-check")
    check_step = steps[check]
    assert "/health" in check_step["run"] and "WANT" in check_step["env"]
    assert not check_step.get("continue-on-error"), "version-check must not ignore failures"
    pushes = [i for i, s in enumerate(steps) if _is_push_step(s)]
    assert pushes, "no docker push step found"
    for push in pushes:
        assert build_index < check < push, f"push step {push} does not follow build ({build_index}) and check ({check})"
        cond = str(steps[push].get("if", "")).strip()
        if cond:
            assert "always()" not in cond and "failure()" not in cond, f"push step bypasses check: {cond}"
            assert "success()" in cond, f"push step condition must require success(): {cond}"


def test_release_checks_the_image_version_before_pushing() -> None:
    steps = _image_steps()
    build = steps.index(_build_step())
    assert not _build_step()["with"].get("push"), "the build must not push before the version check"
    assert _build_step()["with"].get("load") is True
    _version_check_gates_push(steps, build)


@pytest.mark.parametrize(
    "steps",
    [
        [
            {"name": "build"},
            {"id": "version-check", "run": "curl /health", "env": {"WANT": "1"}, "continue-on-error": True},
            {"run": 'docker push "$TAG"'},
        ],
        [
            {"name": "build"},
            {"id": "version-check", "run": "curl /health", "env": {"WANT": "1"}},
            {"if": "always()", "run": 'docker push "$TAG"'},
        ],
        [
            {"name": "build"},
            {"run": 'echo "docker push happens later"'},
            {"id": "version-check", "run": "curl /health", "env": {"WANT": "1"}},
        ],
    ],
    ids=["continue-on-error", "if-always", "echo-not-push"],
)
def test_version_check_gate_rejects_bypassed_or_spoofed_push(steps: list[dict]) -> None:
    with pytest.raises(AssertionError):
        _version_check_gates_push(steps, 0)


def _ignored(path: str, patterns: list[str]) -> bool:
    """Whether a ``.dockerignore`` pattern drops ``path`` or one of its parent directories (no ``!`` support)."""
    parts = path.split("/")
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    for pattern in patterns:
        if pattern.startswith("**/"):
            tail = pattern[3:]
            if any(fnmatch.fnmatchcase(part, tail) for part in parts) or any(
                fnmatch.fnmatchcase(p, pattern) or fnmatch.fnmatchcase(p, tail) for p in prefixes
            ):
                return True
        elif any(fnmatch.fnmatchcase(p, pattern) for p in prefixes):
            return True
    return False


def test_dockerignore_drops_no_tracked_file() -> None:
    """Git inside the build sees a dropped tracked file as deleted, so the tree reads dirty."""
    if not shutil.which("git") or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    patterns = [line.strip().lstrip("/") for line in lines if line.strip() and not line.startswith("#")]
    assert not any(p.startswith("!") for p in patterns), "teach _ignored about ! exceptions"
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    dropped = [path for path in tracked.splitlines() if _ignored(path, patterns)]
    assert not dropped, f".dockerignore leaves tracked files out of the build context: {dropped}"


def test_dockerignore_check_catches_a_dropped_directory() -> None:
    assert _ignored(".github/workflows/release.yml", [".github"])
    assert _ignored("src/pkg/__pycache__/x.pyc", ["**/__pycache__"])
    assert not _ignored("src/pkg/build.py", ["build"])
