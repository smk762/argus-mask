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
    # Before the tip check, only the plan, which decides whether to deploy and deploys nothing: a step placed
    # earlier would run before the staleness check.
    assert [s.get("id") for s in steps[:tip]] == ["plan"], steps[:tip]
    assert steps[0]["with"]["step"] == "check", steps[0]  # pages-deploy's check step: it plans, it never deploys
    assert steps[tip]["if"] == "steps.plan.outputs.go == 'true' && github.event_name == 'workflow_run'"
    assert steps[tip]["env"]["SHA"] == "${{ github.event.workflow_run.head_sha }}"
    assert 'repos/$GITHUB_REPOSITORY/commits/dev" --jq .sha' in steps[tip]["run"]
    gate = "steps.plan.outputs.go == 'true' && steps.tip.outputs.stale != 'true'"
    later = steps[tip + 1 :]
    # The one step not behind the gate is the CI wait, which never runs on a workflow_run (the only trigger the tip
    # check runs on) and deploys nothing. Anything else, whatever its name, is behind the gate.
    ungated = [s for s in later if s.get("if") != gate]
    assert ungated == [next(s for s in steps if s.get("name") == "The commit passed CI")], ungated
    assert ungated[0]["if"] == "steps.plan.outputs.go == 'true' && github.event_name != 'workflow_run'"
    assert "uses" not in ungated[0] and not any(w in ungated[0]["run"] for w in ("wrangler", "build.py", "pages"))
    assert len(later) - len(ungated) >= 5, "a step deploys a stale commit"


def _tip(tmp_path: Path, tip: str, sha: str) -> dict[str, str]:
    """Run pages.yml's tip check, with gh answering that dev's tip is *tip*; return the step's outputs."""
    step = next(s for s in _steps("pages.yml", "deploy") if s.get("id") == "tip")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "gh").write_text(f"#!/bin/sh\necho {tip}\n", encoding="utf-8")
    (bin_ / "gh").chmod(0o755)
    out = tmp_path / "output"
    out.touch()
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "SHA": sha, "GITHUB_REPOSITORY": "o/r"}
    env["GITHUB_OUTPUT"] = str(out)
    subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=True)
    return dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines() if "=" in line)


def test_the_tip_check_marks_stale_only_a_commit_dev_has_moved_past(tmp_path: Path) -> None:
    """The script itself, not its text: an older commit is stale, the commit at the tip is not."""
    (tmp_path / "old").mkdir()
    (tmp_path / "current").mkdir()
    assert _tip(tmp_path / "old", tip="new", sha="old") == {"stale": "true"}
    assert _tip(tmp_path / "current", tip="abc", sha="abc") == {}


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


def test_compose_says_what_guards_the_a2f_port() -> None:
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "takes a stream only with A2F_TOKEN" in compose and "never 0.0.0.0" in compose


def _workflows() -> list[Path]:
    """Every workflow file. Actions reads ``.yml`` and ``.yaml``; a scan of one suffix misses the other."""
    return sorted(p for p in WORKFLOWS.iterdir() if p.is_file() and p.suffix in {".yml", ".yaml"})


def _token_is_limited(flow: dict) -> bool:
    jobs = (flow.get("jobs") or {}).values()
    return "permissions" in flow or all("permissions" in j for j in jobs)


def test_a_yaml_workflow_without_permissions_is_caught() -> None:
    """The check is the permissions key, on either suffix. A workflow that sets none is not skipped."""
    assert not _token_is_limited({"jobs": {"build": {"runs-on": "ubuntu-latest"}}})
    assert _token_is_limited({"permissions": {"contents": "read"}, "jobs": {"build": {}}})


def test_every_workflow_sets_its_token_s_permissions() -> None:
    """A workflow without ``permissions`` gets the repository's default token, which may write: each says what it
    needs, and the CI and suite checks need only to read."""
    files = _workflows()
    assert files
    assert {p.name for p in files} == {p.name for p in WORKFLOWS.iterdir() if p.suffix in {".yml", ".yaml"}}
    for path in files:
        flow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert _token_is_limited(flow), f"{path.name} sets no permissions"
    for name in ("ci.yml", "suite.yml"):
        flow = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
        assert flow["permissions"] == {"contents": "read"}, name
        assert all("permissions" not in j for j in flow["jobs"].values()), f"a job in {name} widens the token"
