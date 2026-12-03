#!/bin/sh
# Linux/amd64 release gate. Uses unique disposable volumes, binding only loopback.
set -eu
cd "$(dirname "$0")/.."
docker info >/dev/null
umask 077
work=$(mktemp -d)
project="ai4sci-smoke-$(basename "$work" | tr -cd 'a-z0-9')-$$"
export TLS_DIR="$work/tls" BIND_IP=127.0.0.1 AI4SCI_IMAGE="ai4sci-disposable:$project"
# Use engine-assigned port and discover via compose port.
export TLS_PORT=0
dc() { docker compose --project-name "$project" -f deploy/compose.yaml "$@"; }
cleanup() {
    dc --profile verification --profile provision --profile shared-verification --profile shared-provision down --volumes --remove-orphans
    if docker image inspect "$AI4SCI_IMAGE" >/dev/null 2>&1; then docker image rm "$AI4SCI_IMAGE" >/dev/null; fi
    rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 2' INT TERM
mkdir -m 755 "$TLS_DIR"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=IP:127.0.0.1 -keyout "$TLS_DIR/privkey.pem" -out "$TLS_DIR/fullchain.pem" 2>/dev/null
# Test key remains behind the 0700 parent on the host; the child mount is readable
# to the non-root proxy UID inside this short-lived container.
chmod 0444 "$TLS_DIR/privkey.pem" "$TLS_DIR/fullchain.pem"
dc --profile verification --profile provision config --quiet
# Resolve the optional production overlay and verify separation of key mounts.
VALIDATOR_DIR="$work/validators" WEBHOOK_SECRET_FILE="$work/webhook" GITHUB_KEY_FILE="$work/key" \
    docker compose -f deploy/compose.yaml -f deploy/research-services.yaml --profile repository --profile verification \
    config --format json > "$work/overlay.json"
python3 - "$work/overlay.json" <<'OVERLAY'
import json,sys
services=json.load(open(sys.argv[1]))["services"]
def targets(name):
    return {v["target"] for v in services[name]["volumes"]}
assert "/run/secrets/app.pem" in targets("github-sync") and "/run/secrets/app.pem" not in targets("api")
assert "/run/secrets/webhook" in targets("api") and "/run/secrets/webhook" not in targets("worker")
assert services["worker"]["network_mode"]=="none"
OVERLAY
if [ -n "${AI4SCI_IMAGE_OUTPUT:-}" ]; then
    bash scripts/build_release_image.sh "$AI4SCI_IMAGE"
    first_build=$(docker image inspect --format '{{.Id}}' "$AI4SCI_IMAGE")
    bash scripts/build_release_image.sh "$AI4SCI_IMAGE"
    test "$first_build" = "$(docker image inspect --format '{{.Id}}' "$AI4SCI_IMAGE")"
else
    dc build api
fi
dc pull tls
TLS_IMAGE=$(dc config --format json | python3 -c 'import json,sys;print(json.load(sys.stdin)["services"]["tls"]["image"])')
export TLS_IMAGE
disposable_community() {
    COMPOSE_PROJECT_NAME="$project" COMMUNITY_ENV=/dev/null AI4SCI_OFFLINE_IMAGES=1 \
        WORKER_PROJECT=pilot COMMUNITY_NAME='Container acceptance demonstration' bash deploy/community.sh "$@"
}
if AI4SCI_IMAGE="ai4sci-disposable:absent-$project" disposable_community init; then
    echo 'Offline bootstrap accepted an absent application image' >&2; exit 1
fi
if docker volume inspect "${project}_research" >/dev/null 2>&1; then
    echo 'Offline bootstrap changed storage before local images were available' >&2; exit 1
fi
disposable_community init
# Queue the first check before the worker is allowed to consume it.
dc --profile verification stop worker
dc exec -T api python3 - <<'PYTHON'
import os
from pathlib import Path

assert os.getuid() == 10001
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
assert int(status["CapEff"], 16) == 0 and int(status["NoNewPrivs"]) == 1
# Strict cgroup v2 deployment baseline. Check applied limits from inside the process.
cg = Path("/sys/fs/cgroup")
quota, period = (cg / "cpu.max").read_text().split()
assert quota != "max" and int(quota) <= int(period)
assert int((cg / "memory.max").read_text()) <= 512 * 1024**2
assert int((cg / "pids.max").read_text()) <= 64
print("Container UID, capabilities, no-new-privileges and cgroup limits verified")
PYTHON
endpoint=$(dc port api 8443)
probe() {
    curl --noproxy '*' --silent --show-error --fail --retry 10 --retry-connrefused --retry-delay 1 \
        --cacert "$TLS_DIR/fullchain.pem" "https://$endpoint/ready" | python3 -c 'import json,sys; assert json.load(sys.stdin)["ready"]'
}
probe
dc exec -T api python3 -c 'from research.verification import checker_digest,run_checker; assert run_checker(b"{}", checker_digest())["outcome"]=="fail"; assert run_checker(b"{\"n\":0}", checker_digest())["outcome"]=="pass"'
# Keep disposable role credentials in a private host directory. Never log them.
for role in lead member reviewer admin integrator; do
    dc exec -T api python3 -m research --state /var/lib/research/state member pilot "$role" "$role" \
        --token-file "/tmp/$role.token" --ttl 900
    dc exec -T api cat "/tmp/$role.token" > "$work/$role.token"
    dc exec -T api rm "/tmp/$role.token"
done
exercise() {
    SSL_CERT_FILE="$TLS_DIR/fullchain.pem" NO_PROXY=127.0.0.1 no_proxy=127.0.0.1 \
        python3 -m scripts.compose_case "$1" "https://$endpoint" "$work"
}
exercise submit
exercise handoff
exercise files
dc run --rm --no-deps provision-worker
dc --profile verification up -d --wait --wait-timeout 90 worker
worker_id=$(dc ps -q worker)
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$worker_id")" = none
dc exec -T api python3 -m research --state /var/lib/research/state worker-status pilot checker-service --require worker
generation() {
    dc exec -T api python3 -c 'from research import store; from pathlib import Path
with store.transaction(Path("/var/lib/research/state")) as (db, meta):
    assert db.execute("select count(*) from projects where id=?", ("pilot",)).fetchone()[0] == 1
    print(meta["generation"])'
}
exercise wait > "$work/result.json"
cat "$work/result.json"
before=$(generation)
api_id=$(dc ps -q api)
tls_id=$(dc ps -q tls)
# Exercise the documented stop/start pair with the same isolated project and volumes.
disposable_community stop
disposable_community up
test "$(dc ps -q api)" = "$api_id"
test "$(dc ps -q tls)" = "$tls_id"
test "$(dc ps -q worker)" = "$worker_id"
if [ -n "${AI4SCI_INVENTORY_FILE:-}" ]; then
    sh scripts/image_inventory.sh "$AI4SCI_IMAGE" "$(dc images -q tls)" > "$AI4SCI_INVENTORY_FILE"
fi
endpoint=$(dc port api 8443)
probe
test "$(generation)" = "$before"
exercise verify > "$work/restarted.json"
cmp "$work/result.json" "$work/restarted.json"
exercise files-restart
exercise research
echo 'Compose passed: HTTPS member package and delegated runner, submission, queued reservation, verifier result, single charge and restart persistence'
# Same trusted deployment volume, separate read-only project verifier credentials, no external network.
dc exec -T api python3 - prepare < scripts/check_shared_worker.py
for topic in observations sources; do
    dc run --rm --no-deps provision-shared-worker worker-token "$topic" "checker-$topic" \
        --token-file "/var/lib/research-worker/$topic.token"
done
dc --profile shared-verification up -d --wait --wait-timeout 75 shared-worker
shared_id=$(dc ps -q shared-worker)
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}/{{.Config.User}}' "$shared_id")" = "none/10001:10001"
dc exec -T shared-worker python3 -c 'from pathlib import Path
assert "ro" in next(line for line in Path("/proc/mounts").read_text().splitlines()
    if line.split()[1]=="/var/lib/research-worker").split()[3].split(",")'
