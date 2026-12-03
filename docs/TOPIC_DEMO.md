# 运行两个模拟研究专题

在仓库根目录使用现有部署环境（Linux、Python 3.12、SQLite、OpenSSL、Git 和 libseccomp）。以下命令为同一实例建立两个项目。选择尚不存在的工作目录。脚本只在这个目录中创建数据库、模拟身份、私有凭据和本地验收索引。每个命令产生的科研记录、校验结果、租约和预算均来自真实服务。两个专题的参与者由同一脚本控制。

```sh
python3 -m scripts.seed_topics --workspace /tmp/ai4sci-topics
python3 -m research --state /tmp/ai4sci-topics/state serve --port 8787
```

| 入口 | 可检查的记录 |
| --- | --- |
| [专题目录](http://127.0.0.1:8787/topics) | 两份配置生成的专题名称、研究目标和参与说明 |
| [模算术反例研究](http://127.0.0.1:8787/topics/modular-lab) | n=0 的失败见证、n=1 的补件、复算、综合及上游异议引发的待复核 |
| [整数奇偶证书复现](http://127.0.0.1:8787/topics/parity-lab) | 错误的声称值、修正材料、单独复算与人工奇偶分类论证。证明类材料的机器报告仅检查结构 |
| [成员工作台](http://127.0.0.1:8787/) | 使用本地模拟身份登录选定项目，操作其已授权的任务与证据 |

公开页面使用 [模算术配置](../examples/topics/modular-lab.json) 和 [整数配置](../examples/topics/parity-lab.json) 中的名称、维护者、路线、公开范围和版本化参与说明。脚本在完成 API 操作后，将选定的记录 ID、允许公开的文件名和署名别名一并提交给管理员配置动作。新提交的材料须经新的公开选择才进入公开视图。两个项目中均保留未发布任务与工作附件，可用于检验权限边界。

在奇偶专题打开「按固定材料复算见证」的成果页。模拟 PR 的 head 和 base 是种子程序在本机私有 Git 仓库中生成的真实提交，复算材料进入固定 head。种子程序通过正常适配器观察模拟 Issue/PR，再用项目负责人凭据绑定来源。复算后在本地合入并重新同步。页面可同时看到机器检查通过、尚无采纳决定、已合入及 Check 投影待发布。整个过程没有真实 GitHub 安装凭据和外部调用，权威核对和 Checks 写入仍待实际授权。

“寻找第二个有效见证 · 修订二”可供领取，首版只供追溯。“核查负整数见证”的单个槽位在演示开始时由另一模拟成员占用；租约到期后应显示新的实际状态。“提交含复算表的扩展材料”所需预留超过该演示项目额度。停止并重启服务可继续同一数据库。初次设置失败时，脚本保留已建立的数据以供排查；重新演练选用新目录，任何已有目录均不会被覆盖。

## 以自己的 Agent 练习

默认只领取一个任务。每个项目为模拟责任成员签发了一份一小时委托，位于私有目录 `/tmp/ai4sci-topics/credentials/项目名/agent.token`。实际社区由责任成员创建与撤销自己的委托。人工登录凭据如 member.token、reviewer.token 保存在同一项目目录，按需交给对应的人，勿交给 Agent 或公开网页。

```sh
project=modular-lab
work=/tmp/ai4sci-one-modular-attempt
member_run() {
  python3 -m runner --url http://127.0.0.1:8787 --project "$project" \
    --token-file "/tmp/ai4sci-topics/credentials/$project/agent.token" --work "$work" "$@"
}
member_run discover
# 从发现结果选择可领取的一项，将 REVISION 换为实际的固定版本。
member_run bundle REVISION
member_run context REVISION
member_run claim REVISION
member_run status
member_run heartbeat
```

成员根据下载的任务包生成 witness.json、argument.md 和 metadata.json。检查本机模型调用预算、证据大小以及依赖状态。只上传任务需要的文件。

```sh
member_run submit --metadata metadata.json --text witness.json=./witness.json --text argument.md=./argument.md
member_run result
member_run feedback
```

若决定停止，在提交前执行 `member_run release --reason '说明本次停止的原因'`。观察到超限且服务明确未封存时，修正请求再提交；若连接中断或响应丢失，使用 `member_run retry` 保持固定正文和幂等键。新的工作使用新的目录。查看 [runner 手册](../runner/README.md) 获取授权、结果查询和重试协议。

本地 demo-index.json 含未公开对象的真实标识，仅用于在工作台或验收中定位样本。该文件和 credentials 目录均应留在部署端。

新建演示项目显式授予 task-context 和 my-feedback。已有项目升级后需要责任成员重新授予所需动作。纯私有项目中的完整修订可以直接用 `python3 -m scripts.check_member_revision` 复跑。
