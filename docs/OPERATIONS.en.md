# Install and operate a small research community

[中文](OPERATIONS.zh.md) · [Documentation index](INDEX.md)

Use one Linux host for the community SQLite writer. A starting budget for an invited pilot is 2 vCPUs, 4 GiB RAM and 20 GiB of local SSD, with backups on separate storage. This is a planning estimate. It covers the API, TLS and a small trusted worker, with one initial verification slot. Size storage for retained submissions, history, backups and temporary space during restore. Benchmark on the target disk before increasing concurrency. Prior synthetic trials covered two projects, 1,000 directory tasks and 16 simulated members. Scale observations

The native path below uses Debian/Ubuntu with systemd, CPython 3.12+, venv, SQLite JSON functions, OpenSSL 3, libseccomp2, NGINX and curl. Compose requires Linux/amd64, Docker Engine with BuildKit, Compose v2.20+ and cgroup v2 limits. Use local filesystems with reliable locking, hard links, fsync and SQLite rollback journals. The privileged host and installed rules are trusted. Member files are data. Keep raw HTTP on loopback and restrict the TLS port to the intended clients.

## Native Linux

For a source-only installation, build a wheel from the source root as a regular user. This requires CPython 3.12, venv and a package source for build tools including `setuptools>=77`. The local manifest checks your own build output. Verify source provenance separately.

```bash
CANDIDATE=$(mktemp -d)
python3.12 -m venv "$CANDIDATE/build-env"
"$CANDIDATE/build-env/bin/python" -m pip wheel --no-deps --wheel-dir "$CANDIDATE" .
(cd "$CANDIDATE" && sha256sum ./*.whl > SHA256SUMS)
```

Continue with the CANDIDATE directory created above. The installer owns executable code and the service account owns writable state. These commands assume a fresh site, Bash, sudo access and a certificate and key matching your chosen DNS name.

```bash
(cd "$CANDIDATE" && sha256sum -c SHA256SUMS)
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin ai4sci
sudo install -d -m 0755 /opt/ai4sci /etc/ai4sci
sudo install -d -m 0700 -o ai4sci -g ai4sci /srv/ai4sci /srv/ai4sci-secure
sudo sh -c 'umask 022; exec "$1" -m venv /opt/ai4sci/venv' sh "$(command -v python3.12)"
BIN=/opt/ai4sci/venv/bin
sudo sh -c 'umask 022; "$@"' sh "$BIN/pip" install --no-index --no-deps "$CANDIDATE"/*.whl
STATE=/srv/ai4sci/state
AUTH=/srv/ai4sci-secure/authority.db
svc() { (cd / && sudo -u ai4sci -- "$@"); }
svc "$BIN/ai4sci-preflight" --directory /srv/ai4sci
svc "$BIN/ai4sci-community" --state "$STATE" init --community 'Research Community' --authority "$AUTH"
svc "$BIN/ai4sci-community" --state "$STATE" community-operator operator --token-file /srv/ai4sci-secure/operator.token --ttl 86400
```

Point the site's DNS name at the deployment. Set `CERT_DIR` to the protected directory containing `fullchain.pem` and `privkey.pem`. Open TCP 8443 only for authorized networks. The supplied unprivileged NGINX service listens on 8443 and connects to HTTP on 127.0.0.1:8741. It uses a private temporary directory. An existing site proxy can instead terminate TLS on 443 and proxy to the same loopback address using the limits in [nginx.conf](../deploy/nginx.conf).

```bash
sudo install -d -m 0750 -o root -g www-data /etc/ai4sci/tls
sudo install -m 0640 -o root -g www-data "$CERT_DIR"/{fullchain,privkey}.pem /etc/ai4sci/tls/
sed 's@/run/tls/@/etc/ai4sci/tls/@g' deploy/nginx.conf | sudo install -m 0644 /dev/stdin /etc/ai4sci/nginx.conf
sudo install -m 0644 deploy/systemd/ai4sci-{api,tls}.service /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/ai4sci-{api,tls}.service
sudo systemctl daemon-reload
sudo systemctl enable --now ai4sci-api ai4sci-tls
```

Set `URL=https://your-domain:8443`. From a client that trusts the issuing CA, run `curl -fsS "$URL/live"` and `curl -fsS "$URL/ready"`. Use `--cacert /path/to/ca.pem` for a private CA. Hand off the operator credential privately. Open `$URL/community-admin`, create a named project, and hand its first project administrator the credential from that operation. That administrator invites members and assigns roles. Repeat for additional projects. Separate project credentials and grants even when one service serves both.

