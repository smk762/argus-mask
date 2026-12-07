# syntax=docker/dockerfile:1
# Two stages: the builder has the source tree and its .git (hatch-vcs needs the history) and builds the wheel; the
# runtime stage gets only the wheel, so no source or repository history is in the published image.
# Every image is pinned by digest (the tag says which, the digest makes it so); dependabot proposes updates.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS build

COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /bin/

WORKDIR /src

# hatch-vcs derives the version from git history, so the build context must
# include .git (keep it out of .dockerignore for this image) and the image must
# have the git binary -- python:*-slim does not ship one, and without it the
# build below fails with "unable to detect version". Nothing tracked may be
# left out of the context either: git would see it deleted, call the tree dirty
# and version the image 0.2.1.dev0+g<sha>.d<date> on the v0.2.0 tag (#88).
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY . .

# The release passes the tag (without the v) as VERSION, so the image reports
# it whatever the tree looks like; a local `docker build` leaves it empty and
# git decides. The variable is set only for building this wheel: hatch-vcs
# ignores the per-package SETUPTOOLS_SCM_PRETEND_VERSION_FOR_ARGUS_MASK, and
# the generic one would also version any dependency built from source.
ARG VERSION=""
RUN if [ -n "$VERSION" ]; then export SETUPTOOLS_SCM_PRETEND_VERSION="$VERSION"; fi \
    && uv build --wheel --out-dir /dist

FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /bin/

# Only the wheel crosses over, by a bind mount, so it is not left in a layer either.
RUN --mount=type=bind,from=build,source=/dist,target=/dist \
    uv pip install --system --no-cache "$(ls /dist/argus_mask-*.whl)[server,cli]"

# Run unprivileged. uid 1000 is the usual owner of the host's assets directory, which compose
# mounts read-only; the suite file's group (argus, gid 8120) comes from compose's group_add.
# The home directory holds ~/.cache/argus-mask.
RUN groupadd --gid 1000 mask \
    && useradd --uid 1000 --gid mask --create-home --home-dir /home/mask --shell /usr/sbin/nologin mask \
    && mkdir -p /assets && chown mask:mask /assets

# Faces are mounted here; the image ships none.
ENV ARGUS_MASK_ASSETS_DIR=/assets
VOLUME /assets

EXPOSE 8109
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8109/health?checks=0', timeout=4)"
USER mask
# 0.0.0.0 inside the container; which host address it is published on is compose's choice.
CMD ["argus-mask", "serve", "--host", "0.0.0.0", "--port", "8109"]
