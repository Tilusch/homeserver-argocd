#!/usr/bin/env python3
import argparse
import difflib
import json
import os
import re
import sys
from dataclasses import dataclass, field

import yaml

import rendered

DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)
MAX_DIFF_LINES = 80
MAX_OBJECTS = 40
NOT_AS_DECLARED = 3
VERSION = re.compile(
    r"sha256:[0-9a-f]{64}"
    r"|\b[0-9a-f]{40,64}\b"
    r"|\bsha-[0-9a-f]{7,40}\b"
    r"|v?\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.-]+)?"
)
DECLARATION = re.compile(r"(?im)^[\s>*_`-]*rendered diff[\s*_`]*:[\s*_`]*(.+?)[\s*_`.]*$")
FORMS = (
    '"Rendered diff: none", "Rendered diff: versions" or "Rendered diff: Deployment web, ConfigMap settings"'
)


@dataclass
class Diff:
    total: int = 0
    added: list = field(default_factory=list)
    removed: list = field(default_factory=list)
    changed: dict = field(default_factory=dict)
    beyond_versions: dict = field(default_factory=dict)

    @property
    def differing(self):
        return sorted(set(self.added) | set(self.removed) | set(self.changed))

    @property
    def verdict(self):
        if not self.differing:
            return f"no difference in {self.total} rendered objects"
        return f"{len(self.changed)} changed, {len(self.added)} added, {len(self.removed)} removed, of {self.total} rendered objects"


def objects(text):
    found = {}
    for document in rendered.documents(text):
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


def mask(text):
    return VERSION.sub("<version>", text)


def only_a_version(base, head, path):
    if len(path) >= 2 and path[-2] == "annotations" and str(path[-1]).startswith("checksum/"):
        return True
    return isinstance(base, str) and isinstance(head, str) and mask(base) == mask(head)


def beyond_versions(base, head, path=()):
    if isinstance(base, dict) and isinstance(head, dict):
        for key in sorted(set(base) | set(head), key=str):
            if key not in base or key not in head:
                yield path + (key,)
            else:
                yield from beyond_versions(base[key], head[key], path + (key,))
    elif isinstance(base, list) and isinstance(head, list):
        if len(base) != len(head):
            yield path
        else:
            for index, (old, new) in enumerate(zip(base, head)):
                yield from beyond_versions(old, new, path + (index,))
    elif base != head and not only_a_version(base, head, path):
        yield path


def compare(base_text, head_text):
    base, head = objects(base_text), objects(head_text)
    diff = Diff(total=len(head), added=sorted(set(head) - set(base)), removed=sorted(set(base) - set(head)))
    for key in sorted(set(base) & set(head)):
        if base[key] != head[key]:
            lines = difflib.unified_diff(dump(base[key]), dump(head[key]), "base", "pull request", lineterm="", n=2)
            diff.changed[key] = list(lines)[2:]
            paths = [".".join(map(str, path)) for path in beyond_versions(base[key], head[key])]
            if paths:
                diff.beyond_versions[key] = paths
    return diff


def markdown(diff):
    if not diff.differing:
        return f"### Rendered manifests\n\nThe pull request renders the same {diff.total} objects as its base. Comments and the order of keys are not compared.\n"
    lines = ["### Rendered manifests", "", f"Compared with its base, the pull request has {diff.verdict}.", ""]
    for title, names in (("Added", diff.added), ("Removed", diff.removed)):
        if names:
            lines += [f"**{title}**", ""] + [f"- `{name}`" for name in names[:MAX_OBJECTS]]
            if len(names) > MAX_OBJECTS:
                lines.append(f"- and {len(names) - MAX_OBJECTS} more")
            lines.append("")
    for name, changes in list(diff.changed.items())[:MAX_OBJECTS]:
        kind = "more than versions" if name in diff.beyond_versions else "versions only"
        lines += [f"**Changed ({kind}): `{name}`**", "", "```diff"] + changes[:MAX_DIFF_LINES]
        if len(changes) > MAX_DIFF_LINES:
            lines.append(f"... {len(changes) - MAX_DIFF_LINES} more lines")
        lines += ["```", ""]
    if len(diff.changed) > MAX_OBJECTS:
        lines.append(f"and {len(diff.changed) - MAX_OBJECTS} more changed objects")
    return "\n".join(lines) + "\n"


