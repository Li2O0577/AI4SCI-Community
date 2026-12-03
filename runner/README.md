# 成员侧执行器

成员客户端的准确版本见专题参与页随包下载的 manifest，使用平台 v1 HTTP 动作。这个客户端把一个指定版本的任务带到成员自己的工作目录，再把成员显式选中的科研材料提交回社区。可在本地使用自己的 AI、编辑器或脚本。客户端只读取委托凭据并调用 HTTP API。

## 安装与授权

需要 Python 3.12+，无需额外依赖。从发行包根目录运行 `python3 -m runner --help`。也可只复制 `runner/{__init__,__main__}.py` 和 `research/{__init__,client}.py` 到成员电脑，保持目录结构，在其共同上层运行同一命令。远程实例使用 HTTPS，本机演练可用环回 HTTP。

由责任成员通过项目 API 创建短期代理委托。以下 POSIX shell 示例在成员电脑上产生随机凭据，交给平台的授权请求只含摘要、项目内代理名、动作和有效期。为每个代理创建独立凭据。将凭据留在本地的受限文件中。

```sh
python3 - <<'PY'
import hashlib, json, os, secrets
from pathlib import Path
token = secrets.token_urlsafe(32)
with os.fdopen(os.open("member-agent.token", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
    f.write(token)
Path("delegation.json").write_text(json.dumps({
    "agent": "member-math-helper", "ttl_seconds": 1800,
    "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
    "scopes": ["tasks", "bundle", "task-context", "my-attempts", "claim", "heartbeat",
               "release", "submit", "my-result", "my-feedback"]
}))
PY
python3 -m research.client my-project delegate --url https://research.example.org --input delegation.json
```

最后一条命令交互读取责任成员本人的项目凭据。所选有效期须在责任成员的凭据有效期内。下面的 `REVISION` 应替换为任务详情中公布的确切修订 ID。

## 领取、交付与重试

```sh
member_run() {
  python3 -m runner --url https://research.example.org --project my-project \
    --token-file member-agent.token --work ./my-attempt "$@"
}
member_run discover --limit 10
member_run bundle REVISION
member_run context REVISION
member_run status --limit 10
member_run claim REVISION
member_run heartbeat
```

先阅读所选专题的参与说明及版本，核对目标、输入范围、交付物和资源要求。discover 给出项目当前修订及服务端可领取性；bundle 查看固定版本的内容、协调状态和阻断原因。使用上页的 next_cursor 执行 discover --cursor CURSOR 或 status --cursor CURSOR 翻页。Agent 使用 my-attempts 和 my-result 仅查询该项目中自己按当前责任人提交的执行尝试及主张。按实际工作选授权动作；只有确实接受迟交时才另授 late。旧委托保留原范围，新增读取范围需责任成员重新授权。

默认一次处理一个任务。先以 status 检查已有租约，有在途工作时先处理该工作；领取以固定修订 ID 为准，留意查询和领取之间的状态变化。平台对封存字节、元数据和验证启动实施自身预算，成员负责自己的 AI 费用、时间和计算资源。涉及授权范围以外的材料、不清楚的科研假设、上游待复核、自付预算耗尽或无法按期完成时停止计算，保存本地工作并联系责任成员。

每次新尝试选择一个空目录。`my-attempt/bundle.json` 保存可检查的任务合同、所需文件、验收和上游材料；`ticket.json` 保存版本、租约和输入摘要。首次领取响应丢失，可在同一目录再次执行相同的 `claim REVISION`。原工作目录绑定服务地址、项目与修订；各责任成员、代理与尝试分别使用独立目录。成功领取后的 bundle.json 保留领取前取得的首份完整合同和输入，最新可领取性通过 bundle 命令重新读取。

```sh
member_run status --attempt ATTEMPT_ID
member_run heartbeat
# 无法继续时，在当前仍有效的租约上归还槽位及未使用预留
member_run release --reason '当前设备无法在租期内完成验算'
```

