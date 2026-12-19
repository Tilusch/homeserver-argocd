import contextlib
import io
import os
import re
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import check

WRAPPER_CHART = """\
apiVersion: v2
name: wrapper
version: 0.1.0
dependencies:
  - name: upstream
    version: 1.2.3
    repository: https://example.com/charts
"""

UPSTREAM_CHART = """\
apiVersion: v2
name: upstream
version: 1.2.3
dependencies:
  - name: inner
    version: 4.5.6
    repository: https://example.com/charts
"""

UPSTREAM_VALUES = """\
replicas: 1
ingress:
  enabled: false
  hosts: []
nodeSelector: {}
inner:
  port: 9000
"""

INNER_CHART = """\
apiVersion: v2
name: inner
version: 4.5.6
"""

INNER_VALUES = """\
port: 8080
logLevel: info
"""


def archive(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, content in files.items():
            data = content.encode()
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return buffer.getvalue()


UPSTREAM_ARCHIVE = archive(
    {
        "upstream/Chart.yaml": UPSTREAM_CHART,
        "upstream/values.yaml": UPSTREAM_VALUES,
        "upstream/charts/inner/Chart.yaml": INNER_CHART,
        "upstream/charts/inner/values.yaml": INNER_VALUES,
    }
)


def table(file, *rows):
    lines = [f"| `{file}` | Why it is set |", "|---|---|"]
    lines += [f"| `{path}` | {reason} |" for path, reason in rows]
    return "\n".join(lines) + "\n"


class RepositoryTest(unittest.TestCase):
    def repository(self, files):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
        return root

    def found(self, files, rule, **options):
        findings, _ = check.check(self.repository(files), **options)
        return [(finding.path, finding.line) for finding in findings if finding.rule == rule]

    def wrapper(self, values, readme="", archive_present=True, templates=None):
        files = {"Chart.yaml": WRAPPER_CHART, "values.yaml": values, "README.md": readme}
        if archive_present:
            files["charts/upstream-1.2.3.tgz"] = UPSTREAM_ARCHIVE
        files.update(templates or {})
        return files


class YamlStyle(RepositoryTest):
    def test_inline_mapping_is_reported_at_its_line(self):
        files = {"apps/app.yaml": "metadata:\n  labels: {app: web}\n"}
        self.assertEqual(self.found(files, "flow-mapping"), [("apps/app.yaml", 2)])

    def test_inline_mapping_inside_a_list_is_reported(self):
        files = {"apps/app.yaml": "ports:\n  - {name: http, port: 80}\n"}
        self.assertEqual(self.found(files, "flow-mapping"), [("apps/app.yaml", 2)])

    def test_empty_inline_mapping_is_allowed(self):
        files = {"apps/app.yaml": "volumes:\n  - name: tmp\n    emptyDir: {}\n  - emptyDir: { }\n"}
        self.assertEqual(self.found(files, "flow-mapping"), [])

    def test_duplicate_mapping_key_is_reported_at_the_second_entry(self):
        files = {"values.yaml": "service:\n  port: 80\n  'port': 443\n"}
        findings, _ = check.check(self.repository(files))
        self.assertEqual([(f.rule, f.line, f.col) for f in findings], [("key-duplicates", 3, 3)])
        self.assertIn("port", findings[0].message)

    def test_same_key_in_distinct_documents_is_allowed(self):
        files = {"apps/app.yaml": "kind: Service\n---\nkind: Deployment\n"}
        self.assertEqual(self.found(files, "key-duplicates"), [])

    def test_mutually_exclusive_helm_branches_may_use_the_same_key(self):
        template = "{{- if .Values.local }}\nport: 80\n{{- else }}\nport: 443\n{{- end }}\n"
        files = {"Chart.yaml": WRAPPER_CHART, "templates/service.yaml": template}
        findings, _ = check.check(self.repository(files))
        self.assertEqual(findings, [])

    def test_inline_list_on_one_line_is_allowed(self):
        files = {"apps/app.yaml": "rules:\n  - verbs: [get, list]\n"}
        self.assertEqual(self.found(files, "flow-sequence"), [])

    def test_inline_list_over_several_lines_is_reported(self):
        files = {"apps/app.yaml": "rules:\n  - verbs: [get,\n      list]\n"}
        self.assertEqual(self.found(files, "flow-sequence"), [("apps/app.yaml", 2)])

    def test_inline_mapping_in_a_template_is_reported(self):
        template = (
            "{{- with .Values.pod }}\n"
            "spec:\n"
            "  securityContext: {runAsNonRoot: true}\n"
            "  name: {{ .Release.Name }}\n"
            "{{- end }}\n"
        )
        files = {"Chart.yaml": "apiVersion: v2\nname: own\nversion: 0.1.0\n", "templates/pod.yaml": template}
        self.assertEqual(self.found(files, "flow-mapping"), [("templates/pod.yaml", 3)])

    def test_template_actions_are_not_inline_mappings(self):
        template = (
            "metadata:\n"
            "  name: {{ .Release.Name }}\n"
            "  labels:\n"
            "    {{- include \"own.labels\" . | nindent 4 }}\n"
            "data:\n"
            "  {{ $key | quote }}: {{ $value | quote }}\n"
            "  image: \"{{ .Values.image.repository }}:{{ .Values.image.tag }}\"\n"
            "  command: [\"python3\", {{ .Values.script | quote }}]\n"
        )
        files = {"Chart.yaml": "apiVersion: v2\nname: own\nversion: 0.1.0\n", "templates/config.yaml": template}
        findings, _ = check.check(self.repository(files))
        self.assertEqual(findings, [])

    def test_helper_that_renders_plain_text_does_not_hide_later_lines(self):
        helper = (
            "{{- define \"own.labels\" -}}\n"
            "app: {{ .Release.Name }}\n"
            "{{- end }}\n"
            "{{- define \"own.image\" -}}\n"
            "{{ .Values.image.repository }}:{{ .Values.image.tag }}\n"
            "{{- end }}\n"
            "{{- define \"own.selector\" -}}\n"
            "matchLabels: {app: web}\n"
            "{{- end }}\n"
        )
        files = {"Chart.yaml": "apiVersion: v2\nname: own\nversion: 0.1.0\n", "templates/_helpers.tpl": helper}
        self.assertEqual(self.found(files, "flow-mapping"), [("templates/_helpers.tpl", 8)])
        self.assertEqual(self.found(files, "unreadable"), [])

    def test_broken_yaml_is_reported(self):
        files = {"apps/app.yaml": "metadata:\n  name: [unclosed\n"}
        self.assertEqual(len(self.found(files, "unreadable")), 1)


class Comments(RepositoryTest):
    def test_renovate_refs_on_pinned_actions_are_allowed(self):
        sha = "a1" * 20
        files = {
            ".github/workflows/build.yml": f"steps:\n  - uses: actions/checkout@{sha} # v5\n",
            ".github/workflows/check.yaml": f"uses: Tilusch/homeserver-argocd/rules@{sha} # main\n",
            "rules/action.yml": f"steps:\n  - uses: actions/setup-python@{sha} # v6.1\n  - uses: azure/setup-helm@{sha} # v4.0.2\n",
        }
        self.assertEqual(self.found(files, "comment"), [])

    def test_renovate_refs_must_match_the_path_key_pin_and_ref(self):
        sha = "a1" * 20
        action = f"uses: actions/checkout@{sha} # v5"
        files = {
            ".github/workflows/build.yml": (
                "steps:\n"
                "  - uses: actions/checkout@v5 # v5\n"
                f"  - uses: actions/checkout@{sha[:7]} # v5\n"
                f"  - uses: actions/checkout@{sha.upper()} # main\n"
                f"  - {action} extra text\n"
                f"  - uses: actions/checkout@{sha} # latest\n"
                f"  - name: actions/checkout@{sha} # v5\n"
            ),
            "apps/app.yaml": action,
            "rules/action.yaml": action,
        }
        expected = [(".github/workflows/build.yml", line) for line in range(2, 8)]
        self.assertEqual(self.found(files, "comment"), expected + [("apps/app.yaml", 1), ("rules/action.yaml", 1)])

    def test_comment_on_its_own_line_and_after_a_value_are_reported(self):
        files = {"apps/app.yaml": "# what this is\nkind: Application\nspec:\n  prune: true  # why\n"}
        self.assertEqual(self.found(files, "comment"), [("apps/app.yaml", 1), ("apps/app.yaml", 4)])

    def test_hash_inside_a_value_is_not_a_comment(self):
        text = (
            "url: https://example.com/page#section\n"
            "quoted: \"# not a comment\"\n"
            "single: '# not a comment'\n"
            "script: |\n"
            "  # part of the script\n"
            "  echo done\n"
            "channel: team#ops\n"
        )
        self.assertEqual(self.found({"apps/app.yaml": text}, "comment"), [])

    def test_comment_after_a_block_scalar_indicator_is_reported(self):
        files = {"apps/app.yaml": "script: | # why\n  echo done\n"}
        self.assertEqual(self.found(files, "comment"), [("apps/app.yaml", 1)])

    def test_template_comment_is_reported(self):
        template = "{{- /*\nWhy this template exists.\n*/ -}}\nkind: ConfigMap\n# trailing note\n"
        files = {"Chart.yaml": "apiVersion: v2\nname: own\nversion: 0.1.0\n", "templates/config.yaml": template}
        self.assertEqual(
            self.found(files, "comment"), [("templates/config.yaml", 1), ("templates/config.yaml", 5)]
        )

    def test_comment_in_an_ignore_file_is_reported(self):
        files = {".gitignore": "# build output\ncharts/*.tgz\n", ".helmignore": ".git/\n"}
        self.assertEqual(self.found(files, "comment"), [(".gitignore", 1)])

    def test_github_expression_in_a_workflow_is_not_a_finding(self):
        workflow = (
            "jobs:\n"
            "  build:\n"
            "    steps:\n"
            "      - uses: docker/login-action@v3\n"
            "        if: github.event_name != 'pull_request'\n"
            "        with:\n"
            "          username: ${{ github.actor }}\n"
            "          tags: ${{ env.IMAGE }}:${{ steps.tag.outputs.tag }}\n"
        )
        findings, _ = check.check(self.repository({".github/workflows/build.yaml": workflow}))
        self.assertEqual(findings, [])

    def test_a_values_file_is_pointed_at_its_readme_table(self):
        files = self.wrapper("upstream:\n  replicas: 2  # more load\n")
        findings, _ = check.check(self.repository(files))
        message = next(finding.message for finding in findings if finding.rule == "comment")
        self.assertIn("README.md values table", message)


class Dependencies(RepositoryTest):
    def pinned(self, version):
        chart = WRAPPER_CHART.replace("1.2.3", version)
        return self.found({"Chart.yaml": chart, "README.md": ""}, "dependency-pin")

    def test_version_range_is_reported_at_the_version_line(self):
        for version in ("^1.2.3", "~1.2", "1.x", ">=1.2.3", "*", "1.2"):
            with self.subTest(version=version):
                self.assertEqual(self.pinned(f'"{version}"'), [("Chart.yaml", 6)])

    def test_exact_version_is_accepted(self):
        for version in ("1.2.3", "v1.21.3", "2.0.0-rc.1", "1.2.3+build.5"):
            with self.subTest(version=version):
                self.assertEqual(self.pinned(version), [])

    def test_missing_archive_is_skipped_unless_required(self):
        files = self.wrapper("upstream:\n  replicas: 1\n", archive_present=False)
        findings, notes = check.check(self.repository(files))
        self.assertEqual([finding for finding in findings if finding.rule == "missing-dependency"], [])
        self.assertEqual(len(notes), 1)
        self.assertIn("helm dependency build", notes[0])
        self.assertEqual(self.found(files, "missing-dependency", require_dependencies=True), [("Chart.yaml", 6)])


class UpstreamDefaults(RepositoryTest):
    def repeated(self, values):
        return self.found(self.wrapper(values), "repeats-default")

    def test_value_equal_to_the_default_is_reported_at_its_line(self):
        values = "upstream:\n  ingress:\n    enabled: false\n  replicas: 1\n"
        self.assertEqual(self.repeated(values), [("values.yaml", 3), ("values.yaml", 4)])

    def test_value_that_differs_is_accepted(self):
        self.assertEqual(self.repeated("upstream:\n  replicas: 2\n  ingress:\n    enabled: true\n"), [])

    def test_value_the_chart_does_not_define_is_accepted(self):
        self.assertEqual(self.repeated("upstream:\n  extraArgs:\n    - --verbose\n"), [])

    def test_true_is_not_the_same_as_one(self):
        self.assertEqual(self.repeated("upstream:\n  replicas: true\n"), [])

    def test_text_is_not_the_same_as_a_number(self):
        self.assertEqual(self.repeated('upstream:\n  replicas: "1"\n'), [])

    def test_empty_list_and_empty_mapping_equal_to_the_default_are_reported(self):
        values = "upstream:\n  ingress:\n    hosts: []\n  nodeSelector: {}\n"
        self.assertEqual(self.repeated(values), [("values.yaml", 3), ("values.yaml", 4)])

    def test_default_of_a_subchart_is_compared(self):
        self.assertEqual(self.repeated("upstream:\n  inner:\n    logLevel: info\n"), [("values.yaml", 3)])

    def test_the_parent_chart_overrides_the_default_of_its_subchart(self):
        self.assertEqual(self.repeated("upstream:\n  inner:\n    port: 9000\n"), [("values.yaml", 3)])
        self.assertEqual(self.repeated("upstream:\n  inner:\n    port: 8080\n"), [])

    def test_alias_is_the_key_that_is_compared(self):
        chart = WRAPPER_CHART.replace("    version: 1.2.3\n", "    version: 1.2.3\n    alias: renamed\n")
        files = self.wrapper("renamed:\n  replicas: 1\n")
        files["Chart.yaml"] = chart
        self.assertEqual(self.found(files, "repeats-default"), [("values.yaml", 2)])

    def test_unpacked_dependency_is_read_too(self):
        files = self.wrapper("upstream:\n  replicas: 1\n", archive_present=False)
        files["charts/upstream/Chart.yaml"] = "apiVersion: v2\nname: upstream\nversion: 1.2.3\n"
        files["charts/upstream/values.yaml"] = UPSTREAM_VALUES + "labels: {a: b}  # upstream style\n"
        self.assertEqual(self.found(files, "repeats-default"), [("values.yaml", 2)])
        findings, _ = check.check(self.repository(files))
        self.assertEqual([finding.path for finding in findings if finding.path.startswith("charts/")], [])

    def test_the_message_names_the_value_and_the_chart(self):
        findings, _ = check.check(self.repository(self.wrapper("upstream:\n  ingress:\n    enabled: false\n")))
        message = next(finding.message for finding in findings if finding.rule == "repeats-default")
        self.assertIn("`upstream.ingress.enabled`", message)
        self.assertIn("upstream 1.2.3", message)


class UnusedKeys(RepositoryTest):
    def test_key_that_is_not_the_dependency_is_reported(self):
        files = self.wrapper("upstrem:\n  replicas: 2\n")
        self.assertEqual(self.found(files, "unused-key"), [("values.yaml", 1)])

    def test_dependency_key_and_global_are_accepted(self):
        files = self.wrapper("global:\n  domain: example.com\nupstream:\n  replicas: 2\n")
        self.assertEqual(self.found(files, "unused-key"), [])

    def test_key_read_by_a_template_is_accepted(self):
        templates = {
            "templates/issuer.yaml": "email: {{ $.Values.letsencrypt.email }}\nzone: {{ index .Values \"dns-zone\" }}\n"
        }
        files = self.wrapper("letsencrypt:\n  email: me@example.com\ndns-zone: example.com\n", templates=templates)
        self.assertEqual(self.found(files, "unused-key"), [])

    def test_key_read_by_a_local_library_chart_is_accepted(self):
        files = {
            "charts/library/Chart.yaml": "apiVersion: v2\nname: library\ntype: library\nversion: 0.1.0\n",
            "charts/library/templates/_pod.tpl": "{{- define \"library.pod\" -}}\nimage: {{ .Values.image }}\n{{- end }}\n",
            "charts/game/Chart.yaml": (
                "apiVersion: v2\nname: game\nversion: 0.1.0\ndependencies:\n"
                "  - name: library\n    version: 0.1.0\n    repository: file://../library\n"
            ),
            "charts/game/templates/pod.yaml": "{{ include \"library.pod\" . }}\n",
            "games/game/values.yaml": "image: example/game\nports: 1\n",
            "README.md": "",
        }
        self.assertEqual(self.found(files, "unused-key"), [("games/game/values.yaml", 2)])

    def test_chart_that_passes_all_values_on_is_not_judged(self):
        templates = {"templates/config.yaml": "data:\n  {{- toYaml .Values | nindent 2 }}\n"}
        files = self.wrapper("anything:\n  goes: here\n", templates=templates)
        self.assertEqual(self.found(files, "unused-key"), [])


class ReadmeTable(RepositoryTest):
    VALUES = "upstream:\n  replicas: 2\n  ingress:\n    enabled: true\n    className: traefik\n"

    def test_values_file_without_a_table_is_reported_once(self):
        self.assertEqual(self.found(self.wrapper(self.VALUES), "unexplained-value"), [("values.yaml", 1)])

    def test_value_without_a_row_is_reported_at_its_line(self):
        readme = table("values.yaml", ("upstream.replicas", "Two nodes."))
        self.assertEqual(
            self.found(self.wrapper(self.VALUES, readme), "unexplained-value"),
            [("values.yaml", 4), ("values.yaml", 5)],
        )

    def test_a_row_explains_every_value_below_it(self):
        readme = table("values.yaml", ("upstream.replicas", "Two nodes."), ("upstream.ingress", "Served by Traefik."))
        findings, _ = check.check(self.repository(self.wrapper(self.VALUES, readme)))
        self.assertEqual(findings, [])

    def test_row_for_a_value_that_is_not_set_is_reported_at_its_readme_line(self):
        readme = "# Chart\n\n" + table(
            "values.yaml",
            ("upstream.replicas", "Two nodes."),
            ("upstream.ingress", "Served by Traefik."),
            ("upstream.resources", "Left over from an old version."),
        )
        self.assertEqual(self.found(self.wrapper(self.VALUES, readme), "table-row"), [("README.md", 7)])

    def test_row_without_a_reason_is_reported(self):
        readme = table("values.yaml", ("upstream.replicas", ""), ("upstream.ingress", "Served by Traefik."))
        self.assertEqual(self.found(self.wrapper(self.VALUES, readme), "table-row"), [("README.md", 3)])

    def test_row_that_starts_with_a_question_mark_passes_and_is_noted(self):
        readme = table(
            "values.yaml",
            ("upstream.replicas", "? Two replicas. Nothing says why."),
            ("upstream.ingress", "Served by Traefik."),
        )
        findings, notes = check.check(self.repository(self.wrapper(self.VALUES, readme)))
        self.assertEqual(findings, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("upstream.replicas", notes[0])
        self.assertNotIn("upstream.ingress", notes[0])

    def test_row_for_the_whole_dependency_is_reported(self):
        readme = table("values.yaml", ("upstream", "Everything."))
        self.assertEqual(self.found(self.wrapper(self.VALUES, readme), "table-row"), [("README.md", 3)])

    def test_row_that_is_not_a_path_in_backticks_is_reported(self):
        readme = "| `values.yaml` | Why it is set |\n|---|---|\n| replicas | Two nodes. |\n"
        self.assertEqual(self.found(self.wrapper(self.VALUES, readme), "table-row"), [("README.md", 3)])

    def test_key_with_a_dot_is_written_in_quotes(self):
        values = "upstream:\n  params:\n    server.insecure: true\n"
        findings, _ = check.check(self.repository(self.wrapper(values, table("values.yaml"))))
        message = next(finding.message for finding in findings if finding.rule == "unexplained-value")
        self.assertIn('`upstream.params."server.insecure"`', message)
        readme = table("values.yaml", ('upstream.params."server.insecure"', "TLS ends at the ingress."))
        findings, _ = check.check(self.repository(self.wrapper(values, readme)))
        self.assertEqual(findings, [])

    def test_table_inside_a_code_block_does_not_count(self):
        readme = "```\n" + table("values.yaml", ("upstream", "Example.")) + "```\n"
        self.assertEqual(self.found(self.wrapper(self.VALUES, readme), "unexplained-value"), [("values.yaml", 1)])

    def test_values_next_to_a_chart_of_the_same_name_use_their_own_table(self):
        files = {
            "charts/game/Chart.yaml": "apiVersion: v2\nname: game\nversion: 0.1.0\n",
            "charts/game/templates/pod.yaml": "image: {{ .Values.image }}\n",
            "games/game/values.yaml": "image: example/game\n",
            "README.md": table("games/game/values.yaml", ("image", "The server image.")),
        }
        findings, _ = check.check(self.repository(files))
        self.assertEqual(findings, [])

    def test_library_chart_needs_no_table(self):
        files = {
            "Chart.yaml": "apiVersion: v2\nname: library\ntype: library\nversion: 0.1.0\n",
            "values.yaml": "unused: true\n",
            "README.md": "",
        }
        findings, _ = check.check(self.repository(files))
        self.assertEqual(findings, [])


class Manifests(RepositoryTest):
    APPLICATION = (
        "apiVersion: argoproj.io/v1alpha1\n"
        "kind: Application\n"
        "spec:\n"
        "  source:\n"
        "    path: chart\n"
        "    helm:\n"
        "      releaseName: app\n"
        "{extra}"
    )

    def test_application_with_helm_values_is_reported(self):
        for line, extra in enumerate(("values: \"a: b\"", "valuesObject:\n        a: b", "parameters:\n        - name: a"), 1):
            with self.subTest(extra=extra):
                files = {"apps/app.yaml": self.APPLICATION.format(extra=f"      {extra}\n")}
                self.assertEqual(self.found(files, "inline-app-values"), [("apps/app.yaml", 8)])

    def test_application_set_with_helm_values_is_reported(self):
        text = (
            "kind: ApplicationSet\n"
            "spec:\n"
            "  template:\n"
            "    spec:\n"
            "      source:\n"
            "        helm:\n"
            "          valuesObject:\n"
            "            a: b\n"
        )
        self.assertEqual(self.found({"apps/set.yaml": text}, "inline-app-values"), [("apps/set.yaml", 7)])

    def test_application_that_points_at_value_files_is_accepted(self):
        files = {"apps/app.yaml": self.APPLICATION.format(extra="      valueFiles:\n        - values.yaml\n")}
        self.assertEqual(self.found(files, "inline-app-values"), [])

    def test_secret_manifest_is_reported(self):
        files = {"apps/secret.yaml": "apiVersion: v1\nkind: ConfigMap\n---\napiVersion: v1\nkind: Secret\n"}
        self.assertEqual(self.found(files, "secret-manifest"), [("apps/secret.yaml", 4)])

    def test_secret_in_a_template_is_reported(self):
        template = "apiVersion: v1\nkind: Secret\nmetadata:\n  name: {{ .Release.Name }}\n"
        files = {"Chart.yaml": "apiVersion: v2\nname: own\nversion: 0.1.0\n", "templates/secret.yaml": template}
        self.assertEqual(self.found(files, "secret-manifest"), [("templates/secret.yaml", 2)])

    def test_reference_to_a_secret_is_accepted(self):
        template = "env:\n  - name: TOKEN\n    valueFrom:\n      secretKeyRef:\n        name: app-secrets\n        key: token\n"
        files = {"Chart.yaml": "apiVersion: v2\nname: own\nversion: 0.1.0\n", "templates/pod.yaml": template}
        self.assertEqual(self.found(files, "secret-manifest"), [])


class ResourceLimits(RepositoryTest):
    CHART = "apiVersion: v2\nname: own\nversion: 0.1.0\n"
    VALUES = "upstream:\n  resources:\n    requests:\n      memory: 64Mi\n    limits:\n      memory: 128Mi\n"

    def limits(self, values, *rows):
        return self.found(self.wrapper(values, table("values.yaml", *rows)), "resource-limits")

    def test_memory_limit_with_its_own_row_is_accepted(self):
        rows = (
            ("upstream.resources.requests", "Reserves what it needs at least."),
            ("upstream.resources.limits.memory", "The runtime sizes its heap from the limit."),
        )
        findings, _ = check.check(self.repository(self.wrapper(self.VALUES, table("values.yaml", *rows))))
        self.assertEqual(findings, [])

    def test_memory_limit_that_only_a_broader_row_covers_is_reported_at_its_line(self):
        self.assertEqual(self.limits(self.VALUES, ("upstream.resources", "Sized for the node.")), [("values.yaml", 6)])
        self.assertEqual(self.limits(self.VALUES, ("upstream.resources.limits", "Capped.")), [("values.yaml", 6)])

    def test_memory_limit_whose_row_starts_with_a_question_mark_is_reported(self):
        rows = (("upstream.resources.requests", "Needed."), ("upstream.resources.limits.memory", "? A cap."))
        self.assertEqual(self.limits(self.VALUES, *rows), [("values.yaml", 6)])

    def test_memory_limit_without_any_table_is_reported(self):
        self.assertEqual(self.found(self.wrapper(self.VALUES), "resource-limits"), [("values.yaml", 6)])

    def test_cpu_limit_is_reported_even_with_its_own_row(self):
        values = "upstream:\n  webhook:\n    resources:\n      limits:\n        cpu: 100m\n"
        rows = (("upstream.webhook.resources.limits.cpu", "Keeps it from hogging the node."),)
        self.assertEqual(self.limits(values, *rows), [("values.yaml", 5)])

    def test_requests_alone_are_accepted(self):
        values = "upstream:\n  resources:\n    requests:\n      cpu: 10m\n      memory: 32Mi\n"
        self.assertEqual(self.limits(values, ("upstream.resources", "Reserves what it needs at least.")), [])

    def test_storage_request_and_rbac_resources_are_not_limits(self):
        values = (
            "upstream:\n"
            "  storage:\n"
            "    resources:\n"
            "      requests:\n"
            "        storage: 5Gi\n"
            "  rules:\n"
            "    - resources: [pods, limits]\n"
            "      verbs: [get]\n"
        )
        self.assertEqual(self.limits(values), [])

    def test_limit_inside_a_list_cannot_have_a_row_and_is_reported(self):
        values = "upstream:\n  sidecars:\n    - name: proxy\n      resources:\n        limits:\n          memory: 64Mi\n"
        self.assertEqual(self.limits(values, ("upstream.sidecars", "One proxy.")), [("values.yaml", 6)])

    def test_limit_written_in_a_template_is_reported(self):
        template = (
            "containers:\n"
            "  - name: web\n"
            "    image: {{ .Values.image }}\n"
            "    resources:\n"
            "      requests:\n"
            "        memory: 16Mi\n"
            "      limits:\n"
            "        memory: 64Mi\n"
            "    ports:\n"
            "      - containerPort: 8080\n"
        )
        files = {"Chart.yaml": self.CHART, "templates/deployment.yaml": template}
        self.assertEqual(self.found(files, "resource-limits"), [("templates/deployment.yaml", 7)])

    def test_template_that_takes_its_resources_from_the_values_is_accepted(self):
        template = (
            "containers:\n"
            "  - name: web\n"
            "    resources:\n"
            "      {{- toYaml .Values.resources | nindent 6 }}\n"
            "    limits: unrelated\n"
        )
        files = {"Chart.yaml": self.CHART, "templates/deployment.yaml": template}
        self.assertEqual(self.found(files, "resource-limits"), [])

    def test_limit_in_a_plain_manifest_is_reported(self):
        manifest = (
            "kind: Deployment\n"
            "spec:\n"
            "  template:\n"
            "    spec:\n"
            "      containers:\n"
            "        - name: web\n"
            "          resources:\n"
            "            limits:\n"
            "              memory: 64Mi\n"
        )
        self.assertEqual(self.found({"apps/web.yaml": manifest}, "resource-limits"), [("apps/web.yaml", 8)])


class AgentsCopy(RepositoryTest):
    RULES_TEXT = "# Rules\n\n- one\n- two\n"

    def compared(self, files):
        canonical = self.repository({"AGENTS.md": self.RULES_TEXT}) / "AGENTS.md"
        findings, _ = check.check(self.repository(files), canonical_agents=canonical)
        return [(finding.path, finding.line) for finding in findings if finding.rule == "agents-file"]

    def test_identical_copy_is_accepted(self):
        self.assertEqual(self.compared({"AGENTS.md": self.RULES_TEXT}), [])

    def test_changed_copy_is_reported_at_the_first_line_that_differs(self):
        self.assertEqual(self.compared({"AGENTS.md": "# Rules\n\n- one\n- three\n"}), [("AGENTS.md", 4)])

    def test_longer_copy_is_reported_at_the_first_extra_line(self):
        self.assertEqual(self.compared({"AGENTS.md": self.RULES_TEXT + "- mine\n"}), [("AGENTS.md", 5)])

    def test_missing_copy_is_reported(self):
        self.assertEqual(self.compared({"README.md": ""}), [("AGENTS.md", 1)])

    def test_the_repository_that_holds_the_checker_is_not_compared_with_itself(self):
        root = self.repository({"AGENTS.md": self.RULES_TEXT})
        findings, notes = check.check(root, canonical_agents=root / "AGENTS.md")
        self.assertEqual((findings, notes), ([], []))

    def test_missing_original_blocks_the_check_even_in_the_shared_repository(self):
        root = self.repository({"AGENTS.md": self.RULES_TEXT})
        findings, notes = check.check(root, canonical_agents=root / "elsewhere" / "AGENTS.md")
        self.assertEqual([finding.rule for finding in findings], ["agents-file"])
        self.assertEqual(notes, [])
        empty = self.repository({"README.md": ""})
        findings, _ = check.check(empty, canonical_agents=empty / "AGENTS.md")
        self.assertEqual([finding.rule for finding in findings], ["agents-file"])


class CommandLine(RepositoryTest):
    def run_check(self, root, environment=None):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            with mock.patch.dict(os.environ, environment or {}, clear=False):
                status = check.main([str(root)])
        return status, output.getvalue()

    def clean(self):
        agents = (Path(check.__file__).resolve().parent.parent / "AGENTS.md").read_text(encoding="utf-8")
        return {"apps/app.yaml": "kind: Application\n", "AGENTS.md": agents}

    def test_clean_repository_exits_zero(self):
        status, output = self.run_check(self.repository(self.clean()))
        self.assertEqual(status, 0)
        self.assertIn("no findings", output)

    def test_the_command_compares_agents_md_with_the_copy_next_to_the_checker(self):
        files = self.clean()
        files["AGENTS.md"] += "- my own rule\n"
        status, output = self.run_check(self.repository(files), {"GITHUB_ACTIONS": ""})
        self.assertEqual(status, 1)
        self.assertIn("[agents-file]", output)

    def test_finding_exits_one_and_prints_file_line_column_and_rule(self):
        root = self.repository({**self.clean(), "apps/app.yaml": "kind: Application\nlabels: {a: b}\n"})
        status, output = self.run_check(root, {"GITHUB_ACTIONS": ""})
        self.assertEqual(status, 1)
        self.assertIn("apps/app.yaml:2:9: [flow-mapping]", output)
        self.assertNotIn("::error", output)

    def test_github_actions_gets_an_annotation_on_the_line(self):
        root = self.repository({**self.clean(), "apps/app.yaml": "kind: Application\nlabels: {a: b}\n"})
        _, output = self.run_check(root, {"GITHUB_ACTIONS": "true"})
        self.assertIn("::error file=apps/app.yaml,line=2,col=9,title=flow-mapping::", output)


class AgentsFile(unittest.TestCase):
    def test_agents_md_lists_every_rule_with_the_wording_of_the_checker(self):
        agents = (Path(__file__).resolve().parent.parent / "AGENTS.md").read_text(encoding="utf-8")
        listed = re.findall(r"(?m)^- `([a-z-]+)`: (.+)$", agents)
        self.assertEqual(listed, list(check.RULES.items()))


if __name__ == "__main__":
    unittest.main()
