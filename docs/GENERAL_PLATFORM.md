# 通用科研社区实施与操作手册

专家定义专题、合同和验收标准。成员自行选择工具与算力。科研问题的结论由授权人员签署。

[双语索引](INDEX.md) · [English handbook](USER_GUIDE.en.md)

| 谁来处理 | 第一步 | 交付给谁 |
| --- | --- | --- |
| 社区运维员与项目管理员 | 运维员在社区管理页建立项目并给首位管理员交接新凭据。管理员配置邀请、角色和专题发布范围。[管理入口](COMMUNITY_SERVICES.md) | 负责人、普通成员、审阅者与整合者分别取得项目凭据。 |
| 科研负责人 | 在工作台发布合同，提出并批准研究路线。为执行边选择交接文件和放行条件，为科学前提固定所依赖的成果。 | 成员从大厅领取或接受指派，并查看固定修订及前置材料。 |
| 成员与受限 Agent | 阅读合同，领取任务，在租约期限内续租、归还或提交。用本人结果与反馈找到补件要求。[成员操作](PARTICIPATE.md) | 新修订关联旧成果与审阅意见，提交产生固定清单。 |
| 审阅者与整合者 | 在「验证与审阅」查看获准报告、材料和验证范围，给出支持或补件意见。整合者签署采纳决定。 | 负责人据已采纳来源整合研究问题、记录剩余缺口。管理员另选公开内容。 |

## 部署及第一项任务

依 [部署手册](DEPLOY.md) 初始化服务、项目和角色。登录工作台，在任务版本页打开“通用合同与模板”。专家填写任务名、目标、验收标准、并行名额和交付文件，也可选择已保存模板。模板可下载为 JSON，同一格式可在另一个项目重新导入。更新已有模板时选择当前版本。已发布任务固定模板内容。任务详情中的 bundle 包含完整合同。成员领取后打开“按合同上传”，选择文件并填写责任分工。独立 runner 同时支持 `--text` 和 `--binary`。

## HTTP 合同

所有项目操作沿用 `POST /v1/p/{project}/{action}`，Bearer 授权，写请求使用 Idempotency-Key。通过 `templates` 发现版本，`template-save` 支持新建和导入，`template-export` 输出可移植文档。使用 `publish` 提交 task、title、statement、acceptance 与 template 或 contract。字段包括 background、scope、assumptions、references、inputs、environment、tools、resources、owner、priority、eligibility、tags、fields、review_rules。规则值 independent 要求独立声明，其他文字为专家审阅依据。

```json
{"schema":"research.contract/v1","domain":"computational physics","outputs":[{"path":"trajectory.csv","format":"csv"},{"path":"notes.pdf","format":"pdf","required":false}],"checks":[{"id":"oscillator-energy","version":"1","artifact":"trajectory.csv","parameters":{"omega":1,"absolute_tolerance":0.000001}}],"max_files":4,"max_bytes":262144}
```

文件支持 UTF-8 或规范 base64，清单摘要使用原始字节。格式可选 text、markdown、latex、pdf、json、csv、notebook、code、image、binary、reference。PDF 与图片检查文件头，任意其他科研文件可按 binary 交接。reference 接受含 url 与 version 的 JSON 描述，固定 GitHub PR 来源另沿用既有 source 接口。JSON Schema 支持 type、properties、required、additionalProperties、items、enum、minimum、maximum、minItems、maxItems；未实现的关键字在发布时返回 422。原始字节数同时受固定合同、预留和项目证据预算约束。各存储模式的当前上限见[科研材料存储与恢复](MATERIAL_STORAGE.md)。

## 验证和审阅

`checks: []` 的任务可直接由 reviewer 对 claim 调用 review，省略 report。平台在同一事务复核已封存材料的摘要，记录 format_only 和 domain_validation=not_requested。该操作不占用验证器队列或启动配额。integrator 单独调用 decide，仍需独立于贡献者的支持意见。配置了机器检查时必须先取得该成果的报告。每项检查可设 required=false；必要项失败、未完成或插件缺失均阻止采纳。离线导出保留检查身份、输入、报告、审阅者和决定，允许使用本机匹配的已安装插件复算。旧的数学检查器和综合合同仍按原摘要执行。

