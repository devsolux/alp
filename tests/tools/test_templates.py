"""Tests for MCP templates (Phase 16.3)."""

from __future__ import annotations

import json

import pytest

from alp.tools.templates.loader import ToolTemplate, discover_templates

BUILTIN = {template.spec.name: template for template in discover_templates()}

# A call of each built-in template and its correct answer.
BUILTIN_ANSWERS = [
    ("json_transform", {"input": '{"a":[1]}'}, json.dumps({"a": [1]}, indent=2)),
    ("text_length", {"input": "héllo"}, "5"),
    ("text_lower", {"input": "Hello"}, "hello"),
    ("text_reverse", {"input": "abc"}, "cba"),
    ("text_upper", {"input": "Hello"}, "HELLO"),
    ("unit_convert", {"value": 5, "from_unit": "ft", "to_unit": "in"}, "60.0"),
]


class TestToolTemplate:
    def test_create_template(self):
        template = ToolTemplate(
            {
                "name": "test_tool",
                "description": "A test tool",
                "action": {"type": "transform", "transform": "upper"},
            }
        )
        assert template.spec.name == "test_tool"

    def test_execute_upper_transform(self):
        template = ToolTemplate(
            {
                "name": "upper",
                "description": "Uppercase",
                "action": {"type": "transform", "transform": "upper"},
            }
        )
        result = template.execute(input="hello")
        assert result.success
        assert result.content == "HELLO"

    def test_execute_lower_transform(self):
        template = ToolTemplate(
            {
                "name": "lower",
                "description": "Lowercase",
                "action": {"type": "transform", "transform": "lower"},
            }
        )
        result = template.execute(input="HELLO")
        assert result.success
        assert result.content == "hello"

    def test_execute_reverse_transform(self):
        template = ToolTemplate(
            {
                "name": "reverse",
                "description": "Reverse",
                "action": {"type": "transform", "transform": "reverse"},
            }
        )
        result = template.execute(input="hello")
        assert result.success
        assert result.content == "olleh"

    def test_execute_length_transform(self):
        template = ToolTemplate(
            {
                "name": "length",
                "description": "Length",
                "action": {"type": "transform", "transform": "length"},
            }
        )
        result = template.execute(input="hello")
        assert result.success
        assert result.content == "5"

    def test_execute_json_pretty_transform(self):
        template = ToolTemplate(
            {
                "name": "json",
                "description": "JSON pretty",
                "action": {"type": "transform", "transform": "json_pretty"},
            }
        )
        result = template.execute(input='{"a":1}')
        assert result.success
        assert '"a": 1' in result.content

    def test_execute_json_pretty_invalid(self):
        template = ToolTemplate(
            {
                "name": "json",
                "description": "JSON pretty",
                "action": {"type": "transform", "transform": "json_pretty"},
            }
        )
        result = template.execute(input="not json")
        assert not result.success

    def test_execute_python_action(self):
        template = ToolTemplate(
            {
                "name": "py",
                "description": "Python",
                "action": {"type": "python", "expression": "str(len(input))"},
            }
        )
        result = template.execute(input="hello")
        assert result.success
        assert result.content == "5"

    def test_execute_identity_transform(self):
        template = ToolTemplate(
            {
                "name": "identity",
                "description": "Identity",
                "action": {"type": "transform", "transform": "identity"},
            }
        )
        result = template.execute(input="unchanged")
        assert result.success
        assert result.content == "unchanged"

    def test_unknown_action_type(self):
        template = ToolTemplate(
            {
                "name": "bad",
                "description": "Bad",
                "action": {"type": "unknown"},
            }
        )
        result = template.execute()
        assert not result.success

    def test_template_metadata(self):
        template = ToolTemplate(
            {
                "name": "test",
                "description": "test",
                "action": {"type": "transform"},
            }
        )
        assert template.spec.metadata.get("template") is True


class TestDiscoverTemplates:
    @pytest.mark.parametrize(
        ("name", "params", "answer"),
        BUILTIN_ANSWERS,
        ids=[name for name, _, _ in BUILTIN_ANSWERS],
    )
    def test_builtin_gives_the_right_answer(self, name, params, answer):
        result = BUILTIN[name].execute(**params)
        assert (result.success, result.content) == (True, answer)

    def test_every_builtin_has_a_checked_answer(self):
        """Regression: five templates returned a wrong answer with success."""
        assert BUILTIN.keys() == {name for name, _, _ in BUILTIN_ANSWERS}

    def test_discover_nonexistent_dir(self, tmp_path):
        templates = discover_templates(tmp_path / "nonexistent")
        assert templates == []

    def test_discover_custom_dir(self, tmp_path):
        # Create a custom template
        toml_content = """
[tool]
name = "custom"
description = "Custom tool"
[tool.action]
type = "transform"
transform = "upper"
"""
        (tmp_path / "custom.toml").write_text(toml_content)
        templates = discover_templates(tmp_path)
        assert len(templates) == 1
        assert templates[0].spec.name == "custom"


class TestUnitConvert:
    @staticmethod
    def _convert(value, from_unit, to_unit):
        return BUILTIN["unit_convert"].execute(
            value=value, from_unit=from_unit, to_unit=to_unit
        )

    @pytest.mark.parametrize(
        ("value", "from_unit", "to_unit", "expected"),
        [
            (1, "km", "m", 1000),
            (1, "mi", "km", 1.609344),
            (1, "yd", "ft", 3),
            (2.54, "cm", "in", 1),
            (250, "mm", "m", 0.25),
            (1, "lb", "kg", 0.45359237),
            (16, "oz", "lb", 1),
            (1500, "g", "kg", 1.5),
            (212, "F", "C", 100),
            (-40, "C", "F", -40),
            (0, "K", "C", -273.15),
            (20, "C", "K", 293.15),
            (7, "m", "m", 7),
        ],
    )
    def test_conversions(self, value, from_unit, to_unit, expected):
        result = self._convert(value, from_unit, to_unit)
        assert result.success
        assert float(result.content) == pytest.approx(expected)

    @pytest.mark.parametrize(
        ("from_unit", "to_unit"), [("km", "kg"), ("kg", "C"), ("C", "m"), ("x", "m")]
    )
    def test_units_of_another_kind_fail(self, from_unit, to_unit):
        assert not self._convert(1, from_unit, to_unit).success

    def test_the_units_it_offers_all_work(self):
        properties = BUILTIN["unit_convert"].spec.parameters["properties"]
        assert properties["from_unit"]["enum"] == properties["to_unit"]["enum"]
        for unit in properties["from_unit"]["enum"]:
            result = self._convert(3, unit, unit)
            assert result.success and float(result.content) == pytest.approx(3)
