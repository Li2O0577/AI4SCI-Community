# 综合、撤回与贡献归属

负责人把综合单独发布为 `kind=synthesis` 的任务。发布时用 `required_claims` 列出必要的上游主张版本。领取时检查每项主张的当前采纳和所有必要祖先，固定输入快照中的主张、任务版本、材料、检查、语义审阅和采纳决定。每项贡献只能引用已存在的主张，因而新提交的必要依赖不会产生循环自证。历史快照永远指向领取时的证据。

成员提交 `argument.md` 时还需填写 `assumptions`（已用假设列表）、`compatibility`（上下游定义、量词、单位与适用域能够衔接的理由）和 `open_gaps`（已知缺口列表）。结构检查重读固定引用、核对当前来源与输入快照。声明仍有缺口时报告 inconclusive。报告说明只检查引用；审阅者可以反对任何逻辑跳跃，即使材料齐全、引用检查通过。整合者另行对指定主张作决定。任务数量与 PR 状态均不触发上层结论。

## 撤回演练

```bash
python3 -m scripts.synthesis_demo --evidence /tmp/ai4sci-withdrawal.json
python3 -m unittest -v tests.test_integration
```

演练以同一操作者控制的教学身份作出三个决定。A 的整数证书由精确检查器检查；B 综合 A；C 再综合 B。另一个已领取的 C 任务仍在执行。整合者撤回 A 后，B、C 及在途尝试各有一条影响记录，其中保存触发决定、对象版本和一条依赖路径。存在多条路径时保存最短路径之一，所有直接依赖均保留在原始主张。原有决定保持原值；队列改为待复核。复用旧审阅重新采纳 C 会收到 HTTP 409。工作流允许保存基于陈旧输入的材料；依赖检查仍阻止其晋级。

首版对必要依赖采用保守的修复方式。维护者针对正确输入建立新任务修订，领取者提交新的主张，完成检查、人工审阅及明确采纳。整合者将原影响记录标注为 `superseded` 并引用同一任务的新采纳主张，原主张仍保留其历史情况。更正 B 之后，C 仍需针对新 B 单独修订和复核。若希望证明原结论独立于被撤回前提，可以在新修订中移除该依赖并说明证明，不允许用一句“无影响”覆盖原依赖。

| 操作 | 身份 | 输入要点 |
| --- | --- | --- |
| `withdraw` | 整合者，人类角色 | `claim, decision, rationale`，须匹配当前有效采纳。提交者不能撤回自己成果的采纳决定 |
| `impacts` | 项目成员 | 返回影响路径和复核处置历史 |
| `reassess` | 整合者，人类角色 | `impact, disposition, rationale`。补交修订为 `requires_revision`。用新成果替代时填写 `superseded, replacement`。再次处置须携带 `previous` |
| `ledger` | 项目成员 | 按问题提出、任务设计、研究、综合、触发验证、语义审阅、整合和更正列出 actor、owner 及对应的证据 ID |
| `attribution-dispute` | 贡献者、审阅者、负责人或整合者 | `kind, subject, requested_credit, rationale`，引用台账已有记录 |
| `attribution-resolve` | 另行获权的整合者 | `dispute, outcome, rationale`；保存 confirmed 或 declined 注解。原行为与责任人保持可追溯 |

贡献台账保留验证请求者与其控制主体。机器运行不产生独立研究者身份。署名争议处理的结果作为新注解附在原记录上；平台不自动判断论文署名、顺序或报酬。

## 实质异议和原范围复核

FR-06、FR-09、FR-10 / WP-06、WP-09。审阅人对固定主张给出 `revise` 或 `oppose` 即提出一项实质异议。该 review 的 ID 就是异议 ID，固定报告、范围、理由和利益关系。每一条同时到达的异议单独保存。当前状态立即暂停展示既有采纳，检查结果仍保留。后来的支持意见只能作为处置证据。

1. 整合者在网页「待复核影响」或 `resolve-objection` 单独处置每一项。填写 `objection, previous_decision, review, report, outcome, rationale`。尚无决定时明确传 `previous_decision: null`。整合者必须独立于贡献者和提出该项异议的人。驳回异议（`dismissed`）须以最新非作者支持审阅和通过的复核者检查为据；要求修订（`requires_revision`）保持该版本待复核，另行提交修订。处置记录只追加一次，陈旧证据、重复以其他幂等键处置均返回 409。
2. 驳回某项异议时，原采纳决定和原固定输入继续有效。沿必要依赖产生的每条下游影响仍然待复核。整合者依拓扑顺序对每项调用 `reassess`，传 `disposition: reaffirmed`、对应的 `impact`、该项上一处置 `previous`、目标的 `previous_decision`、当前 `review` 和理由。该路径仅用于源异议已明确驳回、仍引用相同采纳决定、前提可用的情况。有其他异议或影响时该主张继续待复核。
3. 替换任一已有采纳决定（包括改为暂缓、拒绝）与撤回使用同一传播算法。下游改变的决定 ID 永久保留在原输入快照中，这类影响需要新提交。已领取工作的 `heartbeat`、`block` 回执给出 `needs_review`、`blocking_dependency`、`changed_source_decisions` 和历次 `impacts`。新领取在依赖不可用时返回 409。控制面不替换执行者的输入。
4. 对相同固定数学证书产生相反的 pass/fail 时，两个报告经 `report_conflict` 记录关联并触发传播。需调查并在修订后重新验证。没有可判定结论的检查、单纯的支持意见与基础设施错误保持各自原义。综合任务的结构检查会受上下游状态变化影响；其结果需结合快照与人工复核解释。
5. 旧库中的负面审阅和既有数学证书的相反报告在读队列和领取时也会触发保守投影；字段 `conflicting_reports` 列出一对实际报告。首次处置该类旧异议时，系统按当时可见依赖补记影响并保留实际写入时间。已发布综合合同依旧按固定摘要选择原始实现 `research/synthesis_legacy.py`（基线 integration.py 的原始字节），导出使用相应源文件并标明摘要。旧结构检查会把曾有影响的来源持续标为待审。即使源异议已驳回、人工已复核，重新运行该固定版本仍可能返回 inconclusive/source_needs_review。需要新的通过报告时，对原任务发布采用新检查器的后继版本，重新领取、提交和复核。原报告及检查器摘要继续可查。整数检查器字节未变。

**复现与验证。** 在 `39e1456` 上先运行新增的冲突测试。对 A 提交反对后队列返回三个 adopted；再提交 support 后 decide 成功；暂缓和拒绝后的下游及在途影响均为零。修复后运行 `python -m unittest -v tests.test_review_conflicts tests.test_integration`，11 项通过，涵盖三层传播、同时提交两项意见、逐项处置、迟到决定、材料记录缺失时停止沿用采纳、换用旧检查器和导出离线核对。相反的数学报告在测试中通过受控故障注入产生。
