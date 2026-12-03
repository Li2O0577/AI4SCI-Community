# GitHub 接入与对账

一个部署可以为多个项目连接多个 GitHub.com 科研仓库，按仓库 ID 和 App 安装 ID 路由。新部署请按[多仓库配置与迁移](GITHUB_ROUTES.md)登记服务。下文的单仓库配置命令继续支持历史部署。平台支持同仓 PR 与公共 fork PR 的只读来源关联。平台保存任务、证据、报告、审阅与采纳。GitHub 提供 Issue、PR、提交和合并状态。已有 Issue 与 PR 是否服务于同一研究任务，由项目负责人显式确认。

## 配置

由仓库所有者安装 GitHub App，限定试点仓库。配置仓库权限 Issues 读取、Pull requests 读取、Contents 读取、Checks 写入、Metadata 读取。开启 Issues 和 Pull request 事件。Webhook 使用 application/json 指向 TLS 反向代理的 `/hooks/github`。将 GitHub App RSA 私钥与至少 32 字节随机 webhook 密钥分别放在服务账号可读的 0600 文件中。运行需 OpenSSL。管理员在目标主机将下面的标识和路径替换为真实值。

```bash
python3 -m research.github --state /srv/ai4sci/state configure \
  --project PROJECT --repo OWNER/REPO --repo-id REPOSITORY_NUMBER \
  --app-id APP_NUMBER --installation INSTALLATION_NUMBER \
  --key-file /run/secrets/app.pem --secret-file /run/secrets/github-webhook
python3 -m research.github --state /srv/ai4sci/state sync --issue 7 --pr 11
```

配置只接受首次绑定。App JWT 在本地以 RS256 签名，安装令牌仅限配置的仓库与权限并驻留进程内存。网络目的地固定为 api.github.com。安装密钥、Webhook 密钥与访问令牌均不进入研究记录。首次接入时需要在仓库方实际核对安装范围、权限和 HTTPS 可达性。

## 固定输入、报告与 PR

1. 负责人通过 API 动作 `github-bind` 提交 `{"repository_id":仓库数值ID,"issue":7,"pr":11}`。先运行上述 `sync` 取得远端快照。绑定记录保存数字 Issue/PR ID、编号、head/base SHA、安装、PR 的 base 仓库和 head 仓库身份。对公开 fork，worker 只读取已获授权的 base 仓库 PR 元数据，固化 fork 仓库 ID 与名称；不会获得 fork 访问权或从 fork 取文件。删除或私有的 fork 无法确认允许的公开来源时，绑定保持不可用。将返回的 `source` 放入 `publish` 请求；变更来源需发布新修订。
2. 工作成员在所固定的 PR head 中按成果清单的相对路径放置文件。平台照常领取、提交和运行数学检查，GitHub 连接离线时仍可处理本地已有研究记录。
3. 整合者通过 `github-project-check` 提交 `{"report":"报告ID"}`。此步登记发布意图。在存储中保留请求内容摘要、稳定业务键、固定报告和 SHA。报告、社区决定和仓库合并各有独立记录。
4. 经仓库方授权后，操作员运行以下命令。同仓 PR 带 `--publish` 才允许创建待发送的 Check Run。公共 fork 在登记投影意图时即被拒绝。worker 重新读取当前 PR、核对 head/base，并在固定 head 上逐个下载产物，对比路径、原始字节数和 SHA-256。只有匹配才投影该报告结论。Check 仅说明该 head 中这些文件的检查结果；合并候选、最终树、仓库 CI 及其余科学论断仍需相应验证。
5. 任一项目成员通过 `github-status` 读取最近抓取的状态、快照新鲜度、投影意图与交付异常。带 `source` 的修订、任务领取快照、验证报告、Check Run ID 可从完整导出重建。GitHub 的 merged 状态始终来自权威 GET。

```bash
python3 -m research.github --state /srv/ai4sci/state sync
python3 -m research.github --state /srv/ai4sci/state sync --publish
python3 -m research.client PROJECT github-status --url https://community.example.org
```

守护或定时运行单次 `sync` 即可抓取未处理的 webhook 并重读已跟踪对象；无写入授权的安装保持只读同步。应用验证原始请求 HMAC、仓库与安装，保存接收记录后返回。交付去重后允许重新读取远端，事件顺序不覆盖当前状态。每批最多处理 200 条待处理/失败交付，小规模试点需关注失败积压。与 GitHub 的同步不修改 Issue/PR 正文，不执行仓库源码。README 中的 CLI 登录和项目权限同样适用于上述本地动作。