def report(base_text, head_text):
    diff = compare(base_text, head_text)
    return diff.verdict, markdown(diff)


def declaration(description):
    match = DECLARATION.search(description or "")
    return match.group(1).strip() if match else None


def identity(key):
    kind, _, rest = key.partition(" ")
    namespace, _, name = rest.partition("/")
    return kind, namespace, re.sub(r" \(\d+\)$", "", name)


def declared_objects(declared):
    for item in declared.split(","):
        words = item.replace("`", " ").split()
        if len(words) >= 2:
            namespace, _, name = words[-1].rpartition("/")
            yield words[0], namespace or None, name


def matches(wanted, key):
    kind, namespace, name = identity(key)
    return wanted[0] == kind and wanted[2] == name and wanted[1] in (None, namespace)


def judge(declared, diff):
    if declared is None:
        return False, f"the pull request does not say what the rendered diff should be. Add one line to its description: {FORMS}. This time the diff is: {diff.verdict}."
    word = declared.lower()
    if word == "none":
        if diff.differing:
            return False, f"declared none, but {diff.verdict}: {', '.join(diff.differing[:8])}. Either the change does more than intended, or the line in the description has to name these objects."
        return True, f"as declared (none): {diff.verdict}"
    if word in ("versions", "version"):
        if diff.added or diff.removed:
            return False, f"declared versions, but objects are added or removed: {', '.join((diff.added + diff.removed)[:8])}. Look at the diff in the summary, then name the objects in the description if this is wanted."
        if diff.beyond_versions:
            name, paths = next(iter(diff.beyond_versions.items()))
            return False, f"declared versions, but {len(diff.beyond_versions)} object(s) change more than version numbers, image tags and checksums. First one: {name} at {', '.join(paths[:4])}. Look at the diff in the summary, then name the objects in the description if this is wanted."
        return True, f"as declared (versions): {diff.verdict}"
    wanted = list(declared_objects(declared))
    if not wanted:
        return False, f'the line "Rendered diff: {declared}" is none of the known forms: {FORMS}.'
    unexpected = [key for key in diff.differing if not any(matches(item, key) for item in wanted)]
    unchanged = [f"{kind} {name}" for kind, namespace, name in wanted if not any(matches((kind, namespace, name), key) for key in diff.differing)]
    if unexpected or unchanged:
        parts = []
        if unexpected:
            parts.append(f"not declared but different: {', '.join(unexpected[:8])}")
        if unchanged:
            parts.append(f"declared but the same as before: {', '.join(unchanged[:8])}")
        return False, f"the rendered diff is not the declared one. {'; '.join(parts)}. A declared object that did not change often means a mistyped key."
    return True, f"as declared ({declared}): {diff.verdict}"


def pull_request_description():
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as source:
        pull_request = (json.load(source) or {}).get("pull_request")
    return None if pull_request is None else (pull_request.get("body") or "")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Compares two files of rendered manifests object by object. On a pull request it also checks the result against the line 'Rendered diff: ...' of the description."
    )
    parser.add_argument("base", help="manifests rendered from the base of the pull request")
    parser.add_argument("head", help="manifests rendered from the pull request")
    arguments = parser.parse_args(argv)
    with open(arguments.base, encoding="utf-8") as base, open(arguments.head, encoding="utf-8") as head:
        diff = compare(base.read(), head.read())
    description = pull_request_description()
    as_declared, message = (True, diff.verdict) if description is None else judge(declaration(description), diff)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as target:
            target.write(markdown(diff))
            if description is not None:
                target.write(f"\n{'As declared' if as_declared else 'Not as declared'}: {message}\n")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        level = "notice" if as_declared else "error"
        print(f"::{level} title=Rendered manifests::{escaped}")
    else:
        print(markdown(diff) if not summary else message)
    return 0 if as_declared else NOT_AS_DECLARED


if __name__ == "__main__":
    sys.exit(main())
