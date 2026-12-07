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
    pushes = [i for i, s in enumerate(steps) if "docker push" in str(s.get("run", ""))]
    assert pushes and all(builds[0] < check < i for i in pushes)
    assert all("if" not in steps[i] for i in pushes)  # a failed check stops the job: no always() past it


def _stages(dockerfile: str) -> list[str]:
    return re.split(r"(?m)^FROM ", dockerfile)[1:]


def test_the_runtime_image_carries_no_source_tree_or_git_history() -> None:
    """hatch-vcs needs .git to build, so it is in the context: only the build stage may copy the context in."""
    stages = _stages((ROOT / "Dockerfile").read_text(encoding="utf-8"))
    assert len(stages) >= 2
    *_, runtime = stages
    copies = re.findall(r"(?m)^COPY .*$", runtime)
    assert copies and all("--from=" in line for line in copies), copies
    assert "from=build" in runtime and "/dist" in runtime  # the wheel, and only the wheel, crosses over
    assert "COPY . ." in stages[0]


def _requirements() -> dict[str, str]:
    text = (ROOT / "demo" / "requirements.txt").read_text(encoding="utf-8")
    pins: dict[str, str] = {}
    for block in re.split(r"\n(?=\S)", text):
        if block.startswith("#") or not block.strip():
            continue
        name, version = re.match(r"([A-Za-z0-9_.-]+)==(\S+)", block).groups()
        assert "--hash=sha256:" in block, f"{name} has no hash"
        pins[name.lower()] = version
    return pins


def test_the_demo_deploy_installs_only_hashed_pins() -> None:
    """The deploy job holds OPSEC_DENYLIST: nothing it installs may be whatever a range resolves to on the day."""
    installs = [s["run"] for s in _steps("pages.yml", "deploy") if "pip install" in str(s.get("run", ""))]
    assert installs == ["python3 -m pip install --require-hashes --no-deps -r demo/requirements.txt"]
    pins = _requirements()
    assert {"markdown-it-py", "argus-cortex"} <= set(pins)
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    cortex = next(p["version"] for p in lock["package"] if p["name"] == "argus-cortex")
    assert pins["argus-cortex"] == cortex, "demo/requirements.txt is behind uv.lock's argus-cortex: regenerate it"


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
