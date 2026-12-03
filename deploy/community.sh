#!/usr/bin/env bash
# Run from a trusted release checkout with an operator-owned env file and TLS directory.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
envfile=${COMMUNITY_ENV:-"$here/.env"}
files=(-f "$here/compose.yaml")
if [[ -n ${VALIDATOR_DIR:-} ]]; then files+=(-f "$here/validators.yaml"); fi
if [[ ${ENABLE_GITHUB_SYNC:-0} == 1 ]]; then
  overlay=research-services.yaml
  if [[ -n ${GITHUB_PROFILE_WEBHOOK_DIR:-} ]]; then overlay=github-profiles.yaml; fi
  files+=(-f "$here/$overlay" --profile repository)
fi
dc() {
  if [[ ${AI4SCI_OFFLINE_IMAGES:-0} == 1 ]]; then
    case "$1" in
      up) shift; set -- up --pull never --no-build "$@" ;;
      run) shift; set -- run --pull never "$@" ;;
    esac
  fi
  docker compose --env-file "$envfile" "${files[@]}" --profile verification --profile provision "$@"
}
# The TLS proxy joins the API network namespace. After a stop/reboot, let the API
# regain readiness before Compose starts the proxy and checks the worker.
start_with_api() {
    dc up -d --wait api
    dc up -d --wait tls "$@"
}
case "${1:-}" in
  compose)
    : "${2:?supply a Compose subcommand}"
    shift
    dc "$@" ;;
  init)
    : "${WORKER_PROJECT:?set WORKER_PROJECT to the new project identifier}"
    : "${COMMUNITY_NAME:?set COMMUNITY_NAME}"
    dc config --quiet
    if [[ ${AI4SCI_OFFLINE_IMAGES:-0} == 1 ]]; then
      docker image inspect "${AI4SCI_IMAGE:?load the verified application image}" \
        "${TLS_IMAGE:?load the verified TLS image}" >/dev/null
    else
      dc build api
    fi
    dc run --rm --no-deps api init --community "$COMMUNITY_NAME" --authority /var/lib/research-authority/authority.db
    dc run --rm --no-deps api project "$WORKER_PROJECT"
    dc run --rm --no-deps provision-worker
    start_with_api worker
    dc exec -T api python3 -m research --state /var/lib/research/state member "$WORKER_PROJECT" administrator admin --token-file /tmp/bootstrap-admin.token
    dc exec -T api python3 -m research --state /var/lib/research/state community-operator operator --token-file /tmp/community-operator.token
    echo 'Community operator credential created inside api at /tmp/community-operator.token for /community-admin. Copy privately and remove after handoff.'
    echo 'Administrator credential created inside api at /tmp/bootstrap-admin.token. Copy privately and remove after handoff.'
    ;;
  up) start_with_api worker
      if [[ ${ENABLE_GITHUB_SYNC:-0} == 1 ]]; then dc up -d github-sync; fi ;;
  shared-provision)
    : "${2:?supply project identifier}" "${3:?supply verifier actor}"
    dc run --rm --no-deps provision-shared-worker worker-token "$2" "$3" \
        --token-file "/var/lib/research-worker/$2.token" --ttl "${WORKER_TTL_SECONDS:-86400}" "${@:4}" ;;
  shared-up) start_with_api shared-worker ;;
  status) dc --profile shared-verification ps ;;
  logs) dc --profile shared-verification logs --tail 100 ;;
  rotate-worker) dc run --rm --no-deps provision-worker ;;
  stop) dc --profile shared-verification stop ;;
  *) echo 'Usage: bash deploy/community.sh {init|up|status|logs|compose ARGS...|rotate-worker|shared-provision PROJECT ACTOR [--authorize]|shared-up|stop}' >&2; exit 2 ;;
esac
