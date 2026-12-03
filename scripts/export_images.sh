#!/usr/bin/env bash
# Archive the exact images a successful deployment used. No registry access.
set -euo pipefail
if [[ $# != 3 ]]; then
    echo 'Usage: bash scripts/export_images.sh APP_IMAGE_ID TLS_IMAGE_ID NEW_DIRECTORY' >&2
    exit 2
fi
app_id=$1
tls_id=$2
out=$(realpath -m "$3")
if [[ -e $out || -L $out ]]; then
    echo 'Choose a new image output directory.' >&2
    exit 2
fi
cd "$(dirname "$0")/.."
revision=$(git rev-parse HEAD)
stage=$(mktemp -d "$(dirname "$out")/.ai4sci-images.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
app_tag=ai4sci-community:$revision
tls_tag=ai4sci-tls:$revision
for id in "$app_id" "$tls_id"; do
    [[ $id =~ ^sha256:[a-f0-9]{64}$ ]]
    [[ $(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$id") == linux/amd64 ]]
done
tag_image() {
    local id=$1 tag=$2 existing
    existing=$(docker image inspect --format '{{.Id}}' "$tag" 2>/dev/null || true)
    if [[ -n $existing && $existing != "$id" ]]; then
        echo "Local image tag already names a different build: $tag" >&2
        return 1
    fi
    docker image tag "$id" "$tag"
}
tag_image "$app_id" "$app_tag"
tag_image "$tls_id" "$tls_tag"
docker image save "$app_tag" "$tls_tag" | gzip -n -1 > "$stage/images.tar.gz"
# Existing daemon tags alone cannot prove that both references are in the archive.
python3 - "$stage/images.tar.gz" "$app_tag" "$app_id" "$tls_tag" "$tls_id" <<'PYTHON'
import json
from pathlib import PurePosixPath
import sys
import tarfile

archive, app_tag, app_id, tls_tag, tls_id = sys.argv[1:]
expected = {app_tag: app_id, tls_tag: tls_id}
with tarfile.open(archive, "r|gz") as stream:
    for member in stream:
        if member.name == "manifest.json":
            manifest = json.load(stream.extractfile(member))
            break
    else:
        raise SystemExit("Docker image archive is missing manifest.json")
images = {tag: "sha256:" + PurePosixPath(image["Config"]).name.removesuffix(".json")
          for image in manifest for tag in image.get("RepoTags") or []}
if images != expected:
    raise SystemExit(f"Archive references differ from the tested image IDs: {images}")
PYTHON
docker image load --input "$stage/images.tar.gz"
[[ $(docker image inspect --format '{{.Id}}' "$app_tag") == "$app_id" ]]
[[ $(docker image inspect --format '{{.Id}}' "$tls_tag") == "$tls_id" ]]
printf 'AI4SCI_IMAGE=%s\nTLS_IMAGE=%s\n' "$app_tag" "$tls_tag" > "$stage/images.env"
printf '%s  %s\n' "$app_id" "$app_tag" "$tls_id" "$tls_tag" > "$stage/image-ids.txt"
sh scripts/image_inventory.sh "$app_tag" "$tls_tag" > "$stage/installed-components.txt"
(cd "$stage" && sha256sum images.tar.gz images.env image-ids.txt installed-components.txt > SHA256SUMS && sha256sum -c SHA256SUMS)
mv -T "$stage" "$out"