Use `sudo systemctl status ai4sci-api ai4sci-tls`, `sudo journalctl -u ai4sci-api -u ai4sci-tls --since '1 hour ago'`, and `sudo systemctl restart ai4sci-api ai4sci-tls`. Stop ingress first using `sudo systemctl stop ai4sci-tls ai4sci-api`. On certificate renewal install the two new files, run `sudo -u www-data /usr/sbin/nginx -e stderr -t -c /etc/ai4sci/nginx.conf`, then `sudo systemctl reload ai4sci-tls` and verify HTTPS from a client.

For asynchronous local checks, set `PROJECT` to an existing project ID and provision the trusted verifier below. It uses the local state and authority inside a private network namespace. Start dispatching when worker-status reports the current credential online.

```bash
sudo install -d -m 0700 -o ai4sci -g ai4sci /srv/ai4sci-secure/worker
svc "$BIN/ai4sci-community" --state "$STATE" worker-token "$PROJECT" checker-service --token-file "/srv/ai4sci-secure/worker/$PROJECT.token" --ttl 86400
sudo install -m 0644 deploy/systemd/ai4sci-worker@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now "ai4sci-worker@$PROJECT"
svc "$BIN/ai4sci-community" --state "$STATE" worker-status "$PROJECT" checker-service --require worker
```

Allow time for the first heartbeat before checking. Renew using the same worker-token command and path. Stop or disable each project’s worker unit during maintenance or retirement.

## Compose

Use the matching checkout, keep the same Compose project name across upgrades, and protect the env file. Copy `deploy/env.example` to a new, operator-owned `deploy/.env`. Set `TLS_DIR` to the absolute host certificate directory. Give mapped UID 101 read access to its chain and private key. Set `WORKER_PROJECT` to the first project ID. The default listener is 127.0.0.1:8443. Set `BIND_IP` to the desired host interface and publish DNS only after the TLS and access checks. App and worker run under mapped UID 10001. State, authority with witness, and worker credentials live in separate persistent volumes.

```bash
umask 077
cp -n deploy/env.example deploy/.env
export COMMUNITY_ENV="$PWD/deploy/.env" COMPOSE_PROJECT_NAME=ai4sci-pilot
# Edit the new .env with the site-specific paths, port, project and image.
set -a
. "$COMMUNITY_ENV"
set +a
export COMMUNITY_NAME='Research Community'
dc() { bash deploy/community.sh compose "$@"; }
dc config --quiet
```

Initialization builds the application image from this source and fetches the configured base and TLS images as needed.

```bash
bash deploy/community.sh init
HANDOFF=$(mktemp -d "$HOME/ai4sci-handoff.XXXXXXXX")
( set -e
  for item in bootstrap-admin community-operator; do
    dc cp "api:/tmp/$item.token" "$HANDOFF/$item.token"
    chmod 0600 "$HANDOFF/$item.token"
    dc exec -T api rm "/tmp/$item.token"
  done
)
bash deploy/community.sh status
bash deploy/community.sh logs
dc exec -T api python3 -m research --state /var/lib/research/state worker-status "$WORKER_PROJECT" checker-service --require worker
```

Use an **unused private handoff directory** for these copies. Deliver each credential only to its intended person. If init is interrupted, inspect services, state and credential files and resume from the last completed [individual bootstrap command](DEPLOY.md). For a regular stop/start use `bash deploy/community.sh stop` followed by `bash deploy/community.sh up`. These retain volumes. Verify /ready over TLS and the current worker heartbeat. For another project at the same site, use the existing community administration page.

## Verification host and routine checks

Start with one approved rule and one slot. Register the independent service, exact rule version/digest and execution environment. Grant each project its own verifier identity and resource cap. On a separate Linux verification host use the same application image, the correct community CA, a private controller spool, read-only project credentials, approved rules and an isolated executor. A network controller contacts the community over HTTPS. The offline executor receives only authorized input. Use the [controller installation, projects.json and resource settings](VALIDATION_SERVICES.md). Preflight on this host with its actual account and writable exchange directory:

```bash
ai4sci-preflight --role executor --directory /var/lib/validation-exchange --concurrency 1 --memory-mib 64
```

Only raise slots when the host and service/project limits allow it. Check the administrator's queue, blocking reason, reserved capacity, recent contacts, run ID and receipt. Use OS metrics or `docker stats --no-stream` on the worker host for actual CPU and memory. Diagnose /live failures at the listener or TLS layer. For /ready failures check writable storage, space, authority, witness and active generation. For stuck jobs reconcile the run and frozen request before using the documented recovery operation. [Verifier handoff and monitoring](VALIDATION_SERVICES.md)

## Backup, upgrade, restore and uninstall