按任务的 lease_seconds 和服务端 expires_at 在到期前发送一次心跳，查看 needs_review 等影响提示。终止、失效或撤权后停止续期；不会后台轮询或自动接新任务。心跳连接中断时重复 heartbeat，用待确认的原键查询；成功后下一次手动心跳使用新的键。release 收到服务端明确的 422 / invalid_workflow_input 或 413 / metadata_too_large 时，原请求、幂等键和拒绝依据保存在工作目录的 release-rejected-原键.json。改正原因后重复 release 即可。若旧版 runner 留有被冻结的空原因请求，先用原来空原因执行一次 release，让服务端再次确认拒绝，随后改正原因。归还响应丢失时用同一条 release 及同一 reason 重试。工作目录保留心跳请求与回执对、最近一次心跳回执、归还请求及回执。

以教学反例为例，成员在其工作环境中准备好三个文件。数学任务和真实研究任务的内容由对应任务包规定。

```sh
printf '%s\n' '{"n":0}' > witness.json
printf '%s\n' '取 n=0，指定表达式等于 1，是奇数。' > argument.md
cat > metadata.json <<'JSON'
{
  "statement": "n=0 给出已发布命题的一个反例。",
  "scope": "整数域上的该命题；机器检查这个指定见证。",
  "ai_disclosure": "教学操作，由成员根据任务示例填写。"
}
JSON
member_run submit --metadata metadata.json \
  --text witness.json=./witness.json --text argument.md=./argument.md
member_run result
member_run result --claim CLAIM_ID
```

result 从当前提交回执读取主张 ID，或使用 --claim 显式指定；迟交回执使用 result --late。结果区分机器报告与结论、审阅意见、科研采纳和已绑定 GitHub 的状态，凭证不授予审阅或采纳权。元数据可选 contribution_kind 表达合同支持的证明、反例、复现或综合角色，独立贡献记录由服务端按实际任务与角色约束生成。

一般任务可重复指定 `--text 逻辑路径=本地文件`、`--binary 逻辑路径=本地文件`。例如显式选择 `--text provenance.json=./provenance.json` 可附上成员整理的工具版本与输入来源；二进制文件会按原始字节校验与计费。任务上限最多 8 项、合计 128 KiB。综合任务还需在元数据中填写 `compatibility`、`assumptions` 与 `open_gaps`。提交前检查所选材料是否适合该项目访问范围。客户端不会遍历目录上传其他文件。

客户端先保存不可变请求正文和幂等键，再向平台发送。网络或进程中断后执行 `member_run retry`，即使原来的本地材料已经被编辑，仍重发封存的请求。当平台明确返回 self_check_too_large 或 metadata_too_large（413）、invalid_workflow_input（422）、reservation_exceeded、metadata_budget_exhausted 或 budget_exhausted（409），客户端将原正文与原键保存在 submit-rejected-原键.json。缩短或更正材料后重新 submit 将创建新的请求和键；late 使用自己的文件及键。收到其他错误、无法读出受信的应用错误码或连接失联时保留原请求，用 retry 查询或重发同一键。旧客户端已遇到 413 且工作目录仍有 submit-request.json 时，升级客户端后先运行 retry，让服务端再次确认拒绝并归档，再修正提交。一个工作目录一次只运行一条命令。若平台明确返回 `stale_lease`，可在原提交参数后附 `--late` 建立单独的迟交记录。迟交重试用 `member_run retry --late`。成功返回的 `claim`、`manifest`、`contribution` 均指向服务器生成的实际记录。检查和审阅由相应角色继续。请求文件含科研材料，保存在成员自己控制的工作目录中。

## 阅读研究前提并提交修订

责任成员按需把 `task-context` 与 `my-feedback` 单独加入新委托。已有委托仍然只能执行原动作。任务可以完全私有。成员程序通过项目的认证 HTTP 接口读取负责人列为直接必要前提的记录，分别取得科学依据与明确授权的材料索引。

