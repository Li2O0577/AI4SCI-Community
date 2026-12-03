"""The simulated new member uses only its published handoff and its own short-lived credential."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from urllib.parse import urljoin
from zipfile import ZipFile

from research.client import call

SCOPES = ["tasks", "bundle", "task-context", "claim", "heartbeat", "release", "submit",
          "my-attempts", "my-result", "my-feedback"]
CLIENT_FILES = {"runner/__init__.py", "runner/__main__.py", "research/__init__.py", "research/client.py"}
TITLE = "检验平方数模三的零余数猜想"
INITIAL_STATEMENT = "初稿：整数 1 给出平方模 3 的反例"
REVISED_STATEMENT = "修订：平方余数 1 反驳全称零余数命题"
SUPPLEMENT = "请写出 n=1 代入 n² 的计算与模 3 余数，并说明这个见证反驳的量词。"
PRIVATE_NOTE = "模拟成员内部工作笔记；未批准发布。"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def preauthorize(url, project, owner_token, credential_path):
    """Fixture bootstrap by the responsible member, before handing control to the Agent."""
    token = secrets.token_urlsafe(32)
    with os.fdopen(os.open(credential_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
        stream.write(token)
    return call(url, owner_token, project, "delegate", {
        "agent": "square-certificate-agent", "token_sha256": sha(token.encode()),
        "ttl_seconds": 600, "scopes": SCOPES,
    })


class NewMember:
    def __init__(self, temp_dir, url, project, credential_path):
        self.root = Path(temp_dir).resolve()
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.client = self.root / "member-client"
        self.client.mkdir(mode=0o700)
        self.url = url
        self.project = project
        self.token_file = self.root / "member.token"
        with os.fdopen(os.open(self.token_file, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "wb") as stream:
            stream.write(Path(credential_path).read_bytes())
        self.evidence = {"scopes": SCOPES, "project": project}

    def install(self, public_page):
        """Start from the visitor-facing links. No files are sourced from the server checkout."""
        if not public_page.url.endswith("#guide"):
            public_page.locator('a[href="#guide"]').first.click()
        machine = public_page.get_by_role("link", name="机器可读指南", exact=True)
        machine.wait_for()
        guide_url = urljoin(public_page.url, machine.get_attribute("href"))
        reply = public_page.request.get(guide_url)
        assert reply.ok
        guide = reply.json()
        assert guide["project"] == self.project and guide["version"] and guide["steps"] and guide["prompt"]
        text_link = public_page.get_by_role("link", name="纯文本参与指南", exact=True)
        text_reply = public_page.request.get(urljoin(public_page.url, text_link.get_attribute("href")))
        assert text_reply.ok and guide["prompt"] in text_reply.text()
        # In Chromium, validate the actual clipboard contents provided to the next Agent.
        public_page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.url)
        public_page.get_by_role("button", name="复制 Agent 提示词", exact=True).click()
        public_page.get_by_text("已复制", exact=True).wait_for()
        copied = public_page.evaluate("navigator.clipboard.readText()")
        assert self.url in copied and guide["prompt"] in copied
        distribution = guide["client"]
        package_link = public_page.get_by_role("link", name="下载成员客户端", exact=True)
        assert urljoin(public_page.url, package_link.get_attribute("href")) == urljoin(guide_url, distribution["url"])
        with public_page.expect_download() as download:
            package_link.click()
        package_path = self.root / "member-client.zip"
        download.value.save_as(package_path)
        archive = package_path.read_bytes()
        assert len(archive) == distribution["size"] and sha(archive) == distribution["sha256"]
        token = self.token_file.read_bytes().strip()
        assert token not in reply.body() and token not in text_reply.body() and token.decode() not in copied
        assert token not in package_link.get_attribute("href").encode()
        with ZipFile(package_path) as package:
            assert sorted(package.namelist()) == sorted(CLIENT_FILES | {"MANIFEST.json"})
            manifest = json.loads(package.read("MANIFEST.json"))
            assert manifest["version"] == distribution["version"] and manifest["files"] == distribution["files"]
            assert {item["path"] for item in manifest["files"]} == CLIENT_FILES
            for item in manifest["files"]:
                data = package.read(item["path"])
                assert len(data) == item["size"] and sha(data) == item["sha256"]
                assert token not in data
                target = self.client / item["path"]
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(data)
        self.evidence["handoff"] = {
            "project": guide["project"], "guide_version": guide["version"], "client_version": distribution["version"],
            "archive_sha256": sha(archive), "archive_bytes": len(archive), "verified_files": sorted(CLIENT_FILES),
            "prompt_copied": True, "text_guide_matched": True,
        }

    def run(self, work, *args):
        argv = [sys.executable, "-E", "-s", "-B", "-m", "runner", "--url", self.url, "--project", self.project,
                "--token-file", str(self.token_file.resolve()), "--work", str((self.root / work).resolve()), *args]
        result = subprocess.run(argv, cwd=self.client, capture_output=True, text=True, timeout=30,
                                env={"PATH": os.defpath, "HOME": str(self.root), "NO_PROXY": "127.0.0.1"})
        assert self.token_file.read_text().strip() not in result.stdout + result.stderr
        if result.returncode:
            raise RuntimeError(f"Member command {args[0]} failed: {result.stderr.strip()}")
        return json.loads(result.stdout)

    def lease(self, work):
        listing = self.run(work, "discover")
        matches = [task for task in listing["tasks"] if task["data"]["title"] == TITLE]
        assert len(matches) == 1 and matches[0]["claimability"]["claimable"]
        revision = matches[0]["id"]
        contract = self.run(work, "bundle", revision)
        assert contract["data"]["parameters"] == {"coefficients": [0, 0, 1], "modulus": 3, "residue": 0}
        preview = self.run(work, "context", revision)
        receipt = self.run(work, "claim", revision)
        fixed = self.run(work, "context")
        assert fixed["mode"] == "fixed" and fixed["attempt"] == receipt["attempt"]
        assert fixed["revision"] == revision and fixed["input_digest"] == preview["input_digest"] == receipt["input_digest"]
        assert self.run(work, "heartbeat")["status"] == "running"
        return receipt

    def submit(self, work, statement, argument, *reply_args):
        materials = self.root / (work + "-materials")
        materials.mkdir()
        (materials / "metadata.json").write_text(json.dumps({
            "statement": statement, "scope": "整数平方模三；指定见证 n=1。", "contribution_kind": "counterexample",
            "ai_disclosure": "同一测试装置控制的模拟成员 Agent，无外部模型调用。",
        }, ensure_ascii=False))
        (materials / "witness.json").write_text('{"n":1}')
        (materials / "argument.md").write_text(argument)
        (materials / "work-notes.txt").write_text(PRIVATE_NOTE)
        args = ["submit", "--metadata", str(materials / "metadata.json"), *reply_args]
        for name in ("witness.json", "argument.md", "work-notes.txt"):
            args.extend(["--text", f"{name}={materials / name}"])
        receipt = self.run(work, *args)
        scientific_state = self.run(work, "result")
        assert scientific_state["claim"] == receipt["claim"] and scientific_state["verification"]["outcome"] == "unchecked"
        assert scientific_state["adoption"]["status"] == "proposed"
        assert self.run(work, "retry") == receipt
        return receipt

    def submit_first(self):
        ticket = self.lease("initial")
        self.first = self.submit("initial", INITIAL_STATEMENT, "见证 n=1。")
        self.evidence["initial"] = {"attempt": ticket["attempt"], "input_digest": ticket["input_digest"], **self.first}
        return self.first

    def read_and_revise(self):
        feedback = self.run("initial", "feedback")
        review = feedback["review"]
        assert feedback["claim"] == self.first["claim"] and review["verdict"] == "revise"
        assert SUPPLEMENT in (review["requested_changes"] or "")
        assert feedback["verification"]["outcome"] == "pass" and review["report"] == feedback["verification"]["report"]
        assert any(objection["review"] == review["review"] for objection in feedback["open_objections"])
        ticket = self.lease("revision")
        assert ticket["attempt"] != self.evidence["initial"]["attempt"]
        self.revised = self.submit("revision", REVISED_STATEMENT, "取整数 n=1。1²=1，1 除以 3 的余数是 1，而非 0。"
                                   "因此一个见证反驳了‘所有整数的平方模 3 都等于 0’这一全称命题。",
                                   "--revision-of", self.first["claim"], "--responds-to", review["review"])
        assert self.revised["revision_of"] == self.first["claim"] and self.revised["responds_to"] == [review["review"]]
        assert self.revised["manifest"] != self.first["manifest"]
        self.evidence.update(feedback={"review": review["review"], "requested_changes": review["requested_changes"],
                                       "report": review["report"]},
                             revised={"attempt": ticket["attempt"], "input_digest": ticket["input_digest"], **self.revised})
        return self.revised

    def verify_adopted(self):
        result = self.run("revision", "result")
        assert result["adoption"]["status"] == "adopted" and result["review"]["verdict"] == "support"
        feedback = self.run("revision", "feedback")
        assert feedback["verification"]["outcome"] == "pass" and feedback["responds_to"] == self.revised["responds_to"]
        assert any(check.get("measurements", {}).get("value_mod_m") == 1 for check in feedback["verification"]["checks"])
        self.evidence["accepted"] = {
            "outcome": feedback["verification"]["outcome"], "report": result["verification"]["report"],
            "review": result["review"]["review"], "decision": result["adoption"]["decision"],
        }
        ticket = self.lease("return")
        returned = self.run("return", "release", "--reason", "模拟成员本地计算时间用尽，归还未使用的槽位。")
        assert returned["attempt"] == ticket["attempt"] and returned["status"] == "cancelled"
        own = self.run("return", "status", "--attempt", ticket["attempt"])["attempts"]
        assert len(own) == 1 and own[0]["status"] == "cancelled"
        self.evidence["release"] = {"attempt": ticket["attempt"], "status": returned["status"]}
        assert self.token_file.read_text().strip() not in json.dumps(self.evidence)
        return self.evidence
