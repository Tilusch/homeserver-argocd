"""Check Renovate's JSON report even when a skipped lookup exits successfully."""
import json
import sys
import tomllib
from itertools import chain
from pathlib import Path


def failures(packages, tools):
    expected = {("rules/mise.toml", name) for name in tools}
    expected.add(("rules/action.yml", "jdx/mise"))
    for file in chain.from_iterable(packages.values()):
        path = file["packageFile"]
        for dep in file["deps"]:
            name = dep["depName"]
            required = (path, name) in expected
            expected.discard((path, name))
            reason = dep.get("skipReason")
            warnings = [w["message"] for w in dep.get("warnings", [])]
            if dep.get("lookupFailed") or reason == "internal-error" or warnings:
                yield f"{path}: {name}: {', '.join(warnings) or reason or 'lookup failed'}"
            elif required and (reason or not dep.get("currentVersion")):
                yield f"{path}: {name}: {reason or 'unresolved version'}"
            elif required and name == "jdx/mise" and not dep.get("currentDigest"):
                yield f"{path}: missing jdx/mise digest"
    for path, name in sorted(expected):
        yield f"{path}: Renovate did not resolve {name}"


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
    tools = tomllib.loads(Path("rules/mise.toml").read_text())["tools"]
    errors = list(failures(report["repositories"]["local"]["packageFiles"], tools))
    if errors:
        sys.exit("\n".join(errors))
    print(f"Renovate resolved the mise installer and all {len(tools)} tools without lookup errors.")