运维可在 API 和 worker 的 AI4SCI_VALIDATORS 目录同时部署 `名称--版本.py`，再通过 validators 查看登记。平台仅执行受信任运维安装的适配器；投稿内容作为标准输入数据。插件接收 research.validator/v1、subject、parameters 与单份 artifact（path、sha256、base64）。通过 stdout 返回同一 protocol 和 subject，以及 outcome、reason、scope、limitations，可附 measurements。旧同步接口采用四秒墙钟上限。多文件与长时验证可采用[异步服务协议](VALIDATION_SERVICES.md)并指定独立执行身份。发布时固定插件源码 SHA-256。内附的 oscillator-energy 实际从 t,x,v 计算各采样时刻能量与最大绝对漂移。该检查只覆盖提交的有限采样点。

## 专家拆解与分配 API

读取 research-map 获得当前 plan 和节点。plan-propose 接收 previous、key、node 和 rationale。node 的 type 可为 problem、route、package、milestone、task；parent 表示归属，任务节点的 revision 指向固定合同，depends_on 为前置任务节点的 key 数组。相同父节点可有多条路线。审批者通过 plan-decide 对 proposal 作 approve 或 decline 决定。修改、移动或移除节点需要新提案。环、无效引用和过时审批均被拒绝。每次批准保存新快照、历史前身和受影响节点。执行依赖以该任务固定版本最新封存的提交作为领取时回执。既有票据保留原提交，后续新提交在上下文中标注 execution_inputs_changed。上下文同时列出固定版本的归属路线。执行依赖只要求已提交前置成果；需要科学采纳时，发布任务另填 required_claims。执行票据固定执行路线及上游提交。路线调整后已有快照仍可复核。

成员或 Agent 用 resource-profile 登记 tags、available 和 environment。合同 eligibility 表示必要标签，resources 是同名资源量要求。coordination 返回按优先级排列的可领取任务、匹配者、执行状态、申请、指派和计量。成员可直接 claim，也可 task-apply，负责人通过 task-offer 邀请指定执行者；受邀者在 my-offers 中查询并用 task-respond 接受或拒绝。接受时事务调用同一 claim 操作，才产生实际租约并预留容量。名额被占时可在归还或超时后重试。heartbeat、block、release、reap 沿用原协议。自带执行器可用 execution-handoff 获取本人固定版本的 research.executor/v1 请求；执行器自主决定是否执行。

resource-limit 记录按单位计的项目或固定任务额度。成员对本人 attempt 调用 resource-log 报告已用量，超过任一口径时整笔拒绝。此账本计量自报使用量。证据字节与验证器启动仍由平台强制计量；外部电脑、GPU 和模型账户由提供者控制。运行 `python3 -m unittest tests.test_organization -v` 验证图、准入、分派、容量和额度。

## 讨论、失败经验与问题整合

discussion-post 的 anchor.kind 可选 topic、node、question、revision、claim、plan_proposal。node 引用固定 plan 中的节点，其他科研对象引用固定记录。填写 title、text、category，用 reply_to 回复、quotes 引用其他讨论。附件选取封存材料的 manifest 与 name，discussion-file 按 post 和 index 读取原始字节。撤回原文件会同步停止读取。专题内的论坛读取权限可单独委托给 Agent。

knowledge-search 支持 query、category、subject、thread、cursor、limit。用 negative 检索失败方法，用 blocker 查找阻碍。discussion-updates 提供本人参与或被引用讨论中的后续回复。负责人可调用 discussion-derive，用原帖、kind=revision 和任务发布合同生成新任务；kind=plan_proposal 可生成待审批拆分。帖子和新任务可双向检索，发帖不会产生正式审阅记录。

integrator 对固定图中的问题调用 problem-integrate，指定 node、plan、已采纳 claims、summary、gaps 以及 partial、resolved 或 reopened。problem-status 报告当前结论。源采纳撤回、证据失效、影响路径或该问题子树变化会触发重新复核；子任务完成后母问题仍默认开放。运行 `python3 -m unittest tests.test_community -v` 复验。

## 专家与成员工作台