dc exec -T api python3 - verify < scripts/check_shared_worker.py

# Export immutable IDs used by these containers after the end-to-end deployment checks.
if [ -n "${AI4SCI_IMAGE_OUTPUT:-}" ]; then
    bash scripts/export_images.sh "$(docker inspect --format '{{.Image}}' "$api_id")" \
        "$(docker inspect --format '{{.Image}}' "$tls_id")" "$AI4SCI_IMAGE_OUTPUT"
    {
        printf 'revision=%s\nepoch=%s\nplatform=linux/amd64\nmatching_no_cache_builds=2\nimage_id=%s\n' \
            "$(git rev-parse HEAD)" "$(git show -s --format=%ct HEAD)" "$first_build"
        docker version --format 'engine={{.Server.Version}}'
        docker buildx version
    } > "$AI4SCI_IMAGE_OUTPUT/rebuild.txt"
    (
        set -a
        . "$AI4SCI_IMAGE_OUTPUT/images.env"
        set +a
        export COMPOSE_PROJECT_NAME="$project-loaded" AI4SCI_OFFLINE_IMAGES=1 COMMUNITY_ENV=/dev/null
        export WORKER_PROJECT=offline COMMUNITY_NAME='Loaded image acceptance'
        loaded_dc() { docker compose --env-file /dev/null -f deploy/compose.yaml "$@"; }
        trap 'loaded_dc --profile verification --profile provision down --volumes --remove-orphans' EXIT
        bash deploy/community.sh init
        actual_app=$(docker inspect --format '{{.Image}}' "$(loaded_dc ps -q api)")
        actual_tls=$(docker inspect --format '{{.Image}}' "$(loaded_dc ps -q tls)")
        test "$actual_app" = "$(docker inspect --format '{{.Image}}' "$api_id")"
        test "$actual_tls" = "$(docker inspect --format '{{.Image}}' "$tls_id")"
        endpoint=$(loaded_dc port api 8443)
        probe
        python3 - "$AI4SCI_IMAGE_OUTPUT/loaded-boot.json" "$actual_app" "$actual_tls" <<'BOOT'
import json
from pathlib import Path
import sys

output, app, tls = sys.argv[1:]
Path(output).write_text(json.dumps({"ready_over_https": True, "mode": "fresh volumes, no build or pull",
                                   "application_image_id": app, "tls_image_id": tls}, indent=2) + "\n")
BOOT
        (cd "$AI4SCI_IMAGE_OUTPUT" && sha256sum rebuild.txt loaded-boot.json >> SHA256SUMS && sha256sum -c SHA256SUMS)
    )
fi
