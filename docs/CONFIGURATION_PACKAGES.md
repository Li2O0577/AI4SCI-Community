# 迁移科研社区配置

项目管理员可以将专题的组织结构交给另一个独立部署的社区。先在目标部署创建项目并取得该项目的管理员凭据。源项目与目标项目可以使用不同的标识。每个专题分别授权与提交。

| 需要完成的操作 | 交付物及入口 |
| --- | --- |
| 在另一项目建立研究组织结构 | 管理工作台「配置迁移」，或本页的配置 CLI |
| 交换、保存和复核已经产生的科研证据 | 科研成果归档 |
| 恢复实例的历史、证据和状态 | [备份、权限库和恢复操作](RECOVERY.md) |

## 管理员网页流程

1. 登录源项目，在「配置迁移」勾选允许交付的研究问题、任务模板、任务、路线节点、专题说明与参与指南、准入规则和额度。选取任务使用的模板、命名问题以及路线节点使用的上游、父节点。任务发布时自动创建的问题随任务一起转移。
2. 点击「检查所选配置」，展开内容。确认自由文本、引用、负责人自行定义的字段和验证参数适合交给接收方。平台按结构排除身份、署名、记录、附件、文件授权和凭据字段，并检查常见秘密格式。管理员须审阅自由文本可能包含的人名、私密研究内容或未标记的秘密。确认后下载 JSON。
3. 登录目标项目，打开「配置迁移」，选择 JSON。在每个仓库槽位的下拉列表中按名称选择本项目已授权的仓库，网页自动使用经过核对的仓库编号。命名验证规则须在目标环境安装，或授权支持指定摘要、格式、资源与环境的服务。源实例的仓库地址、安装与凭据路径、服务身份及验证器程序均不会移植。
4. 点击「预览目标项目」，核对数量、同名对象、缺少的服务和错误。缺服务时先完成部署端安装或项目授权，再次预览。非默认的 GitHub 自动排队模式仍受目标独立部署的保护配置约束。
5. 点击「确认在本项目导入」。服务在单一事务内重建引用、冻结目标任务版本并保存回执。可直接打开「研究路线」检查父子关系和交付条件。专题说明归入私有草稿，目标管理员在「专题发布」另行选择公开对象、文件与署名。新成员按目标项目的正常准入手续加入。重新导入完全相同的包与绑定会返回原回执。

## CLI 与多专题

随源码运行以下命令。也可以用 `RESEARCH_TOKEN` 或交互密码提示提供本项目的管理员凭据。网站和客户端通过同一组 API 工作。

```sh
python3 -m research.configuration_cli --url http://127.0.0.1:8787 --project origin --token-file /run/secrets/source-admin inventory
python3 -m research.configuration_cli --url http://127.0.0.1:8787 --project origin --token-file /run/secrets/source-admin export topic.json --selection selection.json
python3 -m research.configuration_cli --url http://127.0.0.1:8788 --project replica --token-file /run/secrets/target-admin preview topic.json
python3 -m research.configuration_cli --url http://127.0.0.1:8788 --project replica --token-file /run/secrets/target-admin import topic.json --digest "$PREVIEW_DIGEST"
```

`selection.json` 是 inventory 响应中的 `selection` 对象，按需删除条目。明确选择整个当前专题时，可将 `--selection selection.json` 换成 `--all`。将预览返回的 `digest` 用作 `PREVIEW_DIGEST`。有 GitHub 策略的项目在预览和提交两次命令中均添加 `--bindings bindings.json`，例如 `{"repository-1":{"repository":"team/studies","repository_id":314}}`。未解决的预览返回退出码 2，其他输入或网络错误返回 1。

一个社区可以把独立导出的多个专题装入一个文件。以下操作仅处理本地 JSON，主题名是操作者为便于交接起的别名。

```sh
python3 -m research.configuration_cli pack community.json --topic field=field.json --topic archives=archives.json
python3 -m research.configuration_cli unpack community.json field moved-field.json
```

对每个别名显式选定目标项目，然后在相应凭据下预览、导入。一次项目导入失败完全回滚，另一项目已经确认的导入保留。集合限 16 MiB。协议 v1 保存项目级配置与集合别名。实例名称、运维引导和各项目的管理员授权由目标部署单独设置。

## 协议 v1

`POST /v1/p/{project}/{action}`，使用正常 HTTPS、项目 Bearer 凭据及写入幂等键。仅人类管理员角色有权操作。

| 动作 | 请求体 | 结果 |
| --- | --- | --- |
| `config-inventory` | `{}` | 当前可供选择的命名对象、可用章节，以及本项目已授权且可按名称核实的目标仓库列表 |
| `config-export` | `{"selection":{...}}` | `package`，一个 `research.community-configuration/v1` 对象 |
| `config-preview` | `{"package":{...},"bindings":{...}}` | `ready, digest, counts, conflicts, issues, missing_services`；相同服务问题合并为一条，`service_requirements[].objects` 列出涉及的模板和任务；已应用时返回既有回执 |
| `config-import` | 同一包和绑定，另加 `digest` | 事务提交后的 `receipt`；不同幂等键的等价重试也可查得同一回执 |

`questions, templates, tasks, nodes` 是以逻辑名为键的字典。任务以逻辑名引用 `question` 和 `template`，或携带内联合同。节点以逻辑名引用 `task, question, parent, depends_on` 和 `handoffs`。合同按原规则保留交付路径、格式、JSON Schema、接受标准、必要与可选检查、资源条件及审阅要求。根级 `rules` 保存 `id, version, rule_sha256`，服务池选择还可以在合同中固定环境、资源和时限。每一仓库绑定只接收 `repository` 和数字 `repository_id`，操作检查目标项目的本地部署授权。网络地址、安装动作和可执行规则均无配置包执行入口。

可选的 `profile` 包含描述性字段和版本化参与指南。目标默认私有。 `admission` 保存准入模式，申请、邀请、成员和授权全部由目标社区自行建立。 `quotas` 保存项目与任务资源额度，以及证据字节、提交元数据和验证启动上限。运行使用量、预算预留、租约、心跳、身份映射和实际执行授权均留在源实例。配置包最多 1 MiB。

v1 支持新建对象。目标已有同名模板、问题、任务、同名路线节点或已配置的同类策略时，预览会列出冲突。可以改选空目标，或在源项目明确改变逻辑名与关系后重新导出。源任务绑定到已封存材料、科学前提或固定科研 PR 时，导出会指出对象；可导出可复用的通用模板，将已有科研材料通过证据归档移交。已过时的引用和冻结到单项实际提交的交接条件需要专家重新选择。平台保留目标既有科学决策。

## 可复跑验收

```sh
python3 -m unittest -v tests.test_configuration
python3 -m tests.browser_configuration --chromium /path/to/chromium
```

测试初始化两套单独的控制库、权限库、连续性见证和 HTTP 服务。模拟管理员登录各自项目后导出并导入问题、模板、带采纳交接条件的任务、参与指南和额度。在目标通过真实领取接口检查上游约束。回归还覆盖未授权角色、未知格式、来自异构部署的仓库绑定、缺失或摘要不符的验证器、事务回滚、重试及重复导入。仓库绑定测试只核对本地授权；实际 GitHub App 安装及线上保护合并需另行联调。

模板已保存的显式 `scheduling.rule_sha256` 和已发布任务的固定验证计划可用于导出历史配置，即使来源服务后来被停用或撤权。未记录固定摘要的模板仍须能解析当前规则。目标项目在预览和提交导入时均需自行满足精确规则版本、摘要和服务授权。
