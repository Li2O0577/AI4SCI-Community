# 一个社区管理多个项目

部署者在自己的机器上保管科研材料、授权库和部署端的服务凭据。一个实例可创建多个项目，各项目单独设置成员、研究合同、验收政策和服务授权。用户通过 HTTPS 访问首页的「社区管理」。在同一台机器试用时可通过 http://127.0.0.1:8741/community-admin 打开。生成浏览器凭据需要 HTTPS 或浏览器认可的 localhost 安全上下文。

## 第一次登录

`deploy/community.sh init` 创建两个有效一天的初始凭据。项目管理员文件是容器中的 `/tmp/bootstrap-admin.token`，社区运维员文件是 `/tmp/community-operator.token`。通过私有终端或秘密交接渠道分发并删除临时副本。升级现有部署时，按以下命令为获授权的运维人员签发第一个社区运维凭据；`--token-file` 必须是新文件。

```bash
umask 077
python3 -m research --state "$STATE" community-operator operator --token-file /secure/new-operator.token --ttl 86400
```

同名重新签发立即轮换，`revoke-operator operator` 立即撤销。社区运维凭据的有效期为 60 秒到 30 天。项目管理员凭据仅用于项目工作台。恢复到新实例代次后，重新签发运维凭据并逐一核准项目服务授权。凭据轮换不改变历史材料或审阅记录。

1. 用社区运维凭据登录，打开「新建项目」，填写项目及首位项目管理员的标识。保管网页在本机生成的项目登录令牌并交给该管理员。服务器只接收令牌指纹。
2. 在「当前项目」间切换，检查各自的实际验证队列，设置申请模式并处理成员申请及角色。管理员也可使用项目首页的原有邀请和授权入口。
3. 在「服务目录」登记服务，选择类型、版本、协议，按需填写执行规则和资源能力。每种规则具有独立的 ID、版本、实现 SHA-256、输入格式、环境标识和资源要求。使用已经部署且可信的实现的真实摘要。登记本身不会安装程序或连接外部地址。
4. 选择项目，打开「项目服务授权」，选择服务、项目执行身份与项目并发上限。共享服务需要对每个项目独立执行此步，并为执行身份分别签发凭据。项目上限受服务总上限约束；共享额度在运行时竞争。
5. 项目视图列出授权、实际连接观察、失败计数以及收到的轮询。首次使用会显示「尚无运行记录」。过去的成功仅表示当时的观察。配置变更记录带具体操作者、项目、时间和版本。服务停用影响其全部项目，撤销单项授权仅影响对应项目。

## 部署服务和凭据

| 类型 | 运维操作 | 作用 |
| --- | --- | --- |
| independent、jenkins、github-actions | 按独立验证服务器手册部署控制器并签发每项目独立的 verifier 凭据，在目录中登记协议 research.validation-service/v2 和冻结规则 | 从有权的项目领取并提交对应检查 |
| local-worker | 将可信本地验证器与社区存储部署在同一操作边界，按下文配置 | 可以为多个项目轮询标准验证队列 |
| github | 按 GitHub 接入手册准备命名 App 配置，再在「部署端 GitHub 配置」选择仓库，使用 github-app/v1 | 项目授权把仓库绑定到唯一项目，科研自动合并仍由单独政策控制 |
| file 或自定义类型 | 安装对应部署端适配器，登记版本和协议 | 记录已授权服务和能力，具体连接与执行须由对应适配器提供 |

配置和凭据引用使用部署侧预先登记的别名，服务管理接口只接受别名。以下命令登记允许在网页选择的名字，实际配置文件及令牌由相应适配器读取。GitHub 下拉列表从已安装的命名 App 配置读取。请把服务私钥、令牌和路径留在部署端。

```bash
python3 -m research --state "$STATE" service-alias config_ref cluster-controller
python3 -m research --state "$STATE" service-alias credential_ref controller-auth
```

已安装的历史 `.async.json` 验证描述仅对持有对应有效 verifier 身份的项目可见。首次把某个项目的执行身份登记为托管验证服务后，这个项目对该身份的规则浏览、发布、材料交付和结果接收都依赖现行授权。不同项目可独立使用同名身份。服务改名时，以新标识登记服务并显式授权。撤权、换绑及恢复后，旧身份的托管登记历史继续阻止同一项目回退到静态描述。

新验证请求的摘要覆盖社区实例、项目、恢复代次、规则及执行尝试。托管服务绑定还记录服务和授权版本。轮换仍有效的项目 verifier 凭据后，旧令牌立即失效，新凭据可对账该身份仍有效的尝试。撤销或过期后的重新签发须重新领取有效尝试。服务预留仅统计拥有有效 verifier 身份的运行。其他项目可在原项目没有 worker 清理的情况下使用已到期的名额。已封存的历史报告、审阅决定及原始回执保留原始摘要。

权限变化及配置换版将使旧授权版本失效。相同服务的多条规则可以显式共享服务容量。CPU、GPU、内存和存储字段描述能力或需求。容器的资源限制、密钥挂载、网络边界和实际硬件配额仍由运维环境落实。

### 运行跨项目的本地 worker

在工作台登记 `kind=local-worker`、`protocol=research.local/v1`，为每个项目授权独立的 verifier 身份。下例中实例已有项目 `paper` 和 `data`，共享服务标识为 `local-node`。只在能访问平台数据库和授权库的可信运维机器上运行本地 worker。独立领域控制器和规则执行器继续使用网络协议与隔离容器。

