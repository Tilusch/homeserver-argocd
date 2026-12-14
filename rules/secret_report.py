#!/usr/bin/env python3
import json
import os
import sys


def lines(report):
    for finding in report:
        file = finding.get("File") or "?"
        line = finding.get("StartLine") or 1
        rule = finding.get("RuleID") or "secret"
        commit = (finding.get("Commit") or "")[:7] or "the working tree"
        fingerprint = finding.get("Fingerprint") or ""
        message = (
            f"possible secret ({rule}), committed in {commit}. If it is real, replace it now: it stays in the Git history. "
            f"If it is not a secret, add this line to .gitleaksignore: {fingerprint}"
        )
        yield file, line, message


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    with open(arguments[0], encoding="utf-8") as source:
        report = json.load(source) or []
    on_github = os.environ.get("GITHUB_ACTIONS") == "true"
    for file, line, message in lines(report):
        print(f"{file}:{line}: [secret] {message}")
        if on_github:
            escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error file={file},line={line},title=secret::{escaped}")
    if report:
        print(f"{len(report)} possible secret(s) in the Git history.", file=sys.stderr)
        return 1
    commits = arguments[1] if len(arguments) > 1 else "all"
    verdict = f"no findings in {commits} commits"
    if on_github:
        print(f"::notice title=Secret scan::{verdict}")
    else:
        print(f"secrets: {verdict}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
