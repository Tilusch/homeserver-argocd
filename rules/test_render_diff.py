import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import render_diff

BASE = """\
# Source: chart/templates/deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  namespace: site
spec:
  replicas: 1   # one is enough
  template:
    spec:
      containers:
        - name: web
          image: nginx:1.27
---
apiVersion: v1
kind: Service
metadata:
  name: web
  namespace: site
spec:
  ports:
    - port: 80
"""


class RenderedManifests(unittest.TestCase):
    def test_same_objects_without_comments_and_in_another_order_are_no_difference(self):
        head = """\
apiVersion: v1
kind: Service
metadata:
  namespace: site
  name: web
spec:
  ports:
    - port: 80
---
kind: Deployment
apiVersion: apps/v1
metadata:
  name: web
  namespace: site
spec:
  replicas: 1
  template:
    spec:
      containers:
        - image: nginx:1.27
          name: web
"""
        diff = render_diff.compare(BASE, head)
        markdown = render_diff.markdown(diff)
        self.assertEqual(diff.verdict, "no difference in 2 rendered objects")
        self.assertIn("same 2 objects", markdown)

    def test_only_the_changed_field_is_shown(self):
        diff = render_diff.compare(BASE, BASE.replace("replicas: 1", "replicas: 2"))
        markdown = render_diff.markdown(diff)
        self.assertEqual(diff.verdict, "1 changed, 0 added, 0 removed, of 2 rendered objects")
        self.assertIn("**Changed (more than versions): `Deployment site/web`**", markdown)
        self.assertIn("```diff\n- /spec/replicas: 1\n+ /spec/replicas: 2", markdown)
        self.assertNotIn("nginx:1.27", markdown)
        self.assertNotIn("Service site/web", markdown)

    def test_added_and_removed_objects_are_listed(self):
        head = BASE.split("---")[0] + "---\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: settings\n"
        diff = render_diff.compare(BASE, head)
        markdown = render_diff.markdown(diff)
        self.assertEqual(diff.verdict, "0 changed, 1 added, 1 removed, of 2 rendered objects")
        self.assertIn("**Added: `ConfigMap -/settings`**", markdown)
        self.assertIn("+ kind: ConfigMap", markdown)
        self.assertIn("**Removed: `Service site/web`**", markdown)
        self.assertIn("- kind: Service", markdown)

    def test_list_edits_show_the_original_values_in_patch_order(self):
        base = "kind: ConfigMap\nmetadata: {name: demo}\ndata: {items: [one, two, three]}\n"
        report = render_diff.markdown(render_diff.compare(base, base.replace("one, two, three", "three, four")))
        self.assertIn('- /data/items/0: "one"', report)
        self.assertIn('- /data/items/0: "two"', report)
        self.assertIn('+ /data/items/1: "four"', report)
        self.assertNotIn('"three"', report)

    def test_two_objects_with_the_same_name_are_both_compared(self):
        twice = BASE + "---\n" + BASE.split("---")[1]
        diff = render_diff.compare(twice, twice.replace("port: 80", "port: 81", 1))
        self.assertEqual(diff.verdict, "1 changed, 0 added, 0 removed, of 3 rendered objects")

    def test_an_equals_sign_as_a_value_is_read_as_text(self):
        crd = "kind: CustomResourceDefinition\nmetadata:\n  name: matchers\nspec:\n  enum:\n    - '!='\n    - =\n    - =~\n"
        diff = render_diff.compare(crd, crd)
        self.assertEqual(diff.verdict, "no difference in 1 rendered objects")
        self.assertEqual(render_diff.objects(crd)["CustomResourceDefinition -/matchers"]["spec"]["enum"], ["!=", "=", "=~"])

    def test_empty_documents_are_skipped(self):
        diff = render_diff.compare("---\n---\n" + BASE, BASE + "---\n")
        self.assertEqual(diff.verdict, "no difference in 2 rendered objects")


BUMPED = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  namespace: site
  labels:
    helm.sh/chart: web-{chart}
    app.kubernetes.io/version: {app}
