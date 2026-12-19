#!/usr/bin/env python3
import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from urllib.parse import quote

from jsonpatch import JsonPatch
from jsonpointer import JsonPointer

import rendered

MAX_DIFF_LINES = 80
MAX_OBJECTS = 40
NOT_AS_DECLARED = 3
PASSED = "passed"
FAILED = "failed"
UNCHECKED = "unchecked"
HELD = "held to versions, because the description declares nothing and the pull request comes from a bot or a renovate/ branch"
VERSION = r"v?[0-9]+(?:\.[0-9]+)+(?:[-+_][0-9A-Za-z._-]+)?"
IMAGE = re.compile(rf"([^@\s]+?)(?::(?:{VERSION}|sha-[0-9a-f]{{7,40}})|@sha256:[0-9a-f]{{64}})")
CHART = re.compile(rf"(.+?)-({VERSION})")
TEMPLATES = ((), ("spec", "template"), ("spec", "jobTemplate", "spec", "template"))
DECLARATION = re.compile(r"(?im)^[ \t>*_`-]*rendered diff[ \t*_`]*:[ \t*_`]*(.*?)[ \t*`\r]*$")
FORMS = (
    '"Rendered diff: none", "Rendered diff: versions" or "Rendered diff: Deployment web /spec/replicas, ConfigMap settings"'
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


def only_a_version(base, head, path):
    if not isinstance(base, str) or not isinstance(head, str):
        return False
    if len(path) >= 3 and path[:-3] in TEMPLATES:
        if path[-3:-1] == ("metadata", "annotations") and str(path[-1]).startswith("checksum/"):
            return all(re.fullmatch(r"[0-9a-fA-F]+", value) for value in (base, head))
        if path[-3:-1] == ("metadata", "labels"):
            if path[-1] == "app.kubernetes.io/version":
                return all(re.fullmatch(VERSION, value) for value in (base, head))
            if path[-1] == "helm.sh/chart":
                old, new = CHART.fullmatch(base), CHART.fullmatch(head)
                return bool(old and new and old[1] == new[1])
    if (len(path) >= 4 and path[:-4] in TEMPLATES and path[-4] == "spec"
            and path[-3] in ("containers", "initContainers") and path[-2].isdecimal() and path[-1] == "image"):
        old, new = IMAGE.fullmatch(base), IMAGE.fullmatch(head)
        return bool(old and new and old[1] == new[1])
    return False


def changes(base, head):
    # Disable moves so both the removed and added paths must be reviewed.
    patch = JsonPatch.from_diff(base, head, optimization=False)
    for op in sorted(patch.patch, key=lambda op: op["path"]):
        pointer = JsonPointer(op["path"])
        path = tuple(pointer.parts)
        version = op["op"] == "replace" and only_a_version(pointer.resolve(base, None), op["value"], path)
        if version and path[-1] == "image":
            version = isinstance(JsonPointer.from_parts(path[:-2]).resolve(base, None), list)
        yield quote(pointer.path), version


def compare(base_text, head_text):
    base, head = objects(base_text), objects(head_text)
    diff = Diff(total=len(head), added=sorted(set(head) - set(base)), removed=sorted(set(base) - set(head)))
    for key in sorted(set(base) & set(head)):
        for field_name, version in changes(base[key], head[key]):
            diff.changed.setdefault(key, []).append(field_name)
            if not version:
                diff.beyond_versions.setdefault(key, []).append(field_name)
    return diff


def fit_comment(text, limit=60000):
    if len(text) <= limit:
        return text
    kept = text[:limit].rpartition("\n")[0] or text[:limit]
    fence = "\n```" if kept.count("```") % 2 else ""
    return f"{kept}{fence}\n\nCut off here. The summary of the workflow run has the rest.\n"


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
        lines += [f"**Changed ({kind}): `{name}`**", "", "```text"] + changes[:MAX_DIFF_LINES]
        if len(changes) > MAX_DIFF_LINES:
            lines.append(f"... {len(changes) - MAX_DIFF_LINES} more fields")
        lines += ["```", ""]
    if len(diff.changed) > MAX_OBJECTS:
        lines.append(f"and {len(diff.changed) - MAX_OBJECTS} more changed objects")
    return "\n".join(lines) + "\n"


def report(base_text, head_text):
    diff = compare(base_text, head_text)
    return diff.verdict, markdown(diff)


def declaration(description):
    matches = DECLARATION.findall(description or "")
    if len(matches) > 1:
        raise ValueError("Keep exactly one Rendered diff declaration in the pull request description.")
    if not matches:
        return None
    value = matches[0].strip()
    return value if re.search(r"\s/", value) else value.rstrip("._")


def identity(key):
    kind, _, rest = key.partition(" ")
    namespace, _, name = rest.partition("/")
    return kind, namespace, re.sub(r" \(\d+\)$", "", name)


def declared_objects(declared):
    for item in declared.split(","):
        words = item.replace("`", " ").split()
        if len(words) >= 2 and all(path.startswith("/") for path in words[2:]):
            namespace, _, name = words[1].rpartition("/")
            yield (words[0], namespace or None, name), sorted(words[2:])


def matches(wanted, key):
    kind, namespace, name = identity(key)
    return wanted[0] == kind and wanted[2] == name and wanted[1] in (None, namespace)


def beyond(diff):
    if diff.added or diff.removed:
        return f"objects are added or removed: {', '.join((diff.added + diff.removed)[:8])}"
    if diff.beyond_versions:
        name, paths = next(iter(diff.beyond_versions.items()))
        return f"{len(diff.beyond_versions)} object(s) change more than version numbers, image tags and checksums. First one: {name} at {', '.join(paths[:4])}"
    return None


def judge(declared, diff):
    word = declared.lower()
    if word == "none":
        if diff.differing:
            return False, f"declared none, but {diff.verdict}: {', '.join(diff.differing[:8])}. Either the change does more than intended, or the line in the description has to name these objects."
        return True, f"as declared (none): {diff.verdict}"
    if word in ("versions", "version"):
        more = beyond(diff)
        if more:
            return False, f"declared versions, but {more}. Look at the diff, then name the objects in the description if this is wanted."
        return True, f"as declared (versions): {diff.verdict}"
    wanted = list(declared_objects(declared))
    if len(wanted) != len(declared.split(",")):
        return False, f"Unrecognized Rendered diff declaration. Use {FORMS}."
    expected = {}
    unchanged = []
    for item, fields in wanted:
        keys = [key for key in diff.differing if matches(item, key)]
        if not keys:
            unchanged.append(f"{quote(item[0])} {quote(item[2])}")
        elif len(keys) != 1 or keys[0] in expected:
            return False, "Ambiguous or duplicate object. Include the namespace and list each object once."
        else:
            expected[keys[0]] = fields
    unexpected = [key for key in diff.differing if key not in expected]
    if unexpected or unchanged:
        parts = []
        if unexpected:
            parts.append(f"not declared but different: {', '.join(unexpected[:8])}")
        if unchanged:
            parts.append(f"declared but the same as before: {', '.join(unchanged[:8])}")
        return False, f"the rendered diff is not the declared one. {'; '.join(parts)}. A declared object that did not change often means a mistyped key."
    for key, fields in expected.items():
        actual = diff.changed.get(key, [])
        if fields != actual:
            if not actual:
                return False, f"{key} was added or removed. Declare just its kind and name."
            return False, (f"Declared fields differ for {key}. Review the actual JSON pointers and fix any unintended change. "
                           f"Changed paths (up to 8 shown): {' '.join(actual[:8])}")
    return True, f"as declared ({declared}): {diff.verdict}"


def pull_request():
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as source:
        return (json.load(source) or {}).get("pull_request")


def unattended(request):
    author = (request.get("user") or {}).get("type")
    branch = (request.get("head") or {}).get("ref") or ""
    return author == "Bot" or branch.startswith("renovate/")


def outcome(request, diff):
    if request is None:
        return UNCHECKED, diff.verdict
    try:
        declared = declaration(request.get("body"))
    except ValueError as error:
        return FAILED, str(error)
    if declared is not None:
        if unattended(request) and declared.lower() not in ("none", "versions", "version"):
            return FAILED, "A bot or renovate/ branch may only declare none or versions. Review other changes in a separate PR."
        as_declared, message = judge(declared, diff)
        return (PASSED if as_declared else FAILED), message
    if not unattended(request):
        return FAILED, f"Missing Rendered diff declaration. Add one line to the pull request description using {FORMS}."
    more = beyond(diff)
    if more:
        return FAILED, f"{HELD}, but {more}. Review other changes in a separate PR."
    return PASSED, f"{HELD}: {diff.verdict}"


def verdict_line(state, message):
    if state == PASSED:
        return f"**Checked:** {message}"
    if state == FAILED:
        return f"**Check failed:** {message}"
    return ""


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Compares two files of rendered manifests object by object. On a pull request it also checks the result against the required Rendered diff declaration."
    )
    parser.add_argument("base", help="manifests rendered from the base of the pull request")
    parser.add_argument("head", help="manifests rendered from the pull request")
    parser.add_argument("--comment", help="file that receives the text for the comment on the pull request")
    arguments = parser.parse_args(argv)
    with open(arguments.base, encoding="utf-8") as base, open(arguments.head, encoding="utf-8") as head:
        diff = compare(base.read(), head.read())
    request = pull_request()
    if request is None and os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        parser.error("Missing pull request metadata. Cannot verify the expected changes.")
    if request is None and not os.environ.get("GITHUB_EVENT_NAME") and "EXPECTED_DIFF" in os.environ:
        request = {"body": "Rendered diff: " + os.environ["EXPECTED_DIFF"]}
    state, message = outcome(request, diff)
    line = verdict_line(state, message)
    text = markdown(diff) + (f"\n{line}\n" if line else "")
    sha = ((request or {}).get("head") or {}).get("sha")
    if sha:
        text += f"\nCompared for commit `{sha[:12]}`.\n"
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as target:
            target.write(text)
    if arguments.comment:
        with open(arguments.comment, "w", encoding="utf-8") as target:
            target.write(fit_comment(text))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        level = "error" if state == FAILED else "notice"
        print(f"::{level} title=Rendered manifests::{escaped}")
    else:
        print(text if not summary else message)
    return NOT_AS_DECLARED if state == FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
