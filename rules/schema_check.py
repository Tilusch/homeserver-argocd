#!/usr/bin/env python3
import argparse
import json
import os
import sys
from pathlib import Path

import yaml

LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
IDENTITY = {"apiVersion": {"type": "string"}, "kind": {"type": "string"}, "metadata": {"type": "object"}}


def strict(schema):
    if not isinstance(schema, dict):
        return schema
    result = dict(schema)
    if result.get("nullable") is True and isinstance(result.get("type"), str):
        result["type"] = [result["type"], "null"]
    properties = result.get("properties")
    if isinstance(properties, dict):
        result["properties"] = {name: strict(value) for name, value in properties.items()}
        if "additionalProperties" not in result and not result.get("x-kubernetes-preserve-unknown-fields"):
            result["additionalProperties"] = False
    if isinstance(result.get("additionalProperties"), dict):
        result["additionalProperties"] = strict(result["additionalProperties"])
    if isinstance(result.get("items"), dict):
        result["items"] = strict(result["items"])
    return result


def resource_schema(schema):
    result = strict(schema)
    if isinstance(result.get("properties"), dict):
        result["properties"] = {**result["properties"], **IDENTITY}
    return result


def crd_schemas(text):
    for document in yaml.load_all(text, Loader=LOADER):
        if not isinstance(document, dict) or document.get("kind") != "CustomResourceDefinition":
            continue
        spec = document.get("spec") or {}
        group = spec.get("group")
        kind = (spec.get("names") or {}).get("kind")
        for version in spec.get("versions") or []:
            schema = (version.get("schema") or {}).get("openAPIV3Schema")
            if group and kind and version.get("name") and isinstance(schema, dict):
                yield f"{group}/{kind.lower()}_{version['name']}.json", resource_schema(schema)


def write_schemas(rendered, directory):
    count = 0
    for name, schema in crd_schemas(Path(rendered).read_text(encoding="utf-8")):
        target = Path(directory, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(schema, default=str), encoding="utf-8")
        count += 1
    return count


def describe(resource):
    name = resource.get("name") or "?"
    return f"{resource.get('kind') or '?'} {name} ({resource.get('version') or '?'})"


def problems(resource):
    errors = resource.get("validationErrors") or []
    if errors:
        return "; ".join(f"{error.get('path') or '/'}: {error.get('msg')}" for error in errors)
    return resource.get("msg") or "no detail given"


def sort(result):
    invalid, skipped, valid = [], [], 0
    for resource in result.get("resources") or []:
        status = str(resource.get("status") or "").lower()
        if "invalid" in status or "error" in status:
            invalid.append(resource)
        elif "skipped" in status:
            if resource.get("kind") != "CustomResourceDefinition":
                skipped.append(resource)
        elif "valid" in status:
            valid += 1
    return invalid, skipped, valid


def report(path):
    text = Path(path).read_text(encoding="utf-8")
    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        print(f"::error title=Schema validation::kubeconform gave no result. {text[:300]}")
        return 1
    invalid, skipped, valid = sort(result)
    on_github = os.environ.get("GITHUB_ACTIONS") == "true"
    for resource in invalid:
        message = (
            f"the rendered {describe(resource)} does not match its schema: {problems(resource)}. "
            "Fix the template, the manifest or the value that produces this object."
        )
        print(f"[schema] {message}")
        if on_github:
            escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error title=schema::{escaped}")
    if skipped:
        kinds = sorted({f"{resource.get('kind')} ({resource.get('version')})" for resource in skipped})
        note = f"{len(skipped)} rendered object(s) have no schema and were not validated: {', '.join(kinds)}"
        print(f"note: {note}", file=sys.stderr)
        if on_github:
            print(f"::warning title=Schema validation::{note}")
    verdict = f"{valid} valid, {len(invalid)} invalid, {len(skipped)} without a schema"
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as target:
            target.write(f"\n### Schema validation\n\nOf the rendered objects, {verdict}.\n")
    if on_github:
        print(f"::notice title=Schema validation::{verdict}")
    else:
        print(f"schemas: {verdict}")
    return 1 if invalid else 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Turns the CRDs in rendered manifests into schemas for kubeconform, and reports what kubeconform found."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    crds = commands.add_parser("crds", help="write one schema per CRD version in the rendered manifests")
    crds.add_argument("rendered")
    crds.add_argument("directory")
    result = commands.add_parser("report", help="report the JSON result of kubeconform")
    result.add_argument("result")
    arguments = parser.parse_args(argv)
    if arguments.command == "crds":
        print(f"schemas: {write_schemas(arguments.rendered, arguments.directory)} taken from the rendered CRDs")
        return 0
    return report(arguments.result)


if __name__ == "__main__":
    sys.exit(main())
