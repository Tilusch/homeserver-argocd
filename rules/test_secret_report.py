import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import secret_report

FINDING = {
    "RuleID": "generic-api-key",
    "File": "values.yaml",
    "StartLine": 12,
    "Commit": "0123456789abcdef0123456789abcdef01234567",
    "Secret": "REDACTED",
    "Fingerprint": "0123456789abcdef0123456789abcdef01234567:values.yaml:generic-api-key:12",
}


class SecretReport(unittest.TestCase):
    def run_report(self, report):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "report.json")
            path.write_text(json.dumps(report), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
                    status = secret_report.main([str(path)])
        return status, output.getvalue()

    def test_empty_report_passes(self):
        for report in ([], None):
            with self.subTest(report=report):
                status, output = self.run_report(report)
                self.assertEqual(status, 0)
                self.assertIn("::notice title=Secret scan::no findings in all commits", output)

    def test_finding_fails_with_file_line_commit_and_the_line_for_the_ignore_file(self):
        status, output = self.run_report([FINDING])
        self.assertEqual(status, 1)
        self.assertIn("::error file=values.yaml,line=12,title=secret::possible secret (generic-api-key), committed in 0123456.", output)
        self.assertIn(".gitleaksignore: 0123456789abcdef0123456789abcdef01234567:values.yaml:generic-api-key:12", output)

    def test_the_secret_itself_is_never_printed(self):
        status, output = self.run_report([{**FINDING, "Secret": "hunter2-very-secret", "Match": "password: hunter2-very-secret"}])
        self.assertNotIn("hunter2", output)


if __name__ == "__main__":
    unittest.main()
