# 连接社区验证服务器

专家在任务合同中选择检查、指定可读取的交付文件及必需检查。管理员在社区工作台登记服务、规则和项目授权，并给实际执行身份签发项目内专用 verifier 凭据。旧部署可以继续使用固定服务描述文件。社区成员仍以自己的受限委托提交成果。

## 部署一次可执行的多文件核验

以下示例使用 examples/validation-services/sample_rule.py 对两份材料重新计算整数样本总和。在平台 API 与本地调度 worker 中设置同一 AI4SCI_VALIDATORS 目录。两者须使用相同版本的平台和相同的描述文件。正式部署将目录设为仅管理员可写，并在更新规则时安装新的版本。

```sh
python3 -m scripts.install_async_validator /srv/ai4sci/validators sample-total 1 ci-lab \
  --provider jenkins --rule examples/validation-services/sample_rule.py --timeout 900
python3 -m research --state /srv/ai4sci/state member algebra ci-lab verifier \
  --token-file /srv/ai4sci-secure/credentials/ci-lab.token
```

将服务凭据按现有私密通道交给验证控制器。API、调度 worker 和每个外部控制器分别管理凭据与到期轮换。部署中保留常驻的本地 verifier worker，它预留并启动作业、处理超时，并在外部回执到齐后生成最终报告。等待远端计算时平台会释放数据库事务及 worker 进程。

在「配置交付物与验证规则」添加 observations.json 和 total.txt，为第一项选 sample-total 并在其他输入框加入 total.txt。也可以发布以下合同。无 checks 的任务继续支持纯人工验收。

```json
{
  "outputs": [{"path":"observations.json","format":"json"},{"path":"total.txt","format":"text"}],
  "checks": [{"id":"sample-total","version":"1","artifact":"observations.json","artifacts":["observations.json","total.txt"],"required":true}]
}
```

成员提交文件后，审阅者对该主张发起检查。异步检查显示作业编号与状态，页面可刷新验证进展。管理员、负责人和审阅者可以读 validation-services 获取各服务规则摘要、最近一次经身份验证的轮询时间和待处理数量。时间为空表示尚未观察到该实例上的轮询。check-status 可按作业查询。持有显式 my-validation 委托的 Agent 可按本人的 claim 分页查看作业、进度及诊断。以上接口均使用项目现有的认证 HTTP 入口。

### 三种外部控制器

在独立 Linux 验证机上，从审核过的发布版本安装本项目到 /opt/ai4sci-controller，将只读规则放在 /opt/ai4sci-rules。示例需 Python 3.12、Docker、锁定摘要的 Python 镜像以及到社区 HTTPS 的网络。控制器从验证队列领取工作，每个 CI build/run 处理一项。将周期按队列负载、验证时限和社区的 CI 成本设定；空闲轮询会留下普通请求记录。

- **Jenkins** 使用受保护作业中的 [Jenkinsfile](../examples/validation-services/Jenkinsfile)。在作业环境配置 COMMUNITY_URL 和 VALIDATION_PROJECT，在 Jenkins 秘密文件凭据中配置 research-verifier-token。适配器从 JOB_NAME 和 BUILD_NUMBER 生成运行标识。
- **GitHub Actions** 安装同类描述文件时使用 provider github-actions 及独立 actor。将[示例工作流](../examples/validation-services/github-actions.yml)安装在可信验证仓库，并为专用运行器配置变量和凭据文件。运行标识包含仓库、run ID 和 attempt。工作流从受保护的调度或手动入口运行。
- **独立服务** 使用 provider independent，设置唯一的 VALIDATION_RUN_ID。控制器可使用下列命令或直接调用同一 HTTP 协议。普通本地 worker 和现有 research.validator/v1 插件仍可与异步检查共同出现在验证计划中。

```sh
python3 -m research.ci_service --url "$COMMUNITY_URL" --project "$PROJECT" \
  --token-file "$SERVICE_TOKEN_FILE" --provider independent --work "$WORK" take
```

take 校验请求摘要并下载获准文件到新建的服务工作目录 inputs/。在同一运行和工作目录重试可确认相同的领取。运行中可执行 progress --percent 30 --log '已读入样本'。完成后使用 finish --rule /path/to/trusted-rule.py --result /path/to/result.json。完整的受限容器执行命令见 [run.sh](../examples/validation-services/run.sh)。工作目录由可信控制器独占。机密不进入 log、请求、报告或成果目录。

