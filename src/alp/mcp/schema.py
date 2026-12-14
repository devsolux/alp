"""Bounded JSON Schema checks for MCP tool schemas and values.

MCP tool ``inputSchema`` and ``outputSchema`` use JSON Schema 2020-12 unless
they name another dialect in ``$schema``. ALP has no general JSON Schema
library in its core dependencies, so this module checks the structural
vocabulary tool schemas use in practice and ignores the rest:

* ``type`` (a name or a list), ``enum``, ``const``;
* objects: ``properties``, ``required``, ``additionalProperties``;
* arrays: ``items``, ``prefixItems``, ``minItems``, ``maxItems``;
* strings: ``minLength``, ``maxLength``;
* numbers: ``minimum``, ``maximum``, ``exclusiveMinimum``,
  ``exclusiveMaximum``;
* ``allOf``, ``anyOf``, ``oneOf``, ``not`` and local ``$ref`` pointers
  (``#``, ``#/$defs/...``, ``#/definitions/...``).

Other keywords (``pattern``, ``format``, ``patternProperties``,
``dependentSchemas``, ...) are not evaluated: a value they would reject is
accepted here. ``pattern`` is skipped on purpose, because a remote schema's
regular expression could make validation itself expensive.

Safety limits: a schema naming an unsupported dialect, or any ``$ref`` that
is not a local pointer, is refused (nothing is ever fetched); evaluation
stops at a fixed depth and step budget.
"""

from __future__ import annotations

import math
from typing import Any

# ``$schema`` values accepted. Absent means 2020-12.
SUPPORTED_DIALECTS = frozenset(
    {
        "https://json-schema.org/draft/2020-12/schema",
        "https://json-schema.org/draft/2020-12/schema#",
        "http://json-schema.org/draft-07/schema",
        "http://json-schema.org/draft-07/schema#",
    }
)
MAX_DEPTH = 32
MAX_STEPS = 20_000

_TYPE_NAMES = frozenset(
    {"object", "array", "string", "number", "integer", "boolean", "null"}
)


class _Budget:
    def __init__(self) -> None:
        self.steps = 0

    def spend(self) -> None:
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise _TooComplex


class _TooComplex(Exception):
    pass


def check_schema(schema: Any, *, root_object: bool = True) -> str | None:
    """Return why *schema* is unusable as a tool schema, or ``None``.

    With *root_object*, the root must be an object schema (``type:
    "object"``), as MCP requires for ``inputSchema`` and ``outputSchema``.
    """
    if not isinstance(schema, dict):
        return "the schema is not an object"
    dialect = schema.get("$schema")
    if dialect is not None and dialect not in SUPPORTED_DIALECTS:
        return "the schema uses an unsupported JSON Schema dialect"
    if root_object and schema.get("type") != "object":
        return 'the schema root must have type "object"'
    try:
        problem = _check_node(schema, schema, 0, _Budget())
    except _TooComplex:
        return "the schema is too complex"
    return problem


def _check_node(
    node: Any, root: dict[str, Any], depth: int, budget: _Budget
) -> str | None:
    budget.spend()
    if depth > MAX_DEPTH:
        return "the schema is nested too deeply"
    if isinstance(node, bool):
        return None
    if not isinstance(node, dict):
        return "a subschema is not an object"
    ref = node.get("$ref")
    if ref is not None:
        if not isinstance(ref, str) or not ref.startswith("#"):
            return "the schema references an external document"
        if _resolve(root, ref) is _MISSING:
            return f"the schema reference {ref[:80]!r} does not resolve"
    kind = node.get("type")
    kinds = kind if isinstance(kind, list) else [kind] if kind is not None else []
    for name in kinds:
        if name not in _TYPE_NAMES:
            return "the schema names an unknown type"
    for key in ("properties", "$defs", "definitions"):
        children = node.get(key)
        if children is None:
            continue
        if not isinstance(children, dict):
            return f"{key} must be an object"
        for child in children.values():
            problem = _check_node(child, root, depth + 1, budget)
            if problem:
                return problem
    required = node.get("required")
    if required is not None and (
        not isinstance(required, list)
        or not all(isinstance(item, str) for item in required)
    ):
        return "required must be a list of names"
    items = node.get("items")
    if isinstance(items, list):
        # draft-07 tuple form; 2020-12 spells it prefixItems.
        for child in items:
            problem = _check_node(child, root, depth + 1, budget)
            if problem:
                return problem
    for key in ("additionalProperties", "not") + (
        () if isinstance(items, list) else ("items",)
    ):
        child = node.get(key)
        if child is not None:
            problem = _check_node(child, root, depth + 1, budget)
            if problem:
                return problem
    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        children = node.get(key)
        if children is None:
            continue
        if not isinstance(children, list) or not children:
            return f"{key} must be a non-empty list"
        for child in children:
            problem = _check_node(child, root, depth + 1, budget)
            if problem:
                return problem
    return None


