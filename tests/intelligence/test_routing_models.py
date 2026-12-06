"""Tests for the router with model catalog via canonical imports."""

from __future__ import annotations

from alp.core.types import RoutingContext
from alp.intelligence.model_catalog import register_builtin_models
from alp.learning.routing.router import (
    HeuristicRouter,
    build_routing_context,
)


def _setup_models() -> None:
    register_builtin_models()


class TestRouterWithModels:
    def test_short_query(self) -> None:
        _setup_models()
        router = HeuristicRouter(
            available_models=["qwen3.5:9b", "gpt-oss:120b"],
        )
        ctx = RoutingContext(query="hi", query_length=2)
        assert router.select_model(ctx) == "qwen3.5:9b"

    def test_code_query(self) -> None:
        _setup_models()
        router = HeuristicRouter(
            available_models=["qwen3.5:9b", "gpt-oss:120b"],
        )
        ctx = build_routing_context("def merge_sort(arr):")
        assert router.select_model(ctx) == "gpt-oss:120b"