spec:
  replicas: 1
  template:
    metadata:
      annotations:
        checksum/config: {checksum}
    spec:
      containers:
        - name: web
          image: ghcr.io/example/web:{app}
          args:
            - --config-reloader=quay.io/example/reloader:v3.6.4
{extra}"""


def bumped(chart="1.4.2", app="v3.6.4", checksum="0f1e2d", extra=""):
    return BUMPED.format(chart=chart, app=app, checksum=checksum, extra=extra)


class VersionsOnly(unittest.TestCase):
    def test_chart_label_image_tag_and_checksum_are_versions(self):
        diff = render_diff.compare(bumped(), bumped(chart="1.4.3", app="v3.6.5", checksum="aa99bb"))
        self.assertEqual(list(diff.changed), ["Deployment site/web"])
        self.assertEqual(diff.beyond_versions, {})

    def test_image_digest_and_commit_tag_are_versions(self):
        for old, new in (("web:sha-d5c2248", "web:sha-0a1b2c3"),
                         ("nginx@sha256:" + "a" * 64, "nginx@sha256:" + "b" * 64)):
            base = BASE.replace("nginx:1.27", old)
            head = BASE.replace("nginx:1.27", new)
            self.assertTrue(render_diff.compare(base, head).changed)
            self.assertEqual(render_diff.compare(base, head).beyond_versions, {})

    def test_version_shaped_configuration_is_not_a_version_bump(self):
        for key, old, new in (("address", "10.0.0.1", "10.0.0.2"), ("cidr", "10.1.0.0/16", "10.2.0.0/16"),
                              ("image", "nginx:1.27", "nginx:1.28"), ("threshold", "0.5", "1.5")):
            with self.subTest(key=key):
                base = f"kind: ConfigMap\nmetadata:\n  name: demo\ndata:\n  {key}: '{old}'\n"
                self.assertFalse(render_diff.judge("versions", render_diff.compare(base, base.replace(old, new)))[0])
        base = bumped(extra="          resources:\n            requests:\n              cpu: '0.5'\n")
        for head in (base.replace("0.5", "1.5"), base.replace("reloader:v3.6.4", "reloader:v3.6.5"),
                     base.replace("web-1.4.2", "other-1.4.3"), base.replace("replicas: 1", "replicas: true")):
            self.assertFalse(render_diff.judge("versions", render_diff.compare(base, head))[0])

    def test_only_known_image_arguments_can_change_tags(self):
        for flag in ("--acme-http01-solver-image", "--prometheus-config-reloader", "--thanos-default-base-image"):
            with self.subTest(flag=flag):
                base = bumped().replace("--config-reloader=", flag + "=")
                head = base.replace("reloader:v3.6.4", "reloader:v3.6.5")
                self.assertTrue(render_diff.judge("versions", render_diff.compare(base, head))[0])
                for other in (head.replace(flag, "--other"), head.replace("example/reloader", "other/reloader"),
                              head.replace("reloader:v3.6.5", "reloader:latest"), head.replace("args:", "command:")):
                    self.assertFalse(render_diff.judge("versions", render_diff.compare(base, other))[0])

    def test_only_the_stable_vintage_story_server_game_version_is_a_version(self):
        base = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: vintage-story
spec:
  template:
    spec:
      containers:
        - name: server
          env:
            - {name: GAME_BRANCH, value: stable}
            - {name: GAME_VERSION, value: 1.22.6}
            - {name: OTHER, value: 'unchanged'}
"""
        head = base.replace("1.22.6", "1.22.7")
        self.assertTrue(render_diff.judge("versions", render_diff.compare(base, head))[0])
        for old, new in (("vintage-story", "other"), ("name: server", "name: sidecar"),
                         ("GAME_VERSION", "OTHER_VERSION"), ("stable", "unstable"), ("containers", "initContainers")):
            with self.subTest(field=old):
                diff = render_diff.compare(base.replace(old, new), head.replace(old, new))
                self.assertFalse(render_diff.judge("versions", diff)[0])
        for other in (head.replace("1.22.7", "latest"), head.replace("1.22.7", "1.22.7-rc.1"),
                      head.replace("unchanged", "changed")):
            self.assertFalse(render_diff.judge("versions", render_diff.compare(base, other))[0])

    def test_prometheus_image_version_and_chart_label(self):
        base = """apiVersion: monitoring.coreos.com/v1
kind: Prometheus
metadata:
  name: monitoring
  labels:
    chart: kube-prometheus-stack-94.7.0
spec:
  image: quay.io/prometheus/prometheus:v3.16.0-distroless
  version: v3.16.0-distroless
"""
        head = base.replace("94.7.0", "94.7.1").replace("3.16.0", "3.16.1")
        self.assertTrue(render_diff.judge("versions", render_diff.compare(base, head))[0])
        for other in (head.replace("quay.io", "example.org"), head.replace("kube-prometheus-stack", "other"),
                      head.replace("version: v3.16.1-distroless", "version: latest")):
            self.assertFalse(render_diff.judge("versions", render_diff.compare(base, other))[0])
        for field in ("Prometheus", "monitoring.coreos.com"):
            other = base.replace(field, "Unrelated")
            self.assertFalse(render_diff.judge("versions", render_diff.compare(other, other.replace("3.16.0", "3.16.1")))[0])

    def test_only_crd_schema_help_text_is_cosmetic(self):
        base = """apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: certificates.cert-manager.io
spec:
  versions:
    - schema:
        openAPIV3Schema:
          properties:
            size:
              description: Original text
              minimum: 2048
              default:
                description: User value
"""
        head = base.replace("Original text", "Clarified text")
        self.assertTrue(render_diff.judge("versions", render_diff.compare(base, head))[0])
        for other in (head.replace("2048", "1024"), head.replace("User value", "Changed value"),
                      head.replace("description: Clarified text", "maxItems: 3")):
            self.assertFalse(render_diff.judge("versions", render_diff.compare(base, other))[0])

    def test_new_argument_is_more_than_a_version(self):
        diff = render_diff.compare(bumped(), bumped(app="v3.6.5", extra="            - --new-flag\n"))
        self.assertEqual(diff.beyond_versions, {"Deployment site/web": ["/spec/template/spec/containers/0/args/1"]})

    def test_changed_number_and_new_key_are_more_than_versions(self):
        head = bumped().replace("replicas: 1", "replicas: 2").replace("    app.kubernetes.io/version: v3.6.4\n", "    app.kubernetes.io/version: v3.6.4\n    tier: front\n")
        diff = render_diff.compare(bumped(), head)
        self.assertEqual(diff.beyond_versions, {"Deployment site/web": ["/metadata/labels/tier", "/spec/replicas"]})

    def test_different_text_with_the_same_version_is_more_than_a_version(self):
        head = bumped().replace("ghcr.io/example/web:v3.6.4", "ghcr.io/other/web:v3.6.4")
        self.assertEqual(list(render_diff.compare(bumped(), head).beyond_versions), ["Deployment site/web"])


