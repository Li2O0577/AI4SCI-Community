"""An operator can safely reconcile the private file and the committed authority."""
import contextlib
import os
import stat
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from research import community_admin, continuity, store


class CredentialPublication(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.state = self.root / "state"
        store.initialize(self.state, "Credential lifecycle fixture")
        store.project_add(self.state, "project")

    def issue(self, kind, path):
        if kind == "member":
            store.grant(self.state, "project", "person", "member", path, 1800)
        else:
            community_admin.issue_operator(self.state, "operator", path, 1800)

    def verify(self, kind, token):
        if kind == "member":
            return store.dispatch(self.state, token, "project", "identity", {})["actor"]
        return community_admin.dispatch(self.state, token, "overview", {})["can_manage"]

    def test_output_creation_interruption_never_exposes_an_empty_target(self):
        real_open = os.open
        for kind in ("member", "operator"):
            with self.subTest(kind=kind):
                prior = self.root / (kind + "-old")
                path = self.root / (kind + "-new")
                self.issue(kind, prior)
                observed = []

                def interrupted(name, flags, *args, **kwargs):
                    fd = real_open(name, flags, *args, **kwargs)
                    if flags & os.O_CREAT and flags & os.O_EXCL:
                        observed.append(path.exists())
                        os.close(fd)
                        raise OSError("file created before confirmation")
                    return fd

                with patch.object(os, "open", interrupted), self.assertRaises(OSError):
                    self.issue(kind, path)
                self.assertEqual(observed, [False])
                self.assertFalse(path.exists())
                self.assertTrue(self.verify(kind, prior.read_text().strip()))
                self.assertFalse(list(self.root.glob(".credential-stage-*")))

    def test_file_sync_and_publication_confirmation_failures(self):
        for kind in ("member", "operator"):
            prior = self.root / (kind + "-old")
            self.issue(kind, prior)
            with store.transaction(self.state) as (db, _):
                known = db.execute("SELECT count(*) FROM auth.issued_credentials").fetchone()[0]
            for fault in ("file_sync", "link_confirmation", "directory_sync", "replaced_path"):
                with self.subTest(kind=kind, fault=fault):
                    path = self.root / (kind + "-" + fault)
                    real_link, real_sync = os.link, os.fsync

                    def link(source, target, *args, **kwargs):
                        real_link(source, target, *args, **kwargs)
                        if Path(target) == path and fault in ("link_confirmation", "replaced_path"):
                            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                            self.assertEqual(path.read_bytes(), Path(source).read_bytes())
                            self.assertGreater(len(path.read_text().strip()), 32)
                            if fault == "replaced_path":
                                path.unlink()
                                path.write_text("operator document")
                            raise OSError("lost publication confirmation")

                    def sync(fd):
                        real_sync(fd)
                        mode = os.fstat(fd).st_mode
                        if fault == "file_sync" and stat.S_ISREG(mode):
                            self.assertFalse(path.exists())
                            raise OSError("temporary file sync interrupted")
                        if fault == "directory_sync" and stat.S_ISDIR(mode) and path.exists():
                            raise OSError("parent sync interrupted")

                    with patch.object(os, "link", link), patch.object(os, "fsync", sync), self.assertRaises(OSError):
                        self.issue(kind, path)
                    if fault == "replaced_path":
                        self.assertEqual(path.read_text(), "operator document")
                    else:
                        self.assertFalse(path.exists())
                    self.assertTrue(self.verify(kind, prior.read_text().strip()))
                    with store.transaction(self.state) as (db, _):
                        self.assertEqual(db.execute("SELECT count(*) FROM auth.issued_credentials").fetchone()[0], known)
            self.assertFalse(list(self.root.glob(".credential-stage-*")))

    def test_failed_rotation_preserves_existing_login_and_output_ownership(self):
        for kind in ("member","operator"):
            prior = self.root / (kind+"-old")
            replacement = self.root / (kind+"-new")
            self.issue(kind,prior)
            with patch.object(continuity,"advance",side_effect=OSError("simulated commit failure")):
                with self.assertRaises(OSError):
                    self.issue(kind,replacement)
            self.assertTrue(self.verify(kind,prior.read_text().strip()))
            self.assertFalse(replacement.exists())
            self.issue(kind,replacement)
            token = replacement.read_text().strip()
            with self.assertRaises(FileExistsError):
                self.issue(kind,replacement)
            self.assertEqual(replacement.read_text().strip(),token)
            self.assertTrue(self.verify(kind,token))

    def test_interruption_after_actual_commit_keeps_a_working_token(self):
        real = store.transaction
        @contextlib.contextmanager
        def lost(state):
            with real(state) as conn:
                yield conn
            raise OSError("commit confirmation lost")
        for kind in ("member","operator"):
            path = self.root / kind
            with patch.object(store,"transaction",lost):
                with self.assertRaises(OSError):
                    self.issue(kind,path)
            self.assertTrue(self.verify(kind,path.read_text().strip()))
