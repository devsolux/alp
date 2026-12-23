"""Tests for config key validation."""

from __future__ import annotations

from types import NoneType, UnionType
from typing import get_args, get_origin

import pytest

from alp.core.config import validate_config_key


class TestValidateConfigKey:
    def test_valid_engine_default(self):
        field_type = validate_config_key("engine.default")
        assert field_type is str

    def test_valid_engine_ollama_host(self):
        field_type = validate_config_key("engine.ollama.host")
        assert field_type is str

    def test_valid_intelligence_temperature(self):
        field_type = validate_config_key("intelligence.temperature")
        assert field_type is float

    def test_valid_intelligence_max_tokens(self):
        field_type = validate_config_key("intelligence.max_tokens")
        assert field_type is int

    def test_valid_agent_default_agent(self):
        field_type = validate_config_key("agent.default_agent")
        assert field_type is str

    def test_invalid_top_level_key(self):
        with pytest.raises(ValueError, match="Unknown config key"):
            validate_config_key("nonexistent.foo")

    def test_invalid_nested_key(self):
        with pytest.raises(ValueError, match="Unknown config key"):
            validate_config_key("engine.olllama.host")

    def test_invalid_leaf_key(self):
        with pytest.raises(ValueError, match="Unknown config key"):
            validate_config_key("engine.ollama.nonexistent")

    def test_empty_key(self):
        with pytest.raises(ValueError):
            validate_config_key("")

    def test_single_segment(self):
        with pytest.raises(ValueError):
            validate_config_key("engine")

    def test_hardware_key_rejected(self):
        """Hardware is auto-detected, not user-settable."""
        with pytest.raises(ValueError, match="Unknown config key"):
            validate_config_key("hardware.cpu_count")

    def test_nested_dataclass_section_is_not_settable(self):
        with pytest.raises(ValueError, match="names a section") as exc_info:
            validate_config_key("engine.ollama")

        assert "engine.ollama.host" in str(exc_info.value)

    def test_list_of_dataclasses_is_not_settable(self):
        with pytest.raises(ValueError, match="names a section"):
            validate_config_key("skills.sources")

    def test_plain_list_leaf_remains_settable(self):
        field_type = validate_config_key("digest.sections")

        assert get_origin(field_type) is list
        assert get_args(field_type) == (str,)

    def test_every_settable_key_resolves_to_a_runtime_type(self):
        """Postponed annotations resolve through typing.get_type_hints.

        Covers every leaf under every settable section, including classes
        defined outside alp.core.config, so no key raises NameError or
        comes back as a raw annotation string.
        """
        from dataclasses import fields, is_dataclass

        from alp.core.config import _SETTABLE_SECTIONS, ALPConfig, _config_field_types

        top = _config_field_types(ALPConfig)
        pending = [(name, top[name]) for name in _SETTABLE_SECTIONS]
        checked = 0
        while pending:
            prefix, cls = pending.pop()
            if not is_dataclass(cls):
                continue
            hints = _config_field_types(cls)
            for fld in fields(cls):
                key = f"{prefix}.{fld.name}"
                try:
                    resolved = validate_config_key(key)
                except ValueError as exc:
                    assert "names a section" in str(exc), key
                    pending.append((key, hints[fld.name]))
                    continue
                assert not isinstance(resolved, str), key
                # A setting that can be unset resolves to the type of its value.
                expected = hints[fld.name]
                if get_origin(expected) is UnionType:
                    (expected,) = set(get_args(expected)) - {NoneType}
                assert resolved == expected, key
                checked += 1

        assert checked > 100
        assert validate_config_key("intelligence.top_p") is float
