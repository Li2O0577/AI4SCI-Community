#!/usr/bin/env bash
# Fresh, disposable production configuration, including a separately networked TLS controller.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
case_dir=$(mktemp -d)
export COMPOSE_PROJECT_NAME="research-controller-$(basename "$case_dir" | tr -cd 'a-z0-9')-$$"
export COMMUNITY_ENV="$case_dir/.env" COMMUNITY_NAME="Isolated network acceptance" WORKER_PROJECT=pilot
export BIND_IP=127.0.0.1 TLS_PORT=0 TLS_DIR="$case_dir/tls" VALIDATOR_DIR="$case_dir/registry"
export AI4SCI_IMAGE="ai4sci-disposable:$COMPOSE_PROJECT_NAME" COMMUNITY_URL=https://api:8443
export COMMUNITY_CA="$TLS_DIR/fullchain.pem" CONTROLLER_WORK="$case_dir/controller" CONTROLLER_IDENTITY="$case_dir/identity"
export CONTROLLER_RULE="$PWD/examples/validation-services/sample_rule.py"
compose_files=(-f deploy/compose.yaml -f deploy/validators.yaml -f deploy/controller.yaml)
pool_workers=()
dc() { docker compose --env-file "$COMMUNITY_ENV" "${compose_files[@]}" --profile verification --profile provision "$@"; }
cleanup() {
    for name in "${pool_workers[@]}"; do docker rm -f "$name" >/dev/null 2>&1 || true; done
    dc down --volumes --remove-orphans
    if docker image inspect "$AI4SCI_IMAGE" >/dev/null 2>&1; then
        docker run --rm --user 10001:10001 --network none --entrypoint /bin/sh -v "$CONTROLLER_WORK:/work" "$AI4SCI_IMAGE" -c 'rm -rf /work/spool'
        docker image rm "$AI4SCI_IMAGE" >/dev/null
    fi
    rm -rf "$case_dir"
}
cp deploy/env.example "$COMMUNITY_ENV"
mkdir -m 755 "$TLS_DIR" "$VALIDATOR_DIR" "$CONTROLLER_IDENTITY"
mkdir "$CONTROLLER_WORK"
# Disposable bind mounts are beneath a private host parent. The worker writes as UID 10001.
chmod 0777 "$CONTROLLER_WORK"
trap cleanup EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=api -addext subjectAltName=DNS:api,IP:127.0.0.1 \
    -keyout "$TLS_DIR/privkey.pem" -out "$COMMUNITY_CA" 2>/dev/null
chmod 0444 "$TLS_DIR/privkey.pem" "$COMMUNITY_CA"
python3 -m scripts.install_async_validator "$VALIDATOR_DIR" fixed-sample 1 controller \
    --provider independent --rule "$CONTROLLER_RULE" --timeout 120
