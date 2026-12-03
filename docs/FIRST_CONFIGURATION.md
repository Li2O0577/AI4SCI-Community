# 首次配置时的常用接口示例

## 1. 开放申请、审批、查询

部署有 HTTPS 的 `URL`、已建专题 `PROJECT`、项目管理员凭据文件。管理员在自己的终端设置环境，只把申请编号交给负责审批的人。网页「成员管理」也提供以下动作。

```sh
export URL=https://community.example PROJECT=survey
export RESEARCH_TOKEN="$(cat ./admin.token)"
admin() { python3 -m research.client "$PROJECT" "$1" --url "$URL" --input -; }
previous=$(printf '{}' | admin membership-admin | python3 -c 'import json,sys;print(json.dumps(json.load(sys.stdin)["policy"]["version"]))')
printf '{"mode":"public","previous":%s}' "$previous" | admin membership-policy
unset RESEARCH_TOKEN
```

申请人在自己的终端产生随机登录凭据。以下 Python 片段读取同样的 URL/PROJECT 环境变量，保存私有 token 和申请回执。重复执行时沿用既有 token。

```python
import hashlib, json, os, pathlib, secrets, urllib.request
os.umask(0o077)
token = pathlib.Path("applicant.token")
if not token.exists():
    with token.open("x") as f:
        f.write(secrets.token_hex(32))
value = token.read_text().strip()
endpoint = os.environ["URL"] + "/v1/join/" + os.environ["PROJECT"]
def post(url, body, secret=None):
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["Authorization"] = "Bearer " + secret
    request = urllib.request.Request(url, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request) as response:
        return json.load(response)
receipt = post(endpoint, {"actor": "new-member", "reason": "Participate in this project",
                          "token_sha256": hashlib.sha256(value.encode()).hexdigest()})
print(receipt)
print(post(endpoint + "/status", {"application": receipt["application"]}, value))
```

管理员重新载入自己的凭据、从列表选择相符的申请，再批准。申请人可重复上面的 status 调用，用自己的凭据访问该项目。

```sh
export RESEARCH_TOKEN="$(cat ./admin.token)"
printf '{}' | admin membership-admin
printf '{"application":"%s","decision":"approved"}' "$APPLICATION" | admin membership-review
unset RESEARCH_TOKEN
```

## 2. 两条材料依赖汇合到一个任务

在已有两个任务节点 `source-a` 和 `source-b` 的路线中，用当前计划 ID、当前下游任务版本替换占位符，然后向 `plan-propose` 提交下面的 JSON。`handoffs` 的键与 `depends_on` 使用相同节点键。文件名须属于对应上游合同。

```json
{
  "previous": "CURRENT_PLAN_ID",
  "key": "synthesis",
  "node": {
    "type": "task", "title": "整合两组材料", "revision": "DOWNSTREAM_REVISION_ID",
    "depends_on": ["source-a", "source-b"],
    "handoffs": {
      "source-a": {"condition": "adopted", "files": ["summary.csv"]},
      "source-b": {"condition": "submitted", "files": ["notes.md"]}
    }
  },
  "rationale": "研究者需要两组授权材料才能开始整合"
}
```

负责人用返回的 proposal 调用 `plan-decide`，传入 `{"proposal":"PROPOSAL_ID","decision":"approve","rationale":"批准交接范围"}`。成员从 `task-context` 获取固定版本与摘要，用自己的租约下载。其余条件和撤回行为见 [材料交接](EXECUTION_HANDOFF.md)。

## 3. 本地可信验证器的输出类型

`research.validator/v1` 规则从标准输入读取一个 JSON 对象。它包含 `subject`、`validator`、`input`、`parameters` 和 `artifact`。其中 `artifact` 含 path、sha256 和 base64，`input` 指向固定材料、合同版本、尝试及输入摘要。规则只输出一个 JSON 对象，绑定收到的 protocol 和 subject。

```json
{
  "protocol": "research.validator/v1", "subject": "COPY_REQUEST_SUBJECT",
  "outcome": "inconclusive", "reason": "材料缺少独立比对所需的参考值",
  "scope": "本次提交的声明文件", "limitations": "此检查只比较指定的数据范围。",
  "measurements": {"matched_rows": 0}, "environment": "operator-pinned-rule-v1"
}
```

outcome 取 pass、fail、inconclusive 或 infra_error；reason、scope、limitations 都是非空字符串。无效返回会产生诊断并阻止将其作为成功检查。运行源码来自运维安装并固定摘要的规则。成员贡献的程序应走独立隔离验证环境，见 [独立验证服务](VALIDATION_SERVICES.md)。

## 4. 发布仅需人工审阅的自定义任务

负责人在项目工作台发布任务，或使用项目负责人凭据向 `publish` 发送下列 JSON。自定义任务使用 `kind: "research"`，也可在提供 `contract` 时省略 kind。已经版本化的模板可用 `template` 字段指定，取代内联 contract。

```json
{
  "kind": "research",
  "task": "summarize-observations",
  "title": "汇总本轮观察",
  "statement": "说明观察范围及仍未解决的问题",
  "acceptance": "审阅者能逐项核对报告中的证据来源",
  "contract": {"outputs": [{"path": "report.md", "format": "markdown"}]}
}
```

发布响应的 revision 是本轮参与者领取的固定版本。更改合同需另发修订，并以当前 revision 作为 parent。
