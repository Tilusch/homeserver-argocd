import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import check


class SourcePolicies(unittest.TestCase):
    def findings(self, obj, name="values.yaml", rows=None):
        return list(check.policies(Path(name), obj, rows or {}))

    def test_exact_chart_dependencies(self):
        for version in ("v1.21.3", "0.1.0", "1.2.3-rc.1+build", "1.2.x", "^1.2.3", ">=1.0", ""):
            chart = {"dependencies": [{"name": "chart", "version": version}]}
            with self.subTest(version=version):
                self.assertEqual(bool(self.findings(chart, "Chart.yaml")), version in ("1.2.x", "^1.2.3", ">=1.0", ""))

    def test_application_set_and_multiple_sources(self):
        helm = {"valueFiles": ["values.yaml"]}
        app = {"kind": "Application", "spec": {"sources": [{"helm": helm}]}}
        apps = {"kind": "ApplicationSet", "spec": {"template": {"spec": app["spec"]}}}
        for source in (app, apps):
            self.assertFalse(self.findings(source, "application.yaml"))
            for setting in ("parameters", "fileParameters", "values", "valuesObject"):
                helm[setting] = {}
                self.assertTrue(self.findings(source, "application.yaml"))
                del helm[setting]

    def test_secrets_in_source_and_literal_templates(self):
        self.assertTrue(self.findings({"kind": "Secret"}, "secret.yaml"))
        self.assertTrue(self.findings({"kind": "List", "items": [{"kind": "Secret"}]}, "list.yaml"))
        self.assertTrue(list(check.template_policies('{{ if .Values.enabled }}\nkind: "Secret" # do not commit')))
        self.assertFalse(list(check.template_policies("secretRef:\n  name: existing\n# kind: Secret")))

    def test_limits_require_a_specific_explanation_in_the_right_table(self):
        key = "server.resources.limits.memory"
        values = {"server": {"resources": {"limits": {"memory": "8Gi"}}}}
        table = "| `games/one/values.yaml` | Why |\n|---|---|\n| `" + key + "` | Sizes the JVM heap. |"
        for path, expected in (("games/one/values.yaml", False), ("games/two/values.yaml", True)):
            rows = dict(check.reasons(table, path))
            self.assertEqual(bool(self.findings(values, path, rows)), expected)
        for rows in ({"server": "Group"}, {key: "? TODO"}, {}):
            self.assertTrue(self.findings(values, rows=rows))
        self.assertTrue(self.findings(values, "pod.yaml", {key: "Sizes the heap."}))
        self.assertTrue(self.findings({"containers": [{"resources": {"limits": {"cpu": 1}}}]}))
        self.assertFalse(self.findings({"resources": {"requests": {"cpu": "1"}}}, rows={"resources": "Reserve"}))

    def test_template_limits_and_values_references(self):
        self.assertTrue(list(check.template_policies("resources:\n  requests:\n    cpu: 1\n  limits:\n    cpu: 2")))
        self.assertFalse(list(check.template_policies("resources:\n  {{ toYaml .Values.resources }}\nlimits: other")))

    def test_cli_lints_plain_yaml_and_allows_local_guidance_and_template_branches(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(["git", "init", "-q", folder], check=True)
            (root / "AGENTS.md").write_text("Local instructions")
            (root / "README.md").write_text("Some settings still need reasons.")
            (root / "templates").mkdir()
            (root / "templates/web.yaml").write_text("{{ if .Values.label }}\nname: a\n{{ else }}\nname: b\n{{ end }}")
            for yaml, valid in (("# note\nitems: [one,\n  two]\n", True), ("x: 1\nx: 2", False), ("x: {a: b}", False)):
                (root / "values.yaml").write_text(yaml)
                result = subprocess.run([sys.executable, check.__file__], cwd=root, capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode == 0, valid, result.stdout + result.stderr)
