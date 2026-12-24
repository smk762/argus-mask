"""What the release image and the demo deploy publish, and the checks that come before they do."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _steps(workflow: str, job: str) -> list[dict]:
    return yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"][job]["steps"]


def test_the_image_is_checked_before_any_tag_is_pushed() -> None:
    """A broken image must fail the job before it replaces `latest` or a version tag on GHCR."""
    steps = _steps("release.yml", "publish-image")
    builds = [i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("docker/build-push-action@")]
    assert len(builds) == 1
    build = steps[builds[0]]["with"]
    assert build.get("load") is True and not build.get("push"), "the build pushes before the check"
    check = next(i for i, s in enumerate(steps) if "/health" in str(s.get("run", "")))
    pushes = [
        i
        for i, s in enumerate(steps)
        if "docker push" in str(s.get("run", ""))
        or "--push" in str(s.get("run", ""))
        or "buildx" in str(s.get("run", ""))
        or (str(s.get("uses", "")).startswith("docker/build-push-action@") and s.get("with", {}).get("push"))
    ]
    detector = (
        Path(__file__).read_text(encoding="utf-8").split("def test_the_image_is_checked_before_any_tag_is_pushed", 1)[1]
    )
    detector = detector.split("\ndef ", 1)[0]
    assert "build-push-action@" in detector and "--push" in detector and "buildx" in detector
    assert pushes and all(builds[0] < check < i for i in pushes)
    assert all("if" not in steps[i] for i in pushes)  # a failed check stops the job: no always() past it
    # ...and the check can fail it: it is not skipped or forgiven, and a wrong version or an error reply fails it.
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["publish-image"]
    assert "continue-on-error" not in job and not ({"if", "continue-on-error"} & set(steps[check])), steps[check]
    run = steps[check]["run"]
    assert "curl -f" in run, "an HTTP error from /health must not read as a reply"
    last = run.strip().splitlines()
    assert "exit(V(os.environ['GOT']) != V(os.environ['WANT']))" in last[-1], "the version comparison is not last"
    assert (
        _effective_shell(workflow, job, steps[check]) == "bash"
    )  # the runner's bash -e: a failed command fails the step


def _effective_shell(workflow: dict, job: dict, step: dict) -> str:
    """The shell GitHub Actions runs *step* with: the step, else the job, else the workflow, else bash."""
    return (
        step.get("shell")
        or job.get("defaults", {}).get("run", {}).get("shell")
        or workflow.get("defaults", {}).get("run", {}).get("shell")
        or "bash"
    )


def test_a_job_default_shell_without_errexit_is_not_bash() -> None:
    workflow = {"defaults": {"run": {"shell": "sh"}}}
    job = {"defaults": {"run": {"shell": "python"}}}
    assert _effective_shell(workflow, {}, {}) == "sh"
    assert _effective_shell({}, job, {}) == "python"
    assert _effective_shell({}, {}, {"shell": "bash"}) == "bash"


_FROM = re.compile(r"(?im)^[ \t]*FROM[ \t]+(?:--\S+[ \t]+)*(\S+)(?:[ \t]+AS[ \t]+(\S+))?")


def _stages(dockerfile: str) -> list[str]:
    """Each stage, from its FROM (instructions are case-insensitive, may be indented or tab-separated) to the next."""
    return re.split(r"(?im)^[ \t]*FROM[ \t]+", dockerfile)[1:]


def _from_images(dockerfile: str) -> list[str]:
    """The image (or stage) each FROM names, skipping ``--platform`` and other flags."""
    return [m.group(1) for m in _FROM.finditer(dockerfile)]


def _from_stages(dockerfile: str) -> set[str]:
    return {m.group(2) for m in _FROM.finditer(dockerfile) if m.group(2)}


def _bind_mounts(stage: str) -> list[dict[str, str]]:
    """The options of each bind mount in *stage*. A ``--mount`` with no ``type`` is a bind (BuildKit's default), and
    one with no ``from`` mounts the build context, so a mount is a bind unless it names another type."""
    mounts = [dict(kv.split("=", 1) for kv in m.split(",") if "=" in kv) for m in re.findall(r"--mount=(\S+)", stage)]
    return [m for m in mounts if m.get("type", "bind") == "bind"]


def test_a_mount_that_names_no_type_is_checked_as_a_bind() -> None:
    """``--mount=target=/src`` binds the whole context (.git and all): the gate must see it, not only type=bind."""
    stage = "RUN --mount=target=/src cp -r /src /app\nRUN --mount=type=cache,target=/root/.cache true\n"
    assert _bind_mounts(stage) == [{"target": "/src"}]
    assert _bind_mounts("RUN --mount=type=bind,from=build,source=/dist,target=/dist true") == [
        {"type": "bind", "from": "build", "source": "/dist", "target": "/dist"}
    ]


_BUILD_STAGE = re.compile(r"\S+\s+AS\s+build(?:\s|$)", re.I)


def test_a_stage_named_like_build_is_not_the_build_stage() -> None:
    """``build-context`` and ``build.x`` are other stages. The gate matches the stage named ``build`` only."""
    assert _BUILD_STAGE.match("python:3.13 AS build\n")
    assert not _BUILD_STAGE.match("python:3.13 AS build-context\n")
    assert not _BUILD_STAGE.match("python:3.13 AS build.x\n")


def _copies_more_than_the_wheel(stage: str) -> list[str]:
    """The COPY and ADD lines of *stage* that take from the build stage anything but wheels straight under its /dist.

    /dist itself is the whole build output (the wheel and the sdist), and so are ``/dist/.`` and ``/dist/*``. Only a
    name ending ``.whl`` there is the wheel alone. The build stage holds the whole context, .git and all."""
    bad = []
    for line in re.findall(r"(?im)^[ \t]*(?:COPY|ADD)[ \t].*$", stage.replace("\\\n", " ")):
        words = line.split()[1:]
        if "--from=build" not in words:
            continue
        sources = [w for w in words if not w.startswith("--")][:-1]  # the last operand is where they go
        if not sources or not all(re.fullmatch(r"/dist/[^/\[\]\s\"]*\.whl", s) for s in sources):
            bad.append(line.strip())
    return bad


@pytest.mark.parametrize(
    "line",
    [
        "COPY --from=build /src /app",
        "COPY --from=build . .",
        "copy --chown=1:1 --from=build /dist /src /app/",
        "COPY --from=build /dist/../src /app",
        "COPY --from=build /dist/. /app/",  # the directory itself, by another name
        "COPY --from=build /dist/* /app/",  # everything in it: the sdist too
        "COPY --from=build /dist/*.whl /dist/*.tar.gz /app/",
        "COPY --from=build /dist/.. /app",
        "COPY --from=build \\\n  /src /app",
        'COPY --from=build ["/src", "/app"]',
        "ADD --from=build / /app",
    ],
)
def test_a_copy_of_the_build_stage_s_tree_is_seen(line: str) -> None:
    assert _copies_more_than_the_wheel(line)


def test_a_copy_of_the_wheel_alone_passes() -> None:
    assert not _copies_more_than_the_wheel("COPY --from=build /dist/*.whl /tmp/")
    assert not _copies_more_than_the_wheel("COPY --from=build /dist/argus_mask-0.7.0-py3-none-any.whl /tmp/")


def test_a_copy_of_the_whole_dist_directory_is_flagged() -> None:
    assert _copies_more_than_the_wheel("COPY --from=build /dist /dist")


def _copies_context(stage: str) -> bool:
    """Whether *stage* runs a literal ``COPY . .`` instruction (not a comment, ``COPY . ./sub``, or ``COPY . ./.``)."""
    return bool(re.search(r"(?im)^[ \t]*COPY[ \t]+\.[ \t]+\.[ \t]*$", stage))


def test_context_copy_check_matches_only_the_instruction() -> None:
    assert _copies_context("WORKDIR /src\nCOPY . .\n")
    assert _copies_context("  copy\t.\t.\n")
    assert not _copies_context("# COPY . .\n")
    assert not _copies_context("COPY . ./subdir\n")
    assert not _copies_context("COPY . ./.\n")


def test_the_runtime_image_carries_no_source_tree_or_git_history() -> None:
    """hatch-vcs needs .git to build, so it is in the context: only the build stage may copy the context in."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    stages = _stages(dockerfile)
    # every FROM is a stage: one written in a way the split missed would leave a stage unchecked
    assert len(stages) == len(re.findall(r"(?im)^\s*FROM\s", dockerfile)) >= 2
    *_, runtime = stages
    assert not _copies_more_than_the_wheel(runtime), _copies_more_than_the_wheel(runtime)
    # COPY and ADD (any case) bring files in; so does a bind mount. In the runtime stage, only from the build stage.
    copies = re.findall(r"(?im)^\s*(?:COPY|ADD)\s.*$", runtime)
    assert copies and all("--from=" in line for line in copies), copies
    # A COPY --from names the build stage exactly, or an image pinned by digest (uv's): never another stage of
    # the context, such as one named build-context or builder.
    sources = [re.search(r"--from=(\S+)", line).group(1) for line in copies]
    assert all(f == "build" or "@sha256:" in f for f in sources), sources
    # Every bind mount is the build stage's /dist, read by its options, not a substring: the wheel, and only it.
    binds = _bind_mounts(runtime)
    assert binds and all(b.get("from") == "build" and b.get("source") == "/dist" for b in binds), binds
    build = [st for st in stages if _BUILD_STAGE.match(st)]
    assert len(build) == 1 and build[0] is not runtime, "no single stage named build"
    assert _copies_context(build[0])


def test_every_image_the_release_builds_from_is_pinned_by_digest() -> None:
    """A tag moves: the base and the uv binary copied into the published image are what the digest says, and change
    only by a commit (dependabot proposes one)."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    stages = _from_stages(dockerfile)
    images = _from_images(dockerfile) + re.findall(r"(?i)--from=(\S+)", dockerfile)
    outside = [i for i in images if i not in stages]
    assert outside and all(re.search(r":[^/@]+@sha256:[0-9a-f]{64}$", i) for i in outside), outside


def test_from_platform_is_not_taken_as_the_image() -> None:
    digest = "a" * 64
    dockerfile = (
        f"FROM --platform=linux/amd64 python:3.13-slim@sha256:{digest} AS build\n"
        f"FROM --platform=$BUILDPLATFORM python:3.13-slim@sha256:{digest}\n"
    )
    assert _from_stages(dockerfile) == {"build"}
    assert _from_images(dockerfile) == [
        f"python:3.13-slim@sha256:{digest}",
        f"python:3.13-slim@sha256:{digest}",
    ]
    ecosystems = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))["updates"]
    assert any(u["package-ecosystem"] == "docker" and u["directory"] == "/" for u in ecosystems)


def _requirements(text: str | None = None) -> dict[str, str]:
    if text is None:
        text = (ROOT / "demo" / "requirements.txt").read_text(encoding="utf-8")
    pins: dict[str, str] = {}
    for block in re.split(r"\n(?=\S)", text):
        if block.startswith("#") or not block.strip():
            continue
        match = re.match(r"([A-Za-z0-9_.-]+)==(\S+)", block)
        assert match, f"unparseable requirement block (expected name==version): {block!r}"
        name, version = match.groups()
        assert "--hash=sha256:" in block, f"{name} has no hash"
        pins[name.lower()] = version
    return pins


@pytest.mark.parametrize("bad", ["-r other.txt\n", "pkg>=1.0\n", "pkg[extra]==1.0 --hash=sha256:00\n"])
def test_requirements_parser_fails_cleanly_on_unpinned_or_option_block(bad: str) -> None:
    with pytest.raises(AssertionError, match="unparseable requirement block"):
        _requirements(bad)


def test_the_demo_deploy_installs_only_hashed_pins() -> None:
    """The deploy job holds OPSEC_DENYLIST: nothing it installs may be whatever a range resolves to on the day."""
    installer = re.compile(
        r"\b(?:pip3?|uv|uvx|pipx|poetry|pdm|pipenv|conda|mamba|npm|npx|yarn|pnpm|apt(?:-get)?|easy_install"
        r"|ensurepip|gem|cargo|brew)\b"
        r"|setup\.py\s+(?:install|develop)"
        r"|\bgo\s+install\b"
    )
    installs = [s["run"] for s in _steps("pages.yml", "deploy") if installer.search(str(s.get("run", "")))]
    assert installs == ["python3 -m pip install --require-hashes --no-deps -r demo/requirements.txt"]
    for spelling in (
        "pip3 install x",
        "uv pip install x",
        "python3 -m pip3 install x",
        "uv sync",
        "npx x",
        "uvx x",
        "pipenv install x",
        "python3 -m ensurepip",
        "gem install x",
        "cargo install x",
        "go install x",
        "brew install x",
    ):
        assert installer.search(spelling), spelling
    pins = _requirements()
    assert {"markdown-it-py", "argus-cortex"} <= set(pins)
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    cortex = [p["version"] for p in lock["package"] if p["name"] == "argus-cortex"]
    assert len(cortex) == 1, f"uv.lock holds argus-cortex {cortex}: the demo pins one, so which is ambiguous"
    assert pins["argus-cortex"] == cortex[0], "demo/requirements.txt is behind uv.lock's argus-cortex: regenerate it"


def _wait_for_ci(tmp_path: Path, replies: list[str]) -> subprocess.CompletedProcess:
    """Run pages.yml's CI wait with gh answering ``replies`` in turn, and sleep a no-op."""
    step = next(s for s in _steps("pages.yml", "deploy") if s.get("name") == "The commit passed CI")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for n, reply in enumerate(replies):
        (tmp_path / f"reply{n}").write_text(reply, encoding="utf-8")
    (bin_ / "gh").write_text(
        f"#!/bin/sh\nn=$(cat {tmp_path}/count 2>/dev/null || echo 0)\necho $((n + 1)) > {tmp_path}/count\n"
        f"cat {tmp_path}/reply$n 2>/dev/null || cat {tmp_path}/reply{len(replies) - 1}\n",
        encoding="utf-8",
    )
    (bin_ / "sleep").write_text("#!/bin/sh\n", encoding="utf-8")
    for tool in ("gh", "sleep"):
        (bin_ / tool).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "SHA": "abc", "GITHUB_REPOSITORY": "o/r"}
    env["GITHUB_REF_NAME"] = "v1.0.0"
    return subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False)


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq, as the runner has")
def test_a_tag_waits_for_ci_that_is_not_queued_yet(tmp_path: Path) -> None:
    """A tag pushed right after its commit finds no CI run at first: that is a wait, not a failure."""
    done = '[{"status": "completed", "conclusion": "success"}]'
    result = _wait_for_ci(tmp_path, ["[]", "[]", '[{"status": "queued", "conclusion": null}]', done])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CI passed on abc" in result.stdout


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq, as the runner has")
def test_a_tag_whose_ci_failed_or_never_ran_is_not_deployed(tmp_path: Path) -> None:
    (tmp_path / "failed").mkdir()
    failed = _wait_for_ci(tmp_path / "failed", ['[{"status": "completed", "conclusion": "failure"}]'])
    assert failed.returncode == 1 and (tmp_path / "failed" / "count").read_text().strip() == "1"  # no point waiting
    (tmp_path / "never").mkdir()
    never = _wait_for_ci(tmp_path / "never", ["[]"])
    assert never.returncode == 1 and "has no CI run that passed" in never.stdout + never.stderr
    assert (tmp_path / "never" / "count").read_text().strip() == "30"  # it waited the whole loop
