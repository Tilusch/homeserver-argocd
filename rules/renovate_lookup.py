"""Check Renovate's JSON report even when a skipped lookup exits successfully."""
import json
import os
import sys
import tomllib
from itertools import chain
from pathlib import Path


def failures(packages, tools=None):
    expected = set()
    if tools is not None:
        expected.add(("rules/action.yml", "jdx/mise"))
        expected.update(("rules/mise.toml", name) for name in tools)
    resolved = 0
    for file in chain.from_iterable(packages.values()):
        path = file["packageFile"]
        for dep in file["deps"]:
            name = dep["depName"]
            required = (path, name) in expected
            expected.discard((path, name))
            reason = dep.get("skipReason")
            warnings = [w["message"] for w in dep.get("warnings", [])]
            if dep.get("lookupFailed") or reason in ("internal-error", "github-token-required") or warnings:
                yield f"{path}: {name}: {', '.join(warnings) or reason or 'lookup failed'}"
            elif required and (reason or not dep.get("currentVersion")):
                yield f"{path}: {name}: {reason or 'unresolved version'}"
            elif required and name == "jdx/mise" and not dep.get("currentDigest"):
                yield f"{path}: missing jdx/mise digest"
            elif not reason and (dep.get("currentVersion") or dep.get("currentDigest")):
                resolved += 1
    for path, name in sorted(expected):
        yield f"{path}: Renovate did not resolve {name}"
    if not resolved:
        yield "Renovate did not resolve any dependencies"


if __name__ == "__main__":
    report = None
    for line in sys.stdin:
        record = json.loads(line)
        if "report" in record:
            report = record["report"]
        else:
            print("Renovate:", record["msg"])
    if not report:
        sys.exit("Renovate returned no lookup report")
    repository = os.environ["GITHUB_REPOSITORY"]
    tools = None
    if repository == "Tilusch/homeserver-argocd":
        tools = tomllib.loads(Path("rules/mise.toml").read_text())["tools"]
    errors = list(failures(report["repositories"]["local"]["packageFiles"], tools))
    if errors:
        sys.exit("\n".join(errors))
    print(f"Renovate lookup passed for {repository}.")
    if tools is not None:
        print(f"Resolved the mise installer and all {len(tools)} tools.")
