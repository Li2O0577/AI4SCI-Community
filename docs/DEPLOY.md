# 单节点部署与值守手册

标准安装与卸载、原生 systemd 单元、双语值守路径见[中文运维手册](OPERATIONS.zh.md)和[English operations](OPERATIONS.en.md)。下文保留逐步初始化及 verifier 的专项操作。

**支持边界。** 原生路径适用于 Linux、CPython 3.12、SQLite JSON 函数和 libseccomp.so.2。GitHub App 签名使用 openssl 命令。当前容器锁定 Linux/amd64，部署验收要求 cgroup v2 的 CPU、内存和 PID 控制器可用。API 监听回环地址，NGINX 在同一网络命名空间终止 TLS，只有 TLS 端口映射到宿主。使用本地有持久同步写保证的磁盘运行 SQLite。生产科研仓库的合并权限需要现场测试。受保护队列、分离部署和接入步骤见部署联调手册。多主机共享写入、网络文件系统和任意成员代码执行超出当前部署范围。

## 从一份干净源码初始化

首次初始化须为业务库、权威库和连续性见证指定独立的新文件，避开各数据库的 SQLite 旁文件名（-journal、-wal、-shm）。已有恢复日志须随所属数据库保留。安装器先在各目标的同一文件系统中生成并检查新数据库，最后发布 `authority.path`。签名程序失败时可修复环境后原样重试。如果主机恰在发布文件名时断电，请保留现有文件，核对是否已有就绪实例。仅在确认是从未启用的新部署时，才改用全新的路径初始化；运行过的实例按[恢复手册](RECOVERY.md)处理。

原生：

```sh
umask 077
mkdir -p /srv/ai4sci-secure
python3 -m research --state /srv/ai4sci/state init --community 'Community name' --authority /srv/ai4sci-secure/authority.db
python3 -m research --state /srv/ai4sci/state project pilot
python3 -m research --state /srv/ai4sci/state serve --port 8741
```

由系统管理员预先创建并移交以上目录给专用低权限服务用户，源码与可信 checker 归部署人员维护。维护者选定证书，将 NGINX 配置中的证书与私钥位置指向本实例；默认 `/run/tls/fullchain.pem`、`/run/tls/privkey.pem`。`nginx -t -c /absolute/path/to/deploy/nginx.conf` 通过后启动代理。长期运行应交给主机的服务管理器，失败自动重启、受控滚动日志、限制进程数与内存。

Compose（支持 BuildKit 的 Docker Engine，Docker Compose v2.20+ 或 v5，宿主等待健康依赖）：

```sh
cp deploy/env.example deploy/.env
# 先按下文完成证书与地址配置
dc() { docker compose --env-file deploy/.env -f deploy/compose.yaml "$@"; }
dc --profile verification --profile provision config --quiet
dc build api
dc run --rm --no-deps api init --community 'Community name' --authority /var/lib/research-authority/authority.db
dc run --rm --no-deps api project pilot
dc up -d --wait api tls
dc ps
```

