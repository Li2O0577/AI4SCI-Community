#!/bin/sh
# Inventory two locally present images. Never fetch images or mount operator data.
set -eu
if [ "$#" -ne 2 ]; then
    echo "Usage: sh scripts/image_inventory.sh APP_IMAGE TLS_IMAGE" >&2
    exit 2
fi
for image in "$@"; do
    docker image inspect --format '{{.Id}} {{json .RepoDigests}}' "$image"
    docker run --pull=never --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
        --entrypoint /bin/sh "$image" -ec '
        if command -v dpkg-query >/dev/null; then
            dpkg-query -W
        elif command -v apk >/dev/null; then
            apk info -v
            if [ -r /lib/apk/db/installed ]; then
                echo "Alpine package and declared license"
                awk -F: "/^P:/{pkg=\$2} /^L:/{print pkg, substr(\$0,3)}" /lib/apk/db/installed
            fi
        else
            echo "Unknown package inventory format" >&2
            exit 1
        fi
        echo "Retained notice and license file digests"
        if [ -d /usr/share/common-licenses ]; then
            find /usr/share/common-licenses -type f -exec sha256sum {} \;
        fi
        for dir in /usr/share/doc /usr/share/licenses /usr/local/lib; do
            if [ -d "$dir" ]; then
                find "$dir" -type f \( -name copyright -o -iname "LICENSE*" -o -iname "NOTICE*" -o -iname "COPYING*" \) -exec sha256sum {} \;
            fi
        done'
done