```bash
install -d -m 700 /secure/local-node
python3 -m research --state "$STATE" worker-token paper paper-verifier --token-file /secure/local-node/paper.token
python3 -m research --state "$STATE" worker-token data data-verifier --token-file /secure/local-node/data.token
python3 -m research.service_worker --state "$STATE" --service local-node --credentials /secure/local-node --threads 4 --once
python3 -m research.service_worker --state "$STATE" --service local-node --credentials /secure/local-node --threads 4 --loop
```

部署操作系统的服务管理器负责长期运行及重启。每个控制器进程读取仅该服务账号可读的常规文件 `项目标识.token`。控制器逐项目报告缺失凭据、失败或执行结果，在当前授权项目间轮转。项目授权变化和服务版本变化会使在途本地结果失效并释放预留。原有单项目的 `python -m research.jobs --project ...` 仍支持旧部署；切换时停用已由共享服务接管的旧轮询进程。工作台内「项目服务授权」和 `worker-status` 可用于复核连接。轮换凭据可继续使用原有 `worker-token` 流程。

## 社区管理 API

请求使用 `POST /v1/community/{action}`、`Content-Type: application/json` 和社区运维 Bearer 凭据。所有写操作需携带 `Idempotency-Key`；遇到未知结果，以完全相同的请求和键重试。同一凭据身份、实例代次、操作和键得到原成功结果。服务和授权写入均需指定旧版本，冲突返回 HTTP 409。社区配置中不得传送密码、源文件、部署路径或服务器端可执行命令。

| 操作 | JSON 参数及结果 |
| --- | --- |
| overview | 空对象；返回项目、队列计数、服务、安全的部署别名和仓库元数据 |
| project-create | project、admin、客户端新随机凭据的 token_sha256；创建项目及首位管理员 |
| project-status | project；返回服务授权、运行记录与项目成员管理数据 |
| service-save | id、kind、version、protocol、capacity、active、resources、rules、config_ref、credential_ref、previous。首次 previous=0；返回 revision |
| service-grant | service、project、actor、capacity、active、previous。首次 previous=0；active=false 撤权，成功生成新的 revision |
| service-history | 可按 project、service、before 过滤；每页最多 50 条记录，next_before 用于取下一页 |
| membership-policy、membership-review、membership-role、membership-revoke、membership-invite、invite-revoke | 加 project 字段，其余参数与对应项目成员 API 相同 |

项目管理员、负责人或审阅者可使用项目凭据读取 `POST /v1/p/{project}/project-services`。返回本项目的授权和可用能力，隐藏部署别名。科研结果继续通过项目合同、冻结验证报告及专家决定处理。社区运维 API 的服务状态来自执行连接，与科学采纳决定各自记录。

本机复验命令为 `python3 -m unittest -v tests.test_community_admin` 和 `python3 -m tests.browser_community_admin --chromium /path/to/chromium`。浏览器用例在空实例建立两个项目，授权同一个服务后撤销其中一项，随后核对另一个项目和管理审计。

### 以 Compose 常驻共享 worker

先按上线手册启动 API，在社区工作台登记 `local-node` 并将其授权给所需项目。从可信部署终端行使签发权限，沿用原来实例的 `COMMUNITY_ENV`、Compose 项目名、存储卷和镜像版本。以下两个已创建的项目分别使用自己的身份。默认的单项目 worker 保留在原 verification profile 中。

```bash
bash deploy/community.sh shared-provision paper paper-verifier
bash deploy/community.sh shared-provision data data-verifier
bash deploy/community.sh shared-up
bash deploy/community.sh status
```

部署 env 文件的 `SHARED_WORKER_ID` 指向服务目录的标识，`SHARED_WORKER_THREADS` 控制本进程的线程上限。所有进程仍共同服从数据库中该服务的总容量和项目授权上限。若旧 worker 已轮询这些项目，应先停掉重叠轮询进程。正常换发使用原签发命令，撤权或恢复后须明确重新授权。宿主机保管的独立验证描述可通过原有 validators.yaml 只读挂载；对需要联网的规则，请部署外部控制器。

共享 worker 使用 UID/GID 10001、只读根文件系统和独立的只读项目凭据卷，无网络、无额外 Linux capabilities。它能访问平台控制库、授权库和科研材料卷，属于受信的运维控制面。外部成员代码只进入独立隔离执行器。健康探针读取当前授权项目的真实轮询及执行记录；个别凭据缺失会记录到对应项目，其他项目继续工作。标准 `scripts/check_compose.sh` 在一次性部署实际从两个项目发起 HTTP 验证任务，并核对报告中的 worker 身份和各自的服务用量。


### 运行状态和近期故障

选择项目并刷新管理页。GitHub 同步和本地 worker 的调用计数分别记录最近状态、累计失败，以及最近出现的八种连接错误码、最近时间和保留期间的次数。恢复成功后仍能看到已记录的错误。升级前的汇总继续显示累计值，逐项诊断从首次启用本版本起采集。仅对连接的受信运营者错误码做聚合，不存储远端消息或凭据。

独立验证、Actions 和 Jenkins 的「验证作业」来自当前项目自己的检查回执。可匹配队列表示此服务能执行的候选检查；正在预留的 CPU、GPU、内存和存储数来自调度器的有效绑定，完成、超时或撤权后释放。部署者可分别查看连接故障和验证作业故障；受邀项目之间不能查看对方的用量。硬件实际使用量应由边界外的受管执行环境测量。