1. 设置 `TLS_DIR`（建议绝对路径），存放完整证书链与对应私钥。主机上的凭据目录由管理员保护，只授权容器映射后的 UID 101 读取证书文件。默认 `127.0.0.1:8443`；对外开放前配置域名、证书与防火墙，由管理员明确选定 `BIND_IP` 和 `TLS_PORT`。定期续证、检查到期日，替换证书后执行 `dc exec tls nginx -t` 和 `dc exec tls nginx -s reload`。
2. 使用 `dc exec api python3 -m research --state /var/lib/research/state member pilot alice lead --token-file /tmp/alice.token` 创建短期人员凭据，其他成员按同样入口分别选择 member、reviewer、integrator、observer。以 `umask 077` 建立私有目录，再使用 `dc cp api:/tmp/alice.token /private/handoff/alice.token`；核对权限、通过社区选定的私密渠道交本人后，清理容器临时副本。此命令也适用于首次引导或运维恢复。日常申请、邀请、角色调整和换发可在「成员与身份」操作。每份凭据采取唯一新文件名。长期私钥、成员模型密钥和承载身份的数据库须排除在日志、研究导出和源码之外。
3. 异步验证使用 `WORKER_PROJECT` 对应项目。用 `dc run --rm --no-deps provision-worker` 初次签发专用凭据，启动 `dc --profile verification up -d --wait worker`。凭据卷对 worker 只读。可信协调进程无外网，读写本实例的业务、权限与连续性见证。只有证书材料进入受限 checker 子进程。值班人员按下节换发和探测。
4. 操作上优先分配三处数据：`research` 业务卷、独立保留的 `authority` 权限／恢复代次／副作用账本卷，以及 `worker-identity` 受控凭据卷。GitHub 安装私钥及 webhook 密钥按需只读挂载给确有需要的适配器进程，文件对其运行用户可读且模式为 0600 或 0400。检查原始导出时使用已授权人员入口。不要把 `docker compose down --volumes` 用在持久实例。
5. Compose 中服务以无特权用户运行，无 capabilities、禁止提升权限、只读根文件系统、限额临时目录、CPU、内存和进程数。宿主本身、属主与高权限部署人员属于信任边界。将 Linux 主机与 Docker Engine 更新到本社区支持的版本，保留旧镜像和源码用于演练。发行包尚未通过独立社区管理员安装验收。

完成初始化后，管理员可为专家、成员、审阅者和整合者发放相应凭据。访问服务根路径进入工作台，按[通用科研社区操作手册](GENERAL_PLATFORM.md)建立自己的研究专题、配置模板及验证器、分派工作并公开进展。

## Verifier 值班与换发

本手册原生服务状态目录为 `/srv/ai4sci/state`，权限库为 `/srv/ai4sci-secure/authority.db`。Compose 容器内对应 `/var/lib/research/state` 与 `/var/lib/research-authority/authority.db`。演示命令在自己的临时目录中运行。换发由掌握部署 OS 身份的维护者执行，服务容器只读凭据，应用成员无权换发。

| 要观察的事实 | 检查与处置 |
| --- | --- |
| HTTPS 到 API 存活 | 从独立客户端验证证书后 GET `/live`。连接失败先检查代理、网络、证书和 API 进程。 |
| 数据库可提供服务 | GET `/ready` 同时验证业务库、活动代次、权威和见证。503 时暂停写入，按恢复手册定位原因。 |
| worker 能否领取 | 在 API 容器中运行下列 `worker-status` 命令。最近 30 秒内同一代次、同一项目、同一当前凭据成功轮询，且凭据仍有效时才返回 available。正常 worker 每两秒轮询，空闲时约十秒更新一次观察记录。 |
| 队列是否推进 | 检查 queued、running、expired_leases、最老待办时间、最近准入及完成时刻。idle 表示队列已空；awaiting_progress 表示有新待办尚无进展；recent_progress 表示最近有准入或报告；超 30 秒有待办而无近期进展标为 stalled。项目级近期进展仍可能掩盖一项长期停滞，需同时监视最老待办的年龄。 |
| 凭据是否临期 | `--warn-before 3600 --require credential` 在到期前一小时起返回非零。用 OS 监控每分钟执行并通知值班人。检查数据库失败同样返回非零。 |

```sh
dc exec -T api python3 -m research --state /var/lib/research/state worker-status pilot checker-service
dc exec -T api python3 -m research --state /var/lib/research/state worker-status pilot checker-service --warn-before 3600 --require credential
dc exec -T api python3 -m research --state /var/lib/research/state worker-status pilot checker-service --require queue
dc run --rm --no-deps provision-worker
dc --profile verification ps worker
```

