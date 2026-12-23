"""Which models go to a cloud provider, and what happens to them in an outage.

A prompt for a local model must stay on the machine. Every place that decides
where a model runs has to give the same answer: the cloud engine, MultiEngine
and the server's direct cloud router.
"""

from __future__ import annotations

import httpx
import pytest

from alp.core.config import ALPConfig
from alp.core.registry import EngineRegistry
from alp.core.types import Message, Role
from alp.engine import ModelListUnavailable, get_engine
from alp.engine.cloud import CloudEngine
from alp.engine.cloud_models import is_cloud_model
from alp.engine.multi import MultiEngine
from alp.engine.nim import NIMEngine
from alp.engine.ollama import OllamaEngine
from alp.engine.openai_compat_engines import VLLMEngine
from alp.server import cloud_router

_PROMPT = [Message(role=Role.USER, content="my private diary")]

LOCAL_MODELS = [
    # OpenAI's open-weight family, as Ollama, LM Studio and vLLM name it
    "gpt-oss",
    "gpt-oss:20b",
    "gpt-oss-20b",
    "GPT-OSS-120B",
    # Ollama tags with a vendor's name
    "deepseek-r1:8b",
    "minimax-m3:cloud",
    "gemini-3-flash-preview:cloud",
    # Distilled and merged models that mention a vendor
    "qwen3.5-claude-distill",
    "llama-gemini-merge",
    # Hugging Face files that Ollama pulled
    "hf.co/bartowski/DeepSeek-R1-GGUF:Q4_K_M",
]
CLOUD_MODELS = {
    "gpt-6.2-sol": "openai",
    "chatgpt-5-latest": "openai",
    "o3": "openai",
    "o4-mini": "openai",
    "claude-opus-5-5": "anthropic",
    "gemini-3.8-flash": "google",
    "MiniMax-M4": "minimax",
    "deepseek-v4-pro": "deepseek",
    "openrouter/openai/gpt-oss-20b": "openrouter",
    "openrouter/qwen/qwen3:free": "openrouter",
    "atlascloud/openai/gpt-oss-120b": "atlascloud",
    "codex/gpt-6-luna": "codex",
}


def _cloud_with_every_client() -> CloudEngine:
    engine = CloudEngine()
    for name in (
        "openai",
        "anthropic",
        "google",
        "openrouter",
        "atlascloud",
        "minimax",
        "deepseek",
        "codex",
    ):
        setattr(engine, f"_{name}_client", object())
    return engine


@pytest.mark.parametrize("model", LOCAL_MODELS)
def test_local_models_never_belong_to_a_cloud_provider(model: str) -> None:
    assert _cloud_with_every_client().can_serve(model) is False
    assert is_cloud_model(model) is False
    assert cloud_router.get_provider(model) is None


@pytest.mark.parametrize("model", CLOUD_MODELS)
def test_cloud_models_belong_to_their_provider_everywhere(model: str) -> None:
    cloud = _cloud_with_every_client()
    assert cloud.can_serve(model) is True
    assert is_cloud_model(model) is True
    assert cloud_router.get_provider(model) == CLOUD_MODELS[model]
    # MultiEngine sends it to the cloud engine although no list names it.
    cloud.list_models = lambda: []
    multi = MultiEngine([("cloud", cloud)])
    assert multi._engine_for(model) is cloud
    assert multi.served_by(model) == "cloud"


# A Hugging Face ID is ambiguous: a local server may own it, else OpenRouter's
# "vendor/model" form applies. It is never an ID of the vendor's own API.
@pytest.mark.parametrize(
    "model", ["deepseek-ai/DeepSeek-R1", "MiniMaxAI/MiniMax-M3", "openai/gpt-oss-20b"]
)
def test_a_hugging_face_id_is_not_the_vendors_own(model: str) -> None:
    assert _cloud_with_every_client().can_serve(model) is False
    assert cloud_router.get_provider(model) == "openrouter"


