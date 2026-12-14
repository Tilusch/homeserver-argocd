#!/usr/bin/env python3
import argparse
import difflib
import os
import sys

import yaml

LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)
MAX_DIFF_LINES = 80
MAX_OBJECTS = 40


def objects(text):
    found = {}
    for document in yaml.load_all(text, Loader=LOADER):
        if not isinstance(document, dict):
            continue
        metadata = document.get("metadata") or {}
        name = f"{document.get('kind', '?')} {metadata.get('namespace') or '-'}/{metadata.get('name', '?')}"
        key = name
        copy = 2
        while key in found:
            key = f"{name} ({copy})"
            copy += 1
        found[key] = document
    return found


def dump(document):
    return yaml.dump(document, Dumper=DUMPER, sort_keys=True, default_flow_style=False).splitlines()


def compare(base, head):
    added = sorted(set(head) - set(base))
    removed = sorted(set(base) - set(head))
    changed = {}
    for key in sorted(set(base) & set(head)):
        if base[key] != head[key]:
            changed[key] = list(difflib.unified_diff(dump(base[key]), dump(head[key]), "base", "pull request", lineterm="", n=2))[2:]
    return added, removed, changed


def report(base_text, head_text):
    base, head = objects(base_text), objects(head_text)
    added, removed, changed = compare(base, head)
    if not (added or removed or changed):
        verdict = f"no difference in {len(head)} rendered objects"
        return verdict, f"### Rendered manifests\n\nThe pull request renders the same {len(head)} objects as its base. Comments and the order of keys are not compared.\n"
    verdict = f"{len(changed)} changed, {len(added)} added, {len(removed)} removed, of {len(head)} rendered objects"
    lines = ["### Rendered manifests", "", f"Compared with its base, the pull request has {verdict}.", ""]
    for title, names in (("Added", added), ("Removed", removed)):
        if names:
            lines += [f"**{title}**", ""] + [f"- `{name}`" for name in names[:MAX_OBJECTS]]
            if len(names) > MAX_OBJECTS:
                lines.append(f"- and {len(names) - MAX_OBJECTS} more")
            lines.append("")
    for name, diff in list(changed.items())[:MAX_OBJECTS]:
        lines += [f"**Changed: `{name}`**", "", "```diff"] + diff[:MAX_DIFF_LINES]
        if len(diff) > MAX_DIFF_LINES:
            lines.append(f"... {len(diff) - MAX_DIFF_LINES} more lines")
        lines += ["```", ""]
    if len(changed) > MAX_OBJECTS:
        lines.append(f"and {len(changed) - MAX_OBJECTS} more changed objects")
    return verdict, "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Compares two files of rendered manifests object by object and writes what differs as Markdown."
    )
    parser.add_argument("base", help="manifests rendered from the base of the pull request")
    parser.add_argument("head", help="manifests rendered from the pull request")
    arguments = parser.parse_args(argv)
    with open(arguments.base, encoding="utf-8") as base, open(arguments.head, encoding="utf-8") as head:
        verdict, markdown = report(base.read(), head.read())
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as target:
            target.write(markdown)
        print(f"::notice title=Rendered manifests::{verdict}")
    else:
        print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