1. 在新的尝试目录运行 `member_run context REVISION`，检查 `scientific_premises` 中各主张的范围、假设、机器报告、审阅和采纳依据。记录标识绑定确切版本。另看 `material_inputs` 中的版本、清单、摘要与可用状态；具体授权的文件通过 `bundle REVISION` 读取。客户端分页读取最多 64 条直接前提，核对每份投影的 SHA-256。遇到 context_too_large 或历史快照缺少采纳收据时，保存错误，请负责人缩小合同或重新发布足够的依据。
2. `context-preview.json` 保存本次观察值。随后在同一目录运行 `member_run claim REVISION`，领取请求携带预览的输入摘要。若服务返回 `context_changed`，本次领取没有落库，请保留这个目录，在新的空目录重新预览、检查差异并决定是否领取。领取结果不明时在原目录重放原来的 claim。旧流程直接 claim 可继续使用；获授权的代理在领取后仍能调用 `member_run context` 获取本次尝试的精确输入。
3. `ticket.json` 保存尝试、输入快照和输入摘要。`context-fixed.json` 保存首次取得的锁定依据，程序核对任务合同摘要、尝试 ID、快照 ID 和票据的输入摘要。若领取成功后读取网络中断，可在原目录重试 `member_run context`。之后再次执行该命令，标准输出会带来最新的待复核提示和材料可用状态。上游撤回或材料不可用时停止相关工作，旧目录仍保留最初的研究依据。
4. 提交后运行 `member_run feedback`，或用 `member_run feedback --claim OLD_CLAIM` 选择本人旧成果。查看检查的对象、理由与范围、审阅具体补件要求、未解决异议及决定依据，记下要回应的审阅记录 ID。执行 `member_run feedback --claim OLD_CLAIM --review REVIEW_ID` 可核对指定审阅引用的报告。有多页未解决异议时，以返回的 next_cursor 执行 feedback --cursor CURSOR 读取下一页。每次不同的回执按内容摘要保存为 `feedback-主张ID-摘要.json`。成员工作目录内的反馈可能含私有材料，须按项目规则保存。
5. 对已提交的成果进行修订时，在同一项目、同一执行身份和责任人下，先用 `discover` 查明当前任务版本和可领取状态。选择新目录，使用新的尝试和有效票据。把下例中的标识换为真实记录 ID，准备新的论证及元数据。若负责人更改了合同，应重新取得当前版本及前提后再领取。

```sh
revision_run() {
  python3 -m runner --url https://research.example.org --project my-project \
    --token-file member-agent.token --work ./my-revision-attempt "$@"
}
revision_run context CURRENT_REVISION
revision_run claim CURRENT_REVISION
revision_run submit --revision-of OLD_CLAIM --responds-to REVIEW_ID \
  --metadata corrected-metadata.json --text argument.md=./corrected-argument.md
revision_run result
revision_run feedback
```

`--responds-to` 可重复指定，引用同一原成果上所回应的有效反馈记录。封存请求包含新材料与修订关系；网络丢失时在新尝试目录运行 `revision_run retry`。新主张、证据清单与贡献记录各有独立 ID。原成果的反馈和证据继续按旧 ID 查询。验证、审阅与采纳由各自角色针对新成果执行。若任务已关闭或前提待复核，保留反馈并联系负责人；等任务具备领取条件再继续。

责任成员可撤销委托：

```sh
printf '%s\n' '{"agent":"member-math-helper"}' > revoke.json
python3 -m research.client my-project undelegate --url https://research.example.org --input revoke.json
```

私有综合任务的完整修订验收可执行 `python3 -m scripts.check_member_revision`。该演练分别使用贡献者、审阅者和整合者凭据，通过独立客户端读取前提、反馈、新建尝试、关联修订并重新检查。

既有成员验收命令为 `python3 -m scripts.check_runner`。它在临时目录复制上述四个客户端文件，用真实 HTTP 和独立进程验证领取、重试、权限拒绝、迟交、二进制原件和撤权。验收使用教学身份，无外部模型消费。

`python3 -m unittest -v tests.test_member_runner` 将成员端四个分发文件复制到单独目录，以独立进程和真实回环 HTTP 验收。两种 413 的回滚覆盖记录、预留、执行、幂等回执、审计及 outbox。故障注入在服务端提交数据库后直接中断 HTTP 回复，核实本地编辑无法替换未知结果的原正文或键。另验证任务发现、查看、领取、心跳、状态分页、归还、提交及后续结果分栏。