## 合并候选与实际合并提交的只读核对

在同仓 PR 上，操作员可以为已固定来源的数学或综合报告运行下列命令。它通过只读安装令牌读取 GitHub，生成独立的 `github_comparison` 研究记录，按记录 ID 可在历史、GitHub 状态和导出中查阅。重复取得完全相同的观察内容会返回原记录。此路径无需 Checks 写入权限。

```bash
python3 -m research.github --state /srv/ai4sci/state compare --report REPORT_ID --target candidate
python3 -m research.github --state /srv/ai4sci/state compare --report REPORT_ID --target merged
```

- **候选**只接受 GitHub 报告为 open、未合并且 mergeable 为 true 的测试合并 SHA。读取 Git commit 对象，校验其两个父提交依次等于批准版本的 base 和 head，再按候选 SHA 获取清单内的每个文件。
- **实际合并结果**读取 GitHub 对该已合并 PR 返回的 merge_commit_sha，记录提交与 tree SHA、全部父提交、是否恰好对应上述两个父提交。squash 或 rebase 可以没有这对父提交；在 PR 的固定两端仍相符时，可以核对最终文件的字节。一次父提交观察无法单独识别仓库的合并策略。
- 报告给出每个可读文件的预期和观察到的 SHA-256、字节长度。等价为 equivalent，有实测内容差异为 different。缺少测试合并、文件无法读取、访问受限或 API 暂不可用为 unavailable。PR 两端移动、测试合并父提交不匹配、读取文件前后 PR 候选变化为 stale；这些状态均不能据以合入。命令只在 equivalent 时返回零。
- 清单的文件数按固定任务版本的 `contract.max_files` 校验，缺少该字段的历史版本默认 8 项。材料大小在提交时按该合同与项目预算核算。比较还要求 Contents API 在选定提交返回每个文件的完整 base64 内容。适配器限制每次远端 JSON 响应至 4 MiB（含编码和元数据）。读取后按解码字节的长度和 SHA-256 与清单分别比对。远端缺少文件字节或响应超限时结果为 `unavailable`，取得字节但不吻合时为 `different`。历史观察记录文件当时的字节等价性，科研决定仍由社区审阅与采纳流程产生。

