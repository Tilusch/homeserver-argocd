#!/usr/bin/env python3
import argparse
import json
import os
import sys
from pathlib import Path

import rendered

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
    for document in rendered.documents(text):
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
    return "check schema availability and rerun kubeconform locally for details"


def sort(resources):
    invalid, skipped, valid = [], [], 0
    for resource in resources:
        status = str(resource.get("status") or "").lower().removeprefix("status")
        if status == "valid":
            valid += 1
        elif status == "skipped" or (status == "error" and "could not find schema" in (resource.get("msg") or "")):
            if resource.get("kind") != "CustomResourceDefinition":
                skipped.append(resource)
            elif status != "skipped":
                invalid.append(resource)
        else:
            invalid.append(resource)
    return invalid, skipped, valid


def report(path, expected=None):
    try:
        result = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = None
    resources = result.get("resources") if isinstance(result, dict) else None
    if not isinstance(resources, list) or not resources or not all(isinstance(item, dict) for item in resources):
        print("::error title=Schema validation::kubeconform gave no result. Check the rendered YAML and rerun.")
        return 1
    # kubeconform 0.7 emits a blank record for each empty YAML document between Helm templates.
    resources = [item for item in resources if any(item.get(k) != "" for k in ("kind", "name", "version", "status", "msg"))]
    if not resources:
        print("::error title=Schema validation::No rendered objects to validate.")
        return 1
    if expected is not None and len(resources) != expected:
        print(f"::error title=Schema validation::Expected {expected} results, received {len(resources)}. Rerun kubeconform.")
        return 1
    invalid, skipped, valid = sort(resources)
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
        note = f"{len(skipped)} rendered object(s) have no schema: {', '.join(kinds)}. Supply the CRD or a matching schema."
        print(f"::error title=Schema validation::{note}" if on_github else f"[schema] {note}")
    verdict = f"{valid} valid, {len(invalid)} invalid, {len(skipped)} without a schema"
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as target:
            target.write(f"\n### Schema validation\n\nOf the rendered objects, {verdict}.\n")
    if on_github:
        print(f"::notice title=Schema validation::{verdict}")
    else:
        print(f"schemas: {verdict}")
    return 1 if invalid or skipped else 0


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
    result.add_argument("rendered")
    arguments = parser.parse_args(argv)
    if arguments.command == "crds":
        print(f"schemas: {write_schemas(arguments.rendered, arguments.directory)} taken from the rendered CRDs")
        return 0
    documents = rendered.documents(Path(arguments.rendered).read_text(encoding="utf-8"))
    return report(arguments.result, expected=sum(document is not None for document in documents))


if __name__ == "__main__":
    sys.exit(main())