## 协议与信任边界

| 操作 | 约束和记录 |
| --- | --- |
| validation-take | verifier 主体、项目、provider 必须与不可变检查规则匹配。请求带 generation、job/epoch、规则及描述摘要、任务/主张/尝试/清单摘要、材料白名单、环境和资源要求。绑定科研 PR 的提交另有确切 head、base 及记录标识。 |
| validation-file | 每次按已授权的相对路径重新校验服务身份、作业状态、请求摘要、材料撤回和当前任务授权。返回原字节的 base64 与 SHA-256。 |
| validation-progress | 同一 request ID、run 与摘要才能更新；进度单调，保留最近 16 次有变化的进度与日志。每条日志限 2048 字符。历史 CI 日志按运行标识在服务端查看。 |
| validation-finish | 核对 run、epoch、权限和规则摘要。16 KiB 以内的结果包含 outcome、reason、scope、limitations，可附环境、测量和最多 32 项产物摘要。所报产物原件由验证服务保管。重试沿用原幂等键。 |
| 汇总、取消、重试 | 本地 worker 在全部必要远程检查结束后汇总。尚未完成的可选项标记 skipped，并保留已有诊断。必要检查未通过会阻止采纳。check-cancel 关闭整个作业，validation-cancel 单独取消一项。CI 进程由 CI 时限或运维终止。已完成作业可另行申请新检查。 |
| 部署恢复 | 作业、输入摘要、回执和进度保存在控制库中。普通服务重启可续跑；备份切换恢复代次会取消旧代次作业，并要求重新授权。导出包含服务执行及请求摘要，离线检查核对回执与报告对应关系；需要运行外部服务的计算标记为待在线复核。 |

每项异步检查分别计算排队和执行时限，每项均可设置 5 秒至 24 小时。单项超时不会缩短同成果其他检查的时限。控制器可传递合同参数、环境和资源需求。示例容器固定关闭网络、只读根目录、非 root、1 CPU、256 MiB 内存、64 PID，只读挂载获准输入和可信规则。控制器在宿主机保管项目 verifier 凭据，沙箱没有平台数据库、凭据文件或 Docker socket。示例规则只解析材料。执行成员代码的学科规则须在独立隔离环境收集观测，由受保护的控制程序根据固定规则得出结论。成员提交的工作流和 Jenkinsfile 均不具有验证服务的报告权。

## 按规则选择授权服务

在社区管理工作台登记服务类型（independent、jenkins 或 github-actions）、版本、协议 research.validation-service/v2 和总容量。在规则列表列出每项规则的 id、version、rule_sha256、formats、environment、resources。例如登记 JSON 数据规则、命令行环境版本和单次所需的 cpu 数量。能够运行同一审核规则的验证机可分别登记。授权服务到目标专题时选定该项目的 verifier 身份并设置项目容量。每个项目使用独立身份和凭据。选用给定项目的凭据访问其他项目会被拒绝。

在专家工作台的「配置交付物与验证规则」中选择带摘要的规则并填写执行时限、排队时限、最大尝试次数。也可以在合同 JSON 中填写调度要求。以下片段属于一个使用 observations.json 交付文件的 checks 数组。请用所登记规则的实际 SHA-256 替换占位符。

```json
{"id":"observation-check","version":"1","artifact":"observations.json","required":true,
 "scheduling":{"rule_sha256":"<64 hex characters>","environment":"observatory-2","resources":{"cpu":1},
               "timeout_seconds":3600,"queue_timeout_seconds":600,"max_attempts":2}}
```

合同冻结规则、版本、摘要、可读格式、环境和最低资源。签发请求时选择符合条件的项目授权，并记录执行服务的软件版本、登记规则的环境、服务及项目授权版本、资源预留和独立运行标识。该执行快照写入成果报告和归档。环境登记值由运维提供，验证程序可以另行报告实测环境。全社区的服务名额、该专题名额和服务总资源在同一个事务中检查。额度是平台的准入预留，主机或容器的物理隔离及运行限额由运维另行配置。修改服务或项目授权后，旧的领取无法继续读取材料或交付新结果。已封存报告会保留原执行信息。

独立验证机可以部署审核过的多个规则。将每份规则以其 SHA-256 加 .py 扩展名存入仅运维可写的目录。下列配置沿用本页后文的独立验证机配置，其余变量照常设置。