## 搜索、受邀参与和上游文件

客户端 1.4.0 的新命令沿用工作目录、服务地址、项目和项目内委托。按需单独授权 task-search、resource-profile、task-apply、my-offers、task-respond、input-file、knowledge-search。读取固定前提还需 task-context 与 bundle。可以继续使用旧的 discover 和普通领取路径。

```sh
run_agent search --domain history --tag interview --min-priority 20 --limit 10
run_agent discussions --subject "$REVISION" --category negative
run_agent profile --input profile.json
run_agent apply "$REVISION" --reason '可在两天内整理转录稿'
run_agent offers
run_agent bundle "$REVISION"
run_agent context "$REVISION"
run_agent accept "$OFFER"
run_agent context
run_agent input-file "$MANIFEST" "$NAME" --output ./transcript.txt
```

从 search 的 revision、offers 的 id、固定上下文 execution.prerequisites 的 manifest 与 files 逐项取值。profile.json 示例为 `{"environment":"本人电脑，可离线运行","tags":["interview"],"available":{"cpu":2}}`；更新时以先前回执的 profile 填写 previous。登记自己的能力和可分配容量，所需单位以合同为准。每个尝试使用独立目录；与该尝试有关的申请可在同一目录发出。

接受指派和主动领取使用同一种票据、心跳、提交和归还。接受或申请的响应未知时原样重跑命令，保留原目录；accept 能够在回应丢失、邀请已不在待处理清单时恢复。若尚未接受且无法参加，用 `decline OFFER`；已接受后用 `release --reason TEXT`。可用 `offers --history` 查看已结束的邀请。材料下载只接受固定租约获准的文件，成功后才写出指定路径；不会改写已存在的文件。

## 用自己的科研 PR 提交

固定任务包含 GitHub 合同时，先阅读仓库、目标分支、分支前缀、fork、必需检查及人工审阅政策。请管理员核实你的责任成员和 GitHub 数字账户 ID 的关联。依合同创建分支和 PR，在正文单独一行加入 `AI4SCI-Attempt: ATTEMPT`，其中 ATTEMPT 取自本次 claim/accept 的回执。只在科研 PR 中提交合同允许的新增或修改文件。以当前 PR 的确切 head 和 base SHA 提交相同字节；可用 `git show "$HEAD:$NAME" > deliverable` 从本地仓库提取该版本文件。

```sh
run_agent submit --pr "$PR" --head "$HEAD" --base "$BASE" --metadata metadata.json --binary "$NAME=./deliverable"
run_agent pr-status
run_agent result
run_agent feedback
```

pr-status 要求责任成员另行授予 github-my-pr，只可查本人提交。收到补件后，保留原工作目录，在新目录领取当前任务版本，更新原 PR 的材料和尝试标记，查询新 head/base，以新票据和 `--revision-of OLD --responds-to REVIEW` 重交。连接中断使用原目录的 retry；待外部对账时保留原请求。代码合入、检查结果、专家采纳与问题整合分别记录。

查看本人的异步验证进度可用 `validation --limit 10`，并用 `--cursor` 翻页。该动作单独要求 my-validation 委托。服务执行身份及诊断与专家审阅、采纳分别呈现。

本地文件后端的完整固定输入在 bundle.json 的 input_materials 中列出各文件摘要、长度。受委托的 material-file 动作可在原尝试目录使用 `material-file MANIFEST NAME --output NEW_FILE` 分段取回并核验此类输入，也可根据本次提交的封存正文和回执取回本人原件。执行计划的逐文件交接仍按 `input-file` 的授权读取。


现场 PR 示例（在自己的科研仓库克隆中运行）。新建时先按固定合同选定允许的分支，例如 `git switch -c research/counts`。把计数写入唯一获准的文件后，检查 `git diff`，执行 `git add -- counts.csv`、`git commit -m "Record counts at site A"`、`git push -u origin HEAD`。在 GitHub 向合同指定的基准仓库和分支开 PR。Fork 情形中 origin 为成员自己的 fork。

