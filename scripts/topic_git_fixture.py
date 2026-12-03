"""Read-only GitHub transport for a simulated PR backed by a real local Git worktree."""
import json
import os
import secrets
import subprocess

from research import github
from scripts.demo import require


class LocalPullRequest:
    slug = "simulation/parity-certificate"
    repo_id = 901
    issue_number = 1
    pr_number = 2

    def __init__(self, state, folder, witness, argument):
        self.state = state
        self.path = folder / "simulated-repository"
        self.path.mkdir(mode=0o700)
        self.git("init", "--quiet", "--initial-branch=main")
        (self.path / "README.md").write_text("本地模拟 GitHub 对端，仅用于奇偶证书的固定版本复算。\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git("commit", "--quiet", "-m", "Initialize simulated parity repository")
        self.base = self.git("rev-parse", "HEAD")
        self.git("switch", "--quiet", "-c", "reproduce-witness")
        (self.path / "argument.md").write_text(argument, encoding="utf-8")
        (self.path / "witness.json").write_text(json.dumps(witness), encoding="utf-8")
        self.git("add", "argument.md", "witness.json")
        self.git("commit", "--quiet", "-m", "Record simulated reproduction files")
        self.head = self.git("rev-parse", "HEAD")
        self.git("switch", "--quiet", "main")

        # The installed transport is supplied explicitly to sync. This sentinel cannot sign an App JWT.
        key, hook = folder / "no-app-private-key", folder / "local-webhook-secret"
        for path, value in ((key, b"LOCAL SIMULATION; no signing key installed"), (hook, secrets.token_bytes(48))):
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(value)
        github.configure(state, "parity-lab", self.slug, self.repo_id, 902, 903, key, hook)
        self.observe()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.path), "-c", "user.name=Demo Operator",
                                        "-c", "user.email=demo@example.invalid", "-c", "commit.gpgsign=false",
                                        "-c", "core.hooksPath=/dev/null", *args], text=True).strip()

    def repo(self, path):
        if not path:
            return {"id": self.repo_id}
        stamp = self.git("show", "-s", "--format=%cI", "main")
        if path == "/issues/1":
            return {"id": 904, "number": 1, "state": "open", "updated_at": stamp, "title": "模拟议题：复算奇偶见证"}
        if path != "/pulls/2":
            raise ValueError("Unsupported local fixture read")
        tip = self.git("rev-parse", "main")
        merged = self.git("merge-base", "main", self.head) == self.head
        return {"id": 905, "number": 2, "title": "模拟 PR：整数证书复算材料", "updated_at": stamp,
                "state": "closed" if merged else "open", "merged": merged, "mergeable": None,
                "merge_commit_sha": tip if merged else None, "base": {"sha": self.base, "repo": {"id": self.repo_id}},
                "head": {"sha": self.head, "repo": {"id": self.repo_id, "full_name": self.slug}}}

    def observe(self):
        sync = github.sync(self.state, [("issue", self.issue_number), ("pr", self.pr_number)], api=self)
        require(not sync["errors"], "Unable to observe the local simulated PR")

    def merge(self):
        self.git("merge", "--quiet", "--no-ff", "-m", "Merge simulated reproduction", "reproduce-witness")
        self.observe()
