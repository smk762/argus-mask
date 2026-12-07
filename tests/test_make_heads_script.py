"""lam/: make_heads.sh clears directories named after its arguments, and the image checks every model it fetches."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "lam" / "make_heads.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@pytest.mark.parametrize("pair", ["=portrait.png", "../x=portrait.png", "a/b=portrait.png", "..=p.png", "noequals"])
def test_a_name_that_is_not_one_plain_word_is_refused_before_anything_runs(tmp_path: Path, pair: str) -> None:
    heads, work, bin_ = tmp_path / "heads", tmp_path / "work", tmp_path / "bin"
    for directory in (heads / "kept", work, bin_):
        directory.mkdir(parents=True)
    (heads / "kept" / "head.zip").write_bytes(b"a head made before")
    ran = tmp_path / "docker-ran"
    docker = bin_ / "docker"
    docker.write_text(f"#!/usr/bin/env bash\ntouch {ran}\n")
    docker.chmod(0o755)
    flame = tmp_path / "flame.pkl"
    flame.write_bytes(b"x")
    env = {
        **os.environ,
        "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}",
        "HEADS": str(heads),
        "WORK": str(work),
        "FLAME_OPEN": str(flame),
        "LAM_DIR": str(tmp_path / "lam"),
    }
    done = subprocess.run(["bash", str(SCRIPT), pair], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "letters, digits, _ and - only" in done.stdout
    assert (heads / "kept" / "head.zip").read_bytes() == b"a head made before"
    assert not ran.exists()


def test_every_model_file_the_lam_image_downloads_is_held_to_a_hash() -> None:
    """birefnet.py runs under trust_remote_code: like the weights, every downloaded file is checked, none passed by."""
    import re

    fetch = (SCRIPT.parent / "Dockerfile").read_text(encoding="utf-8").split("RUN python - <<'PY'", 1)[1]
    fetch = fetch.split("\nPY\n", 1)[0]
    names = re.findall(r'\("([\w./-]+)", "([0-9a-f]{64})"\)', fetch)
    assert {n for n, _ in names} == {"birefnet.py", "BiRefNet_config.py", "config.json"}
    assert fetch.count('"4a4eb3a5469b75f0cccaec6772c22fc30e6c12ed429c2c0ba71b43e3d8d97182"') == 1  # the weights
    assert "None" not in fetch and "if got != sha:" in fetch