The commands below use the native variables and service account established above. `BACKUP` is a **new** directory under a private, writable backup parent. Retain snapshots on separate protected storage. Independently preserve the latest consistent authority **and witness** as a pair, the certificate, configuration, current image/wheel, approved rules, identities and controller spools. The default witness is `$AUTH.witness`. A research backup alone cannot recover later revocations. Use a consistent filesystem snapshot or stop all writers before copying authority and witness together.

```bash
ops() { svc "$BIN/python" -I -m research.ops "$@"; }
ops backup "$STATE" "$BACKUP"
ops check-backup "$BACKUP" "$AUTH"
```

For **upgrade**, pause ingress, outgoing adapters and all validation workers. Make and check a fresh backup, and preserve the old runtime. Install the verified new wheel in a separate venv with world-readable runtime files, update ExecStart in all installed application units (API, worker and optional GitHub sync) to the corresponding executables in that environment, and set `BIN` accordingly (Compose: update the image refs in the persistent site configuration). Run `ops upgrade "$STATE"`, repeat to verify `changed=false`, then restart with `systemctl daemon-reload`, the API and TLS. Check /ready, a known evidence record, grants and pending attempts before restarting workers. Preserve the original spool for receipt reconciliation. Schema 1 and failed migrations are covered in [Recovery](RECOVERY.md).

For **restore**, stop all writers and adapters. Run `ops restore "$BACKUP" /srv/ai4sci/recovered "$AUTH"` with an unused target. This activates a new generation and fences the old instance. Set `AI4SCI_STATE=/srv/ai4sci/recovered` in `/etc/default/ai4sci-api` and set `STATE` to the same directory for all maintenance commands. Restart the API and TLS. Verify retained records, revoked authority and old-token rejection. Reissue only reviewed identities, reconnect workers to the new state and reconcile external actions before enabling them. If a restore loses its final acknowledgement, determine the active directory using [the readiness procedure](RECOVERY.md#恢复切换中断时).

With **Compose**, the state and authority arguments are `/var/lib/research/state` and `/var/lib/research-authority/authority.db`. Set `BACKUP_PARENT` to an **absolute host path** on protected backup storage (for example, `BACKUP_PARENT=/srv/ai4sci-backups`). On a rootful host without user-namespace remapping, create it with `sudo install -d -m 0700 -o 10001 -g 10001 "$BACKUP_PARENT"`. With UID mapping grant the equivalent mapped account access. Use the running site’s volumes. For example, run `dc run --rm --no-deps -v "$BACKUP_PARENT:/backup" --entrypoint python3 api -m research.ops backup /var/lib/research/state /backup/snapshot1`, then verify with `dc run --rm --no-deps -e TMPDIR=/var/lib/research -v "$BACKUP_PARENT:/backup:ro" --entrypoint python3 api -m research.ops check-backup /backup/snapshot1 /var/lib/research-authority/authority.db`. TMPDIR gives the rehearsal room for the full temporary copy on the business volume (the default container /tmp is 32 MiB). After stopping all services, run `upgrade /var/lib/research/state` with the new image, then start with the original Compose project name. For an actual restore keep the site's existing volumes and project name. Proceed only after stopping **all writers**, verifying the backup and ensuring the business volume has room for both copies. Retain the original directory and restore to the path already configured in all containers. If state-before-restore already exists, choose a different unused retention name.

```bash
bash deploy/community.sh stop
dc run --rm --no-deps --entrypoint sh api -ec 'cd /var/lib/research; test ! -e state-before-restore; mv state state-before-restore'
dc run --rm --no-deps -v "$BACKUP_PARENT:/backup" --entrypoint python3 api -m research.ops restore /backup/snapshot1 /var/lib/research/state /var/lib/research-authority/authority.db
dc up -d --wait api
dc up -d --wait tls
```

Verify the active generation and scientific history, issue a new operator credential and reissue reviewed personnel credentials. Follow the [worker renewal procedure](DEPLOY.md) with explicit `--authorize` and start it using `bash deploy/community.sh up`. If restore is interrupted keep both directories and determine readiness before reopening ingress. [Recovery](RECOVERY.md)

To retire a native service, take and verify a backup, stop adapters/workers and run `sudo systemctl disable --now ai4sci-tls ai4sci-api`. Remove only their installed unit files and run `sudo systemctl daemon-reload`. The dedicated venv may then be uninstalled with `sudo "$BIN/pip" uninstall ai4sci-community`. For Compose use `bash deploy/community.sh stop` and `dc --profile shared-verification --profile shared-provision down`. Keep volumes, authority, backups and signing material according to the community's retention policy. After decommissioning, revoke external credentials separately.
