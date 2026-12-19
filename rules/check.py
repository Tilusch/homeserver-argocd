#!/usr/bin/env python3
import argparse
import bisect
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml
from yamllint import linter
from yamllint.config import YamlLintConfig
from yamllint.parser import comments_between_tokens

RULES = {
    "comment": "No comments in YAML, Helm templates and ignore files except Renovate refs on pinned actions. Reasons live in README.md.",
    "flow-mapping": "Mappings are written in block style. Only an empty {} stays inline.",
    "key-duplicates": "No duplicate mapping keys in plain YAML.",
    "flow-sequence": "An inline list stays on one line.",
    "dependency-pin": "Chart dependencies are pinned to one exact version.",
    "repeats-default": "No value repeats the default of the upstream chart.",
    "unused-key": "No top-level values key that no chart reads.",
    "unexplained-value": "Every value has a row in its README.md table that says why it is set.",
    "table-row": "Every row of a README.md values table names one value that exists and says why.",
    "inline-app-values": "An Argo CD Application carries no Helm values.",
    "secret-manifest": "No Secret manifests in Git.",
    "resource-limits": "No CPU limits. A memory limit has its own README.md row that says why.",
    "agents-file": "AGENTS.md is the copy from the repository that holds the checker.",
}

YAML_LINT = YamlLintConfig(file=Path(__file__).with_name(".yamllint.yaml"))
YAML_SUFFIXES = (".yaml", ".yml")
TEMPLATE_SUFFIXES = (".yaml", ".yml", ".tpl")
IGNORE_FILES = (".gitignore", ".helmignore", ".dockerignore")
HELM_RESERVED_KEYS = ("global", "tags")
INLINE_VALUE_KEYS = ("values", "valuesObject", "parameters")
EXACT_VERSION = re.compile(
    r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?"
)
ACTION = re.compile(r"\{\{.*?\}\}", re.S)
ACTION_FILE = re.compile(r"\.github/workflows/[^/]+\.ya?ml|rules/action\.yml")
RENOVATE_REF = re.compile(
    r" *(?:- +)?uses: +[a-zA-Z0-9-]+/[\w.-]+(?:/[\w.-]+)*@[0-9a-f]{40} +# (?:main|v\d+(?:\.\d+){0,2})",
    re.ASCII,
)
RESOURCES_KEY = re.compile(r"^( *)(?:- )?resources:[ \t]*$")
LIMITS_KEY = re.compile(r"^ *limits:")
LIMITS_MESSAGE = "resource limit outside a values file. Set resources through a values file: there a memory limit can have its own README.md row that says why. A CPU limit is never set."
SECRET_KIND = re.compile(r"(?m)^kind:[ \t]*[\"']?Secret[\"']?[ \t]*$")
VALUES_INDEX = re.compile(r'index\s+\$?(?:\.\w+)*\.Values\s+"([^"]+)"')
VALUES_FIELD = re.compile(r"\.Values\.([A-Za-z_]\w*)")
VALUES_WHOLE = re.compile(r"\.Values(?![.\w])")
BARE_SEGMENT = re.compile(r"[A-Za-z0-9_/-]+")
PATH_SEGMENT = re.compile(r'"([^"]*)"|([^."]+)')
CODE_CELL = re.compile(r"`([^`]+)`")
MASK = "\x00"


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    col: int
    rule: str
    message: str

    def __str__(self):
        return f"{self.path}:{self.line}:{self.col}: [{self.rule}] {self.message}"


class Lines:
    def __init__(self, text):
        self.starts = [0]
        for index, char in enumerate(text):
            if char == "\n":
                self.starts.append(index + 1)

    def locate(self, index):
        line = bisect.bisect_right(self.starts, index) - 1
        return line + 1, index - self.starts[line] + 1


def repository_files(root):
    try:
        listing = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True,
            check=True,
        ).stdout.decode()
        names = [name for name in listing.split("\0") if name]
    except (OSError, subprocess.CalledProcessError):
        names = [
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file() and ".git" not in path.relative_to(root).parts
        ]
    return sorted(name for name in names if (root / name).is_file())


