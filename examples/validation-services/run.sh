#!/usr/bin/env bash
# Launch from a protected checkout on a dedicated CI host. One run accepts one request.
set -euo pipefail
umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
controller=(python3 -m research.ci_service --provider "$CI_PROVIDER" --project "$VALIDATION_PROJECT"
  --url "$COMMUNITY_URL" --token-file "$SERVICE_TOKEN_FILE" --work "$work")
"${controller[@]}" take > "$work/take.json"
if ! test -f "$work/receipt.json"; then
  cat "$work/take.json"
  exit 0
fi
# The temporary parent stays mode 0700. Permit the container's non-root user to read its input mount.
chmod -R a+rX "$work/inputs"
"${controller[@]}" progress --percent 5 --log 'Received and verified fixed input hashes'
if [[ -n "${TRUSTED_RULES_DIR:-}" ]]; then
  selection=(--rules-dir "$TRUSTED_RULES_DIR")
else
  selection=(--rule "${TRUSTED_RULE:?set an operator-owned rule or TRUSTED_RULES_DIR}")
fi
python3 -m scripts.validation_container --inputs "$work/inputs" --receipt "$work/receipt.json" "${selection[@]}" > "$work/result.json"
"${controller[@]}" finish "${selection[@]}" --result "$work/result.json"
