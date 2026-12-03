# 从源码部署与运行示例 / Deploy from source and run the example

## 1. 环境 / Host requirements

在源码根目录运行下列命令。主机需要 Linux、CPython 3.12、支持 JSON 的 SQLite、OpenSSL 3 和 libseccomp。Debian/Ubuntu 的 libseccomp 运行库名为 `libseccomp2`。本机试用可直接运行 Python 模块。

Run the commands from the source root on Linux with CPython 3.12, SQLite with JSON support, OpenSSL 3 and libseccomp. On Debian/Ubuntu the runtime package is `libseccomp2`. For a local trial, run the Python modules directly.

## 2. 验证安装 / Verify the installation

```sh
umask 077
site_dir=$(mktemp -d)
printf '%s\n' "$site_dir"
python3.12 -m research.preflight --directory "$site_dir"
python3.12 -m scripts.demo --evidence "$site_dir/demo.json"
```

演示会创建临时社区。成员提交整数 0，验证器算出 0 × (0 + 1) + 1 = 1，反驳「该表达式总是偶数」这一教学命题。脚本随后记录审阅与采纳，重启服务并核对记录。成功时会写出 `demo.json`。记下上面打印的私有目录路径。

The demo creates a temporary community. A member submits the integer 0. The verifier obtains 0 × (0 + 1) + 1 = 1, a counterexample to the teaching claim that the expression is always even. The script records review and adoption, restarts the service and checks the records. A successful run writes `demo.json`. Keep the printed path to your private directory.

## 3. 创建自己的空社区 / Start your own empty community

在同一个终端运行。首次启动时执行初始化和签发命令。
Use the same shell. Initialize the community and issue the operator credential once.

```sh
python3.12 -m research --state "$site_dir/state" init --community 'My Research Community'
python3.12 -m research --state "$site_dir/state" community-operator operator --ttl 86400 --token-file "$site_dir/operator.token"
python3.12 -m research --state "$site_dir/state" serve --host 127.0.0.1 --port 8741
```

另开终端运行 `curl -fsS http://127.0.0.1:8741/ready`。在同一主机打开 <http://127.0.0.1:8741/community-admin>，用私有文件 `operator.token` 登录。选择「新建项目」，将生成的管理员凭据私下交给首位管理员。按 Ctrl-C 停服。下次用同一目录执行最后一行即可继续。页面右上方可切换简体中文或 English。

In a second terminal run `curl -fsS http://127.0.0.1:8741/ready`. Open <http://127.0.0.1:8741/community-admin> on the same host and sign in with the contents of `operator.token`. Choose **New project** and privately hand the generated credential to the first project administrator. Stop with Ctrl-C. To resume, run the final command again with the same state directory. The page header offers English and Simplified Chinese.

## 4. 社区部署与示例 / Deploy for a community and explore examples

面向成员部署时，使用运维手册的 Docker Compose 步骤从源码构建，配置域名、TLS、本地持久卷及备份。首次分发包含当前框架源码、部署文档和项目自有的合成示例。离线安装包和预构建镜像留待正式发版。

For a shared deployment, follow the Docker Compose section of the operations guide to build from source and configure the domain, TLS, local persistent volumes and backups. The initial source distribution contains the current framework, deployment documentation and project-authored synthetic examples. Offline installers and prebuilt images are planned for the formal release.

| 用途 / Purpose | 文件 / File |
| --- | --- |
| 部署、备份及恢复 / Deploy, back up and restore | [中文运维手册](OPERATIONS.zh.md) · [English operations guide](OPERATIONS.en.md) |
| 研究任务样例 / Example research tasks | [模运算 / Modular arithmetic](../examples/topics/modular-lab.json) · [奇偶性 / Parity](../examples/topics/parity-lab.json) |
| 文件交付合同 / File delivery contract | [合成材料批次 / Synthetic material batch](../examples/contracts/material-batch.json) |
| 外部验证 / External validation | [Sample rule](../examples/validation-services/sample_rule.py) · [GitHub Actions](../examples/validation-services/github-actions.yml) · [Jenkins](../examples/validation-services/Jenkinsfile) |

## 5. 许可 / License

框架、项目自有文档和随附的自有合成示例采用 MIT。可以使用、修改及再分发这些内容，分发副本或实质部分时须保留版权和许可声明。原文含免责声明。第三方软件遵循其自身许可。社区提交的论文、数据、领域规则和科研成果由各自权利人决定授权及公开范围。

The framework, project-authored documentation and included project-authored synthetic examples are licensed under MIT. You may use, modify and redistribute them. Retain the copyright and permission notices in copies or substantial portions. The license includes a warranty disclaimer. Third-party software retains its own terms. The respective rights holders determine the licenses and publication scope of contributed papers, data, domain rules and research results.

[MIT License](../LICENSE) · [贡献指南 / Contributing](../CONTRIBUTING.md) · [安全报告 / Security](../SECURITY.md)
