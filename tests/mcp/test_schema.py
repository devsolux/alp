"""The bounded JSON Schema subset in ``alp.mcp.schema``."""

from __future__ import annotations

import pytest

from alp.mcp.schema import MAX_DEPTH, check_schema, validate

OBJ = {"type": "object"}


class TestCheckSchema:
    @pytest.mark.parametrize(
        "schema",
        [
            OBJ,
            {"type": "object", "properties": {"a": {"type": "string"}}},
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
            },
            {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object"},
            {
                "type": "object",
                "$defs": {"s": {"type": "string"}},
                "properties": {"a": {"$ref": "#/$defs/s"}},
            },
            {
                "type": "object",
                "properties": {"t": {"type": "array", "items": [{"type": "string"}]}},
            },
        ],
    )
    def test_accepts(self, schema):
        assert check_schema(schema) is None

    @pytest.mark.parametrize(
        ("schema", "needle"),
        [
            ("x", "not an object"),
            ({"type": "array"}, "object"),
            ({}, "object"),
            ({"$schema": "https://example.com/dialect", "type": "object"}, "dialect"),
            ({"type": "object", "$ref": "https://evil.test/s.json"}, "external"),
            (
                {"type": "object", "properties": {"a": {"$ref": "#/$defs/nope"}}},
                "resolve",
            ),
            (
                {"type": "object", "properties": {"a": {"type": "weird"}}},
                "unknown type",
            ),
            ({"type": "object", "properties": []}, "properties"),
            ({"type": "object", "required": "a"}, "required"),
            ({"type": "object", "anyOf": []}, "anyOf"),
        ],
    )
    def test_refuses(self, schema, needle):
        problem = check_schema(schema)
        assert problem and needle in problem

    def test_depth_limit(self):
        schema: dict = {"type": "object"}
        node = schema
        for _ in range(MAX_DEPTH + 5):
            child: dict = {"type": "object"}
            node["properties"] = {"a": child}
            node = child
        assert check_schema(schema)

    def test_non_object_root_allowed_when_not_required(self):
        assert check_schema({"type": "string"}, root_object=False) is None


class TestValidate:
    SCHEMA = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 5},
            "n": {"type": "integer", "minimum": 0, "exclusiveMaximum": 10},
            "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
            "mode": {"enum": ["a", "b"]},
            "flag": {"type": "boolean"},
            "fixed": {"const": 1},
        },
        "required": ["name"],
        "additionalProperties": False,
    }

    def test_valid(self):
        value = {
            "name": "x",
            "n": 3,
            "tags": ["a"],
            "mode": "a",
            "flag": True,
            "fixed": 1,
        }
        assert validate(value, self.SCHEMA) is None

    @pytest.mark.parametrize(
        ("value", "needle"),
        [
            ({}, "missing required property 'name'"),
            ({"name": ""}, "shorter"),
            ({"name": "toolong"}, "longer"),
            ({"name": "x", "n": -1}, "at least"),
            ({"name": "x", "n": 10}, "less than"),
            ({"name": "x", "n": 1.5}, "must be integer"),
            ({"name": "x", "n": True}, "must be integer"),
            ({"name": "x", "tags": ["a", "b", "c"]}, "at most"),
            ({"name": "x", "tags": [1]}, "must be string"),
            ({"name": "x", "mode": "c"}, "one of"),
            ({"name": "x", "fixed": True}, "constant"),
            ({"name": "x", "extra": 1}, "unexpected property 'extra'"),
            ([], "must be object"),
        ],
    )
    def test_invalid(self, value, needle):
        problem = validate(value, self.SCHEMA)
        assert problem and needle in problem

    def test_combinators_and_refs(self):
        schema = {
            "type": "object",
            "$defs": {"pos": {"type": "integer", "minimum": 1}},
            "properties": {
                "a": {"anyOf": [{"type": "string"}, {"$ref": "#/$defs/pos"}]},
                "b": {"oneOf": [{"type": "integer"}, {"type": "number"}]},
                "c": {"not": {"type": "null"}},
                "d": {"allOf": [{"type": "string"}, {"minLength": 2}]},
            },
        }
        assert validate({"a": "x", "c": 1, "d": "ab"}, schema) is None
        assert validate({"a": 0}, schema)
        assert validate({"b": 1}, schema)  # matches both
        assert validate({"c": None}, schema)
        assert validate({"d": "a"}, schema)

    def test_pattern_and_format_are_not_evaluated(self):
        schema = {
            "type": "object",
            "properties": {
                "e": {"type": "string", "pattern": "^x$", "format": "email"}
            },
        }
        assert validate({"e": "anything"}, schema) is None

    def test_self_reference_is_bounded(self):
        schema = {"type": "object", "properties": {"a": {"$ref": "#"}}}
        assert check_schema(schema) is None
        value: dict = {}
        node = value
        for _ in range(MAX_DEPTH + 5):
            node["a"] = {}
            node = node["a"]
        assert validate(value, schema) == "the value is too complex to check"