Compose 默认 TTL 86400 秒。在有待办时，先等待在途作业完成再换发；若任务不断进入，可选维护窗口停收新验证请求。执行换发命令会立刻使旧凭据失效。不必重启 worker，它在下次轮询时重新打开凭据文件。先前运行的作业若在提交报告前遭换发，会在 20 秒租约到期后重试并按现行准入额度计量。重复运行同一命令可再次换发。若签发事务已提交而原子改名中断，重试会接续发布私有同卷的 `.pending` 副本；不得删除该文件或公开凭据卷。到期后轮询暂停领取，续签后队列自动继续。撤权或恢复后，普通换发会失败，维护者审核仍有工作授权后显式带 `--authorize`，并按恢复手册对账。单独运行 `--require worker` 等待新凭据的有效轮询，再比对最近完成时间、报告和预算。

原生命令如下。凭据目录必须由服务账户独占写入。

```sh
install -d -m 0700 /srv/ai4sci-secure/worker
python3 -m research --state /srv/ai4sci/state worker-token pilot checker-service --token-file /srv/ai4sci-secure/worker/worker.token --ttl 86400
python3 -m research --state /srv/ai4sci/state worker-status pilot checker-service --require worker
```

Compose 撤权后的**人工重新授权**使用 `dc run --rm --no-deps provision-worker worker-token pilot checker-service --token-file /var/lib/research-worker/worker.token --ttl 86400 --authorize`，将示例项目换为实际值。凭据换发、吊销和人工重新授权会留下独立权限记录。验证服务状态命令输出的是时间、状态与计数，状态数据只在可信运维入口读取。支持运行中 schema 2 实例，首次专用 worker 轮询时在业务库追加每个项目／主体一行的健康观察；既有 M1 升级、研究报告及 HTTP 协议仍使用原入口。

本地可执行短 TTL 演练见 `python3 -m unittest -v tests.test_worker_service`，其中实际运行一个后台 worker 和数据型 checker，保留同一 worker 进程跨过三秒凭据到期、补发和作业完成。GitHub 同步执行、积压监测和 unknown 对账由项目指定的适配器值班人负责，交接步骤见 [GitHub 运维](github.md)。

## 值守、升级和恢复

- `/live` 检查服务存活；`/ready` 要求代次、应用 schema 和权限库处于可访问状态。定期从客户端走 TLS 探测，配置磁盘余量、备份年龄和证书到期告警。单独监视待审、待验证、长期检查失败和外部 unknown，运维告警区分 `infra_error` 与数学 `fail`。使用只含演示数据的项目做合成探测。
- 备份业务数据时使用 `python3 -m research.ops backup STATE NEW_BACKUP_DIR`。运行在容器内时，用新建且可写的外部备份挂载目录执行 `dc run --rm --no-deps -v "/host/private/backup:/backup" --entrypoint python3 api -m research.ops backup /var/lib/research/state /backup/NEW_SNAPSHOT`。父目录需对映射后的 UID 10001 可写。签名清单核对数据库及产物数量和摘要。备份包含非公开证据，使用受控加密存储，并定期异机校验。
- 单独持久保存权限库、GitHub 配置和凭据、证书、部署配置与可信发行版本。业务快照不能充当最新撤权、安全删除或外部副作用记录。运维人员应为权限库提供独立耐久存储，防止同盘故障，同时保留当前最新一致副本及备份链；热复制 SQLite 文件应通过 SQLite Backup API 或在所有写入完全停止后操作。若最新权限与外发记录的完整性无法确认，保持停服。权限库遗失不能靠签新的密钥使旧快照安全恢复。按社区政策保管／过期清除历史数据；备份本身受相同访问与删除治理。
- 升级前先停止外发、API 与 worker，完成一致备份。使用 `python3 -m research.ops upgrade STATE` 执行受支持的 schema 迁移，核对旧任务／检查摘要、代次和健康探针再开放入口。M1 的旧发行若缺少该备份子命令，先停服、制作完整业务及权限数据库离线副本，并验证副本，再按项目的 schema 1→2 迁移演练升级。升级不改变已公布的研究验收条件。
- 恢复先关闭入口、适配器和所有旧 worker。在隔离的新目录执行 `python3 -m research.ops restore SNAPSHOT NEW_STATE CURRENT_AUTHORITY_DB`。成功会切换权限库中的活动恢复代次，旧服务随即失效；因此演练时必须在测试实例或完全隔离的权限库副本上进行。核对输出清单、归属、撤回和删除对象、保留记录数量与校验，确认旧租约与令牌失效后再切换目录。重新签发仍有授权的人员和 worker 凭据，保持外发关闭，由管理员逐条对账可能已执行的外部操作。无法确认的外发保持 unknown，直到人工核实。
- 勿以启动旧镜像连接已升级的活动库代替回退。遇到不兼容版本、破损快照或证据摘要错误，隔离失败目录，使用可信的匹配发行版、业务快照和当前权限账本恢复到新目录。升级／恢复后的 GitHub App 配置、密钥路径和快照时刻以后的数据损失需由管理员确认。
- 基线建议 RPO 24 小时、RTO 4 小时；由试点负责人按数据量实测并接受，两项均不能从单次演示耗时外推。磁盘耗尽前暂停领取，清理旧调试日志、转移备份，勿手工删除证据行或数据卷。