_MISSING = object()


def _resolve(root: dict[str, Any], ref: str) -> Any:
    """Resolve a local JSON pointer such as ``#/$defs/item``."""
    if ref == "#":
        return root
    if not ref.startswith("#/"):
        return _MISSING
    node: Any = root
    for raw in ref[2:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return _MISSING
    return node


def validate(value: Any, schema: Any) -> str | None:
    """Return the first reason *value* does not match *schema*, or ``None``.

    *schema* must have passed :func:`check_schema`.
    """
    if not isinstance(schema, dict):
        return None
    try:
        return _validate(value, schema, schema, "", 0, _Budget())
    except _TooComplex:
        return "the value is too complex to check"


def _type_matches(value: Any, name: str) -> bool:
    if name == "null":
        return value is None
    if name == "boolean":
        return isinstance(value, bool)
    if name == "string":
        return isinstance(value, str)
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if isinstance(value, bool):
        return False
    if name == "integer":
        if isinstance(value, int):
            return True
        return isinstance(value, float) and math.isfinite(value) and value.is_integer()
    if name == "number":
        return isinstance(value, int) or (
            isinstance(value, float) and math.isfinite(value)
        )
    return False


def _equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    return left == right


def _where(path: str) -> str:
    return path or "the value"


def _validate(
    value: Any,
    node: Any,
    root: dict[str, Any],
    path: str,
    depth: int,
    budget: _Budget,
) -> str | None:
    budget.spend()
    if depth > MAX_DEPTH:
        raise _TooComplex
    if node is True:
        return None
    if node is False:
        return f"{_where(path)} is not allowed"
    if not isinstance(node, dict):
        return None
    ref = node.get("$ref")
    if isinstance(ref, str):
        target = _resolve(root, ref)
        if target is _MISSING:
            return f"{_where(path)}: unresolved schema reference"
        problem = _validate(value, target, root, path, depth + 1, budget)
        if problem:
            return problem

    kind = node.get("type")
    if kind is not None:
        kinds = kind if isinstance(kind, list) else [kind]
        if not any(_type_matches(value, name) for name in kinds):
            return f"{_where(path)} must be {' or '.join(map(str, kinds))}"
    if "const" in node and not _equal(value, node["const"]):
        return f"{_where(path)} must equal the constant value"
    enum = node.get("enum")
    if isinstance(enum, list) and not any(_equal(value, item) for item in enum):
        shown = ", ".join(str(item) for item in enum[:10])
        return f"{_where(path)} must be one of: {shown}"

    if isinstance(value, dict):
        problem = _validate_object(value, node, root, path, depth, budget)
        if problem:
            return problem
    elif isinstance(value, list):
        problem = _validate_array(value, node, root, path, depth, budget)
        if problem:
            return problem
    elif isinstance(value, str):
        min_length = node.get("minLength")
        if _is_count(min_length) and len(value) < min_length:
            return f"{_where(path)} is shorter than {min_length} characters"
        max_length = node.get("maxLength")
        if _is_count(max_length) and len(value) > max_length:
            return f"{_where(path)} is longer than {max_length} characters"
    elif _type_matches(value, "number"):
        problem = _validate_number(value, node, path)
        if problem:
            return problem

    for child in node.get("allOf") or []:
        problem = _validate(value, child, root, path, depth + 1, budget)
        if problem:
            return problem
    any_of = node.get("anyOf")
    if isinstance(any_of, list) and any_of:
        if all(
            _validate(value, child, root, path, depth + 1, budget) for child in any_of
        ):
            return f"{_where(path)} matches none of the allowed shapes"
    one_of = node.get("oneOf")
    if isinstance(one_of, list) and one_of:
        matches = sum(
            1
            for child in one_of
            if not _validate(value, child, root, path, depth + 1, budget)
        )
        if matches != 1:
            return f"{_where(path)} must match exactly one allowed shape"
    if "not" in node and not _validate(
        value, node["not"], root, path, depth + 1, budget
    ):
        return f"{_where(path)} matches a forbidden shape"
    return None


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_bound(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _validate_number(value: Any, node: dict[str, Any], path: str) -> str | None:
    minimum = node.get("minimum")
    if _is_bound(minimum) and value < minimum:
        return f"{_where(path)} must be at least {minimum}"
    maximum = node.get("maximum")
    if _is_bound(maximum) and value > maximum:
        return f"{_where(path)} must be at most {maximum}"
    exclusive_min = node.get("exclusiveMinimum")
    if _is_bound(exclusive_min) and value <= exclusive_min:
        return f"{_where(path)} must be greater than {exclusive_min}"
    exclusive_max = node.get("exclusiveMaximum")
    if _is_bound(exclusive_max) and value >= exclusive_max:
        return f"{_where(path)} must be less than {exclusive_max}"
    return None


def _validate_object(
    value: dict[str, Any],
    node: dict[str, Any],
    root: dict[str, Any],
    path: str,
    depth: int,
    budget: _Budget,
) -> str | None:
    for name in node.get("required") or []:
        if isinstance(name, str) and name not in value:
            return f"{_where(path)}: missing required property '{name[:80]}'"
    properties = node.get("properties")
    properties = properties if isinstance(properties, dict) else {}
    additional = node.get("additionalProperties", True)
    for key, item in value.items():
        child_path = f"{path}.{key}" if path else str(key)
        if key in properties:
            problem = _validate(
                item, properties[key], root, child_path, depth + 1, budget
            )
        elif additional is False:
            return f"{_where(path)}: unexpected property '{str(key)[:80]}'"
        elif isinstance(additional, dict):
            problem = _validate(item, additional, root, child_path, depth + 1, budget)
        else:
            problem = None
        if problem:
            return problem
    return None


def _validate_array(
    value: list[Any],
    node: dict[str, Any],
    root: dict[str, Any],
    path: str,
    depth: int,
    budget: _Budget,
) -> str | None:
    min_items = node.get("minItems")
    if _is_count(min_items) and len(value) < min_items:
        return f"{_where(path)} needs at least {min_items} items"
    max_items = node.get("maxItems")
    if _is_count(max_items) and len(value) > max_items:
        return f"{_where(path)} allows at most {max_items} items"
    prefix = node.get("prefixItems")
    items = node.get("items")
    if isinstance(items, list):
        # draft-07 tuple form: positional schemas, then additionalItems.
        prefix, items = items, node.get("additionalItems")
    prefix = prefix if isinstance(prefix, list) else []
    for index, item in enumerate(value[: len(prefix)]):
        problem = _validate(
            item, prefix[index], root, f"{path}[{index}]", depth + 1, budget
        )
        if problem:
            return problem
    if isinstance(items, dict | bool):
        for index in range(len(prefix), len(value)):
            problem = _validate(
                value[index], items, root, f"{path}[{index}]", depth + 1, budget
            )
            if problem:
                return problem
    return None


__all__ = ["SUPPORTED_DIALECTS", "check_schema", "validate"]