1. 由单社区运维使用部署手册中的 init、project、member 命令预置项目和角色。专题名称、公开范围、参与规则和研究内容随后在网页配置。每个专题拥有独立项目凭据，首次生产部署需设置 TLS 与备份保管地点。
2. lead 在“任务 → 通用合同与模板 → 配置交付物与验证规则”添加输出、选取验证器或使用人工审阅；也可从 JSON 文件导入模板。选择科学前提时使用已采纳成果列表。在“研究路线”创建主问题、子问题、候选路线、工作包、里程碑，再选择实际任务及执行依赖并审批。任务标识和节点标识在页面显示，跨对象操作按名称选择。
3. 成员在“分派与资源”登记能力、申请或回应指派，也可从大厅直接领取。提交页面提供按合同命名的文件选择器。“我的工作”列出执行记录和反馈；需要补件时可绑定旧审阅提交新版本。任务搜索支持领域、标题、工具和标签，排序采用合同优先级。
4. “研究讨论”按类别、关键词和研究对象检索，附件选择已封存成果。帖子可产生后续任务或拆分提案。reviewer 从队列进入“直接人工审阅”或“检查此主张”；integrator 在队列中作出采纳决定，再在研究路线页对具体问题整合、记录缺口或确认解决。
5. admin 在“专题发布”选择拟公开的记录、依赖和具体文件，预览后发布。/topics 展示专题目录。专题页面只展示获得授权的路线、讨论、成果文件、署名与整合摘要。撤下后重新读取页面生效。

合同 storage 可选 inline、compressed 或 filesystem。compressed 使用 SQLite 无损压缩，filesystem 使用独立文件；材料下载、原始字节预算、导出、备份核查及撤回使用同一份原始内容标识。未配置时沿用旧存储策略。

## 外部验证服务与部署验收

运维使用 `python3 -m scripts.install_http_validator /srv/validators sample-sum 1 https://your-validator.example/verify` 安装固定服务地址的适配器。将该目录以只读方式挂载到需要执行或发布合同的进程，并设置 AI4SCI_VALIDATORS。服务接收 POST JSON（协议、validator 身份、冻结输入、artifact、parameters），响应中原样返回 protocol、validator 和 subject，并提供 outcome、reason、scope、limitations，以及可选的 environment 和 measurements。测试的环回服务重算数组总和，正反样例会分别通过和失败。离线验包只核对其归档回执，不连接远端。默认 Compose worker 使用 network_mode: none；使用远程适配器需要单独部署有定向出站权限的可信验证进程。

- `python3 -m unittest discover -v` 运行合同、HTTP 适配器、历史兼容、故障与恢复测试。
- `python3 -m tests.browser_platform --evidence /tmp/three-domains.json` 在同一部署创建数学证明、计算物理与文献专题，经浏览器和 HTTP 完成冻结模板、拆题、分配、提交、审阅、采纳、局部整合、公开和重启。JSON 中保存实际记录标识及导出摘要。可用 --chromium 指定现有浏览器。
- `./scripts/check_compose.sh` 通过 TLS 提交 CSV 和二进制材料，由隔离 worker 实际执行振子检查并由独立角色采纳，同时继续执行旧版恢复与容器检查。

验收参与者和科研 GitHub 对端使用模拟。真实陌生专家的独立可用性、长期并发负载和现场交接仍需实际社区试点。自报外部资源不控制成员设备。当前未提供集中算力调度、通用对象存储后端、完整 JSON Schema 方言或 Lean 专项验证器。

任务负责人可在网页按成员选择，API 使用 task_owner。指定成员只获该任务的指派权限。task-search 支持 query、kind、domain、tag、min_priority 和 claimable，按优先级与稳定标识分页。results-search 支持按主张、范围、任务及当前采纳状态检索。plan-history 记录各次审批的影响范围。Agent 可从专题指南取得版本化协议入口 /v1/protocol/research-community-v1。

## 工作依赖与指派

[专家材料交接](EXECUTION_HANDOFF.md)说明如何选择固定上游及具体文件，如何区分已提交、验证通过和专家采纳条件。[指派与容量](ASSIGNMENTS.md)说明专属任务、过期、撤销、改派及共享容量的边界。上述功能使用同一研究路线、租约和预算。
