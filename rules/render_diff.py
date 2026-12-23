#!/usr/bin/env python3
import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from urllib.parse import quote

import yaml
from jsonpatch import JsonPatch
from jsonpointer import JsonPointer

import rendered

NOT_AS_DECLARED = 3
PASSED = "passed"
REVIEW = "review"
FAILED = "failed"
UNCHECKED = "unchecked"
HELD = "held to versions, because the description declares nothing and the pull request comes from a bot or a renovate/ branch"
VERSION = r"v?[0-9]+(?:\.[0-9]+)+(?:[-+_][0-9A-Za-z._-]+)?"
IMAGE = re.compile(rf"([^@\s]+?)(?::(?:{VERSION}|sha-[0-9a-f]{{7,40}})|@sha256:[0-9a-f]{{64}})")
CHART = re.compile(rf"(.+?)-({VERSION})")
TEMPLATES = ((), ("spec", "template"), ("spec", "jobTemplate", "spec", "template"))
REDACTED_KINDS = {"Secret", "SecretList", "List"}
IMAGE_FLAGS = {"--acme-http01-solver-image", "--prometheus-config-reloader", "--thanos-default-base-image"}
CRD_HELP = re.compile(
    r"/spec/versions/[0-9]+/schema/openAPIV3Schema(?:/properties/[^/]+|/items|/additionalProperties)*/description"
)
DECLARATION = re.compile(r"(?im)^[ \t>*_`-]*rendered diff[ \t*_`]*:[ \t*_`]*(.*?)[ \t*`\r]*$")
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
    details: dict = field(default_factory=dict)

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


def same_image(base, head):
    old, new = IMAGE.fullmatch(base), IMAGE.fullmatch(head)
    return bool(old and new and old[1] == new[1])


def allowed_update(document, pointer, base, head):
    if not isinstance(base, str) or not isinstance(head, str):
        return False
    path = tuple(pointer.parts)
    resource = document.get("apiVersion"), document.get("kind")
    if resource == ("apiextensions.k8s.io/v1", "CustomResourceDefinition") and CRD_HELP.fullmatch(pointer.path):
        return True
    if resource == ("monitoring.coreos.com/v1", "Prometheus"):
        if path == ("spec", "image"):
            return same_image(base, head)
        if path == ("spec", "version"):
            return all(re.fullmatch(VERSION, value) for value in (base, head))
    if (resource == ("apps/v1", "Deployment") and (document.get("metadata") or {}).get("name") == "vintage-story"
            and re.fullmatch(r"/spec/template/spec/containers/[0-9]+/env/[0-9]+/value", pointer.path)):
        container = JsonPointer.from_parts(path[:-3]).resolve(document)
        variable = JsonPointer.from_parts(path[:-1]).resolve(document)
        return (container.get("name") == "server" and variable.get("name") == "GAME_VERSION"
                and {"name": "GAME_BRANCH", "value": "stable"} in container["env"]
                and all(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value) for value in (base, head)))
    if len(path) >= 3 and path[:-3] in TEMPLATES:
        if path[-3:-1] == ("metadata", "annotations") and path[-1].startswith("checksum/"):
            return all(re.fullmatch(r"[0-9a-fA-F]+", value) for value in (base, head))
        if path[-3:-1] == ("metadata", "labels"):
            if path[-1] == "app.kubernetes.io/version":
                return all(re.fullmatch(VERSION, value) for value in (base, head))
            if path[-1] in ("helm.sh/chart", "chart"):
                old, new = CHART.fullmatch(base), CHART.fullmatch(head)
                return bool(old and new and old[1] == new[1])
    if (len(path) >= 4 and path[:-4] in TEMPLATES and path[-4] == "spec"
            and path[-3] in ("containers", "initContainers") and path[-2].isdecimal() and path[-1] == "image"):
        return isinstance(JsonPointer.from_parts(path[:-2]).resolve(document), list) and same_image(base, head)
    if resource == ("apps/v1", "Deployment") and re.fullmatch(r"/spec/template/spec/containers/[0-9]+/args/[0-9]+", pointer.path):
        flag, _, old = base.partition("=")
        other, _, new = head.partition("=")
        return flag in IMAGE_FLAGS and flag == other and same_image(old, new)
    return False


def display(document, value):
    if document.get("kind") in REDACTED_KINDS:
        return "[redacted]"
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def changes(base, head):
    # Apply in patch order. After a deletion the next array entry can have the same pointer.
    patch = JsonPatch.from_diff(base, head, optimization=False)
    for op in patch:
        pointer = JsonPointer(op["path"])
        path = quote(pointer.path)
        old, new = pointer.resolve(base, None), op.get("value")
        allowed = op["op"] == "replace" and allowed_update(base, pointer, old, new)
        lines = []
        if op["op"] in ("remove", "replace"):
            lines.append(f"- {path}: {display(base, old)}")
        if op["op"] in ("add", "replace"):
            lines.append(f"+ {path}: {display(base, new)}")
        yield path, allowed, lines
        JsonPatch([op]).apply(base, in_place=True)


