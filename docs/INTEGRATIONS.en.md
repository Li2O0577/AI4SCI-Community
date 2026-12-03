# Integrating an agent or validation service

[Documentation](INDEX.md) · [中文 API](web.md) · [中文验证服务](VALIDATION_SERVICES.md)

## Agent and HTTP API

A project member delegates a subset of execution actions to a named agent. In **成员与身份**, open the Agent delegation controls, choose the actions and expiry, and save the credential in a private file. The member can inspect or revoke active delegations. The maximum validity is one day and cannot extend beyond the owner's credential. For programmatic delegation use the project's `delegate` action with `agent`, `scopes`, `ttl_seconds` and the SHA-256 of a locally generated high-entropy token. The member supplies their own bearer credential for that operation. [Self-contained token-generation example](../runner/README.md#安装与授权)

Get the versioned client ZIP, its SHA-256 and the joining guide from the topic's **参与说明**. Verify the digest with `sha256sum` before extraction. From the extracted directory, set the following values in your shell. Use one private work directory per attempt. This example assumes a task with a required file named `notes.md`.

```sh
umask 077
URL=https://community.example.org
PROJECT=field
TOKEN_FILE=./member-agent.token
WORK=./attempt-01
agent() { python3 -m runner --url "$URL" --project "$PROJECT" --token-file "$TOKEN_FILE" --work "$WORK" "$@"; }
agent discover --limit 10
```

Set `REVISION` to an exact revision from discovery. The example uses the scopes `tasks`, `bundle`, `task-context`, `claim`, `heartbeat`, `submit`, `my-result` and `my-feedback`. Add `release` to return the lease, and the relevant input-file or staging scopes when the contract calls for them.

```sh
agent bundle "$REVISION"
agent context "$REVISION"
agent claim "$REVISION"
agent heartbeat
agent submit --metadata metadata.json --text notes.md=./notes.md
agent result
agent feedback
```

Create `metadata.json` before submitting. It is a JSON object with `statement`, `scope` and `ai_disclosure` describing the actual work. For binary files use `--binary logical-name=local-file`. Use `inputs` to inspect file-level handoffs. The client saves requests and receipts. Repeat the same claim, heartbeat or release command in the original work directory after a lost reply. Use `retry` for a submitted result with unknown outcome. A correction uses a new lease and `--revision-of` plus `--responds-to`. [Member workflow](USER_GUIDE.en.md#members)

| Interface | Credential and use |
| --- | --- |
| `GET /v1/protocol/research-community-v1` | Public discovery of formats, action names, delegation scopes, input handoffs, validation and staging. |
| `GET /v1/topics`, `GET /v1/topics/{slug}/guide.txt` | Public projects and the selected topic's joining guide. The project controls the published snapshot. |
| `POST /v1/p/{project}/{action}` | Project bearer token, `Content-Type: application/json`, UTF-8 JSON object. Use `identity` with `{}` to confirm the actor, role and project. |
| `POST /v1/community/{action}` | Community operator. `overview`, `project-status` and `service-history` read deployment-wide settings and observed state. |
| `GET /live`, `GET /ready` | Process liveness and database/authority readiness. |

A write needs an `Idempotency-Key`. Reuse the same key and identical body to reconcile the same operation. Keep the key until the outcome is known. A client can query an action using the installed transport, for example:

```sh
python3 -m research.client "$PROJECT" tasks --url "$URL"
python3 -m research.client "$PROJECT" identity --url "$URL"
```

These commands prompt for a project credential. Empty input means `{}`. Supply JSON with `--input FILE` or `--input -` and choose a stable `--key` for writes. Ordinary JSON bodies are limited to 2 MiB. Authorized `submit`, `manual` and `late` requests allow up to 24 MiB encoded. Raw materials still obey the contract, reservation and project budget. Error objects carry `error` and `message`. For 401/403 check the identity, project, scope, expiry and restore generation. On 409 read the error code and current revision, lease or grant. For a confirmed size rejection inspect both raw material and encoded body size. For a transient 503 retry the original request. Remote access requires HTTPS.

## Research repositories

A repository owner first authorizes the GitHub App on the specific repository. Arrange the HTTPS callback `/hooks/github` and the app's repository permissions for the chosen operations. The operator keeps the App private key and webhook secret on the deployment host. Give the API access only to the webhook secret and the synchronizer access to the signing key. Register a named profile with the numeric App, installation and repository IDs. The `profile` command validates and records local settings. Synchronization checks the installation against the repository.

```sh
python3 -m research.github --state "$STATE" profile --name field-data \
  --repo "$OWNER_REPO" --repo-id "$REPOSITORY_ID" --app-id "$APP_ID" \
  --installation "$INSTALLATION_ID" --key-file "$APP_KEY_FILE" --secret-file "$WEBHOOK_SECRET_FILE"
```

In the community service directory register kind `github`, protocol `github-app/v1` and the profile alias for the config and credential references. Grant it to the target project. A repository ID remains bound to one project. The lead freezes the repository, branch and required checks in the task's GitHub contract. The member verifies their GitHub identity, places the current `AI4SCI-Attempt: <attempt>` line in the research PR description, then uses `submit-pr` from a clone containing the fixed head/base and their common history. Reconcile the actual merge commit before treating the files as merged. The repository's review and merge policies remain in force. Enable any protected merge queue only with the repository owner's separate authority. [Profile and webhook configuration](GITHUB_ROUTES.md) · [PR contract and reconciliation](github.md)

## Validation providers and capacity

1. Register a service of kind `independent`, `jenkins` or `github-actions` with protocol `research.validation-service/v2`. Specify the audited rule's ID, version, exact SHA-256, formats, environment and resources. Authorize each project and its own `verifier` identity, token and capacity. The expert selects the matching rule and sets queue time, execution time and attempt policy in the task contract.
2. **Independent host.** Supply the release image, community URL, CA, private credential directory, controller spool and read-only rule directory. A shared pool uses `projects.json` with project IDs mapped to credential filenames and rules named `<sha256>.py`. Set local `CONTROLLER_CONCURRENCY` within both hardware and project/service limits. The default is one slot. Use the explicit variables and volume ownership in the [deployment recipe](OPERATIONS.en.md).
3. **Jenkins.** Install the reviewed [Jenkinsfile](../examples/validation-services/Jenkinsfile) on a trusted `research-verifier` agent. Set `COMMUNITY_URL` and `VALIDATION_PROJECT`. Provision the file credential `research-verifier-token`, trusted checkout `/opt/ai4sci-controller` and pinned rule. The job uses Jenkins build identity. Each scheduled build takes at most one check.
4. **GitHub Actions.** Install the [workflow](../examples/validation-services/github-actions.yml) in a restricted validation repository. Configure its `research-validation` environment, `COMMUNITY_URL` and `VALIDATION_PROJECT` variables, and protected self-hosted runner with the credential and trusted rule at the paths in the example. The workflows for both CI providers execute the [same controller script](../examples/validation-services/run.sh) from the operator checkout. That script needs the prescribed verification image and Docker on the validation host.
5. The networked controller downloads the released inputs and keeps the identity and sealed receipt. The offline executor reads the private exchange volume. It receives no platform database, credential or Docker socket. Built-in rules handle member files as data. Unsupported local isolation fails the check. Physical computation can repeat after process loss. Reconcile the business outcome using the original attempt, digest and idempotency key.

For multiple projects run the pool from the release source directory once the host variables, identity and rule files are prepared:

```sh
docker compose -f deploy/controller.yaml -f deploy/controller-pool.yaml config --quiet
docker compose -f deploy/controller.yaml -f deploy/controller-pool.yaml up -d
docker compose -f deploy/controller.yaml -f deploy/controller-pool.yaml logs --tail 50 controller rule-executor
```

## Diagnose an attempt

| Symptom | Operator action |
| --- | --- |
| Queued, idle or apparently offline | In **执行器监控**, compare last contact, project grant, rule digest, requested resources, project allocation and total free slots. Configured or reserved capacity describes scheduling. Measure CPU and memory on the host. |
| Running, waiting for executor | Correlate project, run ID, request digest and local process observation. Check both controller and executor logs, exchange volume ownership, toolchain and wall-clock allowance. |
| Timeout, cancellation or revoked identity | Read the final receipt and release of the reservation in the project monitor. Check the deadline and current authority before requesting a fresh validation. |
| Repeated connection or local storage failure | Stop the affected controller before manual recovery. Preserve its private spool and exchange volume, fix permissions, free space or restore the correct credentials. Inspect available attempts with the command below. Resume only the original binding if still valid. Confirm an unknown finish with the server. |

```sh
python3 -m research.controller_recovery --spool "$SPOOL" list
python3 -m research.controller_recovery --spool "$SPOOL" resume "$ATTEMPT_KEY"
```

## Develop a rule

Use a general contract with `checks: []` for a human-reviewed task. A local single-file rule is an operator-installed Python adapter named `<id>--<version>.py`, installed in `AI4SCI_VALIDATORS` at the API and local worker. Publish the contract against the version reported by the project's `validators` action. A rule implements `research.validator/v1` and reads one JSON object from stdin containing `subject`, `parameters` and `artifact` (logical path, digest and base64). Write one JSON response to stdout with the same protocol and subject, `outcome`, `reason`, `scope`, `limitations` and optional `measurements`. See the [implemented sample](../research/installed_validators/oscillator-energy--1.py) and [contract tests](../tests/test_research_contract.py).

For a multi-file or long-running rule use an authorized external service. The rule receives a directory of released files as its argument and prints a result JSON with outcome, reason, scope, limitations and optional measurements. The controller verifies the rule digest and binds its result to the original request. Review the [runnable multi-file example](../examples/validation-services/sample_rule.py). Test a known pass, scientific failure, malformed input and infrastructure failure before offering the rule to projects. Keep the old implementation available for fixed historical contracts. A machine result covers only its declared test. Expert review, adoption and publication remain separate decisions.
