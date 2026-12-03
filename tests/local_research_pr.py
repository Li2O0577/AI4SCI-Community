"""Fixture for GitHub's API backed by an actual research repository and a member clone."""
import csv
import io
import subprocess
from pathlib import Path

from research import github


class ResearchRemote:
    def __init__(self, root, *, fork=True):
        self.path = Path(root) / "research-repo"
        self.path.mkdir()
        self.git(self.path, "init","-q","-b","main")
        self.commit_as(self.path)
        (self.path / "README").write_text("Simulated sediment-count project\n")
        self.git(self.path,"add","README")
        self.git(self.path,"commit","-qm","Define project")
        self.base = self.git(self.path,"rev-parse","HEAD")
        self.clone = Path(root) / "member-clone"
        self.git(root,"clone","-q",str(self.path),str(self.clone))
        self.commit_as(self.clone)
        self.branch = "research/counts"
        self.git(self.clone,"switch","-qc",self.branch)
        self.fork = fork
        self.merge_commit = None
        self.open = True
        self.author = 91
        self.check_app = 17
        self.protected = True
        self.marker = ""

    @staticmethod
    def git(path, *args):
        return subprocess.check_output(["git","-C",str(path),*args], text=True, stderr=subprocess.PIPE).strip()

    def commit_as(self,path):
        self.git(path,"config","user.name","Simulated member")
        self.git(path,"config","user.email","fixture@example.invalid")

    def push(self, text):
        (self.clone/"counts.csv").write_text(text)
        self.git(self.clone,"add","counts.csv")
        self.git(self.clone,"commit","-qm","Revise measurements")
        dest = "refs/pull/2/head" if self.fork else "refs/heads/"+self.branch
        self.git(self.clone,"push","-q","origin","HEAD:"+dest)
        self.head = self.git(self.clone,"rev-parse","HEAD")
        return self.head

    def merge(self):
        self.git(self.path,"merge","-q","--no-ff","-m","Integrate reviewed measurements",self.head)
        self.merge_commit = self.git(self.path,"rev-parse","HEAD")
        self.open = False
        return self.merge_commit

    def repo(self, endpoint, data=None):
        assert data is None, "test transport only permits reads"
        if endpoint == "":
            return {"id":12}
        if endpoint == "/pulls/2":
            return {"number":2,"id":101,"state":"open" if self.open else "closed","updated_at":"simulated",
                    "title":"Sediment measurements (simulated)","body":"AI4SCI-Attempt: "+self.marker,"user":{"id":self.author},
                    "base":{"sha":self.merge_commit or self.base,"ref":"main","repo":{"id":12}},
                    "head":{"sha":self.head,"ref":self.branch,"repo":{"id":31 if self.fork else 12,
                            "full_name":"member/fork" if self.fork else "lab/research","private":False}},
                    "changed_files":1,"merged":bool(self.merge_commit),"mergeable":True,"mergeable_state":"clean",
                    "draft":False,"merge_commit_sha":self.merge_commit}
        if endpoint == "/pulls/2/files?per_page=100":
            return [{"status":"added","filename":"counts.csv","sha":self.git(self.path,"rev-parse",self.head+":counts.csv")}]
        if endpoint.startswith("/git/commits/"):
            sha = endpoint.rsplit("/",1)[1]
            return {"sha":sha,"tree":{"sha":self.git(self.path,"rev-parse",sha+"^{tree}")},"parents":[
                {"sha":p} for p in self.git(self.path,"show","-s","--format=%P",sha).split()]}
        if endpoint.startswith("/git/trees/"):
            tree = endpoint.split("/")[3].split("?")[0]
            entries = []
            for line in self.git(self.path,"ls-tree","-r",tree).splitlines():
                meta, path = line.split("\t")
                mode,kind,blob = meta.split()
                entries.append({"type":kind,"mode":mode,"path":path,"sha":blob})
            return {"sha":tree,"truncated":False,"tree":entries}
        if endpoint.startswith("/commits/"):
            # A deterministic trusted fixture CI check on the data at the exact object.
            measurements = csv.DictReader(io.StringIO(self.git(self.path,"show",self.head+":counts.csv")))
            passed = all(int(row["count"]) > 0 for row in measurements)
            return {"total_count":1,"check_runs":[{"id":39,"head_sha":self.head,"name":"Counts","app":{"id":self.check_app},
                    "status":"completed","conclusion":"success" if passed else "failure"}]}
        if endpoint == "/branches/main":
            return {"name":"main","protected":self.protected,"commit":{"sha":self.git(self.path,"rev-parse","main")}}
        raise AssertionError(endpoint)


def contract():
    return {"outputs":[{"path":"counts.csv","format":"csv"}],
            "github":{"repository":"lab/research","repository_id":12,"base_branch":"main","head_prefix":"research/",
                      "allow_forks":True,"required_checks":[{"name":"Counts","app_id":17}],"merge":"protected_merge_commit"}}