```sh
rule=/srv/checked-rules/observation.py
dir=/srv/validation-rules
install -d -m 0755 "$dir"
digest=$(sha256sum "$rule" | cut -d' ' -f1)
install -m 0444 "$rule" "$dir/$digest.py"
export CONTROLLER_RULE="$dir" CONTROLLER_RULE_FLAG=--rules-dir
docker compose -p observations-slot1 -f deploy/controller.yaml up -d
```

独立控制器和离线执行器都支持 `--rules-dir`。上例默认使用单执行槽，`WORKER_PROJECT` 指定项目。需要更多并发时，在同一个服务内配置 `CONTROLLER_CONCURRENCY` 并分配项目额度，各尝试使用各自的私有目录、请求摘要与回执。分别部署多项服务时，为每个服务指定独立 Compose 项目名、工作目录与交接卷。GitHub Actions 和 Jenkins 继续由一次可信 build 领取一项请求，可同时运行多个 build。配置项目凭据和工具链的完整示例见[多项目并发控制器](#多项目并发控制器)。

check-status 与 my-validation 的 services 列表返回每项 id、actor、run、state、attempt、deadline、last_activity、progress、log 和 reserved。events 提供近期进度和日志，history 提供已重试执行的身份及结束原因。审阅者可在运行中的检查界面单独取消或重试，也可向 validation-cancel 或 validation-retry 提交 job 和该项 id。项目内成员只能操作自己请求的作业。每个服务的 eligible_queue 表示当前符合其条件的待分派检查数，共享候选在不同服务的视图中可重叠。取消立即封住该项读写；超时或授权变化会在下一次本地 worker 轮询时使用剩余尝试次数重新排队。新尝试使用新 ID 和新摘要，保留旧尝试记录，其余检查继续。用完次数后必要项以基础设施错误阻止采纳。已完成并汇总的作业须提交新的检查请求。旧的 .async.json 合同仍固定原 actor、provider 和规则摘要，首次执行使用独立时限。升级前已在途的作业保留原 epoch 与原时限。首次将固定服务的执行身份登记为托管服务时，请提前为正在使用该身份的各个专题配置授权和相应规则。尚未结束的旧固定回执将因缺少授权版本而进入基础设施复核，需在新授权下重新检查。此后即使撤销授权并保留旧描述文件，该身份也不能依靠部署文件恢复访问。

## 可重复验收

```sh
python3 -m unittest -v tests.test_validation_service tests.test_validation_pool
python3 -m tests.browser_validation_service
```

测试运行真实 HTTP 与 SQLite，启动独立控制器程序，使用 Jenkins 与 Actions 环境夹具下载两份文件，在控制器外运行固定 Python 算法，核对通过、失败、补件门槛、重复回执、作业取消、超时后重试及服务撤权。针对示例只读容器的实算另外列入部署 CI。验证角色属于模拟身份；生产 Jenkins、科研 GitHub Actions 工作流以及实际成员环境均需获得对应社区授权再联调。

## 独立验证机的运行与恢复

在验证机准备项目专用 verifier 身份、受信任 CA、审核过的规则文件和与社区版本匹配的镜像。设置 `AI4SCI_IMAGE`、`COMMUNITY_URL`、`COMMUNITY_CA`、`WORKER_PROJECT`、`CONTROLLER_WORK`、`CONTROLLER_IDENTITY` 和 `CONTROLLER_RULE`。为 UID 10001 创建私有工作目录，凭据目录内的 `token` 仅向控制器可读。服务端安装描述时固定规则文件的 SHA-256。随后运行：

```sh
docker compose -f deploy/controller.yaml config --quiet
docker compose -f deploy/controller.yaml up -d
docker compose -f deploy/controller.yaml logs --tail 50 controller rule-executor
```

控制器使用 HTTPS 领取作业，重读凭据文件，校验输入并保存回执。离线执行容器运行固定规则，挂载的只有规则和交接卷。该容器关闭网络，不接收平台凭据、控制库和 Docker socket。交接目录由完整请求摘要命名。执行器重新核对文件长度和摘要，结果回传时平台再次核对当前作业代次和授权。结果未知时保留凭据以外的暂存文件，使用原 run 与幂等键重试。管理员可在已挂载的凭据目录内原子替换同一合法身份的 token 后恢复服务。

通过服务面板的 pending、last_poll、作业时限及最近诊断定位积压。日志中 awaiting_executor 表示材料已交接。规则进程报错、超时、无效或过大的报告记为基础设施问题。规则承担科学检查和范围说明。规则应为可重跑的纯计算，执行机断电后可能重算。撤销作业后，控制器下次联通会清理交接目录，离线执行器检测到后终止规则进程组。网络中断期间的物理终止受规则硬时限约束。完全撤销控制器凭据后运维可直接停掉两个服务并清理对应工作卷。不要向不同信任主体共享交接卷。

`bash scripts/check_controller_stack.sh` 从空部署开始，通过 HTTPS 排入双文件任务，停掉控制器，让离线执行容器完成计算，再轮换凭据并恢复控制器。脚本核对容器网络和挂载边界、原请求的验证结果及专家采纳。Jenkins 与 Actions 的实际独立 build 验收见 `scripts/check_network_validation.py` 和工程仓库的 network-controllers CI。

控制器在交接前核对服务请求。规则文件缺失、版本不匹配、执行器信封损坏或指向其他请求时，提交基础设施错误，保留诊断并释放当前作业。版本不匹配时诊断分别记录合同指定的摘要和本机读到的摘要。修复安装后，可按验证作业的重试政策重新检查。

控制器在私有 spool 中封存固定请求摘要、规则摘要与完整检查报告，再用固定键发送。若响应丢失，保留原目录重启控制器即可重放同一结果，之后轮换本机规则也不会改变重放的正文。收到撤权或凭据失效响应后，控制器删除交接卷中正在执行的任务并保留私有回执。新凭据生效后须重新取得服务端对该工作的授权。控制器断网期间，已交出的离线计算最多运行到其本地时限；服务端仍按当前授权与时限审查结果。

## 多项目并发控制器

在社区管理页为同一个 independent 服务登记已安装规则、版本、环境、总容量和资源。再为每个项目授权专用 verifier，填写该项目的容量。服务端在领取事务中审核这些额度。验证机上 `CONTROLLER_CONCURRENCY` 限制本机同时接单和计算的数量，默认 1，范围 1 至 64。调整前按实际 CPU、进程及内存预算分配，确保工作容器总限额足够，并在注册表中登记该验证机可提供的额度。多个独立服务使用独立的凭据、工作目录和交接卷。

准备 `CONTROLLER_IDENTITY/projects.json`，对象的键为项目标识，值为相对该文件目录的凭据文件名。例如：

```json
{"project-a": "project-a.token", "project-b": "project-b.token"}
```

将各项目的 token 文件放在相邻位置，整个目录只读挂入网络控制器。把管理员审核过的规则按 `<SHA-256>.py` 命名并放入 `CONTROLLER_RULE` 指定的目录。使用与本轮源码匹配的镜像，在独立验证机运行：

```sh
export CONTROLLER_CONCURRENCY=3
export EXECUTOR_MEMORY_LIMIT=1g EXECUTOR_CPU_LIMIT=3 EXECUTOR_PIDS_LIMIT=64
export EXECUTOR_JOB_MEMORY_MIB=128
docker compose -f deploy/controller.yaml -f deploy/controller-pool.yaml config --quiet
docker compose -f deploy/controller.yaml -f deploy/controller-pool.yaml up -d
```

单作业虚拟内存上限由 `EXECUTOR_JOB_MEMORY_MIB` 配置，默认 64 MiB。执行器启动时核查可见的 cgroup 和系统预算。所需内存至少为 64 MiB 加并发数乘以（单作业上限加 8 MiB），进程数至少为 8 加 4 倍并发数。验证机上同机部署的其他进程仍需预留空间。控制器对 256 KiB 及以上文件逐份下载和解码；小材料、状态轮询和计算可并行进行。

执行器为管理员审核安装的 Python 数据规则提供独立只读材料目录，阻止网络、文件写入、派生进程和再次执行程序，限制 CPU 时间、地址空间、输出大小及墙钟时间。Linux 需提供 libseccomp 和 Landlock ABI 3 或更高，或允许 bubblewrap 创建隔离的只读挂载空间。缺少两种环境时作业返回基础设施错误。Python 工作环境可通过执行器参数 `--environment-map /opt/toolchains.json` 配置，例如 `{"analysis-v1":"/opt/analysis/bin/python","statistics-v2":"/opt/statistics/bin/python"}`。在 Compose 覆盖文件中把映射和工具链只读挂入 rule-executor，给其现有 command 增加该参数。配置了映射时没有对应标签的尝试会记录基础设施错误。未配置映射时使用镜像随附的 Python。成员提交的文件只作为数据读取，此运行模式禁止执行成员提供的代码。

控制器轮流使用每个项目自己的凭据。每个运行在第一次发送领取请求之前保存项目、端点、provider 和独立 run ID，下载的材料和封存报告留在该尝试的私有目录。执行器只看以固定请求摘要命名的交接目录。运行日志可按项目、run、请求 ID 和摘要对应服务端的 `check-status`。标准大小的结果在 `environment.executor` 中记录执行器自报的 Python 版本、作业环境、隔离方式、内存上限和运行起止时间。已占满原协议大小上限的规则报告保留原文。同一项目一次最多有一个尚未确认的领取请求，队列有工作时继续补足执行槽。日志中的执行器启动时间和 PID 来自离线执行器写入的本次尝试标记。执行器数与服务登记容量取各自限制，服务端还逐项匹配 CPU、GPU、内存和存储资源。预留量描述调度承诺；硬件利用率需要在验证机上单独测量。

升级时保留原 spool、交接卷及其挂载路径。启动后先读取旧版 `active` 及新版 `runs/<project>/<attempt>` 下所有未决回执。单项目旧版若在收到首张回执前崩溃，先以原项目配置重启，再切成多个项目。缩小池容量时已领取的尝试继续对账，空位出现后才领取更多工作。重新加入以前移除的项目可继续对账其原私有目录。凭据撤销或暂不可读会停止该尝试的交接并保留回执；轮换合法凭据后允许再次处理。网络分区期间服务器按请求时限和当前授权审查回执，离线计算受本地硬时限约束。

停机或电源故障可能造成物理计算重跑。服务端依照固定请求、run、授权及验收作业代次检查完成请求，已封存的报文通过原幂等键回放。保留控制器私有卷以对账结果未知的作业。错误诊断与原回执链接到同一科研任务，重试沿用既有的验证策略及证据历史。

### 共享验证服务的项目轮次

社区运维员在服务目录设置总名额、CPU 核、GPU 数、内存与存储 MiB，在每个项目授权中设置项目名额。项目可以各自使用闲置名额，所有并行作业的预留总量仍须满足服务上限。一次领取在同一个 SQLite 写事务内完成当前授权核对、轮次判断和资源预留。完成、超时、取消、撤权和旧代次的预留不再占用额度。请求验证的成员或其委托负责人失效、冻结材料撤回或相关规则暂停时，该项检查及其排队位置也会让出资源。其他项目的下一次领取会在事务内核查，即便原项目的控制器失联也可使用释放的名额。

当两个已授权项目竞争同一个资源时，每个实际轮询且有匹配检查的项目每服务只占一个等候位置，先登记的项目先获机会。调度会给它留出一个名额和所需的 CPU、GPU、内存或存储。另一检查可以使用余量，前提是它不会推迟前面项目的执行。领取成功后该项目退出本轮，下次竞争排到队尾。项目名额已用尽、许可失效、检查已完成或轮询已停止的项目不会无限阻塞其他工作。服务的 `turn_seconds` 控制停止等候后让出位置的时间，默认 30 秒，可设为 5 至 300 秒。这个窗口应长于执行器池轮询一圈的间隔。一个一直没有可用执行器或匹配资源的作业仍可能到达其队列时限。

项目内部按原作业的创建时间排序，每点任务合同优先级最多提前一秒（0 至 100），必需检查额外提前五秒。老任务可超过后来到达的高优先级任务。同分时按创建顺序领取。重试继续使用原作业年龄、冻结的版本及剩余尝试额度。

### 查看执行器和检查

社区运维员在 `/community-admin` 选择项目，展开「执行器监控」。共享服务显示所有当前授权项目的配置名额、已占名额和资源预留。项目管理员在工作台的「项目运行状态」展开相同的监控，只能查看本项目的检查和用量。项目接口为 `validation-monitor`（`group` 取 `all`、`active`、`waiting` 或 `history`，可传 `before`、`limit`）与 `validation-diagnostic`（`job`、`id`）。成员仍通过本人的验证反馈查询提交结果。

监控按当前恢复代次展示服务版本、规则、执行身份、作业等待时间、截止时间、执行时长和重试回执。领取人在当前凭据与授权版本下最近 30 秒的轮询是在线判断依据。等待原因包括没有匹配服务、没有近期轮询、额度或资源不足以及等候前序项目。执行进度与诊断日志由验证服务上报，资源预留是调度台账。机器的瞬时利用率需要部署端指标采集。打开监控时每五秒刷新首页，查看历史页或展开诊断时可手动刷新。

「取消此项检查」结束该检查并释放现有预留。对仍在收集结果且有剩余尝试的基础设施故障，管理员可使用「重新发起此项检查」。等待队列、重试和取消均使用原有科研验收协议；已完成报告保留原回执。管理员可在同一工作台切换服务状态、调整名额和撤销项目授权。调整容量涉及服务或授权版本变更，会使原版本在途执行失效；需要保留其正常结果时，先等在途作业完成，再提交修改。

项目与社区的监控和诊断读取在同一 SQLite 只读快照内核对实例、恢复代次和当次凭据。并行执行的调度器尚未提交进度时，监控仍可查看最近的已提交进度。旧实例首次有权访问监控时会按需建立索引，历史检查和回执保留。调度器按当前项目中尚未结束的检查核对额度；大量已结束的检查可在历史页按游标查看。独立管理进程、备份或 SQLite 提交阶段仍可能短暂等待磁盘和数据库锁。

监控和单项验证详情使用同一已提交状态。即使原项目的调度器尚未再次轮询，请求者权限失效、材料撤回或固定规则暂停后，相应检查也会从在途或等候分页移入历史并显示为已失效；已提交的报告仍显示原结果。单项详情中的 `reserved` 表示仍然占用的预留，`assigned_resources` 保留此次尝试当初分配的资源。操作入口按当前科研角色和作业代次独立核对。

### 本地回执故障与人工恢复

控制器在首次领取前保存项目路由与 run，在交接材料前另存含校验摘要的原始请求绑定。每次完成请求使用同一 run、请求摘要、规则摘要与幂等键。网络应答丢失时，控制器重发已经封存的结果。若普通回执损坏但独立绑定完整，尚未执行的检查可形成有原因的基础设施错误；已有完整封存结果的检查继续对账。工具不会用新 run 补猜已经领取的旧作业。

控制器若在写入绑定、保存回执或下载材料途中中断，会用原 run 重放服务端领取，重新核对请求并下载固定输入。只有全部输入落盘后才写入 `prepared`。若已准备的回执或封存报告由于卷权限而暂不可读，作业保留到权限修复或服务端时限届满。重新执行人工恢复命令时，`already_eligible` 表示该尝试的本地等待记录已清除。

本地暂时性失败、网络超时和凭据不可用均单独计数，最多连续尝试 5 次。各次等待从 `--interval` 开始逐次加倍，单次最多 60 秒。失败次数和下次重试时刻保存在控制器私有卷的 `recovery/`，重启继续原有预算。成功推进恢复该项预算，正常空队列轮询和等待离线执行器不占重试次数。无法证明绑定的工作目录、损坏的封存结果及耗尽预算的尝试保留原工作文件并进入人工处置。若封存结果损坏但绑定完整，控制器以原完成幂等键提交基础设施错误：尚在途的检查释放预留，已经成功的检查保留先前的唯一结果。异常尝试让出本地执行槽。若未确认项目的领取请求或凭据失效，控制器暂停该项目的新领取，并继续服务其他项目。当一个项目已有 32 个待处置尝试时，暂停创建该项目的新领取目录。已在途的尝试继续保留；缩小并发时，原先已领取的作业继续对账。

工作台记录服务端授权、资源预留和最终结果。本机日志的 `attempt` 是管理员核对私有尝试目录的键。若看到 `cleanup_needs_operator`，已退休的目录需要运维按日志中的键检查卷权限并清理；其余尝试继续工作。在可信控制器主机停止控制器，保留工作卷及交换卷，使用原部署账户运行：

```sh
python -m research.controller_recovery --spool /work/spool list
python -m research.controller_recovery --spool /work/spool resume '项目名.32位尝试键'
```

列表给出错误类型、连续失败次数和下次尝试时间。旧单槽目录的键为 `active`。先修复卷空间、权限、网络或项目凭据；文件损坏时只使用该尝试的原始备份。resume 只重置所选尝试的本地预算。以相同项目、端点、provider、两份卷及原规则重启控制器，由平台核查当前授权和旧回执。封存结果、run 或绑定无法查明时，先通过项目工作台检查已生效回执，取消仍在途的检查，或等其到期，确认服务端预留已释放。停止控制器后将对应的私有尝试目录和本地恢复记录移入受控归档，再决定是否按原科研规则重新发起验证。旧版升级前备份整个卷。

可信 Python 规则文件上限为 16 MiB；凭据及规则必须指向普通文件，命名管道或设备文件会被拒绝。

离线执行器将保存回执失败的次数写入交换卷 `.executor-recovery/`，达到上限后停止该尝试。控制器下一次核对时用原绑定回报基础设施错误并清理交换目录；其他规则可继续。在整个交换卷不可写时，执行器在当前进程内停止重试，管理员需先修复存储。网络分区或身份完全丢失时，服务端以冻结的检查时限或管理员取消释放预留，无法承诺离线瞬时撤权或跨重启保存未落盘的数据。CI 容器运行冻结输入副本，受信镜像需提供 `/usr/bin/timeout`，用于在 CI 控制进程失联时结束达到时限的规则。

单个尝试无法读取时，控制器保留该目录。项目有无法确认的领取时会暂停新领取，其他项目继续轮询。无归属的旧 `active` 目录即使无法保存本地诊断也保留原样。若整个 spool 无法写入，当次进程暂停受影响项目的领取并记录 `recovery_storage_unavailable`。离线执行器若无法枚举整个交换卷，记录 `exchange_scan_unavailable`，连续五次失败后停止扫描。两种情况都应修复挂载、空间及权限后重启对应进程。进程存活期间不要替换挂载根目录。

### 空闲轮询与持久回执

内置独立控制器为每个项目单独调整空队列探测间隔。连续空返回按 1、2、4、4 秒等待（默认值），该项目收到工作后重新从基本间隔开始。已有工作、封存结果重传和人工恢复的尝试按各自的恢复时钟处理。通过 `--interval`（Compose `CONTROLLER_INTERVAL`）设置基本节拍，通过 `--idle-max-interval`（`CONTROLLER_IDLE_MAX_INTERVAL`，1 至 15 秒，默认 4）设置空闲退避上限。较长的基本节拍始终保留。

v2 为每个新的领取幂等键保留一条持久回执。即使后来有新作业到达，重试原来的空领取仍返回原空响应，同键更换请求正文会得到 409。已在线的服务持续探测空队列时，平台更新最后联系时间；这些重复空探测仅新增回执。首次联系、离线后恢复联系、凭据或授权修订变化后的首次联系、处理候选检查和实际分配仍产生请求审计及 outbox 事件。旧版的历史回执和事件会保留。

在网络稳定且持续空闲时，每个项目每 4 秒探测一次，回执表每天约新增 21,600 条。低频社区可设基本间隔 2 秒、空闲上限 8 秒，回执每天约新增 10,800 条。单项目和多项目 Compose 控制器都使用上述两个参数。新任务可能等待一个空闲间隔，另计网络、项目轮次和可用执行槽。需要一秒节拍时可将两个参数都设为 1。监控按最近 30 秒的已授权联系判断在线，公平轮次的 `turn_seconds` 和任务排队时限须覆盖实际轮询周期。基本节拍较长时，在线显示可能在两次联系之间变化。

运维可按日观察 `requests.action='validation-take'` 的行数增量、数据库和备份大小，以及各项目从入队到实际执行的 p95。`request.validation-take` 审计事件适合追溯联系状态变化及处理候选检查。项目数、服务数和执行负载会影响实际增量。

托管本地 worker 的服务总额度、项目额度、运行状态和服务就绪检查共用同一套有效执行记录。请求者授权到期或原材料撤回后，其他项目可以在原 worker 再次轮询前使用该名额。已完成和失败次数保留原始作业及最后执行尝试的记录。

服务面板的可匹配队列使用调度器相同的请求者、验证身份、材料、规则、格式和时限约束。固定描述与受托管规则只统计尚未领取的匹配项；容量和项目轮次可能使它们继续等待。