class Declaration(unittest.TestCase):
    def test_line_is_found_anywhere_in_the_description(self):
        self.assertEqual(render_diff.declaration("## What\n\nFix a typo.\n\nRendered diff: none\n\nMore text."), "none")

    def test_markdown_around_the_line_does_not_matter(self):
        self.assertEqual(render_diff.declaration("- **Rendered diff:** `Deployment web`, `ConfigMap settings`"), "Deployment web`, `ConfigMap settings")
        self.assertEqual(render_diff.declaration("> rendered diff: Versions."), "Versions")

    def test_description_without_the_line_declares_nothing(self):
        self.assertIsNone(render_diff.declaration("This renders differently, trust me."))
        self.assertIsNone(render_diff.declaration(None))

    def test_a_pointer_can_end_in_punctuation(self):
        for key in ["api_", "config."]:
            line = f"ConfigMap settings /data/{key}"
            self.assertEqual(render_diff.declaration(f"Rendered diff: `{line}`"), line)


class Judge(unittest.TestCase):
    SAME = render_diff.compare(BASE, BASE)
    REPLICAS = render_diff.compare(BASE, BASE.replace("replicas: 1", "replicas: 2"))
    BUMP = render_diff.compare(bumped(), bumped(chart="1.4.3", app="v3.6.5"))
    ADDED = render_diff.compare(BASE, BASE + "---\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: settings\n")

    def ok(self, declared, diff):
        return render_diff.judge(declared, diff)[0]

    def test_none_holds_only_when_nothing_differs(self):
        self.assertTrue(self.ok("none", self.SAME))
        self.assertFalse(self.ok("none", self.REPLICAS))
        self.assertFalse(self.ok("None", self.BUMP))

    def test_versions_holds_for_a_bump_and_for_no_difference(self):
        self.assertTrue(self.ok("versions", self.BUMP))
        self.assertTrue(self.ok("versions", self.SAME))

    def test_versions_fails_when_more_changes_or_an_object_appears(self):
        as_declared, message = render_diff.judge("versions", self.REPLICAS)
        self.assertFalse(as_declared)
        self.assertIn("Deployment site/web at /spec/replicas", message)
        self.assertFalse(self.ok("versions", self.ADDED))

    def test_named_objects_have_to_be_exactly_the_ones_that_differ(self):
        self.assertTrue(self.ok("Deployment web /spec/replicas", self.REPLICAS))
        self.assertTrue(self.ok("Deployment site/web /spec/replicas", self.REPLICAS))
        self.assertTrue(self.ok("`ConfigMap settings`", self.ADDED))
        self.assertFalse(self.ok("Deployment other/web", self.REPLICAS))
        self.assertFalse(self.ok("Service web", self.REPLICAS))

    def test_declared_object_that_did_not_change_fails(self):
        as_declared, message = render_diff.judge("Deployment web, Service web", self.REPLICAS)
        self.assertFalse(as_declared)
        self.assertIn("declared but the same as before: Service web", message)
        self.assertIn("mistyped key", message)

    def test_object_that_changed_without_being_declared_fails(self):
        as_declared, message = render_diff.judge("ConfigMap settings", render_diff.compare(BASE, BASE.replace("replicas: 1", "replicas: 2") + "---\nkind: ConfigMap\nmetadata:\n  name: settings\n"))
        self.assertFalse(as_declared)
        self.assertIn("not declared but different: Deployment site/web", message)

    def test_line_in_no_known_form_fails(self):
        self.assertFalse(self.ok("whatever", self.SAME))

    def test_optional_field_list_must_be_exact_when_supplied(self):
        declared = "Deployment web /spec/replicas"
        self.assertTrue(self.ok(declared, self.REPLICAS))
        self.assertTrue(self.ok("Deployment web", self.REPLICAS))
        self.assertFalse(self.ok(declared + " /spec/template", self.REPLICAS))
        head = BASE.replace("replicas: 1", "replicas: 2").replace("nginx:1.27", "nginx:1.28")
        diff = render_diff.compare(BASE, head)
        image = "/spec/template/spec/containers/0/image"
        self.assertTrue(self.ok("Deployment web", diff))
        self.assertFalse(self.ok(declared, diff))
        self.assertIn(image, render_diff.judge(declared, diff)[1])
        self.assertTrue(self.ok(f"Deployment site/web {image} /spec/replicas", diff))
        self.assertFalse(self.ok("Deployment site/web /spec", diff))
        self.assertFalse(self.ok("ConfigMap settings /data", self.ADDED))
        self.assertFalse(self.ok("ConfigMap settings, ConfigMap settings", self.ADDED))

    def test_one_name_cannot_approve_two_namespaces(self):
        two = BASE + "---\n" + BASE.replace("namespace: site", "namespace: test")
        diff = render_diff.compare(two, two.replace("replicas: 1", "replicas: 2"))
        self.assertFalse(self.ok("Deployment web /spec/replicas", diff))
        self.assertTrue(self.ok("Deployment site/web /spec/replicas, Deployment test/web /spec/replicas", diff))

    def test_pointers_preserve_keys_containing_slashes_dots_spaces_and_tildes(self):
        base = "kind: ConfigMap\nmetadata:\n  name: settings\ndata:\n  'a.b/c~d, e': before\n"
        diff = render_diff.compare(base, base.replace("before", "after"))
        self.assertTrue(self.ok("ConfigMap settings /data/a.b~1c~0d%2C%20e", diff))
        self.assertFalse(self.ok("ConfigMap settings /data/a/b/c", diff))

    def test_changing_an_entry_and_adding_another_checks_both(self):
        head = BASE.replace("port: 80", "port: 81\n    - port: 82")
        diff = render_diff.compare(BASE, head)
        self.assertFalse(self.ok("Service web /spec/ports/1", diff))
        self.assertTrue(self.ok("Service web /spec/ports/0/port /spec/ports/1", diff))

    def test_plain_iso_date_in_a_configmap_is_a_string(self):
        base = "kind: ConfigMap\nmetadata:\n  name: settings\ndata:\n  date: 2026-01-01\n"
        self.assertTrue(self.ok("none", render_diff.compare(base, base.replace("2026-01-01", "'2026-01-01'"))))
        self.assertTrue(self.ok("ConfigMap settings /data/date", render_diff.compare(base, base.replace("2026", "2027"))))


