"""Exercise the public receipt and one-use recovery endpoints against a live HTTP service."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from research import client, store
from scripts.demo import server


class MemberRecovery(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state=Path(tmp.name)/"state"
        store.initialize(self.state,"Independent member lifecycle")
        store.project_add(self.state,"field")
        admin=Path(tmp.name)/"admin"
        store.grant(self.state,"field","chief","admin",admin,1800)
        self.admin=admin.read_text().strip()
        self.url=self.enterContext(server(self.state))
        self.api(self.admin,"membership-policy",mode="public")
        self.token=self.secret()
        self.body={"actor":"member","token_sha256":self.hash(self.token)}
        self.app=self.public("",None,self.body)

    def secret(self):
        return secrets.token_urlsafe(32)

    def hash(self, value):
        return store.digest(value.encode())

    def api(self, token, action, **body):
        return client.call(self.url,token,"field",action,body)

    def public(self, path, secret, body):
        headers={"Content-Type":"application/json"}
        if secret:
            headers["Authorization"]="Bearer "+secret
        request=Request(self.url+"/v1/join/field"+path, json.dumps(body).encode(), headers)
        with urlopen(request,timeout=5) as response:
            return json.load(response)

    def approve(self):
        self.api(self.admin,"membership-review",**{"application":self.app["application"],"decision":"approved"})

    def test_private_receipt_and_concurrent_recovery(self):
        receipt={"application":self.app["application"]}
        self.assertEqual(self.public("/status",self.token,receipt)["state"],"pending")
        with self.assertRaises(HTTPError) as wrong:
            self.public("/status",self.secret(),receipt)
        self.assertEqual(wrong.exception.code,403)
        self.approve()
        self.assertEqual(self.public("/status",self.token,receipt)["state"],"approved")
        recovery=self.secret()
        self.api(self.token,"recovery-code-set",recovery_sha256=self.hash(recovery))
        agent=self.secret()
        self.api(self.token,"delegate",agent="assistant",scopes=["tasks"],ttl_seconds=900,token_sha256=self.hash(agent))
        with store.transaction(self.state) as (db,_):
            db.execute("UPDATE auth.members SET expires=0 WHERE actor='member'")
        fresh=[self.secret(), self.secret()]
        def recover(token):
            try:
                self.public("/recover",recovery,{"actor":"member","token_sha256":self.hash(token)})
                return token
            except HTTPError as err:
                self.assertEqual(err.code,403)
        with ThreadPoolExecutor(2) as pool:
            wins=[token for token in pool.map(recover,fresh) if token]
        self.assertEqual(len(wins),1)
        self.assertEqual(self.api(wins[0],"identity")["actor"],"member")
        for token in (self.token,agent):
            with self.assertRaises(client.ApiError):
                self.api(token,"tasks")
        with self.assertRaises(client.ApiError):
            self.api(wins[0],"recovery-code-set",recovery_sha256=self.hash(recovery))
        self.assertNotIn(self.hash(recovery),str(self.api(self.admin,"export")))

    def test_expired_recovery_rejected(self):
        self.approve()
        recovery=self.secret()
        setup=self.api(self.token,"recovery-code-set",recovery_sha256=self.hash(recovery))
        with store.transaction(self.state) as (db,_):
            self.assertEqual(db.execute("SELECT expires FROM auth.member_recovery").fetchone()[0],setup["expires"])
            db.execute("UPDATE auth.member_recovery SET expires=0")
        with self.assertRaises(HTTPError):
            self.public("/recover",recovery,{"actor":"member","token_sha256":self.hash(self.secret())})
        self.assertEqual(self.api(self.token,"identity")["role"],"member")

    def test_role_rotation_exit_invalidate_recovery(self):
        self.approve()
        recovery=self.secret()
        self.api(self.token,"recovery-code-set",recovery_sha256=self.hash(recovery))
        self.api(self.admin,"membership-role",actor="member",previous_role="member",role="reviewer")
        self.api(self.admin,"membership-role",actor="member",previous_role="reviewer",role="member")
        with self.assertRaises(HTTPError):
            self.public("/recover",recovery,{"actor":"member","token_sha256":self.hash(self.secret())})
        recovery=self.secret()
        self.api(self.token,"recovery-code-set",recovery_sha256=self.hash(recovery))
        fresh=self.secret()
        self.api(self.token,"credential-renew",token_sha256=self.hash(fresh))
        with self.assertRaises(HTTPError):
            self.public("/recover",recovery,{"actor":"member","token_sha256":self.hash(self.secret())})
        recovery=self.secret()
        self.api(fresh,"recovery-code-set",recovery_sha256=self.hash(recovery))
        with self.assertRaises(client.ApiError):
            self.api(fresh,"membership-leave",confirm_actor="wrong")
        self.assertEqual(self.api(fresh,"membership-leave",confirm_actor="member")["state"],"left")
        with self.assertRaises(HTTPError):
            self.public("/recover",recovery,{"actor":"member","token_sha256":self.hash(self.secret())})