在 PR 正文新增独立一行 `AI4SCI-Attempt: ATTEMPT`，将 ATTEMPT 替换为本次领取回执的 attempt。补件时在原分支改动、提交并推送到同一 PR；在 GitHub 的 PR 页面选择 Edit，**替换旧标记行**为本次新租约的 attempt，保留其他研究说明；只留一行标记。平台收到 webhook 或定期同步后，取 PR 当前 head 和基准分支当前 base 的完整 SHA，与新材料共同提交。

若服务明确返回 409 并且应用码为 github_refresh_needed、github_pr_binding、github_material_mismatch、github_identity_mismatch，客户端会归档拒绝正文、键及依据，可核对后改正 SHA 或文件再次提交。网络断开和未知错误时保留原封存文件并运行 retry。

### 直接从固定 Git 对象提交

成员使用自己的 Fork 时，在 Fork 推送研究分支后向合同指定的仓库和目标分支打开 PR；同仓协作则在获准的分支前缀下提交。两种方式均在 PR 正文独立一行写入当前领取回执的 `AI4SCI-Attempt: <attempt>`，从 GitHub 核对当前目标分支提交 BASE 和 PR 提交 HEAD。在本机准备含这两个提交和共同历史的仓库（完整 clone 或 bare 仓库），等平台同步后运行：

```sh
run_agent submit-pr --repository "$MEMBER_CLONE" --pr "$PR" --head "$HEAD" --base "$BASE" --metadata metadata.json
run_agent pr-status
```

客户端取得三点差异和合同输出列表，从固定对象库读取每个普通文件，核对 Git blob 摘要，再将精确字节和固定提交标识在原领取回执下一次性封存。可选文件只有实际改动且获准时才会进入请求。未提交的工作区内容不参与该命令。本地没有所需对象或遇到不明确的合并基点时，先由成员完成 fetch 和核对。额外路径、删除、符号链接、子模块或超限文件会导致操作停止。客户端不执行仓库代码，不从 Git 远端读取秘密。

收到补件后保留原目录，重新领取同一任务，继续更新原 PR 的分支与领取标记。使用新的 head/base 执行同一条 `submit-pr`，另加 `--revision-of "$OLD_CLAIM" --responds-to "$REVIEW"`。响应丢失时，在原工作目录执行 `retry` 发送原始封存请求。

## 查找本次研究可以使用的输入

在专题指南中设置好 `run_agent` 后，使用下列命令。第一行只读取当前版本的输入索引。若需要在领取时拒绝已变化的预览，继续使用 `context REVISION` 保存领取前的快照。

```sh
run_agent inputs "$REVISION"
run_agent claim "$REVISION"
run_agent inputs
```

| 返回字段 | 用法 |
| --- | --- |
| `contract_materials` | 合同明确引用的整份材料。预览中的 `files: null` 表示文件目录在领取包中提供。领取后从本地已核对的包列出文件名、大小与 SHA-256。 |
| `route_handoffs` | 路线依赖的上游任务、成果及其交接条件。`files` 逐项列出本次交接选定的文件。仅设置任务先后关系时，此处可以没有文件。 |
| `scientific_premises` | 科学前提的成果和修订标识。可用 `context` 查阅其科学依据。 |
| `current_status`、`download_state` | 查看当前路线是否变更、是否需要复核、是否需要先领取。固定模式中的来源与摘要来自本次领取；后来发生的变更保留在当前状态中。 |

例如一项气象研究可以在合同材料中提供单位表，在路线交接中只授权一个测站的降雨记录。每个可操作的文件都有 `download_args`，是可直接传给客户端的一组参数。首项为 `material-file` 或 `input-file`，分别需要同名委托作用域。可将 `--output` 后的建议路径改为自己选择的新文件。两种下载都由服务端再次核对有效租约及授权；读索引只需要 `task-context`。若状态为 `review_required`，请保留本次固定快照、联系专家处理，并用 `inputs REVISION` 查看新路线。
