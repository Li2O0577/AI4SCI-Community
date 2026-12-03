"""Project listings and publication respect the same registered and legacy verifier scope."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from research import community_admin, store
from scripts.install_async_validator import install


class ValidatorCatalogScope(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        self.state=root/"state"
        store.initialize(self.state,"Catalog scope")
        validators=root/"validators"
        env=patch.dict(os.environ,AI4SCI_VALIDATORS=str(validators))
        env.start()
        self.addCleanup(env.stop)
        self.rule="restricted-rule"
        self.actor="lab-validator"
        self.sha="a"*64
        install(validators,self.rule,"1","independent",self.actor,self.sha,120)
        # A broken unrelated operator descriptor must not take down other project catalogs.
        (validators/"offline--1.async.json").write_bytes(b"{")
        self.tokens={}
        for project in ("alpha","beta"):
            store.project_add(self.state,project)
            for role in ("admin","lead"):
                path=root/(project+role)
                store.grant(self.state,project,role,role,path,600)
                self.tokens[project,role]=path.read_text().strip()
        store.grant(self.state,"alpha",self.actor,"verifier",root/"alpha.service.token",600)
        op=root/"site.token"
        community_admin.issue_operator(self.state,"site",op)
        self.operator=op.read_text().strip()

    def call(self,project,action,body=None):
        role="admin" if action=="service-overview" else "lead"
        return store.dispatch(self.state,self.tokens[project,role],project,action,body or {},store.uid())

    def ids(self,project,action):
        key="services" if action=="validation-services" else "validators"
        return {r["id"] for r in self.call(project,action)[key]}

    def visible(self,project,expected):
        for action in ("validators","service-overview","validation-services"):
            with self.subTest(action=action,project=project):
                self.assertEqual(self.rule in self.ids(project,action),expected)

    def test_fixed_legacy_rule_requires_local_verifier_and_current_grant(self):
        self.visible("alpha",True)
        self.visible("beta",False)
        body={"key":"sample","title":"Review field capture","contract":{"domain":"measurement",
              "outputs":[{"path":"sample.csv","format":"csv"}],"checks":[{"id":self.rule,"version":"1","artifact":"sample.csv"}]}}
        self.call("alpha","template-save",body)
        with self.assertRaises(store.Error):
            self.call("beta","template-save",body)
        service={"id":"station","kind":"independent","version":"1","capacity":2,
                 "protocol":"research.validation-service/v2","previous":0,
                 "rules":[{"id":self.rule,"version":"1","rule_sha256":self.sha}]}
        def manage(action,parameters):
            return community_admin.dispatch(self.state,self.operator,action,parameters,store.uid())
        manage("service-save",service)
        binding={"project":"alpha","service":"station","actor":self.actor,"capacity":1,"previous":0}
        manage("service-grant",binding)
        self.visible("alpha",True)
        self.visible("beta",False)
        manage("service-grant",{**binding,"active":False,"previous":1})
        self.visible("alpha",False)
        with self.assertRaises(store.Error):
            self.call("alpha","template-save",{**body,"key":"later"})

    def test_enrollment_history_is_project_local_and_survives_restore(self):
        from research import ops

        root = self.state.parent
        def issue(project, actor, role):
            path = root / store.uid()
            store.grant(self.state, project, actor, role, path, 600)
            return path.read_text().strip()

        def manage(action, **body):
            return community_admin.dispatch(self.state, self.operator, action, body, store.uid())

        spec = {"id": "station", "kind": "independent", "version": "1", "previous": 0,
                "protocol": "research.validation-service/v2",
                "rules": [{"id": self.rule, "version": "1", "rule_sha256": self.sha}]}
        binding = {"service": "station", "actor": self.actor}
        beta_credential = issue("beta", self.actor, "verifier")
        manage("service-save", **spec)
        manage("service-grant", project="alpha", previous=0, **binding)
        manage("service-grant", project="alpha", previous=1, active=False, **binding)
        self.visible("alpha", False)
        self.visible("beta", True)

        # A replacement service ID gets a fresh grant. Reassigning it to another
        # account leaves the old project-scoped name under registry control.
        manage("service-save", **{**spec, "id": "renamed"})
        manage("service-grant", project="alpha", previous=0, service="renamed", actor=self.actor)
        self.visible("alpha", True)
        manage("service-grant", project="alpha", previous=1, service="renamed", actor="next-verifier")
        self.assertFalse(any(r["id"] == self.rule and r.get("routing") != "authorized"
                             for r in self.call("alpha", "validators")["validators"]))
        self.visible("beta", True)
        ops.backup(self.state, root / "snapshot")
        restored = root / "restored"
        ops.restore(root / "snapshot", restored, Path((self.state / "authority.path").read_text()))
        self.state = restored
        for project in ("alpha", "beta"):
            for role in ("admin", "lead"):
                self.tokens[project, role] = issue(project, role, role)
            issue(project, self.actor, "verifier")
        with self.assertRaises(store.Error) as old:
            store.dispatch(self.state, beta_credential, "beta", "identity", {})
        self.assertEqual(old.exception.status, 401)
        self.visible("alpha", False)
        self.visible("beta", True)
        operator = root / "new.operator"
        community_admin.issue_operator(self.state, "site", operator)
        self.operator = operator.read_text().strip()
        manage("service-grant", project="alpha", previous=0, **binding)
        self.visible("alpha", True)