chmod 0444 "$VALIDATOR_DIR"/*.json
bash deploy/community.sh init
for role in lead member reviewer integrator; do
    dc exec -T api python3 -m research --state /var/lib/research/state member pilot "$role" "$role" --token-file "/tmp/$role.token"
    dc exec -T api cat "/tmp/$role.token" > "$case_dir/$role.token"
    dc exec -T api rm "/tmp/$role.token"
done
dc exec -T api python3 -m research --state /var/lib/research/state member pilot controller verifier --token-file /tmp/controller.token
dc exec -T api cat /tmp/controller.token > "$CONTROLLER_IDENTITY/token"
dc exec -T api rm /tmp/controller.token /tmp/bootstrap-admin.token
chmod 0444 "$CONTROLLER_IDENTITY/token"
dc up -d controller
SSL_CERT_FILE="$COMMUNITY_CA" NO_PROXY=127.0.0.1 python3 -m scripts.compose_case controller "https://$(dc port api 8443)" "$case_dir" &
case_pid=$!
# Retain the bound request across a network-controller outage and credential change.
wait_file() {
    for _ in $(seq 1 80); do
        if dc exec -T "$1" python3 -c "from research.validation_executor import published_folders; from pathlib import Path; import sys; sys.exit(not any((p / '$2').is_file() for p in published_folders(Path('/var/lib/validation-exchange'))))"; then return 0; fi
        sleep 1
    done
    dc logs --tail 30
    return 1
}
wait_file controller request.json
dc stop controller
dc up -d rule-executor
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$(dc ps -q rule-executor)")" = none
dc exec -T rule-executor python3 -c "from pathlib import Path; assert not any(Path(p).exists() for p in ['/run/identity/token','/work/spool','/var/lib/research/state','/var/run/docker.sock'])"
wait_file rule-executor result.json
dc exec -T api python3 -m research --state /var/lib/research/state member pilot controller verifier --token-file /tmp/controller-next.token
dc exec -T api cat /tmp/controller-next.token > "$CONTROLLER_IDENTITY/next"
dc exec -T api rm /tmp/controller-next.token
chmod 0444 "$CONTROLLER_IDENTITY/next"
mv "$CONTROLLER_IDENTITY/next" "$CONTROLLER_IDENTITY/token"
dc start controller
if ! wait "$case_pid"; then
    dc logs --tail 30 controller rule-executor
    exit 1
fi
bash deploy/community.sh rotate-worker
bash deploy/community.sh status

# Switch the same tested image to the multi-project overlay. Stage two authorized
# inputs before booting its offline service to make the first real overlap reproducible.
dc stop controller rule-executor
export CONTROLLER_RULE_FLAG=--rules-dir CONTROLLER_RULE="$case_dir/pool-rules"
export CONTROLLER_CONCURRENCY=3 CONTROLLER_INTERVAL=1 CONTROLLER_IDLE_MAX_INTERVAL=3 CONTROLLER_MEMORY_LIMIT=512m
export EXECUTOR_MEMORY_LIMIT=512m EXECUTOR_CPU_LIMIT=2 EXECUTOR_PIDS_LIMIT=64
python3 -m scripts.compose_pool_case prepare "$CONTROLLER_RULE"
chmod 0755 "$CONTROLLER_RULE"
chmod 0444 "$CONTROLLER_RULE"/*.py
dc exec -T api cat /tmp/community-operator.token > "$case_dir/operator.token"
dc exec -T api rm /tmp/community-operator.token
for project in pool-east pool-west; do
    dc exec -T api python3 -m research --state /var/lib/research/state project "$project"
    for role in lead member reviewer verifier; do
        token="$project-$role.token"
        dc exec -T api python3 -m research --state /var/lib/research/state member "$project" "$role" "$role" --token-file "/tmp/$token"
        dc exec -T api cat "/tmp/$token" > "$case_dir/$token"
        dc exec -T api rm "/tmp/$token"
    done
    install -m 0444 "$case_dir/$project-verifier.token" "$CONTROLLER_IDENTITY/$project.token"
    dc run --rm --no-deps provision-worker worker-token "$project" checker-service \
        --token-file "/var/lib/research-worker/$project.token"
    name="$COMPOSE_PROJECT_NAME-$project-scheduler"
    pool_workers+=("$name")
    dc run --rm --no-deps --name "$name" -d worker --state /var/lib/research/state \
        --project "$project" --token-file "/var/lib/research-worker/$project.token" --loop >/dev/null
done
cat > "$CONTROLLER_IDENTITY/projects.json" <<'JSON'
{"pool-east":"pool-east.token","pool-west":"pool-west.token"}
JSON
chmod 0444 "$CONTROLLER_IDENTITY/projects.json"
compose_files+=(-f deploy/controller-pool.yaml)
dc config --format json | python3 -c '
import json, os, sys
command = json.load(sys.stdin)["services"]["controller"]["command"]
assert command[command.index("--idle-max-interval") + 1] == os.environ["CONTROLLER_IDLE_MAX_INTERVAL"]'
dc up -d --no-deps --force-recreate controller
SSL_CERT_FILE="$COMMUNITY_CA" NO_PROXY=127.0.0.1 python3 -m scripts.compose_pool_case run \
    "https://$(dc port api 8443)" "$case_dir" > "$case_dir/pool-acceptance.json" &
pool_case=$!
staged=false
for _ in $(seq 1 80); do
    if ! kill -0 "$pool_case" 2>/dev/null; then
        wait "$pool_case" || true
        break
    fi
    if dc exec -T controller python3 -c "from pathlib import Path; import sys; sys.exit(len(list(Path('/var/lib/validation-exchange').glob('[0-9a-f]'*64+'/request.json'))) != 2)"; then
        staged=true
        break
    fi
    sleep 1
done
if [[ $staged != true ]]; then
    dc logs --tail 40 controller worker
    kill "$pool_case" 2>/dev/null || true
    wait "$pool_case" 2>/dev/null || true
    exit 1
fi
dc up -d --no-deps --force-recreate rule-executor
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$(dc ps -q rule-executor)")" = none
dc exec -T rule-executor python3 -c "from pathlib import Path; assert not any(Path(p).exists() for p in ['/run/identity','/work/spool','/var/lib/research/state','/var/run/docker.sock'])"
if ! wait "$pool_case"; then
    dc logs --tail 40 controller rule-executor worker
    exit 1
fi
cat "$case_dir/pool-acceptance.json"
if [[ -n ${AI4SCI_POOL_EVIDENCE:-} ]]; then cp "$case_dir/pool-acceptance.json" "$AI4SCI_POOL_EVIDENCE"; fi