def chart_directories(names):
    found = {PurePosixPath(name).parent.as_posix() for name in names if PurePosixPath(name).name == "Chart.yaml"}
    own = [
        directory
        for directory in found
        if not any(inside(directory, PurePosixPath(other, "charts").as_posix()) for other in found - {directory})
    ]
    return sorted(own, key=len, reverse=True)


def inside(name, directory):
    return directory == "." or name.startswith(directory + "/")


def relative_to(name, directory):
    return name if directory == "." else name[len(directory) + 1:]


def is_vendored(name, chart_dirs):
    return any(inside(name, PurePosixPath(chart, "charts").as_posix()) for chart in chart_dirs)


def chart_of(name, chart_dirs):
    return next((chart for chart in chart_dirs if inside(name, chart)), None)


def is_template(name, chart_dirs):
    chart = chart_of(name, chart_dirs)
    return (
        chart is not None
        and relative_to(name, chart).startswith("templates/")
        and name.endswith(TEMPLATE_SUFFIXES)
    )


def mask_template(text):
    comment_offsets = []

    def blank(match):
        action = match.group(0)
        if action[2:].lstrip("-").lstrip().startswith("/*"):
            comment_offsets.append(match.start())
        return "".join(char if char == "\n" else MASK for char in action)

    masked_lines = []
    for line in ACTION.sub(blank, text).split("\n"):
        if MASK in line and not line.replace(MASK, "").strip():
            masked_lines.append(" " * len(line))
        else:
            masked_lines.append(line.replace(MASK, "x"))
    return "\n".join(masked_lines), comment_offsets


def comment_offsets(text, tokens):
    for token, following in zip(tokens, tokens[1:]):
        yield from (comment.pointer for comment in comments_between_tokens(token, following))
        if isinstance(token, yaml.ScalarToken) and token.style in ("|", ">"):
            start = token.start_mark.index
            header = text[start:token.end_mark.index].partition("\n")[0]
            if "#" in header:
                yield start + header.index("#")


def scan_template(masked):
    lines = masked.split("\n")
    while True:
        text = "\n".join(lines)
        try:
            return text, list(yaml.scan(text, Loader=yaml.SafeLoader))
        except yaml.MarkedYAMLError as error:
            marks = [mark for mark in (error.context_mark, error.problem_mark) if mark is not None]
            line = next((mark.line for mark in marks if mark.line < len(lines) and lines[mark.line].strip()), None)
            if line is None:
                raise
            lines[line] = " " * len(lines[line])


def unreadable(name, error):
    mark = getattr(error, "problem_mark", None)
    line, col = (mark.line + 1, mark.column + 1) if mark else (1, 1)
    return Finding(name, line, col, "unreadable", f"cannot read this file as YAML: {getattr(error, 'problem', error)}.")


