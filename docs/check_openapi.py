"""Offline check of openapi.yaml: references, duplicate keys and this project's own conventions.

Usage: python docs/check_openapi.py     (needs PyYAML; exit code 1 if anything is wrong)
It does not replace a full OpenAPI 3.1 schema validator.
"""
import re
import sys
from pathlib import Path

import yaml

problems = []


class Loader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node):
    keys = [loader.construct_object(k, deep=True) for k, _ in node.value]
    for k, (key_node, _) in zip(keys, node.value):
        if keys.count(k) > 1:
            problems.append(f"line {key_node.start_mark.line + 1}: duplicate key {k}")
    return loader.construct_mapping(node, deep=True)


Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)
doc = yaml.load((Path(__file__).parent / "openapi.yaml").read_text(encoding="utf-8"), Loader)
refs = set()


def walk(node, path):
    if isinstance(node, dict):
        for key, value in node.items():
            if value is None:
                problems.append(f"{path}: empty value for {key!r} (unquoted comma?)")
            if key == "$ref":
                refs.add(value)
                target = doc
                for part in value[2:].split("/"):
                    target = target.get(part) if isinstance(target, dict) else None
                if target is None:
                    problems.append(f"{path}: broken reference {value}")
            walk(value, f"{path}/{key}")
        if isinstance(node.get("required"), list) and isinstance(node.get("properties"), dict):
            for name in set(node["required"]) - set(node["properties"]):
                problems.append(f"{path}: required property {name} is not defined")
        if isinstance(node.get("pattern"), str):
            re.compile(node["pattern"])
    elif isinstance(node, list):
        for i, value in enumerate(node):
            walk(value, f"{path}[{i}]")


walk(doc, "")

ids = []
for path, item in doc["paths"].items():
    for method, op in item.items():
        if method == "parameters":
            continue
        ids.append(op["operationId"])
        name, role, codes = op["operationId"], op["x-required-role"], op["responses"]
        worker, body = path.startswith("/worker/"), op.get("requestBody")
        if role not in ("public", "member", "admin", "worker"):
            problems.append(f"{name}: unknown role {role}")
        if worker != (op.get("security") == [{"workerToken": []}]) or worker != (role == "worker"):
            problems.append(f"{name}: worker role and worker security do not match")
        if "{id}" in path and {"$ref": "#/components/parameters/Id"} not in item.get("parameters", []):
            problems.append(f"{name}: id parameter is missing")
        uses_revision = "Revision" in str(body) + str(op.get("parameters"))
        for code, needed in {
            "401": role != "public" and name != "openEventStream",
            "403": role == "admin",
            "404": "{id}" in path and not worker,
            "409": uses_revision and name != "decideFaces",
            "422": body is not None,
        }.items():
            if needed and code not in codes:
                problems.append(f"{name}: response {code} is missing")
if len(ids) != len(set(ids)):
    problems.append("operationId values are not unique")

for group, entries in doc["components"].items():
    if group != "securitySchemes":
        for entry in entries:
            # EventAuth and Event are used by docs/events.md only.
            if f"#/components/{group}/{entry}" not in refs and entry not in ("EventAuth", "Event"):
                problems.append(f"unused component {group}/{entry}")

print("\n".join(problems) or f"OK: {len(ids)} operations, {len(doc['components']['schemas'])} schemas")
sys.exit(bool(problems))
