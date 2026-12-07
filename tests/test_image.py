"""The image runs unprivileged."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def test_the_image_ends_on_a_non_root_user() -> None:
    text = (ROOT / "Dockerfile").read_text()
    users = re.findall(r"^USER\s+(\S+)", text, flags=re.MULTILINE)
    assert users, "the Dockerfile sets no USER, so the image runs as root"
    assert users[-1].split(":")[0] not in ("root", "0"), f"the image ends on USER {users[-1]}"
    assert users[-1] == "mask"
    assert re.search(r"useradd --uid 1000 --gid mask ", text)
    # USER comes after the install, so pip's writes to the system site-packages still run as root.
    assert text.index("uv pip install --system") < text.index("USER mask")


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
