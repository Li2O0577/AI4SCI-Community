# 小型科研社区安装与值守手册

[English](OPERATIONS.en.md) · [文档索引](INDEX.md)

受邀试点可从一台 2 vCPU、4 GiB 内存、20 GiB 本地 SSD 的 Linux 主机起步。这个建议配置供 API、TLS 及一个可信验证进程使用，初始验证名额设为 1。按实际材料留存量、历史记录、恢复所需临时空间和独立备份安排磁盘。已有合成负载覆盖过两个项目、1,000 项目录任务、16 名模拟成员。增加并发前应在目标主机复测。规模实测

原生示例适用 Debian/Ubuntu、systemd、CPython 3.12+、venv、支持 JSON 的 SQLite、OpenSSL 3、libseccomp2、NGINX 和 curl。容器方案要求 Linux/amd64、支持 BuildKit 的 Docker Engine、Compose v2.20+ 和 cgroup v2。将 SQLite 写库放在支持锁、硬链接、fsync 和回滚日志的本地文件系统。部署主机、管理员安装的规则属于信任边界。成员附件按数据处理。HTTP 仅监听回环，对选定客户端开放 TLS。

## 原生 Linux

若手头只有源码，可用普通账户在源码根目录构建本机安装所需的 wheel。构建需要 CPython 3.12、venv 和能取得 `setuptools>=77` 等构建工具的包源。下方生成的校验清单用于核对本机构建结果，源码来源需另行核对。

```bash
CANDIDATE=$(mktemp -d)
python3.12 -m venv "$CANDIDATE/build-env"
"$CANDIDATE/build-env/bin/python" -m pip wheel --no-deps --wheel-dir "$CANDIDATE" .
(cd "$CANDIDATE" && sha256sum ./*.whl > SHA256SUMS)
```

继续使用上一步生成的 CANDIDATE 目录。以下命令适用于新站点，需有 sudo 权限。服务账户持有业务文件，安装用户管理程序。预先为选定域名取得证书链和私钥。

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

将域名解析到服务入口，为受邀网络开放 TCP 8443。`CERT_DIR` 指向存放 `fullchain.pem` 和 `privkey.pem` 的私有目录。随包 NGINX 以低权限账户监听 8443、转发到 127.0.0.1:8741，使用独立的临时目录。已有站点代理也可在 443 终止 TLS，参照[代理配置](../deploy/nginx.conf)的大小与超时限制转发到同一回环地址。

```bash
sudo install -d -m 0750 -o root -g www-data /etc/ai4sci/tls
sudo install -m 0640 -o root -g www-data "$CERT_DIR"/{fullchain,privkey}.pem /etc/ai4sci/tls/
sed 's@/run/tls/@/etc/ai4sci/tls/@g' deploy/nginx.conf | sudo install -m 0644 /dev/stdin /etc/ai4sci/nginx.conf
sudo install -m 0644 deploy/systemd/ai4sci-{api,tls}.service /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/ai4sci-{api,tls}.service
sudo systemctl daemon-reload
sudo systemctl enable --now ai4sci-api ai4sci-tls
```

设置 `URL=https://你的域名:8443`。在信任颁发机构的客户端运行 `curl -fsS "$URL/live"` 和 `curl -fsS "$URL/ready"`。私有 CA 可加 `--cacert /path/to/ca.pem`。通过私密渠道交接运维凭据，登录 `$URL/community-admin` 建项目，将该操作建立的首位项目管理员凭据交接本人，由其邀请成员、授予角色。新专题可在同一社区继续建立。共享验证服务仍需每个项目单独授权和持有相应身份。

日常使用 `sudo systemctl status ai4sci-api ai4sci-tls` 查状态，`sudo journalctl -u ai4sci-api -u ai4sci-tls --since '1 hour ago'` 看近期日志，`sudo systemctl restart ai4sci-api ai4sci-tls` 重启。停服用 `sudo systemctl stop ai4sci-tls ai4sci-api`。续证时重新安装证书和私钥，运行 `sudo -u www-data /usr/sbin/nginx -e stderr -t -c /etc/ai4sci/nginx.conf`，然后 `sudo systemctl reload ai4sci-tls`，从外部客户端验证新证书。