GitHub 对合并方式与 merge_commit_sha 的定义见 [Pull requests](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request)。提交的父与树取自 [Git commits](https://docs.github.com/en/rest/git/commits#get-a-commit)。

## 断线、失败与恢复

- 对账先查固定 SHA 下属于本 App 的 Check Run，再按业务 external_id、head、名称、结论匹配。出现超时、回复丢失或服务崩溃时，查询到匹配记录可补记 ID。缺乏远端回执则保留 unknown，即使传入 `--publish` 也不会自动再次创建。单次扫描超过十页进入人工对账；GitHub 可能清理历史 Check Run，未找到不能推出从未创建。
- head/base 已移动会留下 stale。文件不匹配会留下 blocked。需要改动输入时新建固定任务修订、提交、验证报告和对应投影，保留旧记录。GitHub 接口未提供“同时锁定 PR 两端并发出检查”的原子保证；网络请求期间仍可能有移动，Check 始终写到已固定的旧 head。
- 停止旧 HTTP 和同步进程，再按恢复手册切换代次。GitHub 私钥和配置由运维独立保管。恢复目标运行相同的 configure，当前权威库核对 app、安装和仓库身份；新状态恢复后先运行无 `--publish` 的 sync。恢复前的 planned/sending/unknown/confirmed 统一等待对账，保留已知外部 ID 与最近观察到的原生 status/conclusion。即使备份点后产生的报告不在恢复快照里，独立权威库仍保留业务键和外部标识。已删除项目的入站和出站被禁止。
- 还需真实安装验证授权仓库、权限撤销、限流、规模、GitHub 实际交付、Checks 权限和故障窗口。同仓候选和实际合并提交已支持成果文件等价比较。仓库构建、合并队列和自动合并均未接入。恢复后的密钥文件/登记及外部真实状态由社区操作员核对。

## 值班维护者的同步轮次

原生示例约定程序检出在 `/opt/ai4sci`，活动状态在 `/srv/ai4sci/state`，权限库和见证在 `/srv/ai4sci-secure`，所有者均按部署手册分配。系统管理员核对服务账号、解释器、路径、对 SQLite 日志目录的写权、到 api.github.com 的 HTTPS 出站和 App 私钥的读取权限。API 进程只需读取 webhook HMAC 密钥，定时同步进程只需读取 App 私钥。配置步骤由能同时读取两份凭据的受信任管理员执行。Compose 内路径为 `/var/lib/research/state`。密钥文件只读挂载在相关进程配置使用的相同路径。

原生模板使用[标准安装](OPERATIONS.zh.md)的 `/opt/ai4sci/venv/bin/python`。它与 API、worker 共读 `/etc/default/ai4sci-api` 的 `AI4SCI_STATE`，默认 /srv/ai4sci/state。此前使用源码工作目录或其他 Python 安装位置的站点，可保留现有单元直到迁入 wheel，或用本地 systemd override 指向其受信环境。恢复后先核查当前状态目录及凭据，再启用此定时器。

在部署主机将 `deploy/systemd/ai4sci-github-sync.{service,timer}` 安装至 `/etc/systemd/system/`，按上述实际目录替换示例。使用 `systemctl daemon-reload` 和 `systemctl enable --now ai4sci-github-sync.timer`。定时器在开机后及上一轮结束两分钟后触发；每轮仅申请读权限。容器站点可由宿主定时器启动单次专用适配器容器，使用相同状态／权限卷，装入 App 私钥并允许 GitHub HTTPS 出站；验证 worker 继续保持网络禁用。任何一种部署均只运行一套同步定时器。

```sh
systemctl list-timers ai4sci-github-sync.timer
systemctl status ai4sci-github-sync.service
journalctl -u ai4sci-github-sync.service --since '1 hour ago'
python3 -m research.github --state /srv/ai4sci/state backlog
```

`backlog` 可在断网时运行。值班人员比较相邻轮次的 `delivery_counts.pending/failed`（入站）、`effect_counts.planned/sending/unknown/blocked/stale`（外发）、`require_refresh`（失去有效观察的对象）和 `oldest_object_read`（已缓存对象中最早的有效 GET 时间，Unix 秒）。无已跟踪对象时该时间为空。持续增长、两轮后未恢复的读取故障、超过一批的待处理事件和任何 unknown 都应进入值班交接；返回码为零仅表示完成本地查询。单次 sync 有错误时以非零退出并输出对象或业务键及原因；未能找到外部回执的 unknown 可以保持多轮。先恢复只读连通性；值班维护者对照 `github-status` 中该业务键、安装、报告、固定 SHA、原生检查 ID 与 GitHub Check Run 核实。发现多个匹配检查时保持原状态并报出 `github_check_ambiguous`。记录对账者、观察时间和冲突 ID；不要直接修改数据库或重发来消除 unknown。

由指定整合者登记 Check 意图，由具有单次外发授权的适配器操作员执行下面的定向投影。它只处理与项目、仓库、业务键及 SHA 同时匹配的一条意图，其余意图留在原状态；去掉 `--publish` 即为只读对账。普通定时器始终使用只读形式。恢复／撤权演练先停止定时器、当前运行的同步服务、API 和 worker；由维护者对照恢复手册完成代次切换、重新配置安装及凭据后，从只读模式重新连接。

```sh
python3 -m research.github --state /srv/ai4sci/state sync --effect EFFECT_KEY --head FULL_HEAD_SHA --publish
python3 -m research.github --state /srv/ai4sci/state sync --effect EFFECT_KEY --head FULL_HEAD_SHA
```

## 从固定研究任务接收成员 PR

部署时用本手册的 GitHub App configure、HTTPS webhook 和周期 sync 命令连接科研仓库。安装权限为该仓库的内容、Issue、PR、Checks 读取。发布已有的 Check 投影时才启用有限的 Checks 写权限。本流程使用 GitHub 作为 PR 状态与 Git 对象的来源，审批后由有正常合并权限的仓库维护者完成受保护合并。仓库应开启分支保护，明确指定所需检查的提供 App，要求合并时分支为最新，限制管理员绕过。首次部署可运行以下演练。

```sh
python3 -m unittest -v tests.test_research_pr
```

1. 管理员在工作台「GitHub」中为责任成员核准 GitHub 数字用户 ID。通过社区已有的身份核实渠道独立核验该账号的控制权，再记录对应关系。授权绑定责任成员，可由其有限委托 Agent 使用。撤销时清空用户 ID 并保存。恢复代次变化后重新核准。
2. 专家在「发布通用研究任务 → 配置交付物与验证规则」中填写文件列表和格式。在「通过科研仓库 PR 提交」中设定安装仓库名、数字 ID、目标分支、成员分支前缀、公开 Fork 范围及必需的 Check 名称与 App ID。点击「应用合同配置」并发布。专业检查及独立审阅要求继续沿用合同原有字段。使用直接上传的任务可保持原合同。
3. 成员在本机领取后建立分支，向指定 base 提交 PR，在 PR 正文独立一行写入 `AI4SCI-Attempt: <本次回执的 attempt>`。仅放入合同列出的交付物。平台支持授权的同仓分支和可从目标仓库读取固定 commit/tree/blob 的公开 Fork。访问私有 Fork 须另行商定权限。所有读取均通过目标仓库端点完成。
4. 收到 webhook 后同步服务从 GitHub 重读 PR、head/base、变更文件和文件树。未配置 webhook 时可用 `python3 -m research.github --state "$STATE" sync --pr 2` 显式建立监视，后续周期 sync 会重读。成员通过网页或 runner 在正常提交请求附上 PR 编号、head 和 base。上传显式选择的材料；服务器核对 Git blob、合同及身份，成功后一次性封存 PR、尝试、清单、主张和贡献。清单同时保留平台 SHA-256。只接受新增或修改的普通文件，默认支持普通合并提交，单个 PR 最多 100 个变更文件。分页截断、额外路径、符号链接、缺失观察和未知 fork 来源会阻止接收。
5. 检查针对固定 head。任何要求的 Check 未通过、来源 App 不符、PR 头或基线变化、过期或待处理的同步都不能批准该版本。目标分支的最新观测限时两分钟。未封存的尝试可在保留原租约的情况下纠正被明确拒绝的内容。已经封存的成果收到补件后，在同一 PR 提交新 commit。按平台正常修订流程重新领取同一任务，更新 PR 正文的领取标记，以 `--revision-of` 和 `--responds-to` 关联原稿和审阅，旧成果及反馈继续可查。只有 base 移动时也应在科研分支合入新 base 或 rebase，以新的 head 重新核验，不能把旧 head 的采纳自动沿用到不同基线。
6. 专家处理固定主张的审阅和采纳。整合者在「GitHub → 科研提交 → 检查合并条件」核对 GitHub 对保护分支的可合并状态、必需检查、采纳与未处置异议，按固定 head/base 留下合并交接记录。维护者在 GitHub 核对同一 head/base 和仓库当前的全部规则后使用普通 merge commit。CLI 场景可使用 `gh pr merge NUMBER --repo OWNER/REPO --merge --match-head-commit HEAD`，仓库配置要求分支为最新；出现新检查、head/base 或科研决定变化时重新核对并交接。平台的交接只记录观察时点，无法锁定在 GitHub 网页操作前的时间窗。不得使用保护绕过或管理员强制合并。
7. 关闭、重开、同步和合入均由 webhook 或周期 GET 对账。合入后，平台核对实际 merge SHA 的两位父提交和交付物 Git blob，再追加可离线关联的材料比较回执。跳过平台交接的外部合并可记录仓库事实，回执会显示缺少交接。采纳、撤回、更正研究状态使用既有科学权限和依赖传播机制。

对真实 GitHub REST 的接口约定见 [Pull requests](https://docs.github.com/en/rest/pulls/pulls)、[Check runs](https://docs.github.com/en/rest/checks/runs) 和 [Branches](https://docs.github.com/en/rest/branches/branches)。本地验收用真实 Git 仓库与单独工作副本、HTTP 和 SQLite，GitHub App、远端保护及研究身份由测试装置模拟。大于观测上限的仓库树或 Checks 集合、合并队列、rebase/squash 结果、本地科学决定与 GitHub 合并的跨服务原子性均未验收。


### 成果封存时启动合同验证

专家在「通过科研仓库 PR 提交」配置区勾选「封存 PR 成果时自动提交合同验证（作者自检）」，并在同一合同选择至少一项已安装的验证规则。机器可读设置为 `contract.github.auto_self_check: true`。未填写此项的旧合同继续按原流程执行；纯人工任务保持可用。科研仓库本身的 required_checks 仍由独立对账读取。

带此策略的 PR 材料通过 SHA、身份和文件校验后，原提交事务会封存成果，并为提交者预留一次验证启动。回执的 `auto_check` 提供 job 与排队状态；运行中的受托 worker 领取作业。Agent 通过原有 `github-my-pr` 动作查该作业的状态和最终报告。执行和回写时仍核对提交者及责任成员的授权。验证请求按作者自检留痕，审阅者需要审查机器结果时，应以自己的凭据对该成果发起检查并审阅其报告；采纳仍由另一获授权的动作决定。

平台启动预算不足时，提交仍返回成功并保存不可变成果与 PR 绑定。回执返回 `auto_check.state=deferred` 和 `reason=budget_exhausted`。预算恢复后，由责任成员或审阅者对该 claim 发起 `check-queue`；重放原提交会返回原回执，既不重复封存材料，也不重复排队。

### 多个科研 PR 并行入队和批准撤回

在科研仓库启用原生队列前，先按受保护分支与 App 配置核对合同、规则、CI 和队列 App 身份。默认由维护者手动合并。自动模式目前支持单项普通合并组。队列监督器按 PR 读取活动条目的编号、条目 ID、baseCommit 和 headCommit，通过已签名的 merge_group 投递核对候选 SHA，再读取 Git 父对象、交付材料和候选的必需检查。尚未生成候选的条目等待下轮。某项读取失败时，日志中的 error_count、errors 包含 PR、对象和原因，其他 PR 继续对账。[GitHub 队列条目字段](https://docs.github.com/en/graphql/reference/pulls#mergequeueentry)

采纳撤回、变更必要输入、出现冲突报告或基线推进时，监督服务重新核对科研授权。准入检查写入和入队之前还会读取当前仓库保护条件，再校验本地代次与采纳决定。监督服务通过 App、SHA、external_id 和检查编号识别已签发的 head 和候选准入检查，将其结论改为 failure，并请求把仍在队列中的对应条目移出。上游保护与 CI 应持续启用。处理延迟包括 watch 的轮询间隔、积压、网络响应和 GitHub 本身的队列调度。需要短轮询的社区可将 watch --interval 设为 5 秒并观察 App 请求配额。[GitHub Check Run 更新接口](https://docs.github.com/en/rest/checks/runs#update-a-check-run)

自动队列合并回执在首次观察时封存获准的 head、候选 Git SHA、两项准入操作键及候选 CI 回执。合入 SHA 必须与收到准入的候选完全一致。若 GitHub 或维护者重新生成合并提交，即使两个父对象及完整文件树完全相同，平台也记录实际 SHA 与材料相符，同时将科研成果列为待复核。升级前的自动队列回执可从原代次操作账本重新核对。在可用证据不足时，原回执保留，下一次同步追加待复核记录。

当 GitHub 已经合入时，在管理员「运行状态 → 已合并科研成果待复核」核对 PR、合并 SHA 和关联成果。在「GitHub」中读取合并回执及科研决定，通知专家检查受影响的结果和下游研究。原合并 SHA、科学撤回、最后一次观察到的失败检查和后续修正均可保留。管理员在告警表单登记负责人与修正安排，或调用 github-queue-acknowledge 提交 alert、reason。签收记录只处理告警。更正材料由成员按新基线提交，专家重新审阅并作出采纳决定，仓库维护者沿用正常受保护流程。外部请求与 SQLite 决定之间存在时间窗，服务无法在本地事务中阻止已发出的合并。遇到未知写入结果时先核对仓库，恢复相同安装权限后按运维页提示登记重试理由。

在独立工作目录运行以下回归。科研身份、队列与 App 为模拟对端，PR 的父提交、文件树、合并、HTTP 接口、科研审批和持久记录实际运行。

```sh
python3 -m unittest -v tests.test_parallel_queue tests.test_research_pr
```

负责人成员失去项目成员资格时，平台在同一事务中结束其 GitHub 账号映射版本。成员恢复资格后可重新核对同一账号，重新提交的科研 PR 使用新的绑定与审批。监督器撤销旧版本的准入检查并请求出队。有效成员换发密钥或只撤销一个提交 Agent 时，已封存且由该成员负责的绑定仍可使用。

首次观察到外部合并时，平台同时核对负责成员资格和提交时的账号映射。无法确认时，合并回执以 `member_authority_unconfirmed` 列出原因，保留 Git 合并 SHA、父提交和材料比较，并将成果列入复核及管理员告警。GitHub 合并和本地权限变更各自有提交时间，首次对账不能证明两者的精确先后。已在有效授权下对账的同一合并回执保留当时的结论。
