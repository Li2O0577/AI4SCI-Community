# AI4SCI Community

[English](README.en.md) · [文档索引 / Documentation](docs/INDEX.md)

AI4SCI Community 是供科研社区自行部署的协作平台。专家定义研究问题、交付合同与验收规则。成员用自己的工具或受限 Agent 领取任务、提交证据。平台分别记录机器验证、专家审阅、成果采纳、问题整合和 Git 合并。每个专题自行决定研究内容、成员准入和公开范围。

## 系统如何工作

| 环节 | 输入与产出 |
| --- | --- |
| 拆题 | 负责人发布有版本的研究问题与任务，审批路线提案。组织层级、执行材料交接和科学前提在研究图中分别展示。 |
| 执行 | 成员通过网页或 HTTP 客户端领取固定版本，也可接受指派。租约绑定材料摘要、执行身份与期限。 |
| 验证 | 本地 worker 或按项目授权的外部服务执行固定规则。控制器保管服务凭据，离线执行器读取获准材料，分别记录尝试、报告和结算。 |
| 审阅与发布 | 审阅者就固定成果给出支持或补件意见，整合者签署采纳决定。项目管理员预览并选择公开内容。上游撤回时，相关结论进入复核，保留历史决定。 |

浏览器、成员客户端和验证控制器通过 HTTP 连接单节点服务。科研记录与授权状态存储于本地 SQLite，较大的材料可用独立文件存储。可选的 GitHub App 对账固定提交和交付文件，Jenkins、GitHub Actions 或独立验证机可提供固定规则的执行结果。技术入口见[服务接入与开发](docs/INDEX.md)。

## 在本机建立空社区

以下命令从本版本的源码根目录运行，适用于准备好 CPython 3.12、SQLite、OpenSSL 3 和 libseccomp 的 Linux 主机。使用普通账户，为本次试用建立新的私有目录。

```sh
umask 077
site_dir=$(mktemp -d)
printf '%s\n' "$site_dir"
python3 -m research --state "$site_dir/state" init --community 'Pilot'
python3 -m research --state "$site_dir/state" community-operator operator --ttl 86400 --token-file "$site_dir/operator.token"
python3 -m research --state "$site_dir/state" serve --host 127.0.0.1 --port 8741
```

用同一台机器的浏览器打开 <http://127.0.0.1:8741/community-admin>。从私有文件 `operator.token` 读取运维凭据，选择「新建项目」，建立项目并将新生成的凭据交给首位项目管理员。管理员到 <http://127.0.0.1:8741/> 登录，在「成员与身份」配置准入与角色。受邀成员按专题的参与指南开始工作。公开专题目录位于 <http://127.0.0.1:8741/topics>。停止服务按 Ctrl-C，保留同一状态目录以便下次启动。

## 开源与参与

框架、项目自有文档及随附的自有合成示例采用 [MIT 许可证](LICENSE)。从当前源码即可部署和运行示例。成员提交的论文、数据及领域规则按各自授权使用。离线安装包与预构建镜像留待正式发版。

[从源码部署并运行示例](docs/SOURCE_GUIDE.md) · [贡献指南](CONTRIBUTING.md) · [私密报告安全问题](SECURITY.md)

## 安装与交接

[部署及备份](docs/OPERATIONS.zh.md) · [合成教学演示](docs/DEMONSTRATION.md) · [社区管理](docs/COMMUNITY_SERVICES.md) · [专家与成员](docs/GENERAL_PLATFORM.md)
