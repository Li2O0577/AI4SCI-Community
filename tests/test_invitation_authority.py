"""Admission is scoped to a current issuing authority for every redemption."""
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from urllib import error, request

from research import client, community_admin, store
from scripts.demo import server


class Invitations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        store.initialize(self.state, "Controlled membership fixture")
        self.operator = self.site_token()
        self.admin = {}
        for project in ("west", "east"):
            store.project_add(self.state, project)
            self.admin[project] = self.grant(project, "manager", "admin")
        self.url = self.enterContext(server(self.state))

    def grant(self, project, actor, role):
        path = self.root / store.uid()
        store.grant(self.state, project, actor, role, path, 600)
        return path.read_text().strip()

    def site_token(self):
        path = self.root / store.uid()
        community_admin.issue_operator(self.state, "manager", path, 600)
        return path.read_text().strip()

    def post(self, path, data, token=None):
        headers = {"Content-Type":"application/json", "Idempotency-Key":store.uid()}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = request.Request(self.url + "/v1/" + path, store.canonical(data), headers)
        try:
            with request.urlopen(req, timeout=5) as reply:
                return reply.status, json.load(reply)
        except error.HTTPError as exc:
            return exc.code, json.load(exc)

    def invite(self, project, who, *, site=False):
        invitation = secrets.token_urlsafe(32)
        body = {"actor":who, "role":"member", "invite_sha256":store.digest(invitation.encode())}
        if site:
            status, reply = self.post("community/membership-invite", {"project":project, **body}, self.operator)
        else:
            status, reply = self.post("p/"+project+"/membership-invite", body, self.admin[project])
        self.assertEqual(status, 200, reply)
        return invitation, reply["invitation"]

    def redeem(self, project, who, invitation, password=None):
        password = password or secrets.token_urlsafe(32)
        return self.post("join/"+project, {"actor":who, "token_sha256":store.digest(password.encode()), "invite":invitation})

    def test_operator_invite_respects_project_and_current_issuer(self):
        good, ident = self.invite("west", "member-1", site=True)
        self.assertEqual(self.redeem("east", "member-1", good)[0], 403)
        self.assertEqual(self.redeem("west", "member-1", good)[0], 200)
        stale, retired = self.invite("west", "member-2", site=True)
        community_admin.revoke_operator(self.state, "manager")
        self.operator = self.site_token()
        self.assertEqual(self.redeem("west", "member-2", stale)[0], 403)
        invites = client.call(self.url, self.admin["west"], "west", "membership-admin", {})["invites"]
        self.assertNotIn(retired, [i["id"] for i in invites])
        with store.transaction(self.state) as (db, _):
            self.assertEqual(db.execute("SELECT state FROM auth.admission_invites WHERE id=?", (ident,)).fetchone()[0], "used")
            self.assertIsNone(db.execute("SELECT 1 FROM auth.members WHERE project='west' AND actor='member-2'").fetchone())

    def test_project_revocation_and_demotion_permanently_fence_old_invites(self):
        removed, old = self.invite("west", "w-member")
        retained, _ = self.invite("east", "e-member")
        store.revoke(self.state, "west", "manager")
        self.admin["west"] = self.grant("west", "manager", "admin")
        self.assertEqual(self.redeem("west", "w-member", removed)[0], 403)
        self.assertEqual(self.redeem("east", "e-member", retained)[0], 200)
        demoted, _ = self.invite("west", "next-member")
        for before, after in (("admin","member"), ("member","admin")):
            status, reply = self.post("community/membership-role", {"project":"west", "actor":"manager",
                                      "previous_role":before, "role":after}, self.operator)
            self.assertEqual(status, 200, reply)
        self.assertEqual(self.redeem("west", "next-member", demoted)[0], 403)
        info = client.call(self.url, self.admin["west"], "west", "membership-admin", {})
        self.assertEqual(info["invites"], [])

    def test_unbound_rc2_invite_requires_reissue_without_removing_members(self):
        invite, ident = self.invite("west", "visitor")
        with store.transaction(self.state) as (db, _):
            db.execute("DROP TABLE auth.admission_invite_bindings")
            db.execute("DROP INDEX auth.invite_issuer")
            db.execute("DROP TRIGGER auth.retire_admin_invitations")
        self.assertEqual(self.redeem("west","visitor",invite)[0],403)
        self.assertEqual(client.call(self.url,self.admin["west"],"west","membership-admin",{})["invites"],[])
        with store.transaction(self.state) as (db, _):
            self.assertEqual(db.execute("SELECT state FROM auth.admission_invites WHERE id=?", (ident,)).fetchone()[0], "reissue_required")
        self.assertEqual(client.call(self.url,self.admin["west"],"west","identity",{})["role"],"admin")
        new,_ = self.invite("west", "visitor")
        self.assertEqual(self.redeem("west","visitor",new)[0],200)

    def test_invalid_management_fields_leave_membership_state_intact(self):
        for action, body in (("membership-policy", {"mode":[]}),
                             ("membership-invite", {"actor":"reader","role":{}}),
                             ("invite-revoke", {"invitation":[]}),
                             ("membership-review", {"application":{}})):
            with self.subTest(action=action):
                status, _ = self.post("p/west/"+action,body,self.admin["west"])
                self.assertIn(status,(409,422))
        state = client.call(self.url,self.admin["west"],"west","membership-admin",{})
        self.assertEqual((state["policy"]["mode"],state["invites"],state["applications"]),("private",[],[]))

    def test_invitation_secret_cannot_double_as_login_or_recovery(self):
        invite, _ = self.invite("west", "reader")
        self.assertEqual(self.redeem("west", "reader", invite, password=invite)[0], 409)
        self.assertEqual(self.redeem("west", "reader", invite)[0], 200)
        with self.assertRaises(client.ApiError) as duplicate:
            client.call(self.url, self.admin["east"], "east", "recovery-code-set", {"recovery_sha256":store.digest(invite.encode())})
        self.assertEqual(duplicate.exception.code,"credential_in_use")
