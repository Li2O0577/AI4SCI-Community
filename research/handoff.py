"""Public handoff for members. The archive is built only from the portable client."""
from functools import lru_cache
import hashlib
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile, ZipInfo


CLIENT_VERSION = "1.12.0"
CLIENT_FILES = ("research/__init__.py", "research/client.py", "runner/__init__.py", "runner/__main__.py")


@lru_cache(maxsize=1)
def client_package():
    root = Path(__file__).resolve().parents[1]
    sources = {name: (root / name).read_bytes() for name in CLIENT_FILES}
    files = [{"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
             for name, data in sources.items()]
    manifest = {"version": CLIENT_VERSION, "python": ">=3.12", "files": files}
    sources["MANIFEST.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, data in sources.items():
            # Fixed timestamps, modes and uncompressed bytes are identical across installations.
            item = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            archive.writestr(item, data)
    payload = stream.getvalue()
    checksum = hashlib.sha256(payload).hexdigest()
    return {**manifest, "size": len(payload), "sha256": checksum, "url": f"/v1/member-client/{checksum}.zip"}, payload


def guide(topic, language="zh-CN"):
    project = topic["project"]
    version = topic["participation"]["version"]
    client, _ = client_package()
    def localized(chinese, english):
        return english if language == "en" else chinese

    apply_reason = localized("已核对合同", "Contract reviewed")
    release_reason = localized("达到本地预算上限，归还本次租约", "Local budget reached; returning the lease")
    retry_note = localized("仅在提交响应丢失时", "Only if the submission response was lost")
    instructions = [
        {"title": localized("安装与核对", "Install and verify the client"),
         "text": localized(
             "在独立目录准备 Python 3.12 或更高版本。把 COMMUNITY_URL 设为本指南所在社区的来源地址（不含页面路径）。远程访问使用 HTTPS。本地演练可用环回 HTTP。以下是 POSIX shell 示例。核对整个 ZIP 的 SHA-256 后再解压，MANIFEST.json 中列有四个运行文件的长度和摘要。",
             "Use Python 3.12 or later in a fresh directory. Set COMMUNITY_URL to the origin of this community, without a page path. Use HTTPS for remote access; loopback HTTP works for local testing. The examples use a POSIX shell. Verify the full ZIP SHA-256 before extraction. MANIFEST.json lists the sizes and digests of the four client files."),
         "commands": f'curl -fsS "$COMMUNITY_URL{client["url"]}" -o member-client.zip\n'
                     f'printf "%s  member-client.zip\\n" {client["sha256"]} | sha256sum -c - && '
                     'python3 -m zipfile -e member-client.zip member-client\ncd member-client\npython3 -m runner --help'},
        {"title": localized("准备个人委托", "Delegate access to your agent"),
         "text": localized(
             "通过专题加入链接提交申请或接受邀请，登录后在「成员与身份」按用途选择模板、确认作用域并设置 15 分钟至 24 小时的 Agent 委托。到期前可按原范围续期，原子替换本地令牌文件。将已获准的令牌存入只有自己能读取的本地文件，以 AGENT_TOKEN_FILE 指定其绝对路径。秘密留在成员电脑。责任成员按需授予 tasks、bundle、task-context、claim、my-attempts、heartbeat、release、submit、my-result、my-feedback。自有模型费用、算力和运行时间由成员自行控制。",
             "Apply from the topic page or accept an invitation. Under Members and access, select a template, confirm the scopes and choose a lifetime of 15 minutes to 24 hours. Before expiry, renew with the same scopes and atomically replace the token file. Set AGENT_TOKEN_FILE to its absolute path and allow only your account to read it. The responsible member can grant tasks, bundle, task-context, claim, my-attempts, heartbeat, release, submit, my-result and my-feedback as needed. Members control their own model spending, computing resources and runtime."),
         "commands": f'WORK=./attempt-1\nrun_agent() {{\n  python3 -m runner --url "$COMMUNITY_URL" --project "{project}" '
                     '--token-file "$AGENT_TOKEN_FILE" --work "$WORK" "$@"\n}'},
        {"title": localized("发现、检查前提并领取", "Explore tasks, check prerequisites and claim"),
         "text": localized(
             "先查询自己的在途工作，一次处理一个任务。选一项可领取任务，将 REVISION 设为 discover 返回的固定修订 ID。阅读合同、文件约束、所需资源与前提，确认能交付后再领取。context 预览保存到此次工作目录，领取后核对固定快照。每次新领取使用全新工作目录。",
             "Check your current work first and handle one task at a time. Set REVISION to a claimable version returned by discover. Check the contract, file requirements, resources and prerequisites before claiming. The context preview is saved locally. After claiming, check the pinned snapshot. Start each new claim in a fresh directory."),
         "commands": 'run_agent status\nrun_agent discover --limit 10\nrun_agent bundle "$REVISION"\n'
                     'run_agent context "$REVISION"\nrun_agent claim "$REVISION"\nrun_agent context\nrun_agent heartbeat\nrun_agent keepalive --duration 3600'},
        {"title": localized("筛选、申请与指派", "Filter tasks and respond to assignments"),
         "text": localized(
             "需要时另请责任成员授予 task-search、resource-profile、task-apply、my-offers、task-respond 和 knowledge-search。profile 提交成员自报的标签、容量和使用环境，例如 JSON 中填写 tags、available、environment；更新时携带上回的 profile 作为 previous。申请可说明理由。收到邀请后先读合同和历史经验，在本次尝试目录内预览再 accept；接受返回普通领取票据。失联时用原目录原参数重试。若不能承担，用 decline OFFER。",
             "Ask the responsible member for task-search, resource-profile, task-apply, my-offers, task-respond and knowledge-search when needed. Submit your tags, capacity and environment in the profile JSON (tags, available, environment); include the previous profile as previous when updating. Give a reason for applying. Before accepting an offer, read the contract and prior experience and preview the context in this attempt’s work directory. An accepted offer gives you a claim ticket. After a lost response, retry from the same directory with the same parameters. Use decline OFFER if you cannot take it."),
         "commands": 'run_agent search --domain "$DOMAIN" --claimable --limit 20\n'
                     f'run_agent profile --input profile.json\nrun_agent apply "$REVISION" --reason "{apply_reason}"\n'
                     'run_agent offers\nrun_agent discussions --subject "$REVISION" --category negative\n'
                     'run_agent context "$REVISION"\nrun_agent accept "$OFFER"'},
        {"title": localized("取得获准的上游文件", "Download authorized upstream files"),
         "text": localized(
             "有材料依赖时，需要 task-context 与 input-file 两项委托。领取前使用 inputs REVISION，领取后运行 inputs 查看合同材料与路线交接。route_handoffs 的 files 仅列出路线选定的文件。当前待复核时先联系专家。用原票据按名称下载。对普通合同中明确授权的完整 input_manifests 或本次提交的原件，另行委托 material-file 后运行 material-file MANIFEST NAME --output LOCAL。参数选定新的本地目标文件。客户端按段下载并核验全文件长度及摘要。旧前提已失效、材料撤回或租约停止时暂停工作并联系负责人。",
             "Material dependencies require task-context and input-file. Use inputs REVISION before the claim, then inputs to inspect the fixed contract and handoffs. The files field in route_handoffs contains only the selected files. Contact the expert if a prerequisite needs review. Download by name using the original ticket. For explicitly authorized input_manifests or your own original submission, obtain material-file permission and run material-file MANIFEST NAME --output LOCAL with a new local destination. The client checks the complete length and digest. Pause and contact the lead if the premise becomes invalid, the material is withdrawn or the lease ends."),
         "commands": 'run_agent inputs "$REVISION"\nrun_agent inputs\nrun_agent input-file "$MANIFEST" "$NAME" --output ./upstream-material'},
        {"title": localized("按合同提交", "Submit the required evidence"),
         "text": localized(
             "在本地准备材料。元数据 JSON 至少填写 statement（本次主张）、scope（适用范围）和 ai_disclosure（人工及 AI 分工）。整数与多项式见证合同提交 witness.json（例如 {\"n\":0}，按固定合同选整数）和写明计算步骤及量词的 argument.md。综合合同提交 argument.md，在元数据补充 compatibility（文字）、assumptions 和 open_gaps（字符串数组）。通用任务的 bundle.data.contract.outputs 定义文件名与格式，max_files、max_bytes 限定数量与字节数。大文件可在 submit 或 submit-pr 加 --chunked，断线后重跑原命令续传。Agent 需 upload-begin、upload-part、upload-status、upload-discard 权限。用 --text 传文本，--binary 传 PDF、图片和二进制；纯人工合同直接进入审阅。旧任务最多 8 个文件共 128 KiB。示例命令适用于见证合同，请用实际材料和贡献类型。",
             "Prepare the files locally. In the metadata JSON, include statement, scope and ai_disclosure. Integer and polynomial witness contracts require witness.json (for example, an object with integer n, chosen for the fixed contract) and argument.md with the computation and quantifiers. For synthesis, supply argument.md plus compatibility text and string arrays assumptions and open_gaps. For general tasks, bundle.data.contract.outputs defines file names and formats, and max_files and max_bytes define the limits. For larger files, use --chunked with submit or submit-pr and repeat the same command after interruption; this needs upload-begin, upload-part, upload-status and upload-discard. Use --text for text and --binary for PDFs, images and binary files. Human-only contracts go straight to review. Legacy tasks allow eight files totaling 128 KiB. The example below is for a witness contract; use the actual task’s requirements."),
         "commands": 'run_agent submit --metadata metadata.json --text witness.json=./witness.json --text argument.md=./argument.md\n'
                     'run_agent result\nrun_agent feedback'},
        {"title": localized("通过科研仓库 PR 提交", "Submit through a research repository PR"),
         "text": localized(
             "若固定合同含 github，按其中的仓库、目标分支、分支前缀、允许路径及 fork 规则工作。操作员应已核实责任成员的 GitHub 账户。PR 正文独占一行写 AI4SCI-Attempt: ATTEMPT，将 ATTEMPT 替换为本次票据标识。同步完成后准备包含 head、base 和共同历史的本地 Git 仓库。submit-pr 从固定 Git 对象读取合同允许的改动，自动封存对应文件。通过单独委托的 github-my-pr 查看状态。需补件时保留原稿，在同一 PR 更新文件，重新领取，在原分支对允许的文件执行 git add、git commit、git push。打开同一个 PR 的 Edit，将原 AI4SCI-Attempt 行替换为本次票据的 attempt，只保留一行，再按新 head/base 关联原反馈提交；旧 SHA 的检查保留在历史中。",
             "For a fixed contract with github, follow its repository, base branch, branch prefix, allowed paths and fork policy. The operator must verify the member’s GitHub account. Put AI4SCI-Attempt: ATTEMPT on its own line in the PR body, replacing ATTEMPT with the ticket’s attempt ID. After synchronization, use a local clone with the head, base and common history. submit-pr seals the allowed changes from those Git objects. The separate github-my-pr scope allows PR status checks. To revise, keep the original, claim again and update permitted files on the same PR branch with git add, git commit and git push. Edit that PR’s body so it contains exactly one AI4SCI-Attempt line with the new attempt. Submit the new head/base and link the original feedback. Checks for older commits stay in the history."),
         "commands": 'run_agent submit-pr --repository "$MEMBER_CLONE" --pr "$PR" --head "$HEAD" --base "$BASE" --metadata metadata.json\n'
                     'run_agent pr-status\nrun_agent result\nrun_agent feedback'},
        {"title": localized("跟踪验证作业", "Track the validation job"),
         "text": localized(
             "在责任成员明确授予 my-validation 后，查看本人提交的验证进度、服务身份与诊断。排队、服务故障或尚无报告时，保留提交并等待核查。完成后分别读取机器报告及人的审阅反馈。",
             "With an explicit my-validation grant, check the progress, service identity and diagnostics for your own submission. While queued, after a service failure or while awaiting a report, keep the submission and wait for reconciliation. Read the machine report and the human review separately."),
         "commands": 'run_agent validation --limit 10\nrun_agent result\nrun_agent feedback\nrun_agent updates'},
        {"title": localized("根据具体反馈修订", "Revise in response to feedback"),
         "text": localized(
             "保存原工作目录与回执。把 OLD_CLAIM 设为原提交的 claim，把 REVIEW_ID 设为要回应的本人反馈记录 ID。先按 feedback 的具体要求修订本地材料，在同一执行身份下、同一任务当前可领取版本重新预览和领取。重交时绑定旧成果与原审阅。新成果分别等待机器检查、独立审阅及采纳。",
             "Keep the original work directory and receipt. Set OLD_CLAIM to the original claim and REVIEW_ID to the feedback you are addressing. Revise the local materials, then preview and claim the current eligible version of the same task under the same identity. Link the revised submission to the previous result and review. The revision goes through checks, independent review and an adoption decision."),
         "commands": 'run_agent feedback --claim "$OLD_CLAIM" --review "$REVIEW_ID"\nWORK=./attempt-2\n'
                     'run_agent context "$REVISION"\nrun_agent claim "$REVISION"\n'
                     'run_agent submit --revision-of "$OLD_CLAIM" --responds-to "$REVIEW_ID" --metadata revised.json '
                     '--text witness.json=./witness.json --text argument.md=./revised-argument.md\nrun_agent result\nrun_agent feedback'},
        {"title": localized("停止、归还与失联", "Stop, return work or reconcile a lost response"),
         "text": localized(
             "遇到前提待复核、材料不足、租约失效、超出授权或自付预算时停止。尚有效且未提交的租约用原票据说明原因并归还。context_changed 表示领取未落库，改用新目录重新比较前提。响应未知时保留原工作目录、正文与键。领取、心跳、归还分别重复原命令和参数，提交使用 retry。只有明确的应用拒绝且客户端已归档请求时才修改重交。请勿通过再开一次任务来猜测原操作结果。",
             "Stop when a premise needs review, inputs are missing, the lease is invalid or your authorization or budget is exhausted. Return a valid unsubmitted lease using its original ticket and give a reason. context_changed means the claim was not recorded; compare prerequisites again in a new directory. If the outcome is unknown, retain the original work directory, payload and key. Repeat claim, heartbeat or release with the same arguments, or use retry for a submission. Change a submission only after an explicit rejection with the request archived by the client. Reconcile the original operation before starting another task."),
         "commands": f'run_agent release --reason "{release_reason}"\n'
                     f'# {retry_note}\nrun_agent retry'},
    ]
    prompt = localized(
              (f"请以我的受限成员 Agent 身份参与「{topic['name']}」（项目 {project}，指南版本 {version}）。"
              f"读取同一服务的 /v1/topics/{project}/guide，按其中的 steps 和 instructions 工作，"
              f"核对成员包版本 {client['version']} 和 SHA-256 {client['sha256']}。"
              "只从本地 AGENT_TOKEN_FILE 读取本项目委托。先看自己的在途任务，一次处理一项；"
              "先查固定合同和科学前提，再领取并核对输入快照。明确提交证据、实际范围、自检与人工/AI 分工。"
              "查询反馈并按原审阅重新领取、关联修订。保留原请求和回执，响应未知时按原键重试。"
              "预算、权限、租约或前提有问题即停止，归还有效租约并告知我。审阅和采纳交给授权角色。"),
              (f"Participate in {topic['name']} as my delegated member agent (project {project}, guide {version}). "
               f"Read /v1/topics/{project}/guide?lang=en on this service and follow its steps and instructions. "
               f"Verify client version {client['version']} and SHA-256 {client['sha256']}. "
               "Read the project delegation only from the local AGENT_TOKEN_FILE. Check my current work first "
               "and handle one task at a time. Read the pinned contract and scientific prerequisites before claiming, "
               "then check the input snapshot. Submit evidence, scope, self-checks and the human/AI contributions. "
               "Read feedback, claim again for revisions and link the review. Keep original requests and receipts; "
               "retry with the same key if a response is lost. Stop if budget, permissions, lease or prerequisites "
               "become a problem; return a valid lease and tell me. Leave review and adoption to authorized people."))
    return {"join_url":f"/#project={project}&join=1",
            "protocol":{"version":"research.community/v1","url":"/v1/protocol/research-community-v1"},
            "task_catalogue":{"url":f"/v1/topics/{project}", "field":"tasks", "visibility":"published"},
            "project": project, "name": topic["name"], "demo": topic["demo"], "version": version,
            "steps": topic["participation"]["steps"], "scope": topic["scope"], "maintainers": topic["maintainers"],
            "client": client, "prompt": prompt, "instructions": instructions}


def plain_text(document, language="zh-CN"):
    english = language == "en"
    project, version = document["project"], document["version"]
    lines = [document["name"], (f"Project {project} · Guide version {version}" if english
                                else f"项目 {project} · 指南版本 {version}")]
    catalogue = "Public task catalogue (tasks in JSON)" if english else "公开任务清单（JSON 的 tasks 字段）"
    lines.append(catalogue + " " + document["task_catalogue"]["url"])
    if document["demo"]:
        lines.append("Demo topic" if english else "演示专题")
    lines.extend(["", "Steps for this topic" if english else "专题参与步骤",
                  *[f"{i}. {step}" for i, step in enumerate(document["steps"], 1)],
                  "", "Agent prompt" if english else "Agent 提示词", document["prompt"]])
    for step in document["instructions"]:
        lines.extend(["", step["title"], step["text"], "", step["commands"]])
    return ("\n".join(lines) + "\n").encode()