class Outcome(unittest.TestCase):
    SAME = render_diff.compare(BASE, BASE)
    REPLICAS = render_diff.compare(BASE, BASE.replace("replicas: 1", "replicas: 2"))
    BUMP = render_diff.compare(bumped(), bumped(chart="1.4.3", app="v3.6.5"))
    PERSON = {"user": {"type": "User"}, "head": {"ref": "feat/more-replicas"}}
    BOT = {"user": {"type": "Bot"}, "head": {"ref": "renovate/helm-charts"}}

    def test_outside_a_pull_request_nothing_is_checked(self):
        self.assertEqual(render_diff.outcome(None, self.REPLICAS)[0], render_diff.UNCHECKED)

    def test_empty_duplicate_or_partial_declarations_fail(self):
        for body in ("Rendered diff: \nnone", "Rendered diff: none\nRendered diff: versions",
                     "Rendered diff: Deployment web, typo"):
            self.assertEqual(render_diff.outcome({"body": body}, self.SAME)[0], render_diff.FAILED)
        self.assertFalse(render_diff.judge("Deployment web, typo", self.REPLICAS)[0])

    def test_person_who_declares_is_checked(self):
        self.assertEqual(render_diff.outcome({**self.PERSON, "body": "Rendered diff: none"}, self.REPLICAS)[0], render_diff.FAILED)
        self.assertEqual(render_diff.outcome({**self.PERSON, "body": "Rendered diff: Deployment web /spec/replicas"}, self.REPLICAS)[0], render_diff.PASSED)

    def test_agent_using_a_personal_account_must_declare_intent(self):
        for branch, body in (("codex/test", None), ("claude/update", ""), ("agent/test", ""),
                             ("feat/games", "_Generated by [Claude Code](https://claude.ai/code)_")):
            request = {**self.PERSON, "head": {"ref": branch}, "body": body}
            with self.subTest(branch=branch):
                self.assertEqual(render_diff.outcome(request, self.SAME)[0], render_diff.FAILED)
                request["body"] = "Rendered diff: Deployment web"
                self.assertEqual(render_diff.outcome(request, self.REPLICAS)[0], render_diff.PASSED)
                self.assertEqual(render_diff.outcome(request, self.SAME)[0], render_diff.FAILED)

    def test_bot_that_declares_nothing_is_held_to_versions(self):
        state, message = render_diff.outcome({**self.BOT, "body": "Updates the chart."}, self.BUMP)
        self.assertEqual(state, render_diff.PASSED)
        self.assertIn("held to versions", message)
        state, message = render_diff.outcome({**self.BOT, "body": None}, self.REPLICAS)
        self.assertEqual(state, render_diff.FAILED)
        self.assertIn("Deployment site/web at /spec/replicas", message)

    def test_renovate_branch_of_a_person_is_held_to_versions(self):
        request = {"user": {"type": "User"}, "head": {"ref": "renovate/argo-cd-10.x"}, "body": ""}
        self.assertEqual(render_diff.outcome(request, self.REPLICAS)[0], render_diff.FAILED)
        self.assertEqual(render_diff.outcome(request, self.SAME)[0], render_diff.PASSED)

    def test_a_bot_may_narrow_but_never_expand_the_allowed_changes(self):
        exact = {**self.BOT, "body": "Rendered diff: Deployment web /spec/replicas"}
        self.assertEqual(render_diff.outcome(exact, self.REPLICAS)[0], render_diff.FAILED)
        self.assertEqual(render_diff.outcome({**self.BOT, "body": "Rendered diff: Deployment web"}, self.REPLICAS)[0], render_diff.FAILED)
        self.assertEqual(render_diff.outcome({**self.BOT, "body": "Rendered diff: none"}, self.BUMP)[0], render_diff.FAILED)