本机项目启用异步数据检查时，设 `PROJECT` 为已经建立的项目标识，为可信 worker 建专用身份。它与 API 共用本机受控数据库和代次，在私有网络命名空间运行。状态出现当前 worker 的有效联系后开始派工。

```bash
sudo install -d -m 0700 -o ai4sci -g ai4sci /srv/ai4sci-secure/worker
svc "$BIN/ai4sci-community" --state "$STATE" worker-token "$PROJECT" checker-service --token-file "/srv/ai4sci-secure/worker/$PROJECT.token" --ttl 86400
sudo install -m 0644 deploy/systemd/ai4sci-worker@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now "ai4sci-worker@$PROJECT"
svc "$BIN/ai4sci-community" --state "$STATE" worker-status "$PROJECT" checker-service --require worker
```

首次启动等待有效心跳后再核对。普通换发使用相同的 worker-token 命令及文件名。停服或退役时每个项目实例需分别停止或禁用。

## Docker Compose

使用匹配版源码，升级时保留同一 Compose 项目名。将 `deploy/env.example` 复制到部署者独占的新 `deploy/.env`。`TLS_DIR` 填证书目录的宿主绝对路径，授权容器映射后的 UID 101 读取证书链与私钥。`WORKER_PROJECT` 填首个项目标识。默认入口为 127.0.0.1:8443。校验证书和访问权限后才将 `BIND_IP` 改成目标主机接口并公布域名。API 与 worker 使用映射 UID 10001，业务、含见证的权威库、worker 凭据分别使用持久卷。

```bash
umask 077
cp -n deploy/env.example deploy/.env
export COMMUNITY_ENV="$PWD/deploy/.env" COMPOSE_PROJECT_NAME=ai4sci-pilot
# 编辑新建的 .env，填本站路径、端口、项目和镜像。
set -a
. "$COMMUNITY_ENV"
set +a
export COMMUNITY_NAME='Research Community'
dc() { bash deploy/community.sh compose "$@"; }
dc config --quiet
```

初始化会从当前源码构建应用镜像，并在需要时拉取配置指定的基础镜像及 TLS 镜像。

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

每次使用新建的私有交接目录，两个凭据分别只交给对应持有人。初始化中断时先核对容器、库和凭据文件，从已完成的断点接续[单步初始化命令](DEPLOY.md)。常规停机和启动使用 `bash deploy/community.sh stop`、`bash deploy/community.sh up`，保留原卷。启动后从 TLS 重查 /ready、核对 worker 最近一次有效轮询。其他专题可从现有运维工作台建立。

## 独立验证机与日常监控

