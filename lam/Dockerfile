# argus-mask's head builder: the LAM environment (Dockerfile.base) plus the tracker's cleared front end (#126):
# BiRefNet-portrait for the matte (MIT) and MediaPipe Face Landmarker for the landmarks (Apache-2.0), each pinned.
#
#   docker build -t argus-mask-lam lam/
#
# LAM needs numpy 1.23.0 and MediaPipe a newer one, so MediaPipe lives in its own environment (/opt/mediapipe) and
# frontend.py runs it as a subprocess. Its version is the editor's too (MEDIAPIPE in editor/scripts.py): change both.
ARG BASE=argus-mask-lam-base
FROM ${BASE}

# The base image ends as lam. These layers still install packages, so they run as root, and the last
# USER below drops back. Rebuild the base first: this file's USER lam is the user that image creates.
USER root

# BiRefNet's model code wants timm and kornia; --no-deps keeps LAM's numpy and torch as they are. So nothing checks
# their own requirements: importing what birefnet.py imports (at BIREFNET_REVISION) fails the build, not a head build,
# if one is missing.
RUN pip install --no-deps "timm==1.0.9" "kornia==0.7.3" "kornia_rs==0.1.5" \
 && python -c "import numpy; assert numpy.__version__ == '1.23.0', numpy.__version__" \
 && python -c "import einops, kornia.filters, timm.layers, torchvision.ops, transformers"
COPY mediapipe-requirements.txt /tmp/mediapipe-requirements.txt
RUN apt-get update && apt-get install -y --no-install-recommends python3.10-venv && rm -rf /var/lib/apt/lists/* \
 && python -m venv /opt/mediapipe && /opt/mediapipe/bin/pip install --no-cache-dir --require-hashes -r /tmp/mediapipe-requirements.txt \
 && /opt/mediapipe/bin/python -c "import mediapipe"

# The models, each checked against the hash it was tested with.
ENV ARGUS_LAM_MODELS=/opt/argus-models ARGUS_MEDIAPIPE_PYTHON=/opt/mediapipe/bin/python
ARG BIREFNET_REVISION=b6561965a70070d9143fd9e558f6ca3c481510db
RUN python - <<'PY'
import hashlib, os, urllib.request
root = "/opt/argus-models"
rev = os.environ.get("BIREFNET_REVISION", "b6561965a70070d9143fd9e558f6ca3c481510db")
files = {
    "birefnet-portrait/model.safetensors": (
        f"https://huggingface.co/ZhengPeng7/BiRefNet-portrait/resolve/{rev}/model.safetensors",
        "4a4eb3a5469b75f0cccaec6772c22fc30e6c12ed429c2c0ba71b43e3d8d97182",
    ),
    "face_landmarker.task": (
        "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
        "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
    ),
}
# The model's code too: birefnet.py runs under trust_remote_code, so it is held to the bytes tested, like the weights.
# These are the files at the default revision: a BIREFNET_REVISION of another commit needs its own hashes here.
for name, sha in (
    ("birefnet.py", "2a45b4e0ece72d7c4212bca1a988e7d7e52bfe9f98ec59c58b8809c8a8b7a831"),
    ("BiRefNet_config.py", "e7b8c2a74f6cea6a59553d517f71d47f2c1d90e670a13416af17c25fe2f3dc52"),
    ("config.json", "68a27b9f0058e0d81f8b32655c3b5b8d82838c523243a2851b8269dd3f080a0e"),
):
    files[f"birefnet-portrait/{name}"] = (f"https://huggingface.co/ZhengPeng7/BiRefNet-portrait/resolve/{rev}/{name}", sha)
for path, (url, sha) in files.items():
    dest = os.path.join(root, path)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    urllib.request.urlretrieve(url, dest)
    got = hashlib.sha256(open(dest, "rb").read()).hexdigest()
    if got != sha:
        raise SystemExit(f"{path}: sha256 {got}, want {sha}: the download is not the file tested; check the revision")
    print(path, got[:16])
PY
# Read-only for lam, and for whatever host uid make_heads.sh passes. Writes go to mounted volumes, not here.
RUN chown -R root:root /opt/argus-models /opt/mediapipe && chmod -R a+rX,go-w /opt/argus-models /opt/mediapipe
USER lam