def compare(base_text, head_text):
    base, head = objects(base_text), objects(head_text)
    diff = Diff(total=len(head), added=sorted(set(head) - set(base)), removed=sorted(set(base) - set(head)))
    for names, source, sign in ((diff.added, head, "+"), (diff.removed, base, "-")):
        for name in names:
            document = source[name]
            content = "[redacted]" if document.get("kind") in REDACTED_KINDS else yaml.safe_dump(document)
            diff.details[name] = [f"{sign} {line}" for line in content.splitlines()]
    for key in sorted(set(base) & set(head)):
        for path, allowed, lines in changes(base[key], head[key]):
            diff.changed.setdefault(key, []).append(path)
            diff.details.setdefault(key, []).extend(lines)
            if not allowed:
                diff.beyond_versions.setdefault(key, []).append(path)
    for paths in (*diff.changed.values(), *diff.beyond_versions.values()):
        paths.sort()
    return diff


def fit_comment(text, limit=60000, more="Read the workflow summary for a longer diff."):
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    prefix = encoded[:limit].decode("utf-8", errors="ignore")
    kept = prefix.rpartition("\n")[0] or prefix
    fence = "\n```" if sum(line in ("```", "```diff") for line in kept.splitlines()) % 2 else ""
    return f"{kept}{fence}\n\nCut off here. {more}\n"


def markdown(diff, verdict="", sha=None):
    lines = ["### Rendered manifests", ""]
    if sha:
        lines += [f"Compared for commit `{sha[:12]}`.", ""]
    if verdict:
        lines += [verdict, ""]
    if not diff.differing:
        lines.append(f"The pull request renders the same {diff.total} objects as its base. Comments and the order of keys are not compared.")
    else:
        lines += [f"Compared with its base, the pull request has {diff.verdict}.", ""]
    for title, names in (("Added", diff.added), ("Removed", diff.removed), ("Changed", diff.changed)):
        for name in names:
            label = title
            if title == "Changed":
                label += " (more than versions)" if name in diff.beyond_versions else " (within version policy)"
            lines += [f"**{label}: `{name}`**", "", "```diff", *diff.details[name], "```", ""]
    return "\n".join(lines) + "\n"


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
        return f"{len(diff.beyond_versions)} object(s) exceed the version policy. First one: {name} at {', '.join(paths[:4])}"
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
        if fields and fields != actual:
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


def agent_pr(request):
    # A coding agent may use the owner's GitHub account. These are intent signals, not authentication.
    branch = (request.get("head") or {}).get("ref") or ""
    return branch.startswith(("codex/", "claude/", "agent/")) or (
        "Generated by [Claude Code](https://claude.ai/code)" in (request.get("body") or "")
    )


def same_repo_renovate(request):
    user = request.get("user") or {}
    head = request.get("head") or {}
    source = (head.get("repo") or {}).get("id")
    target = ((request.get("base") or {}).get("repo") or {}).get("id")
    return (user.get("type") == "Bot" and user.get("id") == 29139614
            and user.get("login") == "renovate[bot]" and (head.get("ref") or "").startswith("renovate/")
            and source is not None and source == target and not agent_pr(request))


def outcome(request, diff, *, renovate_review=False):
    if request is None:
        return UNCHECKED, diff.verdict
    try:
        declared = declaration(request.get("body"))
    except ValueError as error:
        return FAILED, str(error)
    # Only callers with a separate automerge check may allow manual review here.
    if renovate_review and same_repo_renovate(request) and (declared is None or declared.lower() in ("versions", "version")):
        more = beyond(diff)
        if more:
            return REVIEW, f"{more}. Review the rendered changes before merging manually."
    if declared is not None:
        if unattended(request) and declared.lower() not in ("none", "versions", "version"):
            return FAILED, "A bot or renovate/ branch may only declare none or versions. Review other changes in a separate PR."
        as_declared, message = judge(declared, diff)
        return (PASSED if as_declared else FAILED), message
    if agent_pr(request):
        return FAILED, "Agent PRs must declare the expected changes. " + FORMS
    if not unattended(request):
        return UNCHECKED, diff.verdict
    more = beyond(diff)
    if more:
        return FAILED, f"{HELD}, but {more}. Review other changes in a separate PR."
    return PASSED, f"{HELD}: {diff.verdict}"


def verdict_line(state, message):
    if state == REVIEW:
        return f"**Manual review required.** {message}"
    if state == PASSED:
        return f"**Checked:** {message}"
    if state == FAILED:
        return f"**Check failed:** {message}"
    return ""


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Compares two files of rendered manifests object by object. On a pull request it also checks the result against an optional Rendered diff declaration."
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
    gate = (os.environ.get("RENOVATE_REVIEW") == "true" and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
            and os.environ.get("GITHUB_OUTPUT"))
    state, message = outcome(request, diff, renovate_review=bool(gate))
    if gate and same_repo_renovate(request):
        with open(gate, "a", encoding="utf-8") as output:
            print("renovate_eligible=" + ("true" if state == PASSED else "false"), file=output)
    sha = ((request or {}).get("head") or {}).get("sha")
    text = markdown(diff, verdict_line(state, message), sha)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as target:
            target.write(fit_comment(text, 1000000, "Run mise verify locally for the full diff."))
    if arguments.comment:
        with open(arguments.comment, "w", encoding="utf-8") as target:
            target.write(fit_comment(text))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        level = {FAILED: "error", REVIEW: "warning"}.get(state, "notice")
        print(f"::{level} title=Rendered manifests::{escaped}")
    else:
        print(text if not summary else message)
    return NOT_AS_DECLARED if state == FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