## 在 Compose 部署启用科研仓库与验证服务

使用仓库中的 deploy/research-services.yaml 叠加配置。它为 API 挂载 webhook 密钥，给单独运行的 GitHub 同步进程挂载 App 签名私钥，给 API 和本地 worker 挂载同一只读验证器目录。本地 worker 延续无网络配置。把以下主机**路径**添加到部署的环境文件；文件内容由管理员在部署机准备，供映射 UID 10001 读取。

```ini
VALIDATOR_DIR=/srv/ai4sci-secure/validators
WEBHOOK_SECRET_FILE=/srv/ai4sci-secure/github-webhook
GITHUB_KEY_FILE=/srv/ai4sci-secure/github-app.pem
```

在仓库根目录定义命令；下例中的仓库、项目和数字标识由该社区安装提供。首次绑定前取得仓库方授权并核对实际安装范围。

```sh
dc() { docker compose --env-file deploy/.env -f deploy/compose.yaml -f deploy/research-services.yaml "$@"; }
dc --profile verification --profile repository config --quiet
dc up -d --wait api tls
dc run --rm --no-deps github-sync configure --project "$PROJECT" --repo "$REPO" --repo-id "$REPO_ID" --app-id "$APP_ID" --installation "$INSTALLATION" --key-file /run/secrets/app.pem --secret-file /run/secrets/webhook
dc run --rm --no-deps github-sync sync
dc run --rm --no-deps github-sync backlog
```

将 sync 作为部署用户的周期作业，按社区的响应时间目标设置间隔，并禁止同一个 timer 并发启动。需要向科研仓库发送已授权的 Check 时才选用 sync --publish。使用 backlog 排查未处理交付和结果未知的外发请求，值班员按 [GitHub 对账手册](github.md)核对。管理员可在「运行额度」读取数据库、验证队列、有效 worker 轮询时间、科研仓库最近一次读取和近期异常。注册了适配器仅代表可供选择；真实连接成功需要实际的远端读取或验证回执。服务级日志使用 dc logs --since 1h api worker tls。

项目和社区运维凭据签发使用独立、仅本人可读的新文件。签发程序先在输出目录下的私有临时目录中写入并同步完整令牌，再以不可覆盖的硬链接发布最终文件，最后同步父目录并提交权限变更。输出目录须由签发管理员控制，文件系统须支持硬链接。已确认的事务回滚会清理本次新文件，保留已有凭据。如果签发进程崩溃或命令报告提交结果未知，先保留输出，用该凭据访问项目的 `identity` 或社区的 `overview` 确认身份。恢复实例就绪且确认该凭据已失效后，使用新的私有路径重新签发。进程断电可能留下完整但尚未提交的文件，不能仅凭文件存在判断签发成功。确认签发进程已停止并完成上述对账后，管理员可删除遗留的私有临时目录 `.credential-stage-*`。不要把令牌写入诊断日志。
