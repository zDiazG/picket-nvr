#!/usr/bin/env python3
"""Check the Watchpost contracts: JSON Schemas, their fixtures and the OpenAPI document.

  schemas/<name>.schema.json     JSON Schema 2020-12, checked as a schema
  fixtures/<name>/valid/*        must validate against schemas/<name>.schema.json
  fixtures/<name>/invalid/*      must fail to validate against it
  openapi/*.openapi.yaml         OpenAPI 3.1, checked as a specification

TOML fixtures are parsed with tomllib, which yields the same data a component
reads at start-up. JSON fixtures are parsed with json.

Exit status: 0 when every check passes, 1 with a list of problems otherwise.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate as validate_openapi

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_SUFFIX = ".schema.json"


def load_fixture(path: Path):
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".toml":
        return tomllib.loads(text)
    if path.suffix == ".json":
        return json.loads(text)
    raise ValueError(f"unsupported fixture type: {path}")


def schema_names(root: Path) -> list[str]:
    """Schema names relative to schemas/, without the suffix, e.g. storage/configuration."""
    base = root / "schemas"
    return sorted(str(p.relative_to(base))[: -len(SCHEMA_SUFFIX)] for p in base.rglob("*" + SCHEMA_SUFFIX))


def check_schemas(root: Path, problems: list[str]) -> dict[str, dict]:
    loaded: dict[str, dict] = {}
    ids: dict[str, str] = {}
    for name in schema_names(root):
        path = root / "schemas" / (name + SCHEMA_SUFFIX)
        try:
            schema = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            problems.append(f"{path.relative_to(root)}: not JSON: {exc}")
            continue
        if schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
            problems.append(f"{path.relative_to(root)}: $schema must name draft 2020-12")
        try:
            Draft202012Validator.check_schema(schema)
        except Exception as exc:  # jsonschema raises SchemaError with a message
            problems.append(f"{path.relative_to(root)}: invalid schema: {str(exc).splitlines()[0]}")
            continue
        schema_id = schema.get("$id")
        if not schema_id:
            problems.append(f"{path.relative_to(root)}: $id is required")
        elif schema_id in ids:
            problems.append(f"{path.relative_to(root)}: $id already used by {ids[schema_id]}")
        else:
            ids[schema_id] = str(path.relative_to(root))
        loaded[name] = schema
    if not loaded:
        problems.append("no schemas found under schemas/")
    return loaded


def check_fixtures(root: Path, schemas: dict[str, dict], problems: list[str]) -> None:
    for name, schema in schemas.items():
        validator = Draft202012Validator(schema)
        base = root / "fixtures" / name
        for kind in ("valid", "invalid"):
            folder = base / kind
            if not folder.is_dir():
                problems.append(f"fixtures/{name}/{kind}: directory is missing")
                continue
            files = sorted(p for p in folder.iterdir() if p.is_file())
            if not files:
                problems.append(f"fixtures/{name}/{kind}: no fixtures")
            for path in files:
                rel = path.relative_to(root)
                try:
                    data = load_fixture(path)
                except (ValueError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
                    problems.append(f"{rel}: cannot parse: {exc}")
                    continue
                errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
                if kind == "valid" and errors:
                    first = errors[0]
                    where = "/".join(str(p) for p in first.absolute_path) or "(root)"
                    problems.append(f"{rel}: expected valid, got {first.message} at {where}")
                if kind == "invalid" and not errors:
                    problems.append(f"{rel}: expected invalid, but it validates")


def check_fixture_dirs(root: Path, schemas: dict[str, dict], problems: list[str]) -> None:
    """Every fixture directory must belong to a schema."""
    fixtures = root / "fixtures"
    if not fixtures.is_dir():
        return
    for leaf in sorted(p for p in fixtures.rglob("valid") if p.is_dir()):
        name = str(leaf.parent.relative_to(fixtures))
        if name not in schemas:
            problems.append(f"fixtures/{name}: no schema schemas/{name}{SCHEMA_SUFFIX}")


def check_openapi(root: Path, problems: list[str]) -> None:
    documents = sorted((root / "openapi").glob("*.openapi.yaml"))
    if not documents:
        problems.append("no OpenAPI document under openapi/")
    for path in documents:
        rel = path.relative_to(root)
        try:
            spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            problems.append(f"{rel}: YAML error: {exc}")
            continue
        try:
            validate_openapi(spec)
        except Exception as exc:
            problems.append(f"{rel}: invalid OpenAPI 3.1: {str(exc).splitlines()[0]}")


METHODS = ("get", "put", "post", "patch", "delete")
ACCESS_KEYS = {"auth", "roles", "grants", "recent_sign_in", "filtered_by_grants"}
AUTH_STATES = {"none", "pending_session", "session"}
ROLES = {"admin", "operator", "viewer"}
GRANTS = {"view_live", "view_archive", "export", "ptz", "review"}
NODE_CALL = re.compile(r"^(storage|vision) (GET|PUT|POST|PATCH|DELETE) (/v1/\S+?)( \(planned\))?$")


def node_routes(root: Path, name: str) -> set[tuple[str, str]]:
    spec = yaml.safe_load((root / "openapi" / f"{name}.openapi.yaml").read_text(encoding="utf-8"))
    return {(method.upper(), path) for path, item in spec["paths"].items() for method in item if method in METHODS}


def check_hub_routes(root: Path, problems: list[str]) -> None:
    """Every hub operation says who may call it and which node routes it uses."""
    path = root / "openapi" / "hub.openapi.yaml"
    if not path.is_file():
        return
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    known = {"storage": node_routes(root, "storage"), "vision": node_routes(root, "vision")}
    operation_ids: set[str] = set()
    for route, item in spec["paths"].items():
        for method, op in item.items():
            if method not in METHODS:
                continue
            where = f"openapi/hub.openapi.yaml: {method.upper()} {route}"
            if op.get("operationId") in operation_ids:
                problems.append(f"{where}: operationId {op.get('operationId')} is not unique")
            operation_ids.add(op.get("operationId"))
            access = op.get("x-access")
            if not isinstance(access, dict) or access.get("auth") not in AUTH_STATES:
                problems.append(f"{where}: x-access with a known auth state is required")
                continue
            if set(access) - ACCESS_KEYS:
                problems.append(f"{where}: unknown x-access key {sorted(set(access) - ACCESS_KEYS)}")
            if not set(access.get("roles", [])) <= ROLES:
                problems.append(f"{where}: unknown role in x-access")
            if not set(access.get("grants", [])) <= GRANTS:
                problems.append(f"{where}: unknown grant action in x-access")
            security = op.get("security", spec.get("security", []))
            if (access["auth"] == "none") != (security == []):
                problems.append(f"{where}: auth none and an empty security list must go together")
            if method != "get" and access["auth"] != "none":
                if not any("csrfToken" in requirement for requirement in security):
                    problems.append(f"{where}: a route that changes state must require the CSRF token")
            if "{camera_id}" in route and not (access.get("grants") or access.get("filtered_by_grants") or access.get("roles") == ["admin"]):
                problems.append(f"{where}: a camera route needs a grant action, grant filtering or the admin role")
            if "{camera_id}" in route and "404" not in op["responses"]:
                problems.append(f"{where}: a camera route must answer 404 for an absent or ungranted camera")
            if access["auth"] != "none" and "401" not in op["responses"] and access["auth"] != "pending_session":
                problems.append(f"{where}: an authenticated route must declare 401")
            for call in op.get("x-node-call", []):
                match = NODE_CALL.match(call)
                if not match:
                    problems.append(f"{where}: x-node-call {call!r} is not '<role> <METHOD> <path>[ (planned)]'")
                elif not match.group(4) and (match.group(2), match.group(3)) not in known[match.group(1)]:
                    problems.append(f"{where}: x-node-call {call!r} names a route the {match.group(1)} document does not have")


def run(root: Path = ROOT) -> list[str]:
    problems: list[str] = []
    schemas = check_schemas(root, problems)
    check_fixture_dirs(root, schemas, problems)
    check_fixtures(root, schemas, problems)
    check_openapi(root, problems)
    check_hub_routes(root, problems)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT, help="contracts repository to check")
    args = parser.parse_args(argv)
    problems = run(args.root.resolve())
    for problem in problems:
        print(f"problem: {problem}", file=sys.stderr)
    if problems:
        print(f"contracts: {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print("contracts: all schemas, fixtures and the OpenAPI documents pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