RENOVATE = {
    "user": {"type": "Bot", "login": "renovate[bot]", "id": 29139614},
    "head": {"ref": "renovate/major-helm-charts", "repo": {"id": 42}},
    "base": {"repo": {"id": 42}},
}


class RenovateReview(unittest.TestCase):
    def test_only_a_version_policy_mismatch_can_go_to_review(self):
        for body in ("", "Rendered diff: versions"):
            request = {**RENOVATE, "body": body}
            for diff in (Outcome.REPLICAS, render_diff.compare(BASE, ""), render_diff.compare("", BASE)):
                self.assertEqual(render_diff.outcome(request, diff)[0], render_diff.FAILED)
                self.assertEqual(render_diff.outcome(request, diff, renovate_review=True)[0], render_diff.REVIEW)
        for value in ("none", "Deployment web", "versions\nRendered diff: versions", "invalid"):
            request = {**RENOVATE, "body": "Rendered diff: " + value}
            self.assertEqual(render_diff.outcome(request, Outcome.REPLICAS, renovate_review=True)[0], render_diff.FAILED)

    def test_other_authors_forks_and_agents_keep_their_current_checks(self):
        for override in ({"user": {"type": "User"}}, {"user": {**RENOVATE["user"], "id": 1}},
                         {"head": {**RENOVATE["head"], "repo": {"id": 99}}}, {"base": {}},
                         {"body": "Generated by [Claude Code](https://claude.ai/code)"}):
            request = {**RENOVATE, **override}
            self.assertEqual(render_diff.outcome(request, Outcome.REPLICAS, renovate_review=True)[0], render_diff.FAILED)
        for branch in ("agent/test", "codex/test", "claude/test"):
            for body in ("", "Rendered diff: versions", "Rendered diff: none", "Rendered diff: Deployment web"):
                request = {**Outcome.PERSON, "head": {"ref": branch}, "body": body}
                self.assertEqual(render_diff.outcome(request, Outcome.REPLICAS, renovate_review=True),
                                 render_diff.outcome(request, Outcome.REPLICAS))


