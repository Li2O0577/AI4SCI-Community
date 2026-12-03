"""A separately addressed service recomputes the result and echoes the frozen subject."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from research import exchange
from scripts.install_http_validator import install
from tests.test_verification import ResearchFixture


class AdapterEndpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        request=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        data=json.loads(base64.b64decode(request["artifact"]["base64"]))
        total=sum(data["observations"])
        result={"protocol":request["protocol"],"subject":request["subject"],"validator":request["validator"],
                "outcome":"pass" if total==data["total"] else "fail","reason":"Recomputed sample total",
                "scope":"Submitted observations","limitations":"No inference beyond the sample",
                "measurements":{"sum":total},"environment":{"engine":"fixture/v1"}}
        raw=json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Length",str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self,*args):
        pass


class RemoteValidator(ResearchFixture,unittest.TestCase):
    def test_remote_report_identity_and_offline_behavior(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),AdapterEndpoint)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        directory=Path(self.tmp.name)/"validators"
        install(directory,"sample-sum","1","http://127.0.0.1:"+str(server.server_port)+"/verify")
        with patch.dict(os.environ,AI4SCI_VALIDATORS=str(directory)):
            spec={"outputs":[{"path":"observations.json","format":"json"}],"checks":[
                  {"id":"sample-sum","version":"1","artifact":"observations.json"}]}
            revision=self.call("lead","publish",task="sum",title="Replication",statement="Check the observed total",
                               acceptance="Exact match",contract=spec)["revision"]
            for expected,declared in (("pass",6),("fail",8)):
                ticket=self.call("member","claim",revision=revision)
                result=self.call("member","submit",**ticket,files={"observations.json":json.dumps(
                    {"observations":[1,2,3],"total":declared})},scope="series",statement="Observed sum",ai_disclosure="fixture")
                report=self.call("reviewer","check",claim=result["claim"])
                self.assertEqual(report["outcome"],expected)
                data=self.call("reviewer","record",kind="report",id=report["report"])["data"]
                self.assertEqual(data["checks"][1]["measurements"]["sum"],6)
            exported=self.call("lead","export")
        self.assertEqual(exchange.inspect(exported,True)["replay"][-1]["reason"],"external_service_requires_online_recheck")
