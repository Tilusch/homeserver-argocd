"""Policies for files we maintain. Helm and kubeconform check the render."""
import re
import subprocess
import sys
from pathlib import Path

import rendered
import yaml

VERSION = re.compile(r"v?(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
INLINE = {"values", "valuesObject", "parameters", "fileParameters"}


def sources():
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.yaml", "*.yml", "*.tpl"],
        text=True,
    )
    for name in paths.split("\0"):
        path = Path(name)
        if path.is_file() and not any(p.name == "charts" and (p.parent / "Chart.yaml").is_file() for p in path.parents):
            yield path


def reasons(readme, path):
    """Read only the table headed by this values file. Groups may document a subtree."""
    active = fenced = False
    for line in readme.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        if fenced:
            continue
        row = re.match(r"^\s*\|\s*`([^`]+)`\s*\|\s*(.*?)\s*\|\s*$", line)
        if not line.lstrip().startswith("|"):
            active = False
        elif row and row[1] == str(path):
            active = True
        elif row and active and row[2]:
            yield row[1], row[2]


def walk(node, path=()):
    yield path, node
    if isinstance(node, dict):
        for key, value in node.items():
            key = str(key)
            yield from walk(value, path + (key if re.fullmatch(r"[\w/-]+", key) else f'"{key}"',))
    elif isinstance(node, list):
        for i, item in enumerate(node):
            yield from walk(item, path + (i,))


def policies(path, doc, rows):
    if not isinstance(doc, dict):
        return
    if path.name == "Chart.yaml":
        for dep in doc.get("dependencies", []):
            if not VERSION.fullmatch(str(dep.get("version", ""))):
                yield f"Pin {dep['name']} to an exact chart version."
    values = path.name in ("values.yaml", "values.yml")
    application = doc.get("kind") in ("Application", "ApplicationSet")
    missing = []
    for parts, node in walk(doc):
        key = ".".join(map(str, parts))
        if isinstance(node, dict):
            if node.get("kind") in ("Secret", "SecretList") and (not parts or "items" in parts):
                yield "Reference an existing Secret. Do not commit Secret manifests."
            if application and parts[-1:] == ("helm",) and INLINE.intersection(node):
                yield f"Use valueFiles or chart values instead of inline settings in {key}."
            if parts[-2:] == ("resources", "limits"):
                for resource in node:
                    limit = f"{key}.{resource}"
                    if resource == "cpu":
                        yield f"Remove the CPU limit at {limit}."
                    elif not values or rows.get(limit, "?").startswith("?"):
                        yield f"Set {limit} in values.yaml with its own reason in README.md."
        if (values and parts and not isinstance(node, dict) and all(isinstance(p, str) for p in parts)
                and not any(key == group or key.startswith(group + ".") for group in rows)):
            missing.append(key)
    if missing:
        print(f"{path}: explain these settings in README.md: {', '.join(missing)}")


def template_policies(text):
    # Only literal declarations in first-party templates. Upstream charts may generate Secrets and limits.
    if re.search(r"""(?m)^[ \t]*(?:- )?["']?kind["']?:\s*["']?Secret(?:List)?["']?[ \t]*(?:#.*)?$""", text):
        yield "Reference an existing Secret. Do not commit Secret templates."
    depth = None
    for line in text.splitlines():
        entry = line.strip()
        if not entry or entry.startswith(("#", "{{")):
            continue
        indent = len(line) - len(line.lstrip())
        if depth is not None and indent <= depth:
            depth = None
        if entry.removeprefix("- ").startswith("resources:"):
            depth = indent
        elif depth is not None and entry.startswith("limits:"):
            yield "Move resource limits into values.yaml and explain them in README.md."


def main():
    paths = sorted(sources())
    templates = {p for p in paths if "templates" in p.parts or p.suffix == ".tpl"}
    plain = [str(p) for p in paths if p not in templates]
    config = Path(__file__).with_name(".yamllint.yaml")
    if plain and subprocess.run(["yamllint", "-c", config, "--", *plain], check=False).returncode:
        return 1
    if not Path("AGENTS.md").is_file() or not Path("AGENTS.md").read_text().strip():
        sys.exit("Add repository guidance in AGENTS.md.")
    readme = Path("README.md").read_text()
    failed = False
    for path in paths:
        text = path.read_text()
        if path in templates:
            errors = template_policies(text)
        else:
            rows = dict(reasons(readme, path)) if path.name in ("values.yaml", "values.yml") else {}
            for key, reason in rows.items():
                if reason.startswith("?"):
                    print(f"{path}: reason still needed for {key}")
            errors = (error for doc in rendered.documents(text) for error in policies(path, doc, rows))
        try:
            for error in errors:
                print(f"{path}: {error}", file=sys.stderr)
                failed = True
        except yaml.YAMLError:
            sys.exit(f"{path}: cannot load YAML for policy checks.")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
