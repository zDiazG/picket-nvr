"""A small JSON Schema checker for the subset the contracts schemas use.

The node has no dependencies, so tests carry their own checker. It supports type, enum,
const, pattern, minimum, maximum, exclusiveMinimum, minLength, maxLength, minItems,
maxItems, uniqueItems, required, properties, additionalProperties, items, allOf,
if/then/not and local $ref. ``format`` is not checked.
"""

from __future__ import annotations

import re
from typing import Any


class Invalid(ValueError):
    pass


def _type_ok(kind: str, value: Any) -> bool:
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return False


def check(value: Any, schema: dict, root: dict | None = None, where: str = "$") -> None:
    """Raise Invalid when value breaks schema."""
    root = root or schema
    if "$ref" in schema:
        target: Any = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            target = target[part]
        check(value, target, root, where)
    if "type" in schema and not _type_ok(schema["type"], value):
        raise Invalid(f"{where}: expected {schema['type']}")
    if "const" in schema and (value != schema["const"] or isinstance(value, bool) != isinstance(schema["const"], bool)):
        raise Invalid(f"{where}: must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        raise Invalid(f"{where}: not in enum")
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise Invalid(f"{where}: does not match pattern")
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 1 << 62):
            raise Invalid(f"{where}: length")
    if _type_ok("number", value):
        if "minimum" in schema and value < schema["minimum"]:
            raise Invalid(f"{where}: below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            raise Invalid(f"{where}: above maximum")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            raise Invalid(f"{where}: not above exclusive minimum")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 1 << 62):
            raise Invalid(f"{where}: item count")
        if schema.get("uniqueItems") and len({repr(v) for v in value}) != len(value):
            raise Invalid(f"{where}: repeated items")
        if "items" in schema:
            for number, item in enumerate(value):
                check(item, schema["items"], root, f"{where}[{number}]")
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                raise Invalid(f"{where}: lacks {name}")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = set(value) - set(properties)
            if extra:
                raise Invalid(f"{where}: unknown {sorted(extra)}")
        for name, item in value.items():
            if name in properties:
                check(item, properties[name], root, f"{where}.{name}")
    for sub in schema.get("allOf", []):
        check(value, sub, root, where)
    if "if" in schema:
        try:
            check(value, schema["if"], root, where)
            matched = True
        except Invalid:
            matched = False
        if matched and "then" in schema:
            check(value, schema["then"], root, where)
    if "not" in schema:
        try:
            check(value, schema["not"], root, where)
        except Invalid:
            pass
        else:
            raise Invalid(f"{where}: matches a forbidden shape")
