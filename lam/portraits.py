"""A batch of source portraits for LAM heads, from argus-darkroom: FLUX.1 schnell, no LoRA, one per seed (#151).

    python lam/portraits.py --subject "a woman in her thirties, short dark hair with a fringe over the forehead, \
        green eyes, wearing a charcoal crew-neck top" --seeds 501-508 --out work/portraits

Writes ``<out>/<seed>.png`` and ``<out>/<seed>.generation.json`` (darkroom's record: the face's provenance). A
seed darkroom did not pass, or a record that names a LoRA, writes nothing: such a face would not be `synthetic`.
The prompt around the subject is the recipe in docs/synthetic-faces.md § For a LAM head.

Uses :mod:`argus_mask.portraits` (the same templates and checks the guided editor's source step uses, #167).
Standard library + the installed package only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import itertools
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from argus_mask.portraits import (
    CHARACTER,
    CHECKPOINT,
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    SEMIREAL,
    STYLISED,
    TEMPLATE,
    TEMPLATES,
    generate_body,
    image_sha256,
    prompt_for,
    refusal,
    seeds,
)
from argus_mask.web import open_http

# Re-exported so tests/test_lam.py and callers that import lam/portraits keep the same names.
__all__ = [
    "CHARACTER",
    "CHECKPOINT",
    "DEFAULT_HEIGHT",
    "DEFAULT_WIDTH",
    "SEMIREAL",
    "STYLISED",
    "TEMPLATE",
    "TEMPLATES",
]


# The whole generate stream, not one read: urlopen's timeout bounds each socket read only, so a darkroom that keeps
# trickling progress or keepalives could otherwise hold a seed for ever.
STREAM_BUDGET_S = 1800.0


def last_event(reply, deadline: float | None = None) -> dict:
    """The last JSON event of darkroom's stream: the one that carries the record. An event's ``data:`` lines are
    joined, as server-sent events say, and it ends at a blank line. A bare ``data:`` (a keepalive or terminator)
    carries nothing, so it never stands in for the event before it; nor does one that is not a JSON object (a
    ``[DONE]`` sentinel, or an event cut short), nor one with a line that is not UTF-8. Past *deadline*
    (``time.monotonic()``), the stream is given up with TimeoutError; a stream that stalls outright is the socket's
    read timeout's to end."""
    last: dict = {}
    data: list[str] = []
    broken = False
    def _flush() -> None:
        nonlocal last, data, broken
        if not broken and (payload := "\n".join(data).strip()):
            with contextlib.suppress(ValueError):
                event = json.loads(payload)
                if isinstance(event, dict):
                    last = event
        data, broken = [], False

    for raw in reply:
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("the stream ran past its time budget")
        try:
            line = raw.decode().rstrip("\r\n")
        except UnicodeDecodeError:
            broken = True  # the event this line is part of is broken: skipped, not fatal
            continue
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line:
            _flush()
    _flush()
    return last


class DarkroomError(RuntimeError):
    """Darkroom's stream ended without a record: the generation failed, was refused, or was cut short."""


def darkroom_base(url: str) -> str:
    """Darkroom's base URL, http(s) only: urllib also reads ``file://``, which is never a darkroom."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):  # urlsplit lowercases the scheme
        raise argparse.ArgumentTypeError(f"{url!r}: give darkroom's http(s) address, e.g. http://localhost:8106")
    return url.rstrip("/")


def generate(darkroom: str, prompt: str, seed: int, width: int, height: int, policy: str) -> dict:
    body = generate_body(prompt, seed, width=width, height=height, policy=policy, checkpoint=CHECKPOINT)
    url, data = f"{darkroom_base(darkroom)}/generate/stream", json.dumps(body).encode()
    try:
        with open_http(url, data=data, headers={"Content-Type": "application/json"}, timeout=900) as reply:
            event = last_event(reply, deadline=time.monotonic() + STREAM_BUDGET_S)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise DarkroomError(f"darkroom's stream failed for seed {seed} ({exc}): is darkroom up at {darkroom}?") from exc
    record = event.get("record")
    if not isinstance(record, dict) or not record:
        why = event.get("detail") or event.get("error") or event.get("status") or "the stream was cut short"
        raise DarkroomError(f"darkroom's stream ended without a record ({why}): see darkroom's log for seed {seed}")
    return record


def save(darkroom: str, seed: int, record: dict, out: Path) -> Path:
    """Fetch the record's image and write ``<seed>.png`` and ``<seed>.generation.json``, or raise DarkroomError and
    write nothing. The sidecar is committed before the PNG, each under a temporary name first, so a download or a
    write cut short never leaves an image without its record, or a half file of either."""
    record_id = record.get("id")
    if not isinstance(record_id, str) or not record_id:
        raise DarkroomError(f"darkroom's record for seed {seed} has no id: see darkroom's log")
    want = image_sha256(record)
    if want is None:
        raise DarkroomError(f"darkroom's record for seed {seed} has no image sha256: see darkroom's log")
    try:
        sidecar = json.dumps(record, indent=2) + "\n"
    except (TypeError, ValueError) as exc:
        raise DarkroomError(f"darkroom's record for seed {seed} cannot be written ({exc}): see darkroom's log") from exc
    image = f"{darkroom_base(darkroom)}/image/{urllib.parse.quote(record_id, safe='')}"
    png, partial = out / f"{seed}.png", out / f".{seed}.png.part"
    side, side_part = out / f"{seed}.generation.json", out / f".{seed}.generation.json.part"
    try:
        with open_http(image, timeout=120) as reply:
            data = reply.read()
        # A body with no Content-Length that is cut short reads as complete: only the record's sha256 says it is.
        if hashlib.sha256(data).hexdigest() != want:
            raise DarkroomError(
                f"{image} is not the image darkroom recorded ({len(data)} bytes, sha256 does not match): cut short or "
                f"changed. Re-run with --seeds {seed}"
            )
        partial.write_bytes(data)
        side_part.write_text(sidecar, encoding="utf-8")
        os.replace(side_part, side)
        os.replace(partial, png)
    except (urllib.error.URLError, http.client.HTTPException, OSError, DarkroomError) as exc:
        partial.unlink(missing_ok=True)
        side_part.unlink(missing_ok=True)
        if not png.exists():
            side.unlink(missing_ok=True)
        if isinstance(exc, DarkroomError):
            raise
        raise DarkroomError(f"could not fetch {image} ({exc}): is darkroom up? Re-run with --seeds {seed}") from exc
    return png


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--subject", required=True, help="who: age (18 or over), hair, eyes, clothes; no names")
    ap.add_argument("--seeds", type=seeds, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--darkroom", type=darkroom_base, default="http://localhost:8106")
    ap.add_argument("--policy", default="default")
    ap.add_argument("--width", type=int, default=DEFAULT_WIDTH)
    ap.add_argument("--height", type=int, default=DEFAULT_HEIGHT)
    ap.add_argument("--style", choices=sorted(TEMPLATES), default="photo")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    prompt = prompt_for(a.subject, a.style)
    for seed in a.seeds:
        try:
            record = generate(a.darkroom, prompt, seed, a.width, a.height, a.policy)
            if why := refusal(record):
                print(f"{seed}: skipped: {why}", file=sys.stderr)
                continue
            png = save(a.darkroom, seed, record, a.out)
        except DarkroomError as exc:
            print(f"{seed}: skipped: {exc}", file=sys.stderr)
            continue
        print(f"{seed}: {png}")


if __name__ == "__main__":
    main()