class CommentSize(unittest.TestCase):
    def test_short_text_is_kept(self):
        self.assertEqual(render_diff.fit_comment("### Rendered manifests\n"), "### Rendered manifests\n")

    def test_long_text_is_cut_at_a_line_and_says_so(self):
        cut = render_diff.fit_comment("line\n" * 100, limit=52)
        self.assertTrue(cut.startswith("line\nline\n"))
        self.assertNotIn("lin\n", cut)
        self.assertIn("Cut off here", cut)

    def test_cut_inside_a_code_block_closes_the_block(self):
        cut = render_diff.fit_comment("```diff\n" + "+ line\n" * 100, limit=60)
        self.assertEqual(cut.count("```"), 2)
        self.assertLess(cut.index("```", 3), cut.index("Cut off here"))

    def test_long_utf8_report_keeps_commit_and_failure_before_the_diff(self):
        diff = render_diff.compare(BASE, BASE.replace("nginx:1.27", "ë" * 300))
        report = render_diff.markdown(diff, "**Check failed:** unexpected image", "ab" * 20)
        cut = render_diff.fit_comment(report, limit=700)
        self.assertIn("abababababab", cut)
        self.assertIn("Check failed", cut)
        self.assertIn("Cut off here", cut)
        self.assertEqual(cut.count("```"), 2)

    def test_cut_after_a_code_block_adds_no_fence(self):
        cut = render_diff.fit_comment("```diff\n+ line\n```\n" + "text\n" * 100, limit=60)
        self.assertEqual(cut.count("```"), 2)


