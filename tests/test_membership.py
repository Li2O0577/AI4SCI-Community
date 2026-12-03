"""Admission keys, invitations and account proof under the same project authority as leases."""
import secrets
import tempfile
import unittest
from pathlib import Path
from research import github, membership, store


class Membership(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.state=self.root/"state"
        store.initialize(self.state,"New community")
        store.project_add(self.state,"lab")
        self.admin=self.root/"admin"
        store.grant(self.state,"lab","chief","admin",self.admin,1800)
        self.token=self.admin.read_text().strip()
        self.member=secrets.token_urlsafe(32)
        self.body={"actor":"researcher","token_sha256":store.digest(self.member.encode())}

    def call(self,token,action,**body):
        return store.dispatch(self.state,token,"lab",action,body,store.uid())

    def test_admission_approval_and_delegation_revocation(self):
        with self.assertRaises(store.Error):
            membership.apply(self.state,"lab",self.body)
        self.call(self.token,"membership-policy",mode="public")
        application=membership.apply(self.state,"lab",self.body)
        self.assertEqual(application,membership.apply(self.state,"lab",self.body))
        with self.assertRaises(store.Error):
            self.call(self.member,"identity")
        self.call(self.token,"membership-review",application=application["application"],decision="approved")
        self.assertEqual(self.call(self.member,"identity")["role"],"member")
        agent=secrets.token_urlsafe(32)
        self.call(self.member,"delegate",agent="local",token_sha256=store.digest(agent.encode()),ttl_seconds=600,scopes=["tasks"])
        self.call(agent,"tasks")
        self.call(self.token,"membership-role",actor="researcher",previous_role="member",role="reviewer")
        with self.assertRaises(store.Error):
            self.call(agent,"tasks")
        self.call(self.token,"membership-revoke",actor="researcher",previous_role="reviewer")
        with self.assertRaises(store.Error):
            self.call(self.member,"identity")
        with self.assertRaises(store.Error):
            membership.apply(self.state,"lab",{**self.body,"token_sha256":store.digest(b"different")})

    def test_scoped_renewal_fences_stale_owner_requests(self):
        self.call(self.token,"membership-policy",mode="public")
        app=membership.apply(self.state,"lab",self.body)
        self.call(self.token,"membership-review",application=app["application"],decision="approved")
        grants=self.call(self.member,"delegations")
        self.assertEqual(set(grants["templates"]),{"read","research","discuss"})
        self.assertLessEqual(set(grants["templates"]["research"]),store.AGENT_ACTIONS)
        old=secrets.token_urlsafe(32)
        base={"agent":"assistant","scopes":["tasks"],"ttl_seconds":28800}
        self.call(self.member,"delegate",**base,previous=None,token_sha256=store.digest(old.encode()))
        grant=self.call(self.member,"delegations")["agents"][0]
        self.assertTrue(grant["active"])
        self.assertNotIn(store.digest(old.encode()),str(grant))
        fresh=secrets.token_urlsafe(32)
        self.call(self.member,"delegate",**base,previous=grant["version"],token_sha256=store.digest(fresh.encode()))
        with self.assertRaises(store.Error) as stale:
            self.call(self.member,"undelegate",agent="assistant",previous=grant["version"])
        self.assertEqual(stale.exception.code,"delegation_changed")
        with self.assertRaises(store.Error):
            self.call(old,"tasks")
        self.call(fresh,"tasks")
        with self.assertRaises(store.Error):
            self.call(fresh,"delegate",**base,token_sha256=store.digest(b"unavailable"))
        with self.assertRaises(store.Error):
            self.call(self.member,"delegate",**{**base,"ttl_seconds":86401},token_sha256=store.digest(b"unavailable"))

    def test_invite_and_fixed_github_comment(self):
        invite=secrets.token_urlsafe(32)
        self.call(self.token,"membership-invite",actor="researcher",invite_sha256=store.digest(invite.encode()))
        with self.assertRaises(store.Error):
            membership.apply(self.state,"lab",{**self.body,"actor":"someone","invite":invite})
        self.assertEqual(membership.apply(self.state,"lab",{**self.body,"invite":invite})["state"],"approved")
        with self.assertRaises(store.Error):
            membership.apply(self.state,"lab",{**self.body,"token_sha256":store.digest(b"another"),"invite":invite})
        for name in ("secret","key"):
            path=self.root/name
            path.write_text(secrets.token_hex(32));path.chmod(0o600)
        github.configure(self.state,"lab","sample/field",12,42,3,self.root/"key",self.root/"secret")
        challenge=self.call(self.member,"github-link-start")
        self.call(self.member,"github-link-confirm",request=challenge["request"],comment=21)
        class Remote:
            def repo(self,path):
                assert path=="/issues/comments/21"
                return {"id":21,"body":challenge["comment_text"],"user":{"id":71,"type":"User"}}
        membership.sync_links(self.state,github.config(self.state),Remote())
        self.assertEqual(self.call(self.member,"github-link-status")["latest"]["state"],"verified")
        rows=self.call(self.token,"history")["records"]
        self.assertTrue(any(r["kind"]=="github_identity" and r["data"]["user_id"]==71 for r in rows))
        mapping=next(r for r in rows if r["kind"]=="github_identity")
        challenge=self.call(self.member,"github-link-start")
        self.call(self.member,"github-link-confirm",request=challenge["request"],comment=21)
        membership.sync_links(self.state,github.config(self.state),Remote())
        self.assertEqual(self.call(self.member,"github-link-status")["user_id"],71)
        self.assertEqual([r["id"] for r in self.call(self.token,"history")["records"] if r["kind"]=="github_identity"],
                         [mapping["id"]])
        self.assertNotIn(self.body["token_sha256"],str(self.call(self.token,"export")))