先配置一个已审核规则和一个执行名额。登记独立服务、规则版本与摘要、执行环境，并给每个项目分配专用 verifier 身份及额度。验证机使用对应版本的应用镜像、社区 CA、私有控制器暂存目录、只读项目凭据、已批准的规则及隔离执行器。联网控制器只通过 HTTPS 访问社区，离线执行器接收获准材料。详见[独立控制器安装、projects.json 及资源配置](VALIDATION_SERVICES.md#多项目并发控制器)。在验证机实际运行账户及可写的交换目录下预检。

```bash
ai4sci-preflight --role executor --directory /var/lib/validation-exchange --concurrency 1 --memory-mib 64
```

增加名额前核对实际硬件、服务总额及各项目额度。在运维工作台核对等候原因、预留量、服务联系时间、run ID 与回执。实际 CPU、内存由验证机的 OS 或 `docker stats --no-stream` 观测。/live 失败先查网络、代理与证书。/ready 失败检查磁盘空间、写权限、权威库、见证和活动代次。作业长期停滞时核对原 run、固定请求及回执，再按步骤恢复。[验证器监控和故障处置](VALIDATION_SERVICES.md)

## 备份、升级、恢复与卸载

以下沿用原生安装中的变量、服务账户和函数。`BACKUP` 指向私有可写备份父目录下**尚不存在**的目录。另存一份受控异机备份。独立保管最新一致的权威库**及其见证**、证书、配置、软件版本、批准的规则、凭据及控制器暂存。默认见证为 `$AUTH.witness`。业务快照无法单独证明后来发生的撤权。使用一致文件系统快照，或停止所有写入后将权威库与见证作为一组复制。

```bash
ops() { svc "$BIN/python" -I -m research.ops "$@"; }
ops backup "$STATE" "$BACKUP"
ops check-backup "$BACKUP" "$AUTH"
```

**升级。** 暂停入口、外发适配器和全部验证进程。制作并检查新备份，保留旧运行环境。在新 venv 离线安装已核对的新 wheel，确保服务账户可读，将已安装的 API、worker 和可选 GitHub 同步单元的 ExecStart 一起改指新 venv 的对应程序，并更新 `BIN`。Compose 更新原站点配置里的镜像引用。执行 `ops upgrade "$STATE"`，再次执行核对 `changed=false`。原生服务先 `systemctl daemon-reload` 再启 API 与 TLS。核对 /ready、已知成果、角色及在途尝试，再重启验证服务。保留原暂存以对账未知回执。schema 1 与迁移中断见[恢复手册](RECOVERY.md)。

**恢复。** 停止写入端、worker 及外发进程。在未占用的目标运行 `ops restore "$BACKUP" /srv/ai4sci/recovered "$AUTH"`。成功后代次切换，旧实例失效。在 `/etc/default/ai4sci-api` 写入 `AI4SCI_STATE=/srv/ai4sci/recovered`，同步将运维变量 `STATE` 指向该目录。重启 API/TLS。逐项核对历史证据、撤权和旧令牌失效，只为仍有资格的参与者换发，验证服务改接新状态后再启用。在重新开放外发前对账已发出的请求。切换中断时按[就绪目录核对步骤](RECOVERY.md#恢复切换中断时)判定当前实例。

**Compose 的数据操作。** 状态和权威库路径分别为 `/var/lib/research/state` 和 `/var/lib/research-authority/authority.db`。将 `BACKUP_PARENT` 设为宿主机受保护备份存储上的**绝对路径**，例如 `BACKUP_PARENT=/srv/ai4sci-backups`。无 UID 重映射的 rootful Docker 主机可执行 `sudo install -d -m 0700 -o 10001 -g 10001 "$BACKUP_PARENT"`。启用重映射时，将权限授予对应的宿主账户。沿用站点正在使用的卷。示例为 `dc run --rm --no-deps -v "$BACKUP_PARENT:/backup" --entrypoint python3 api -m research.ops backup /var/lib/research/state /backup/snapshot1`。运行 `dc run --rm --no-deps -e TMPDIR=/var/lib/research -v "$BACKUP_PARENT:/backup:ro" --entrypoint python3 api -m research.ops check-backup /backup/snapshot1 /var/lib/research-authority/authority.db` 校验。TMPDIR 让演练所需整份临时副本使用业务卷的剩余空间，默认容器 /tmp 仅 32 MiB。停服后用新镜像执行 `upgrade /var/lib/research/state`，用原 Compose 项目名重启。正式恢复仍使用原项目名和卷。以下命令在**所有写入端已经停止、备份通过 check-backup、磁盘足以保留两份数据**时执行。在业务卷内保留旧目录，将快照恢复至 Compose 一直使用的标准路径。若已有 state-before-restore，另择未占用的保留名称。

```bash
bash deploy/community.sh stop
dc run --rm --no-deps --entrypoint sh api -ec 'cd /var/lib/research; test ! -e state-before-restore; mv state state-before-restore'
dc run --rm --no-deps -v "$BACKUP_PARENT:/backup" --entrypoint python3 api -m research.ops restore /backup/snapshot1 /var/lib/research/state /var/lib/research-authority/authority.db
dc up -d --wait api
dc up -d --wait tls
```

核对活动代次及历史后重新签发社区运维和仍获授权的人员身份。按[verifier 换发步骤](DEPLOY.md)显式使用 `--authorize`，再执行 `bash deploy/community.sh up`。若恢复中断，两份目录均须保留，依[恢复手册](RECOVERY.md)判定就绪目录后再开放入口。

**卸载软件。** 先备份并校验，停适配器和 worker。原生执行 `sudo systemctl disable --now ai4sci-tls ai4sci-api`，移除这两个已安装的单元文件并执行 `sudo systemctl daemon-reload`。用 `sudo "$BIN/pip" uninstall ai4sci-community` 卸载专用 venv 中的软件。Compose 先执行 `bash deploy/community.sh stop`，再执行 `dc --profile shared-verification --profile shared-provision down`。按社区留存决定保管持久卷、权威、签名材料与备份。彻底退役时另行撤销外部凭据。
