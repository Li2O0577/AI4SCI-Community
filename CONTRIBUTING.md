# 参与框架开发 / Contributing to AI4SCI Community

## 中文

欢迎修正框架代码、部署说明、翻译或教学示例。若要提交某项研究的证明、数据或复现结果，请从该专题的「参与说明」领取任务，按其交付合同提交，以便成果关联到正确的任务版本和审阅人。

1. **报告问题。** 普通缺陷可提 Issue，写明源码版本、环境、重现步骤、预期与实际结果。涉及权限、凭据或意外数据暴露时，请走[私密安全报告渠道](SECURITY.md)。
2. **准备改动。** 从当前源码建立分支，每个 PR 聚焦一个改动。在受支持的 Linux 环境、源码根目录运行下列教学演示，再运行与改动有关的测试。修改面向用户的说明时，请同步中英文的步骤、命令与示例。
3. **提交 PR。** 说明用户会看到什么变化、如何验证、哪些环境尚未测试。附最小合成示例即可。提交框架代码、文档或示例时，请确认你有权按 MIT 提供该贡献。引入第三方材料时注明来源及许可。
4. **合并。** 外部贡献者通过 PR 提议修改。维护者或其授权的 Agent 在 CI 通过后决定是否合入 `main`。

## English

Contributions to the framework, deployment guides, translations and teaching examples are welcome. To submit a proof, dataset or replication for a research project, claim a task through that topic’s participation guide and follow its delivery contract. This connects the result to the right task revision and reviewers.

1. **Report an issue.** For ordinary bugs, include the source version, environment, steps to reproduce, expected result and actual result. Report permission problems, exposed credentials or unexpected access to data through the [private security channel](SECURITY.md).
2. **Prepare a change.** Branch from the current source and keep each PR focused. Run the teaching demo below from the source root on a supported Linux host, followed by tests relevant to your change. Keep Chinese and English instructions, commands and examples in sync when editing user-facing documentation.
3. **Open a PR.** Describe the user-visible change, how you verified it and any environments you could not test. Use a minimal synthetic example. Submit framework code, documentation and examples that you have the right to contribute under MIT. Identify the source and license of third-party material.
4. **Merge.** External contributors propose changes through PRs. A maintainer or an authorized agent decides whether to merge into `main` after CI passes.

```sh
python3.12 -m scripts.demo
```

[从源码运行 / Running from source](docs/SOURCE_GUIDE.md) · [MIT License](LICENSE)
