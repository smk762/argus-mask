"""The release and deploy workflows' gates, held by their shape: CI cannot run a tag push or a production deploy."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _steps(workflow: str, job: str) -> list[dict]:
    return yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"][job]["steps"]


def test_only_the_newest_final_release_moves_latest() -> None:
    """A pre-release, or a fix tagged on an older line after a newer release, must not move the image's `latest`."""
    meta = next(s for s in _steps("release.yml", "publish-image") if s.get("id") == "meta")["with"]
    tags = [t.strip() for t in meta["tags"].splitlines() if t.strip()]
    assert meta["flavor"] == "latest=false"  # metadata-action's own latest would move for any final tag
    assert "type=raw,value=latest" not in tags
    assert "type=raw,value=latest,enable=${{ needs.release-tag.outputs.latest == 'true' }}" in tags
    tag = next(s for s in _steps("release.yml", "release-tag") if s.get("id") == "tag")["run"]
    assert 'if [ "$GITHUB_REF_NAME" = "$newest" ]; then latest=true' in tag


def test_a_tag_or_dispatch_deploys_only_a_commit_ci_passed_on() -> None:
    """Production is a v* tag, which can name any commit: the deploy checks that commit's CI before building."""
    steps = _steps("pages.yml", "deploy")
    gate = next(i for i, s in enumerate(steps) if s.get("name") == "The commit passed CI")
    build = next(i for i, s in enumerate(steps) if "demo/build.py" in str(s.get("run", "")))
    assert gate < build
    assert steps[gate]["if"] == "steps.plan.outputs.go == 'true' && github.event_name != 'workflow_run'"
    assert "actions/workflows/ci.yml/runs?head_sha=$SHA" in steps[gate]["run"]
    assert 'any(.[]; .conclusion == "success")' in steps[gate]["run"]


def test_staging_deploys_only_the_commit_at_dev_s_tip() -> None:
    """CI runs on dev finish out of order: an older commit's run finishing late must not put staging back to it."""
    steps = _steps("pages.yml", "deploy")
    tip = next(i for i, s in enumerate(steps) if s.get("id") == "tip")
    assert steps[tip]["if"] == "steps.plan.outputs.go == 'true' && github.event_name == 'workflow_run'"
    assert steps[tip]["env"]["SHA"] == "${{ github.event.workflow_run.head_sha }}"
    assert 'repos/$GITHUB_REPOSITORY/commits/dev" --jq .sha' in steps[tip]["run"]
    assert (
        'if [ "$tip" != "$SHA" ]' in steps[tip]["run"] and 'echo "stale=true" >> "$GITHUB_OUTPUT"' in steps[tip]["run"]
    )
    later = [s for s in steps[tip + 1 :] if s.get("name") != "The commit passed CI"]
    gate = "steps.plan.outputs.go == 'true' && steps.tip.outputs.stale != 'true'"
    assert later and all(s.get("if") == gate for s in later), "a step deploys a stale commit"


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(("sha", "stale"), [("aaa", False), ("bbb", True)])
def test_the_tip_step_marks_stale_only_a_commit_that_is_not_dev_s_tip(tmp_path: Path, sha: str, stale: bool) -> None:
    """The tip step's script itself, run with a stand-in gh that names dev's tip: only an older commit is stale."""
    run = next(s for s in _steps("pages.yml", "deploy") if s.get("id") == "tip")["run"]
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    gh = bin_ / "gh"
    gh.write_text("#!/bin/sh\necho aaa\n", encoding="utf-8")
    gh.chmod(0o755)
    output = tmp_path / "out"
    output.touch()
    env = {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "SHA": sha, "GITHUB_OUTPUT": str(output)}
    env["GITHUB_REPOSITORY"] = "o/r"
    subprocess.run(["bash", "-e", "-c", run], env=env, check=True, capture_output=True)
    assert ("stale=true" in output.read_text(encoding="utf-8").splitlines()) is stale


def test_compose_warns_that_the_a2f_port_has_no_auth() -> None:
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "The a2f server has no auth" in compose and "never 0.0.0.0" in compose


def test_every_workflow_sets_its_token_s_permissions() -> None:
    """A workflow without ``permissions`` gets the repository's default token, which may write: each says what it
    needs, and the CI and suite checks need only to read."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        flow = yaml.safe_load(path.read_text(encoding="utf-8"))
        jobs = flow["jobs"].values()
        assert "permissions" in flow or all("permissions" in j for j in jobs), f"{path.name} sets no permissions"
    for name in ("ci.yml", "suite.yml"):
        flow = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
        assert flow["permissions"] == {"contents": "read"}, name
        assert all("permissions" not in j for j in flow["jobs"].values()), f"a job in {name} widens the token"