def style_findings(name, text, template=False, reasons_table=False):
    if not text.endswith("\n"):
        text += "\n"  # Let yamllint see a trailing comment before the mapping closes.
    template_comments = []
    source_lines = Lines(text)
    try:
        if template:
            masked, template_comments = mask_template(text)
            text, tokens = scan_template(masked)
        else:
            tokens = list(yaml.scan(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as error:
        yield unreadable(name, error)
        return
    # Plain YAML is already parsed. Masked Helm branches are fragments and may repeat keys.
    for problem in linter.get_cosmetic_problems(text, YAML_LINT, name):
        if problem.rule == "braces":
            yield Finding(
                name, problem.line, problem.column - 1, "flow-mapping",
                "inline mapping. Write it in block style, one key per line. Only an empty {} may stay inline.",
            )
        elif problem.rule == "key-duplicates" and not template:
            yield Finding(
                name, problem.line, problem.column, problem.rule,
                f"{problem.desc}. Keep one entry for this key so another value cannot silently replace it.",
            )
    stack = []
    for token in tokens:
        if isinstance(token, (yaml.FlowMappingStartToken, yaml.FlowSequenceStartToken)):
            stack.append(token)
        elif stack and isinstance(token, (yaml.FlowMappingEndToken, yaml.FlowSequenceEndToken)):
            opened = stack.pop()
            if (not stack and isinstance(opened, yaml.FlowSequenceStartToken)
                    and opened.start_mark.line != token.start_mark.line):
                yield Finding(
                    name, opened.start_mark.line + 1, opened.start_mark.column + 1, "flow-sequence",
                    "inline list over several lines. Keep it on one line or write it as a block list.",
                )
    where = (
        "Its reason is the row of that value in the README.md values table."
        if reasons_table
        else "Move the reason to README.md, or drop it when the README already says it."
    )
    action_lines = text.split("\n") if ACTION_FILE.fullmatch(name) else None
    for offset in comment_offsets(text, tokens):
        line, col = source_lines.locate(offset)
        if action_lines and RENOVATE_REF.fullmatch(action_lines[line - 1]):
            continue
        yield Finding(name, line, col, "comment", f"comment. Delete it. {where}")
    for offset in template_comments:
        yield Finding(name, *source_lines.locate(offset), "comment", f"template comment. Delete it. {where}")


def ignore_file_findings(name, text):
    for number, line in enumerate(text.split("\n"), start=1):
        if line.startswith("#"):
            yield Finding(
                name, number, 1, "comment",
                "comment. Delete it. Move the reason to README.md, or drop it when the README already says it.",
            )


def key_positions(text):
    positions = {}

    def walk(node, path):
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                child = path + (str(key.value),)
                positions[child] = (key.start_mark.line + 1, key.start_mark.column + 1)
                walk(value, child)
        elif isinstance(node, yaml.SequenceNode):
            for index, item in enumerate(node.value):
                child = path + (index,)
                positions[child] = (item.start_mark.line + 1, item.start_mark.column + 1)
                walk(item, child)

    node = yaml.compose(text, Loader=yaml.SafeLoader)
    if node is not None:
        walk(node, ())
    return positions


def load_mapping(text):
    data = yaml.safe_load(text)
    return data if isinstance(data, dict) else {}


def leaves(data, path=()):
    if isinstance(data, dict) and data:
        for key, value in data.items():
            yield from leaves(value, path + (str(key),))
    else:
        yield path


def format_path(path):
    return ".".join(part if BARE_SEGMENT.fullmatch(part) else f'"{part}"' for part in path)


def parse_path(text):
    parts = []
    position = 0
    while position < len(text):
        match = PATH_SEGMENT.match(text, position)
        if not match:
            return None
        parts.append(match.group(1) if match.group(1) is not None else match.group(2))
        position = match.end()
        if position < len(text):
            if text[position] != "." or position + 1 == len(text):
                return None
            position += 1
    return tuple(parts) or None


def exists(data, path):
    for part in path:
        if not isinstance(data, dict):
            return False
        keys = [key for key in data if str(key) == part]
        if not keys:
            return False
        data = data[keys[0]]
    return True


def manifest_findings(name, documents):
    def helm_values(node):
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if key.value == "helm" and isinstance(value, yaml.MappingNode):
                    for setting, _ in value.value:
                        if setting.value in INLINE_VALUE_KEYS:
                            yield setting
                yield from helm_values(value)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                yield from helm_values(item)

    for document in documents:
        if not isinstance(document, yaml.MappingNode):
            continue
        kind = next(
            (value.value for key, value in document.value if key.value == "kind" and isinstance(value, yaml.ScalarNode)),
            None,
        )
        if kind == "Secret":
            yield Finding(
                name, document.start_mark.line + 1, 1, "secret-manifest",
                "Secret manifest. Create the Secret by hand, reference it by name (existingSecret, secretKeyRef) and name it and its keys in README.md.",
            )
        if kind in ("Application", "ApplicationSet"):
            for setting in helm_values(document):
                yield Finding(
                    name, setting.start_mark.line + 1, setting.start_mark.column + 1, "inline-app-values",
                    f"helm.{setting.value} in an Argo CD {kind}. Put the settings in the chart's values.yaml and let the Application only point at the chart.",
                )


def limit_findings(name, documents):
    def limits(node):
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if key.value == "resources" and isinstance(value, yaml.MappingNode):
                    for inner, _ in value.value:
                        if inner.value == "limits":
                            yield inner
                yield from limits(value)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                yield from limits(item)

    for document in documents:
        for key in limits(document):
            yield Finding(name, key.start_mark.line + 1, key.start_mark.column + 1, "resource-limits", LIMITS_MESSAGE)


def limit_paths(data, path=()):
    if isinstance(data, dict):
        for key, value in data.items():
            child = path + (str(key),)
            if str(key) == "resources" and isinstance(value, dict) and isinstance(value.get("limits"), dict):
                for resource in value["limits"]:
                    yield child + ("limits", str(resource))
            yield from limit_paths(value, child)
    elif isinstance(data, list):
        for index, item in enumerate(data):
            yield from limit_paths(item, path + (index,))


def template_limit_findings(name, masked):
    lines = masked.split("\n")
    for number, line in enumerate(lines):
        resources = RESOURCES_KEY.match(line)
        if not resources:
            continue
        indent = len(resources.group(1))
        for below in range(number + 1, len(lines)):
            text = lines[below]
            if not text.strip():
                continue
            depth = len(text) - len(text.lstrip(" "))
            if depth <= indent:
                break
            if LIMITS_KEY.match(text):
                yield Finding(name, below + 1, depth + 1, "resource-limits", LIMITS_MESSAGE)


def template_secret_findings(name, masked):
    lines = Lines(masked)
    for match in SECRET_KIND.finditer(masked):
        line, _ = lines.locate(match.start())
        yield Finding(
            name, line, 1, "secret-manifest",
            "Secret manifest. Create the Secret by hand, reference it by name (existingSecret, secretKeyRef) and name it and its keys in README.md.",
        )


def archive_files(data, prefix=""):
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            path = prefix + member.name
            base = PurePosixPath(path).name
            if base in ("Chart.yaml", "values.yaml"):
                files[path] = archive.extractfile(member).read()
            elif base.endswith(".tgz") and PurePosixPath(path).parent.name == "charts":
                nested = archive.extractfile(member).read()
                files.update(archive_files(nested, PurePosixPath(path).parent.as_posix() + "/"))
    return files


def directory_files(directory, prefix):
    files = {}
    for path in directory.rglob("*"):
        if path.is_file() and path.name in ("Chart.yaml", "values.yaml"):
            files[prefix + path.relative_to(directory).as_posix()] = path.read_bytes()
    return files


def merge(base, override):
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def effective_defaults(files, prefix):
    chart = load_mapping(files.get(prefix + "Chart.yaml", b""))
    values = load_mapping(files.get(prefix + "values.yaml", b""))
    for dependency in chart.get("dependencies") or []:
        sub_prefix = f"{prefix}charts/{dependency.get('name')}/"
        if sub_prefix + "Chart.yaml" not in files:
            continue
        key = dependency.get("alias") or dependency.get("name")
        own = values.get(key) if isinstance(values.get(key), dict) else {}
        values[key] = merge(effective_defaults(files, sub_prefix), own)
    return values


def local_chart(root, chart_dir, dependency):
    repository = str(dependency.get("repository") or "")
    if not repository.startswith("file://"):
        return None
    directory = (root / chart_dir / repository[len("file://"):]).resolve()
    return directory if (directory / "Chart.yaml").is_file() else None


def dependency_defaults(root, chart_dir, dependency):
    name = str(dependency.get("name"))
    charts = root / chart_dir / "charts"
    archive = charts / f"{name}-{dependency.get('version')}.tgz"
    local = local_chart(root, chart_dir, dependency)
    if archive.is_file():
        files = archive_files(archive.read_bytes())
    elif (charts / name / "Chart.yaml").is_file():
        files = directory_files(charts / name, name + "/")
    elif local is not None:
        files = directory_files(local, name + "/")
    else:
        return None
    return effective_defaults(files, name + "/")


def same(mine, default):
    return json.dumps(mine, sort_keys=True, default=str) == json.dumps(default, sort_keys=True, default=str)


def repeated(mine, default, path=()):
    if isinstance(mine, dict) and isinstance(default, dict):
        if not mine:
            yield path
        for key, value in mine.items():
            if key in default:
                yield from repeated(value, default[key], path + (str(key),))
    elif same(mine, default):
        yield path


def template_texts(root, chart_dir, names, seen=None):
    seen = seen if seen is not None else set()
    if chart_dir in seen:
        return
    seen.add(chart_dir)
    for name in names:
        if inside(name, chart_dir) and relative_to(name, chart_dir).startswith("templates/"):
            yield (root / name).read_text(encoding="utf-8", errors="replace")
    chart = load_mapping((root / chart_dir / "Chart.yaml").read_text(encoding="utf-8"))
    for dependency in chart.get("dependencies") or []:
        local = local_chart(root, chart_dir, dependency)
        if local is None:
            continue
        try:
            local_dir = local.relative_to(root.resolve()).as_posix()
        except ValueError:
            continue
        if load_mapping((local / "Chart.yaml").read_text(encoding="utf-8")).get("type") == "library":
            yield from template_texts(root, local_dir, names, seen)


def keys_read_by_templates(texts):
    keys = set()
    for text in texts:
        keys.update(VALUES_INDEX.findall(text))
        remainder = VALUES_INDEX.sub("", text)
        keys.update(VALUES_FIELD.findall(remainder))
        if VALUES_WHOLE.search(remainder):
            return None
    return keys


def readme_tables(text):
    tables = {}
    lines = text.split("\n")
    fenced = False
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fenced = not fenced
        if fenced or not stripped.startswith("|"):
            index += 1
            continue
        rows = []
        while index < len(lines) and lines[index].strip().startswith("|"):
            cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", lines[index].strip().strip("|"))]
            rows.append((index + 1, cells))
            index += 1
        header = CODE_CELL.fullmatch(rows[0][1][0])
        if header:
            tables.setdefault(header.group(1), []).extend(rows[2:])
    return tables


def chart_findings(root, chart_dir, require_dependencies, notes):
    chart_name = PurePosixPath(chart_dir, "Chart.yaml").as_posix()
    chart_text = (root / chart_name).read_text(encoding="utf-8")
    findings = []
    defaults = {}
    try:
        chart = load_mapping(chart_text)
        positions = key_positions(chart_text)
    except yaml.YAMLError:
        return findings, {}, defaults
    for index, dependency in enumerate(chart.get("dependencies") or []):
        if not isinstance(dependency, dict):
            continue
        name = dependency.get("name")
        version = str(dependency.get("version"))
        line, col = positions.get(("dependencies", index, "version"), positions.get(("dependencies", index), (1, 1)))
        if not EXACT_VERSION.fullmatch(version):
            findings.append(Finding(
                chart_name, line, col, "dependency-pin",
                f'dependency "{name}" has version "{version}". Pin one exact version, for example 1.2.3.',
            ))
        try:
            found = dependency_defaults(root, chart_dir, dependency)
        except (yaml.YAMLError, tarfile.TarError, OSError) as error:
            findings.append(Finding(
                chart_name, line, col, "unreadable", f'cannot read the chart of dependency "{name}": {error}.',
            ))
            continue
        if found is None:
            message = (
                f'the archive of dependency "{name}" {version} is missing, so its defaults cannot be compared. '
                f"Run: helm dependency build {chart_dir}"
            )
            if require_dependencies:
                findings.append(Finding(chart_name, line, col, "missing-dependency", message))
            else:
                notes.append(f"{chart_name}: skipped, {message}")
        defaults[dependency.get("alias") or name] = (name, version, found)
    return findings, chart, defaults


def values_findings(root, name, chart_dir, defaults, names, tables, notes):
    text = (root / name).read_text(encoding="utf-8")
    try:
        values = load_mapping(text)
        positions = key_positions(text)
    except yaml.YAMLError:
        return

    def at(path):
        return positions.get(path, (1, 1))

    for key, (dependency, version, default) in defaults.items():
        mine = values.get(key)
        if default is None or not isinstance(mine, dict):
            continue
        for path in repeated(mine, default, (key,)):
            if path == (key,):
                continue
            yield Finding(
                name, *at(path), "repeats-default",
                f"`{format_path(path)}` repeats the default of {dependency} {version}. Delete it: only values that differ from the chart are set.",
            )

    read = keys_read_by_templates(template_texts(root, chart_dir, names))
    if read is not None:
        known = set(defaults) | set(HELM_RESERVED_KEYS) | read
        for key in values:
            if str(key) not in known:
                dependency_keys = ", ".join(sorted(defaults)) or "none"
                yield Finding(
                    name, *at((str(key),)), "unused-key",
                    f"top-level key `{key}` is read by no chart: it is not a dependency ({dependency_keys}) and no template uses .Values.{key}. Put the settings under the key of the chart that reads them.",
                )

    set_paths = [path for path in leaves(values) if path]
    if not set_paths:
        return
    rows = tables.get(name)
    if rows is None:
        yield Finding(
            name, 1, 1, "unexplained-value",
            f"README.md has no table for this file. Add a table whose header row is | `{name}` | Why it is set | with one row per value.",
        )
    explained = []
    unanswered = []
    reasoned = set()
    for line, cells in rows or []:
        cell = CODE_CELL.fullmatch(cells[0]) if cells else None
        path = parse_path(cell.group(1)) if cell else None
        if path is None:
            yield Finding(
                "README.md", line, 1, "table-row",
                f"the first cell of a row in the `{name}` table must be one value path in backticks, for example `{format_path(set_paths[0])}`.",
            )
            continue
        if not exists(values, path):
            yield Finding(
                "README.md", line, 1, "table-row",
                f"row `{format_path(path)}` matches no value in {name}. Fix the path or delete the row.",
            )
            continue
        if len(path) == 1 and path[0] in defaults:
            yield Finding(
                "README.md", line, 1, "table-row",
                f"row `{format_path(path)}` covers a whole dependency. Explain the values under it, one row per setting.",
            )
            continue
        if len(cells) < 2 or not cells[1]:
            yield Finding(
                "README.md", line, 1, "table-row",
                f"row `{format_path(path)}` does not say why the value is set. Fill in the second cell, or start it with ? when nothing says why.",
            )
        elif cells[1].startswith("?"):
            unanswered.append(format_path(path))
        else:
            reasoned.add(path)
        explained.append(path)
    if unanswered:
        notes.append(
            f"README.md: {len(unanswered)} row(s) of the `{name}` table start with ?, so nothing says yet why these values are set: "
            + ", ".join(unanswered)
        )
    for path in limit_paths(values):
        shown = format_path(path) if all(isinstance(part, str) for part in path) else ".".join(map(str, path))
        if path[-1] == "cpu":
            yield Finding(
                name, *at(path), "resource-limits",
                f"`{shown}` is a CPU limit. Delete it: no workload gets a CPU limit. The request reserves what the component needs at least.",
            )
        elif path not in reasoned:
            yield Finding(
                name, *at(path), "resource-limits",
                f"`{shown}` has no row of its own that says why. A limit is the exception: add a row for exactly this path to the `{name}` table in README.md with the reason (a row that starts with ? does not count), or delete the limit.",
            )
    if rows is None:
        return
    for path in set_paths:
        if not any(path[: len(row)] == row for row in explained):
            yield Finding(
                name, *at(path), "unexplained-value",
                f"`{format_path(path)}` has no row in the `{name}` table in README.md. Add a row that says why it is set, or delete the value.",
            )


def agents_findings(root, canonical):
    if canonical is None:
        return
    canonical = Path(canonical)
    mine = root / "AGENTS.md"
    if not canonical.is_file():
        yield Finding("AGENTS.md", 1, 1, "agents-file",
                      "The shared AGENTS.md is missing. Restore it in the repository that holds the checker.")
        return
    source = "the AGENTS.md next to rules/check.py, in the repository that holds the checker"
    if not mine.is_file():
        yield Finding(
            "AGENTS.md", 1, 1, "agents-file",
            f"AGENTS.md is missing. Copy {source}: the rules are the same in every repository.",
        )
        return
    if mine.resolve() == canonical.resolve():
        return
    mine_lines = mine.read_text(encoding="utf-8", errors="replace").split("\n")
    canonical_lines = canonical.read_text(encoding="utf-8", errors="replace").split("\n")
    if mine_lines == canonical_lines:
        return
    shared = min(len(mine_lines), len(canonical_lines))
    first = next((index for index in range(shared) if mine_lines[index] != canonical_lines[index]), shared)
    yield Finding(
        "AGENTS.md", first + 1, 1, "agents-file",
        f"AGENTS.md differs from {source}, first at this line. Copy that file over this one. To change a rule, change it there.",
    )


def values_files(names, chart_dirs):
    associated = {}
    for name in names:
        path = PurePosixPath(name)
        if path.name != "values.yaml":
            continue
        parent = path.parent.as_posix()
        if parent in chart_dirs:
            associated[name] = parent
            continue
        namesakes = [chart for chart in chart_dirs if PurePosixPath(chart).name == path.parent.name]
        if len(namesakes) == 1:
            associated[name] = namesakes[0]
    return associated


def check(root, require_dependencies=False, canonical_agents=None):
    root = Path(root)
    notes = []
    findings = list(agents_findings(root, canonical_agents))
    all_names = repository_files(root)
    chart_dirs = chart_directories(all_names)
    names = [name for name in all_names if not is_vendored(name, chart_dirs)]
    values_of = values_files(names, chart_dirs)

    for name in names:
        base = PurePosixPath(name).name
        if base in IGNORE_FILES:
            findings.extend(ignore_file_findings(name, (root / name).read_text(encoding="utf-8", errors="replace")))
        elif is_template(name, chart_dirs):
            text = (root / name).read_text(encoding="utf-8", errors="replace")
            masked = mask_template(text)[0]
            findings.extend(style_findings(name, text, template=True))
            findings.extend(template_secret_findings(name, masked))
            findings.extend(template_limit_findings(name, masked))
        elif name.endswith(YAML_SUFFIXES):
            text = (root / name).read_text(encoding="utf-8", errors="replace")
            try:
                documents = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
            except yaml.YAMLError as error:
                findings.append(unreadable(name, error))
                continue
            findings.extend(style_findings(name, text, reasons_table=name in values_of))
            findings.extend(manifest_findings(name, documents))
            if name not in values_of:
                findings.extend(limit_findings(name, documents))

    readme = root / "README.md"
    tables = readme_tables(readme.read_text(encoding="utf-8")) if readme.is_file() else {}
    charts = {}
    for chart_dir in chart_dirs:
        chart_issues, chart, defaults = chart_findings(root, chart_dir, require_dependencies, notes)
        findings.extend(chart_issues)
        charts[chart_dir] = (chart, defaults)
    for name, chart_dir in sorted(values_of.items()):
        chart, defaults = charts[chart_dir]
        if chart.get("type") == "library":
            continue
        findings.extend(values_findings(root, name, chart_dir, defaults, names, tables, notes))
    return sorted(set(findings)), notes


def annotation(finding):
    def escape(text, properties=False):
        text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return text.replace(":", "%3A").replace(",", "%2C") if properties else text

    return (
        f"::error file={escape(finding.path, True)},line={finding.line},col={finding.col},"
        f"title={escape(finding.rule, True)}::{escape(finding.message)}"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Checks the rules of this repository that a program can decide. Every finding says what to change."
    )
    parser.add_argument("root", nargs="?", default=".", help="repository to check (default: current directory)")
    parser.add_argument(
        "--require-dependencies",
        action="store_true",
        help="fail when a dependency archive is missing instead of skipping the comparison with its defaults",
    )
    parser.add_argument("--list", action="store_true", help="list the rules and exit")
    arguments = parser.parse_args(argv)
    if arguments.list:
        for rule, summary in RULES.items():
            print(f"{rule}: {summary}")
        return 0
    canonical_agents = Path(__file__).resolve().parent.parent / "AGENTS.md"
    findings, notes = check(arguments.root, arguments.require_dependencies, canonical_agents)
    on_github = os.environ.get("GITHUB_ACTIONS") == "true"
    for note in notes:
        print(f"note: {note}", file=sys.stderr)
        if on_github:
            print(f"::warning title=rules::{note}")
    for finding in findings:
        print(finding)
        if on_github:
            print(annotation(finding))
    if findings:
        print(f"{len(findings)} finding(s). Each line above says what to change.", file=sys.stderr)
        return 1
    print("rules: no findings")
    return 0


if __name__ == "__main__":
    sys.exit(main())