class CommandLine(unittest.TestCase):
    def run_diff(self, base, head, description="absent", request=None):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "base.yaml").write_text(base, encoding="utf-8")
            Path(directory, "head.yaml").write_text(head, encoding="utf-8")
            summary = Path(directory, "summary.md")
            environment = {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_EVENT_PATH": "",
                           "GITHUB_EVENT_NAME": "push" if description == "absent" else "pull_request"}
            if description != "absent":
                event = Path(directory, "event.json")
                event.write_text(json.dumps({"pull_request": {"body": description, **(request or {})}}), encoding="utf-8")
                environment["GITHUB_EVENT_PATH"] = str(event)
            comment = Path(directory, "comment.md")
            output = io.StringIO()
            with contextlib.redirect_stdout(output), mock.patch.dict(os.environ, environment):
                status = render_diff.main(["--comment", str(comment), str(Path(directory, "base.yaml")), str(Path(directory, "head.yaml"))])
            self.comment = comment.read_text(encoding="utf-8")
            self.assertEqual(summary.read_text(encoding="utf-8"), self.comment)
        return status, output.getvalue()

    def test_outside_a_pull_request_the_diff_is_only_reported(self):
        status, output = self.run_diff(BASE, BASE.replace("replicas: 1", "replicas: 2"))
        self.assertEqual(status, 0)
        self.assertIn("::notice title=Rendered manifests::1 changed", output)

    def test_local_expected_diff_is_enforced(self):
        with tempfile.TemporaryDirectory() as directory:
            base, head = Path(directory, "base"), Path(directory, "head")
            base.write_text(BASE)
            head.write_text(BASE.replace("replicas: 1", "replicas: 2"))
            with mock.patch.dict(os.environ, {"EXPECTED_DIFF": "none"}, clear=True), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(render_diff.main([str(base), str(head)]), render_diff.NOT_AS_DECLARED)

    def test_pull_request_whose_diff_is_the_declared_one_passes(self):
        status, output = self.run_diff(BASE, BASE, "Rendered diff: none")
        self.assertEqual(status, 0)
        self.assertIn("::notice title=Rendered manifests::as declared (none): no difference in 2 rendered objects", output)
        self.assertIn("**Checked:** as declared (none)", self.comment)

    def test_pull_request_whose_diff_is_not_the_declared_one_fails(self):
        status, output = self.run_diff(BASE, BASE.replace("replicas: 1", "replicas: 2"), "Rendered diff: none")
        self.assertEqual(status, render_diff.NOT_AS_DECLARED)
        self.assertIn("::error title=Rendered manifests::declared none, but 1 changed", output)
        self.assertIn("**Check failed:** declared none", self.comment)
        self.assertIn("/spec/replicas", self.comment)

    def test_undeclared_human_change_still_shows_values_and_the_compared_commit(self):
        for request in ({}, {"user": {"type": "User"}, "head": {"sha": "ab" * 20}}):
            status, output = self.run_diff(BASE, BASE.replace("nginx:1.27", "nginx:1.28"), None, request)
            self.assertEqual(status, 0)
            self.assertIn('- /spec/template/spec/containers/0/image: "nginx:1.27"', self.comment)
            self.assertIn('+ /spec/template/spec/containers/0/image: "nginx:1.28"', self.comment)
            self.assertNotIn("nginx:", output)
            if request:
                self.assertIn("abababababab", self.comment)

    def test_secret_payloads_are_hidden_even_when_objects_are_added_or_removed(self):
        base = "kind: Secret\nmetadata: {name: settings}\ndata: {key: old-sentinel}\nstringData: {raw: nearby-sentinel}\n"
        for before, after in ((base, base.replace("old-sentinel", "new-sentinel")), ("", base), (base, "")):
            status, output = self.run_diff(before, after, "Rendered diff: versions")
            self.assertEqual(status, render_diff.NOT_AS_DECLARED)
            self.assertIn("Secret -/settings", self.comment)
            self.assertIn("[redacted]", self.comment)
            self.assertNotIn("sentinel", self.comment + output)

    def test_bot_pull_request_that_changes_more_than_versions_fails(self):
        status, output = self.run_diff(BASE, BASE.replace("replicas: 1", "replicas: 2"), "", request={"user": {"type": "Bot"}, "head": {"ref": "renovate/web-1.x"}})
        self.assertEqual(status, render_diff.NOT_AS_DECLARED)
        self.assertIn("::error title=Rendered manifests::held to versions", output)

    def test_bot_pull_request_that_only_moves_versions_passes(self):
        status, output = self.run_diff(bumped(), bumped(chart="1.4.3", app="v3.6.5"), "", request={"user": {"type": "Bot"}, "head": {"ref": "renovate/web-1.x"}})
        self.assertEqual(status, 0)
        self.assertIn("**Checked:** held to versions", self.comment)

    def test_renovate_crd_change_requires_review_but_version_bump_is_eligible(self):
        crd = """apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: prometheuses.monitoring.coreos.com
spec:
  versions:
    - schema:
        openAPIV3Schema:
          properties:
            capacity:
              type: integer
"""
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory, "outputs")
            with mock.patch.dict(os.environ, {"RENOVATE_REVIEW": "true", "GITHUB_OUTPUT": str(output)}):
                status, log = self.run_diff(crd, crd + "              minimum: 0\n", "Rendered diff: versions", RENOVATE)
                self.assertEqual(status, 0)
                self.assertIn("::warning", log)
                self.assertIn("Manual review required", self.comment)
                self.assertIn("/capacity/minimum", self.comment)
                self.assertEqual(output.read_text(), "renovate_eligible=false\n")
                output.unlink()
                status, _ = self.run_diff(bumped(), bumped(chart="1.4.3"), "Rendered diff: versions", RENOVATE)
                self.assertEqual(status, 0)
                self.assertEqual(output.read_text(), "renovate_eligible=true\n")


if __name__ == "__main__":
    unittest.main()
