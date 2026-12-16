#!/usr/bin/env bash
# The demo site (demo/out), with its mesh clip first, that spec.ts is run against: demo/build.py in a venv of its
# own, with its hashed pins.
# CI's checkout is shallow, and the build needs the history: the docs' version and the clips' drift check read it.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
if [ "$(git -C "$root" rev-parse --is-shallow-repository)" = true ]; then
  git -C "$root" fetch --quiet --unshallow --tags origin
fi
python3 -m venv "$here/.venv"
"$here/.venv/bin/python" -m pip install --quiet --require-hashes --no-deps -r "$root/demo/requirements.txt"
"$here/.venv/bin/python" "$root/demo/build.py"
# Only for this run: the first clip is the one a visit opens on, and a splat head needs a GPU (spec.ts says more).
"$here/.venv/bin/python" - "$root/demo/out/clips/index.json" <<'PY'
import json
import sys
from pathlib import Path

index = Path(sys.argv[1])
clips = json.loads(index.read_text(encoding="utf-8"))
clips.sort(key=lambda clip: clip != "how")
assert clips[0] == "how", "the mesh clip 'how' is gone from demo/clips: name another one that is not a splat head"
index.write_text(json.dumps(clips) + "\n", encoding="utf-8")
PY
