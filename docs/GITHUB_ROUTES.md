# 多专题科研仓库管理

社区运维预置研究仓库和私有文件，社区管理员在服务管理页将仓库授予专题。一个专题可使用多个仓库；同一个 GitHub App 安装可覆盖多个得到仓库所有者授权的仓库。每个数值仓库 ID 在本实例固定归属于一个专题，以便迟到的 webhook、历史接收记录和合并回执都有确定归属。任务合同及成员身份核对页面中均可选择项目内的仓库。科研自动合并默认关闭。

## 预置仓库

在 GitHub 为获授权仓库安装 App，参照 [GitHub 接入](github.md) 配置权限、事件订阅及 TLS 入口 `/hooks/github`。将 App 签名私钥和 webhook 密钥置于服务用户专用的两个目录；文件权限 0600。若两个仓库使用同一个 App，一般使用相同的 App webhook 密钥，路由仍核对签名覆盖的安装 ID 与仓库 ID。控制台只显示预置名称、仓库和安装信息。

原生部署在运行 GitHub 同步器的受信主机预置。此命令只校验本地文件和登记稳定身份，不连接 GitHub。

```bash
python3 -m research.github --state /srv/ai4sci/state profile \
  --name field-data --repo example/observations --repo-id 123456 \
  --app-id 2345 --installation 3456 \
  --key-file /run/github-keys/observations.pem \
  --secret-file /run/github-webhooks/observations
```

Docker 在已有部署中使用多仓库叠加配置，替换示例目录与 ID。基础部署所需的环境文件和 TLS 目录沿用[部署手册](DEPLOY.md)。下面的环境变量需要导出到运行脚本的 shell。两个目录必须允许容器服务账号 UID 10001 访问。API 容器只挂载 webhook 文件，同步容器另挂载 App 签名私钥目录。每次增加新 App 都可以在这两个目录预置一个新文件。

```bash
export ENABLE_GITHUB_SYNC=1
export GITHUB_PROFILE_WEBHOOK_DIR=/srv/ai4sci/github-webhooks
export GITHUB_PROFILE_KEY_DIR=/srv/ai4sci/github-keys
bash deploy/community.sh up
docker compose --env-file deploy/.env -f deploy/compose.yaml -f deploy/github-profiles.yaml \
  --profile repository run --rm --no-deps github-sync profile \
  --name field-data --repo example/observations --repo-id 123456 \
  --app-id 2345 --installation 3456 \
  --key-file /run/github-keys/observations.pem --secret-file /run/github-webhooks/observations
```

## 从工作台授权

打开社区管理员的外部服务页面，选择已预置的配置，为每个仓库建立一项服务。服务类型为 `github`、协议为 `github-app/v1`。配置与凭据引用均选同一预置名称。随后选择目标专题，创建项目授权并为每项服务选择不同的执行身份。等价的社区管理员操作如下；两个请求使用独立的 Idempotency-Key，更新时传回工作台显示的当前版本号。

| POST 路径 | 示例 JSON |
|---|---|
| `/v1/community/service-save` | `{"id":"research-data","kind":"github","protocol":"github-app/v1","version":"1","config_ref":"field-data","credential_ref":"field-data","capacity":1,"previous":0}` |
| `/v1/community/service-grant` | `{"project":"field","service":"research-data","actor":"field-data-sync","capacity":1,"active":true,"previous":0}` |

同步器独立轮询已授权仓库，最多同时协调 8 个仓库，每个仓库同时只运行一个同步和一个队列监督过程。每个轮次只向 GitHub 申请当前仓库的短期安装令牌，并实际 GET 仓库以核验稳定 ID。社区工作台显示每项服务的最近成功或错误，以及累计轮次。专题管理员的“项目运行状态”显示本专题各仓库的 webhook、外发操作和固定版本观测。权限调整时，正在网络通信的操作仍可能已经到达对端，运维应依据远端事实对账。

```bash
python3 -m research.github --state /srv/ai4sci/state watch --interval 60
python3 -m research.github --state /srv/ai4sci/state sync --project field --service research-data --pr 7
python3 -m research.github --state /srv/ai4sci/state backlog --project field --repo-id 123456
```

成员在“我的 GitHub 核对状态”旁选择正确仓库并获取限时评论文本。项目内其他仓库不会消费这次核对请求。科研任务的 GitHub 协作合同仍需指定允许的仓库，审阅、分支保护与受保护合并要求按合同执行。

## 迁移、轮换与恢复

1. 在旧 `github.json` 工作正常时备份实例及受信凭据文件。在原生部署中运行 `python3 -m research.github --state /srv/ai4sci/state migrate-legacy --name field-data` 复制旧稳定身份及本机路径。若容器切换到命名目录挂载，改为在新同步容器中运行上述 `profile`，指定相同的稳定身份及新容器路径。预置完成之前或之后、正式授权之前，旧固定配置继续工作。
2. 按前述流程在原专题登记并授权该仓库。此后路由由服务授权控制；即使撤销授权或恢复较旧的业务备份，旧 JSON 也不会再自动启用这个仓库。已有报告、创建意图、接收记录和合并事实继续保留。同步完成后，以当前代次的只读快照核对状态，再安排需要的外发动作。
3. 换发凭据时预先部署新文件，再用相同的 `profile` 命令加 `--rotate` 切换路径。新 webhook 和同步读取立即使用新配置；旧配置的在途结果无法覆盖新观测。更换 App 安装时预置新名称、暂停旧授权，再将新服务授权给原专题。新安装需要重新同步。
4. 停用单个仓库时在工作台撤销其项目授权。未知或已撤权仓库无法写入收件箱，其他项目仍可运行。重启后同步器重新读取显式授权、未处理交付和未知外部操作。恢复实例须遵守[备份恢复说明](DEPLOY.md)，安全保管独立权限库及凭据文件。恢复到新代次后，管理员重新确认服务授权，历史科研证据仍可复核。

## 容器验收

在安装 Docker Compose v2、Git、Python 3 和 OpenSSL 的 Linux/amd64 主机运行 `bash scripts/check_github_profiles.sh`。该命令从空卷启动生产 API、TLS 入口和多仓库同步器。两个临时 Git 仓库分别向各自专题投递同一编号的签名 webhook，验收逐项核对去重、跨仓签名拒绝、项目收件记录及提交 SHA。容器只接入 Docker 内部网络，`api.github.com` 在该网络解析为临时 HTTPS 对端，对端验证真实 App 签名和单仓只读授权。镜像首次构建需要访问镜像仓库。脚本退出时清理临时卷和密钥。

旧式单仓库配置同时校验本机的私有配置文件与实例的仓库登记。相同配置在写入中断后可以按原参数重试。文件与请求归属不一致时，登记回滚，需核对已有项目与仓库绑定。多仓部署通过受控服务配置和项目授权建立各自路由。
