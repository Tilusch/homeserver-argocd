import unittest
from pathlib import Path

import yaml

from renovate_lookup import failures


class RenovateLookup(unittest.TestCase):
    def test_consumer_checks_its_own_dependencies_without_mise(self):
        chart = {"depName": "dex", "currentVersion": "0.26.0", "updates": []}
        packages = {"helmv3": [{"packageFile": "Chart.yaml", "deps": [chart]}]}
        self.assertEqual(list(failures(packages)), [])
        self.assertTrue(list(failures(packages, ["helm"])))
        self.assertTrue(list(failures({})))
        for change in ({"skipReason": "github-token-required"}, {"lookupFailed": True},
                       {"warnings": [{"message": "no-result"}]}):
            with self.subTest(change=change):
                packages["helmv3"][0]["deps"] = [chart, {"depName": "other"} | change]
                self.assertIn("other", next(failures(packages)))

    def test_mise_installer_uses_the_release_tag(self):
        action = yaml.safe_load(Path(__file__).with_name("action.yml").read_text())
        pins = [step["with"] for step in action["runs"]["steps"]
                if step.get("uses", "").startswith("jdx/mise-action@")]
        self.assertEqual(len(pins), 1)
        # The action normalizes the version. Renovate looks up the literal release tag.
        self.assertRegex(pins[0]["version"], r"^v\d{4}\.\d+\.\d+$")
        self.assertRegex(pins[0]["sha256"], r"^[a-f0-9]{64}$")

    def test_lookup_needs_resolved_pins_even_when_no_updates_are_available(self):
        installer = {"depName": "jdx/mise", "currentVersion": "1", "currentDigest": "abc", "updates": []}
        tool = {"depName": "helm", "currentVersion": "4"}
        packages = {
            "github-actions": [{"packageFile": "rules/action.yml", "deps": [installer]}],
            "mise": [{"packageFile": "rules/mise.toml", "deps": [tool]}],
        }
        self.assertEqual(list(failures(packages, ["helm"])), [])
        for change in ({"skipReason": "internal-error"}, {"lookupFailed": True},
                       {"currentDigest": None}, {"warnings": [{"message": "no-result"}]}):
            with self.subTest(change=change):
                packages["github-actions"][0]["deps"] = [installer | change]
                self.assertIn("jdx/mise", next(failures(packages, ["helm"])))
        packages["github-actions"][0]["deps"] = [installer]
        del packages["mise"]
        self.assertIn("helm", next(failures(packages, ["helm"])))
