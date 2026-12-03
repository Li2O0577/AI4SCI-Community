#!/usr/bin/env bash
# Build one local Linux/amd64 image using an isolated, pinned BuildKit driver.
set -euo pipefail
if [[ $# != 1 ]]; then
    echo 'Usage: bash scripts/build_release_image.sh LOCAL_TAG' >&2
    exit 2
fi
cd "$(dirname "$0")/.."
revision=$(git rev-parse HEAD)
epoch=$(git show -s --format=%ct "$revision")
# moby/buildkit v0.35.1 index; the builder is a development dependency.
builder=$(docker buildx create --driver docker-container \
    --driver-opt image=moby/buildkit@sha256:baf6138eb8c37644800c7c913fba051e840ebb9ba13eaf92d92ef9a1712d0b4c)
trap 'docker buildx rm "$builder" >/dev/null' EXIT
# Git archives retain committed modes and use a single fixed mtime for COPY.
# rewrite-timestamp normalizes filesystem changes made inside RUN layers too.
git archive --format=tar "$revision" LICENSE .dockerignore deploy/Dockerfile research runner/__init__.py runner/__main__.py |
    docker buildx build --builder "$builder" --platform linux/amd64 --network none --no-cache \
        --build-arg "SOURCE_DATE_EPOCH=$epoch" --provenance=false \
        --output type=docker,rewrite-timestamp=true -t "$1" -f deploy/Dockerfile -
