import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research import attestation, store


class FreshInstallTests(unittest.TestCase):
    def test_failed_signer_allows_fresh_retry_with_independent_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, authority, witness = root / "state", root / "authority.db", root / "witness.db"
            with patch.object(attestation, "initialize", side_effect=OSError("signer unavailable")):
                with self.assertRaisesRegex(OSError, "signer unavailable"):
                    store.initialize(state, "Installer test", authority, witness)
            self.assertFalse(any(path.exists() for path in (authority, witness, state/"authority.path", state/"control.db")))
            store.initialize(state, "Installer test", authority, witness)
            self.assertTrue(store.ready(state))

    def test_failed_publication_never_removes_another_installation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, authority, witness = root / "state", root / "authority.db", root / "witness.db"
            link = os.link
            def competing_link(source, target):
                if Path(target) == authority:
                    authority.write_bytes(b"previously reserved name")
                return link(source, target)
            with patch.object(os, "link", competing_link), self.assertRaises((store.Error, FileExistsError)):
                store.initialize(state, "Installer test", authority, witness)
            self.assertEqual(authority.read_bytes(), b"previously reserved name")
            self.assertFalse((state/"authority.path").exists())
            self.assertFalse((state/"control.db").exists())
            self.assertFalse(witness.exists())


    def test_lost_link_ack_preserves_published_installation_or_rolls_back_own_inodes(self):
        for position in range(4):
            with self.subTest(position=position), tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                state,auth,witness=root/"fresh"/"state", root/"authority", root/"witness"
                outputs=[state/"control.db",auth,witness,state/"authority.path"]
                real_link=os.link
                def interrupted(source,target):
                    real_link(source,target)
                    if target == outputs[position]:
                        raise OSError("publication acknowledgement lost")
                with patch.object(os,"link",interrupted),self.assertRaisesRegex(OSError,"acknowledgement"):
                    store.initialize(state,"First install",auth,witness)
                if position == 3:
                    self.assertTrue(store.ready(state))
                    store.project_add(state,"first")
                else:
                    self.assertFalse(any(os.path.lexists(p) for p in outputs))
                    store.initialize(state,"Retry install",auth,witness)
                    self.assertTrue(store.ready(state))

    def test_database_sidecar_aliases_and_old_journals_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            state=root/"state"
            for filename in ("control.db-journal","control.db-wal","control.db-shm"):
                with self.subTest(filename=filename), self.assertRaises(store.Error) as caught:
                    store.initialize(state,"New",state/filename)
                self.assertEqual(caught.exception.code,"invalid_destination")
            journal=state/"control.db-journal"
            journal.write_bytes(b"existing recovery companion")
            with self.assertRaises(store.Error) as caught:
                store.initialize(state,"New",root/"authority")
            self.assertEqual(caught.exception.code,"already_initialized")
            self.assertEqual(journal.read_bytes(), b"existing recovery companion")
            self.assertFalse((state/"authority.path").exists())
