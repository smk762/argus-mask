"""The release and deploy workflows' gates, held by their shape: CI cannot run a tag push or a production deploy."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml
from packaging.specifiers import SpecifierSet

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


def _compose_host_ip(published: object) -> str:
    """The host IP a compose ``ports`` entry binds. Short form ``host_ip:host_port:container_port`` keeps the IP
    in front of the last two segments; ``host_port:container_port`` and a bare port bind every interface."""
    if isinstance(published, dict):
        raw = re.sub(r"\$\{\w+:?-([^{}]*)\}", r"\1", str(published.get("host_ip") or "0.0.0.0"))
        if "$" in raw:
            raise ValueError(f"{published!r}: a variable with no default could bind anything")
        return raw or "0.0.0.0"
    # Each variable by its default, wherever it stands: ``${VAR:-127.0.0.1:8112}:8112``, ``${VAR:-127.0.0.1}:8112:8112``.
    raw = re.sub(r"\$\{\w+:?-([^{}]*)\}", r"\1", str(published))
    if "$" in raw:
        raise ValueError(f"{published!r}: a variable with no default could bind anything")
    parts = raw.split(":")
    if len(parts) >= 3:
        return ":".join(parts[:-2])
    return "0.0.0.0"


def test_compose_says_what_guards_the_a2f_port() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    a2f = compose["services"]["a2f"]
    ports = a2f["ports"]
    assert ports, "a2f publishes no port"
    for published in ports:
        host = _compose_host_ip(published)
        assert host != "0.0.0.0", published
        assert host == "127.0.0.1", published
    env = a2f["environment"]
    assert "A2F_TOKEN" in env, env


def test_short_form_compose_ports_keep_the_host_ip() -> None:
    assert _compose_host_ip("127.0.0.1:8011:8011") == "127.0.0.1"
    assert _compose_host_ip("8011:8011") == "0.0.0.0"
    assert _compose_host_ip("8011") == "0.0.0.0"
    assert _compose_host_ip({"host_ip": "127.0.0.1", "published": 8011, "target": 8011}) == "127.0.0.1"
    assert _compose_host_ip({"host_ip": "${BIND:-127.0.0.1}", "published": 8011, "target": 8011}) == "127.0.0.1"
    with pytest.raises(ValueError, match="no default"):
        _compose_host_ip({"host_ip": "${BIND}", "published": 8011, "target": 8011})
    assert _compose_host_ip("${A2F_PUBLISH:-127.0.0.1:8112}:8112") == "127.0.0.1"
    assert _compose_host_ip("${BIND:-127.0.0.1}:8112:8112") == "127.0.0.1"
    assert _compose_host_ip("127.0.0.1:${PORT:-8112}:8112") == "127.0.0.1"
    assert _compose_host_ip("${BIND:-[::1]}:8112:8112") == "[::1]"
    assert _compose_host_ip("${PORT:-8112}:8112") == "0.0.0.0"
    for unset in ("${BIND}:8112:8112", "$BIND:8112:8112"):
        with pytest.raises(ValueError, match="no default"):
            _compose_host_ip(unset)


def _workflows() -> list[Path]:
    """Every workflow file. Actions reads ``.yml`` and ``.yaml``; a scan of one suffix misses the other."""
    return sorted(p for p in WORKFLOWS.iterdir() if p.is_file() and p.suffix in {".yml", ".yaml"})


def _limited(grant: object) -> bool:
    """Whether a ``permissions`` value names its scopes (a mapping, which may grant a write a job needs, like the
    release's ``id-token``) or is ``read-all``. ``write-all`` and any other string grant everything: not limited."""
    return grant == "read-all" or isinstance(grant, dict)


def _token_is_limited(flow: dict) -> bool:
    """The workflow's token is scoped, at the top or in every job. A workflow with no jobs is not a pass."""
    jobs = list((flow.get("jobs") or {}).values())
    if not jobs:
        return False
    if "permissions" in flow and not _limited(flow["permissions"]):
        return False
    top = flow.get("permissions")
    return all(isinstance(j, dict) and _limited(j.get("permissions", top)) for j in jobs)


def test_a_yaml_workflow_without_permissions_is_caught() -> None:
    """The check is the permissions key, on either suffix. A workflow that sets none is not skipped."""
    assert not _token_is_limited({"jobs": {"build": {"runs-on": "ubuntu-latest"}}})
    assert _token_is_limited({"permissions": {"contents": "read"}, "jobs": {"build": {}}})


@pytest.mark.parametrize(
    "flow",
    [
        {"permissions": "write-all", "jobs": {"b": {}}},
        {"permissions": None, "jobs": {"b": {}}},
        {"permissions": {"contents": "read"}, "jobs": {"b": {"permissions": "write-all"}}},
        {"permissions": {"contents": "read"}, "jobs": {"b": {"permissions": None}}},
        {"permissions": {"contents": "read"}, "jobs": {}},
        {"jobs": {"b": {"permissions": "write-all"}}},
        {"jobs": {"b": {"permissions": {"contents": "read"}}, "c": {}}},
        {"jobs": {}},
        {},
    ],
)
def test_a_workflow_granting_everything_or_running_nothing_is_not_limited(flow: dict) -> None:
    assert not _token_is_limited(flow)


def test_a_python_versions_expression_is_skipped_not_parsed() -> None:
    node = {"jobs": {"t": {"with": {"python-versions": "${{ fromJSON(needs.x.outputs.versions) }}"}}}}
    assert _python_versions(node) == []
    assert _python_versions({"with": {"python-versions": '["3.12", "3.13"]'}}) == ["3.12", "3.13"]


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
    release = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
    assert release["permissions"] == {"contents": "read"}
    assert "id-token" not in release["permissions"]
    for job in ("publish-testpypi", "publish-pypi"):
        assert release["jobs"][job]["permissions"]["id-token"] == "write"
    for job, body in release["jobs"].items():
        if job not in {"publish-testpypi", "publish-pypi"}:
            perms = body.get("permissions")
            assert perms is None or (isinstance(perms, dict) and "id-token" not in perms), (job, perms)


def _requires_python() -> SpecifierSet:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return SpecifierSet(project["requires-python"])


def _python_versions(node: object) -> list[str]:
    """Every ``python-version`` (scalar or matrix list) and ``python-versions`` (JSON list string) value, less the
    expressions (``${{ matrix.python-version }}``), whose values are checked where they are defined."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "python-version":
                found += [str(v) for v in value] if isinstance(value, list) else [str(value)]
            elif key == "python-versions":
                if isinstance(value, str) and "${{" in value:
                    continue  # an expression (``fromJSON(...)``): not JSON, and checked where it is defined
                found += [str(v) for v in (json.loads(value) if isinstance(value, str) else value)]
            else:
                found += _python_versions(value)
    elif isinstance(node, list):
        for item in node:
            found += _python_versions(item)
    return [v for v in found if "${{" not in v]


@pytest.mark.parametrize("workflow", _workflows(), ids=lambda p: p.name)
def test_a_workflow_tests_only_pythons_the_package_supports(workflow: Path) -> None:
    """A package with a 3.12 floor once inherited a hard-coded 3.11 release matrix and failed its first release."""
    spec = _requires_python()
    bad = [v for v in _python_versions(yaml.safe_load(workflow.read_text(encoding="utf-8"))) if not spec.contains(v)]
    assert not bad, f"{workflow.name} uses Python {bad}, outside requires-python {spec}: use versions it allows"


def test_ci_and_release_test_the_minimum_python() -> None:
    """argus-ci's default matrix is 3.11 + 3.12, so ci.yml passes its own; release must match it."""
    minimum = str(_requires_python()).removeprefix(">=")
    for name in ("ci.yml", "release.yml"):
        versions = _python_versions(yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8")))
        assert minimum in versions, f"{name} does not test Python {minimum}: {versions}"


def test_bombadil_nightly_uploads_trace_artifact_always() -> None:
    """The nightly walk's trace is its artifact on passing runs as well as failing ones."""
    flow = yaml.safe_load((WORKFLOWS / "bombadil-nightly.yml").read_text(encoding="utf-8"))
    uploads = [
        step
        for step in flow["jobs"]["bombadil"]["steps"]
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert len(uploads) == 1
    assert uploads[0].get("if") == "${{ always() }}"
    assert uploads[0]["with"]["retention-days"] == 14
