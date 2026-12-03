"""Check diagnostics returned to operators implementing the published rule contract."""
import base64
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from research import store, validators


class ValidatorReply(unittest.TestCase):
    def test_malformed_diagnostic_has_field_and_never_passes(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, AI4SCI_VALIDATORS=directory):
            path = Path(directory) / "diagnostic--1.py"
            path.write_text(
                "import json, sys\n"
                "r=json.load(sys.stdin)\n"
                "print(json.dumps({'subject':r['subject'],'protocol':r['protocol'],"
                "'outcome':'pass','reason':'Read input','scope':'bytes','limitations':[]}))\n"
            )
            checked = validators.pin({"id": "diagnostic", "version": "1", "artifact": "note"})
            raw = b"independent observation"
            files = {"note": {"encoding":"base64", "base64":base64.b64encode(raw).decode(), "sha256":store.digest(raw)}}
            report = {k:"fixture" for k in ("subject_sha256","claim","revision","manifest","manifest_sha256","attempt","input_digest")}
            result = validators.invoke(checked, files, report)
            self.assertEqual(result["outcome"], "infra_error")
            self.assertIn("limitations", result["reason"])