class _RecordingCloud(CloudEngine):
    """Every provider is configured; remembers the prompts that reach it."""

    def __init__(self) -> None:
        super().__init__()
        self._openai_client = object()
        self.prompts: list[str] = []

    def generate(self, messages, *, model, **kwargs):
        self.prompts.append(messages[-1].content)
        return {"content": "from the cloud", "usage": {}}


def _local_engine(kind: type, handler) -> object:
    engine = kind(host="http://testhost:1")
    engine._client.close()
    engine._client = httpx.Client(
        base_url="http://testhost:1", transport=httpx.MockTransport(handler)
    )
    return engine


_MODEL_LISTS = [
    (OllamaEngine, {"models": [{"name": "gpt-oss:20b"}]}, {"models": []}),
    (VLLMEngine, {"data": [{"id": "gpt-oss:20b"}]}, {"data": []}),
    (NIMEngine, {"data": [{"id": "gpt-oss:20b"}]}, {"data": []}),
]


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def _reset(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadError("reset", request=request)


_OUTAGES = {
    "refused": _refused,
    "reset": _reset,
    "restarting": lambda request: httpx.Response(503),
    "proxy page": lambda request: httpx.Response(200, text="<html>proxy</html>"),
}


@pytest.mark.parametrize(("kind", "listed", "empty"), _MODEL_LISTS)
@pytest.mark.parametrize("outage", _OUTAGES)
def test_an_outage_is_not_an_empty_model_list(kind, listed, empty, outage) -> None:
    down = _local_engine(kind, _OUTAGES[outage]).list_models()
    assert down == []
    assert isinstance(down, ModelListUnavailable)

    up = _local_engine(kind, lambda request: httpx.Response(200, json=empty))
    assert up.list_models() == []
    assert not isinstance(up.list_models(), ModelListUnavailable)


# Regression: a prompt for the local gpt-oss:20b went to OpenAI while the local
# engine restarted.
@pytest.mark.parametrize(("kind", "listed", "empty"), _MODEL_LISTS)
def test_a_local_model_keeps_its_engine_during_an_outage(kind, listed, empty) -> None:
    state = {"up": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["up"]:
            return httpx.Response(200, json=listed)
        raise httpx.ConnectError("refused", request=request)

    local, cloud = _local_engine(kind, handler), _RecordingCloud()
    multi = MultiEngine([("local", local), ("cloud", cloud)])
    state["up"] = False
    multi.list_models()

    assert multi.engine_key_for("gpt-oss:20b") == "local"
    assert multi.served_by("gpt-oss:20b") == "local"
    with pytest.raises(Exception, match="not reachable"):
        multi.generate(_PROMPT, model="gpt-oss:20b")
    assert cloud.prompts == []


def test_an_unlisted_local_model_is_refused_instead_of_sent_to_the_cloud() -> None:
    local, cloud = _local_engine(OllamaEngine, _refused), _RecordingCloud()
    multi = MultiEngine([("ollama", local), ("cloud", cloud)])

    with pytest.raises(ValueError, match="not found in any engine"):
        multi.generate(_PROMPT, model="gpt-oss:20b")
    assert cloud.prompts == []


def test_engine_selection_does_not_replace_a_local_engine_by_the_cloud(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    EngineRegistry.register_value("ollama", OllamaEngine)
    EngineRegistry.register_value("cloud", CloudEngine)
    monkeypatch.setattr(OllamaEngine, "health", lambda self: False)
    monkeypatch.setattr(
        EngineRegistry, "keys", classmethod(lambda cls: ("ollama", "cloud"))
    )
    config = ALPConfig()
    config.engine.default = "ollama"

    assert get_engine(config, model="gpt-oss:20b") is None
    chosen = get_engine(config, model="gpt-6.2-sol")
    assert chosen is not None and chosen[0] == "cloud"
