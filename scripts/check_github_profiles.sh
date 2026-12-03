#!/usr/bin/env bash
# Boot the production API, TLS and repository watcher against two private Git repositories.
set -euo pipefail
cd "$(dirname "$0")/.."
docker info >/dev/null
umask 077
GATE_DIR=$(mktemp -d)
export GATE_DIR
export AI4SCI_IMAGE="ai4sci-disposable:github-profiles-$(basename "$GATE_DIR" | tr -cd 'a-z0-9')-$$"
project=${AI4SCI_IMAGE#*:}
export TLS_DIR="$GATE_DIR/tls" TLS_PORT=0 BIND_IP=127.0.0.1
export GITHUB_PROFILE_WEBHOOK_DIR="$GATE_DIR/webhooks" GITHUB_PROFILE_KEY_DIR="$GATE_DIR/keys"
export PEER_SCRIPT="$PWD/scripts/github_profiles_case.py" AI4SCI_ENABLE_RESEARCH_QUEUE=0
: > "$GATE_DIR/.env"
dc() { docker compose --env-file "$GATE_DIR/.env" --project-name "$project" -f deploy/compose.yaml \
    -f deploy/github-profiles.yaml -f "$GATE_DIR/fixture.yaml" --profile repository "$@"; }
cleanup() {
    local status=$?
    if (( status )); then dc logs --tail 15 api github-sync peer || true; fi
    dc down --volumes --remove-orphans >/dev/null || true
    docker image rm "$AI4SCI_IMAGE" >/dev/null 2>&1 || true
    rm -rf "$GATE_DIR"
}
trap cleanup EXIT
trap 'exit 2' INT TERM
cat > "$GATE_DIR/fixture.yaml" <<'YAML'
networks:
  default: {internal: true}
services:
  api:
    volumes:
      - ${GATE_DIR}/public:/fixture/public:ro
  github-sync:
    environment:
      SSL_CERT_FILE: /fixture/ca.pem
      NO_PROXY: '*'
      no_proxy: '*'
    volumes:
      - ${GATE_DIR}/public/ca.pem:/fixture/ca.pem:ro
  peer:
    image: ${AI4SCI_IMAGE}
    user: '10001:10001'
    read_only: true
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    sysctls: {net.ipv4.ip_unprivileged_port_start: '0'}
    tmpfs: ['/tmp:rw,nosuid,nodev,noexec,size=4m,mode=1777']
    entrypoint: [python3, /fixture/peer.py, peer]
    networks:
      default:
        aliases: [api.github.com]
    volumes:
      - ${PEER_SCRIPT}:/fixture/peer.py:ro
      - ${GATE_DIR}/public:/fixture/public:ro
      - ${GATE_DIR}/peer:/fixture/tls:ro
    healthcheck:
      test: [CMD, python3, -c, "import socket,ssl; s=socket.create_connection(('127.0.0.1',443),2); ssl.create_default_context(cafile='/fixture/public/ca.pem').wrap_socket(s,server_hostname='api.github.com').close()"]
      interval: 2s
      timeout: 4s
      retries: 10
YAML
mkdir -m 755 "$GATE_DIR"/{keys,webhooks,tls,peer,public}
python3 "$PEER_SCRIPT" prepare --work "$GATE_DIR"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=profiles-test-ca \
    -addext basicConstraints=critical,CA:TRUE -keyout "$GATE_DIR/ca.key" -out "$GATE_DIR/public/ca.pem" 2>/dev/null
for target in tls peer; do
    if [[ $target == tls ]]; then san=IP:127.0.0.1; else san=DNS:api.github.com; fi
    openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$target" -keyout "$GATE_DIR/$target/privkey.pem" \
        -out "$GATE_DIR/$target.csr" 2>/dev/null
    openssl x509 -req -in "$GATE_DIR/$target.csr" -CA "$GATE_DIR/public/ca.pem" -CAkey "$GATE_DIR/ca.key" \
        -CAcreateserial -days 1 -out "$GATE_DIR/$target/fullchain.pem" \
        -extfile <(echo "subjectAltName=$san") 2>/dev/null
done
# Disposable TLS keys are inside a private host parent and separate read-only mounts.
chmod 0444 "$GATE_DIR/public/"*.pem "$GATE_DIR/public/repos.json" "$GATE_DIR"/{tls,peer}/*.pem
dc config --quiet
dc build api
# Real deployment credentials require 0600 and the service UID. Keep host directories removable.
docker run --rm --network none --user 0:0 --cap-drop ALL --cap-add CHOWN \
    -v "$GATE_DIR/keys:/keys" -v "$GATE_DIR/webhooks:/hooks" --entrypoint /bin/sh "$AI4SCI_IMAGE" \
    -ec 'chown 10001:10001 /keys/* /hooks/*'
dc run --rm --no-deps api init --community 'Repository profiles acceptance' --authority /var/lib/research-authority/authority.db
index=0
for name in north south; do
    ((index+=1))
    dc run --rm --no-deps github-sync profile --name "$name" --repo "fixture/$name" --repo-id "$((100+index))" \
        --installation "$((200+index))" --app-id "$((300+index))" --key-file "/run/github-keys/$name" \
        --secret-file "/run/github-webhooks/$name"
done
# The fresh network already exists after provisioning. Check isolation before starting either endpoint.
network=$(docker network inspect -f '{{.Id}}' "${project}_default")
test "$(docker network inspect -f '{{.Internal}}' "$network")" = true
dc up -d --wait --wait-timeout 75 api tls peer
dc exec -T api sh -ec 'test ! -e /run/github-keys && test -r /run/github-webhooks/north'
dc exec -T api python3 -m research --state /var/lib/research/state community-operator operator --token-file /tmp/operator.token
dc exec -T api python3 - submit < "$PEER_SCRIPT"
dc up -d github-sync
for service in api github-sync peer; do
    test "$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.NetworkID}}{{end}}' "$(dc ps -q "$service")")" = "$network"
done
dc exec -T github-sync python3 -c 'import socket; assert socket.gethostbyname("api.github.com") == socket.gethostbyname("peer")'
dc exec -T api python3 - verify < "$PEER_SCRIPT"
