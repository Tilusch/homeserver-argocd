import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pr_comment

GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$GH_LOG"
case "$*" in
  *--paginate*) cat "$GH_COMMENTS" ;;
  *) cat > "$GH_SENT" ;;
esac
exit "${GH_STATUS:-0}"
"""


class Text(unittest.TestCase):
    def test_short_text_is_kept(self):
        self.assertEqual(pr_comment.fit("### Rendered manifests\n"), "### Rendered manifests\n")

    def test_body_starts_with_the_marker(self):
        self.assertTrue(pr_comment.body("text").startswith(pr_comment.MARKER + "\n"))

    def test_long_text_is_cut_at_a_line_and_says_so(self):
        cut = pr_comment.fit("line\n" * 100, limit=52)
        self.assertTrue(cut.startswith("line\nline\n"))
        self.assertNotIn("lin\n", cut)
        self.assertIn("Cut off here", cut)

    def test_cut_inside_a_code_block_closes_the_block(self):
        cut = pr_comment.fit("```diff\n" + "+ line\n" * 100, limit=60)
        self.assertEqual(cut.count("```"), 2)
        self.assertLess(cut.index("```", 3), cut.index("Cut off here"))

    def test_cut_after_a_code_block_adds_no_fence(self):
        cut = pr_comment.fit("```diff\n+ line\n```\n" + "text\n" * 100, limit=60)
        self.assertEqual(cut.count("```"), 2)


class Comments(unittest.TestCase):
    MINE = {"id": 7, "body": pr_comment.MARKER + "\nold", "user": {"login": "github-actions[bot]"}}

    def test_pages_are_read_as_one_list_or_as_several(self):
        self.assertEqual(list(pr_comment.pages("[1, 2]")), [1, 2])
        self.assertEqual(list(pr_comment.pages("[1, 2]\n[3]\n")), [1, 2, 3])
        self.assertEqual(list(pr_comment.pages("[1][2]")), [1, 2])
        self.assertEqual(list(pr_comment.pages("")), [])

    def test_own_comment_is_the_one_of_the_workflow_with_the_marker(self):
        others = [
            {"id": 1, "body": "Looks good", "user": {"login": "Tilusch"}},
            {"id": 2, "body": pr_comment.MARKER + "\ncopied", "user": {"login": "Tilusch"}},
            {"id": 3, "body": "Coverage report", "user": {"login": "github-actions[bot]"}},
            {"id": 4, "body": None, "user": None},
        ]
        self.assertEqual(pr_comment.own(others + [self.MINE]), 7)
        self.assertIsNone(pr_comment.own(others))


class CommandLine(unittest.TestCase):
    def run_comment(self, comments, status="0", event={"pull_request": {"number": 12}}, text="### Rendered manifests\n"):
        with tempfile.TemporaryDirectory() as directory:
            tool = Path(directory, "bin", "gh")
            tool.parent.mkdir()
            tool.write_text(GH, encoding="utf-8")
            tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
            Path(directory, "comments.json").write_text(json.dumps(comments), encoding="utf-8")
            Path(directory, "event.json").write_text(json.dumps(event), encoding="utf-8")
            comment = Path(directory, "comment.md")
            if text is not None:
                comment.write_text(text, encoding="utf-8")
            environment = {
                "PATH": f"{tool.parent}{os.pathsep}{os.environ['PATH']}",
                "GH_LOG": str(Path(directory, "log")),
                "GH_COMMENTS": str(Path(directory, "comments.json")),
                "GH_SENT": str(Path(directory, "sent.json")),
                "GH_STATUS": status,
                "GITHUB_ACTIONS": "true",
                "GITHUB_REPOSITORY": "Tilusch/homeserver-dex",
                "GITHUB_EVENT_PATH": str(Path(directory, "event.json")),
            }
            output = io.StringIO()
            with contextlib.redirect_stdout(output), mock.patch.dict(os.environ, environment):
                code = pr_comment.main([str(comment)])
            log = Path(directory, "log")
            sent = Path(directory, "sent.json")
            self.calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
            self.sent = json.loads(sent.read_text(encoding="utf-8")) if sent.exists() else None
        return code, output.getvalue()

    def test_first_run_writes_a_new_comment(self):
        code, output = self.run_comment([{"id": 1, "body": "Looks good", "user": {"login": "Tilusch"}}])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[1], "api -X POST repos/Tilusch/homeserver-dex/issues/12/comments --input -")
        self.assertEqual(self.sent, {"body": pr_comment.MARKER + "\n### Rendered manifests\n"})
        self.assertIn("comment written", output)

    def test_later_run_updates_its_own_comment(self):
        code, output = self.run_comment([Comments.MINE])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[1], "api -X PATCH repos/Tilusch/homeserver-dex/issues/comments/7 --input -")
        self.assertIn("comment updated", output)

    def test_refused_comment_is_a_warning_and_not_a_failure(self):
        code, output = self.run_comment([], status="1")
        self.assertEqual(code, 0)
        self.assertIn("::warning title=Rendered manifests::the rendered diff could not be written into the pull request", output)
        self.assertIn("pull-requests: write", output)

    def test_without_a_pull_request_or_a_text_nothing_is_sent(self):
        self.assertEqual(self.run_comment([], event={"ref": "refs/heads/main"})[0], 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.run_comment([], text=None)[0], 0)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
