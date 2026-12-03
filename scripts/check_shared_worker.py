"""Prepare and verify shared-worker Compose smoke jobs against a real HTTP API."""
import argparse
import json
from pathlib import Path
import tempfile
import time
from urllib.request import Request, urlopen
from research import community_admin, store


PROJECTS = ("observations","sources")
SERVICE = "local-node"


def rpc(url, path, token, body):
    req = Request(url+path,store.canonical(body),{"Authorization":"Bearer "+token,"Content-Type":"application/json",
                                               "Idempotency-Key":store.uid()})
    with urlopen(req,timeout=10) as response:
        return json.load(response)


def prepare(state,url,work):
    work.mkdir(mode=0o700)
    operator=work/"operator"
    community_admin.issue_operator(state,"smoke-operator",operator,600)
    token=operator.read_text().strip()
    def site(action,body):
        return rpc(url,"/v1/community/"+action,token,body)
    site("service-save",{"id":SERVICE,"kind":"local-worker","protocol":"research.local/v1",
                         "version":"1","capacity":1,"previous":0})
    for project in PROJECTS:
        site("project-create",{"project":project,"admin":"owner","token_sha256":store.digest(store.uid().encode())})
        site("service-grant",{"project":project,"service":SERVICE,"actor":"checker-"+project,"capacity":1,"previous":0})
        credentials={}
        for role in ("lead","member"):
            path=work/(project+"-"+role)
            store.grant(state,project,role,role,path,600)
            credentials[role]=path.read_text().strip()
        def action(role,name,**data):
            return rpc(url,"/v1/p/"+project+"/"+name,credentials[role],data)
        rev=action("lead","publish",task="observation",title="Review evidence",statement="Record one observation",
                   acceptance="Submit the required summary",contract={"outputs":[{"path":"note.md","format":"markdown"}]})["revision"]
        ticket=action("member","claim",revision=rev)
        subject=action("member","submit",**ticket,statement="One record",scope=project,ai_disclosure="Simulated member",
                       files={"note.md":"A recorded observation."})["claim"]
        job=action("member","check-queue",claim=subject)["job"]
        (work/(project+".job")).write_text(job)


def verify(url,work):
    operator=(work/"operator").read_text().strip()
    for project in PROJECTS:
        member=(work/(project+"-member")).read_text().strip()
        job=(work/(project+".job")).read_text()
        deadline=time.monotonic()+60
        while True:
            row=rpc(url,"/v1/p/"+project+"/check-status",member,{"job":job})
            if row["state"] not in ("queued","running"):
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(project)
            time.sleep(0.5)
        assert row["state"]=="completed", row
        report=rpc(url,"/v1/p/"+project+"/record",member,{"id":row["report"],"kind":"report"})
        assert report["data"]["worker"]=="checker-"+project
        grants=rpc(url,"/v1/community/project-status",operator,{"project":project})["grants"]
        grant,=grants
        assert grant["service"]==SERVICE and grant["usage"]["completed"]==1, grants
        print(json.dumps({"project":project,"job":job,"report":row["report"],"worker":report["data"]["worker"]}))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["prepare","verify"])
    parser.add_argument("--state",type=Path,default=Path("/var/lib/research/state"))
    parser.add_argument("--url",default="http://127.0.0.1:8741")
    parser.add_argument("--work",type=Path,default=Path(tempfile.gettempdir())/"shared-worker-smoke")
    args=parser.parse_args()
    if args.action=="prepare":
        prepare(args.state,args.url,args.work)
    else:
        verify(args.url,args.work)
