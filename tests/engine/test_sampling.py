"""Sampling options reach the provider under its own name, or not at all."""

from __future__ import annotations

import json
import sys
from types import ModuleType, SimpleNamespace
from unittest import mock

import httpx
import pytest

from alp.core.config import IntelligenceConfig
from alp.core.types import Message, Role
from alp.engine import configured_sampling
from alp.engine.cloud import CloudEngine
from alp.engine.litellm import LiteLLMEngine
from alp.engine.ollama import OllamaEngine
from alp.engine.openai_compat_engines import (
    LemonadeEngine,
    LlamaCppEngine,
    LMStudioEngine,
    VLLMEngine,
)

_PROMPT = [Message(role=Role.USER, content="hi")]
_OPTIONS = {
    "top_p": 0.22,
    "top_k": 3,
    "min_p": 0.05,
    "repetition_penalty": 1.33,
    "frequency_penalty": 0.1,
    "presence_penalty": 0.2,
    "stop": ["END"],
}


def _only(*names: str) -> dict:
    return {name: _OPTIONS[name] for name in names}


class TestConfiguredSampling:
    def test_unset_keys_are_left_to_the_model(self) -> None:
        assert configured_sampling(IntelligenceConfig()) == {}

    def test_a_key_set_to_a_common_default_is_sent(self) -> None:
        # Zero and one switch a filter off; they do not mean "unset".
        config = IntelligenceConfig(top_p=1.0, top_k=0, repetition_penalty=1.0)
        assert configured_sampling(config) == {
            "top_p": 1.0,
            "top_k": 0,
            "repetition_penalty": 1.0,
        }

    def test_set_keys_become_engine_options(self) -> None:
        config = IntelligenceConfig(
            top_p=0.22,
            top_k=3,
            repetition_penalty=1.33,
            stop_sequences="STOP, </answer>,\n\n,",
        )
        assert configured_sampling(config) == {
            "top_p": 0.22,
            "top_k": 3,
            "repetition_penalty": 1.33,
            "stop": ["STOP", "</answer>", "\n\n"],
        }


def _wire_body(engine, answer: dict, **options) -> dict:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=answer)

    engine._client.close()
    engine._client = httpx.Client(
        base_url="http://testhost", transport=httpx.MockTransport(handler)
    )
    engine.generate(_PROMPT, model="m", **options)
    return seen[0]


def test_ollama_puts_them_into_its_options() -> None:
    answer = {"message": {"content": "ok"}, "done": True}
    body = _wire_body(OllamaEngine(host="http://testhost"), answer, **_OPTIONS)
    options = {**_OPTIONS, "repeat_penalty": 1.33}
    del options["repetition_penalty"]
    assert options.items() <= body["options"].items()
    assert "repetition_penalty" not in body["options"]
    assert not _OPTIONS.keys() & body.keys()

    plain = _wire_body(OllamaEngine(host="http://testhost"), answer)
    assert set(plain["options"]) == {"temperature", "num_predict", "num_ctx"}


@pytest.mark.parametrize(
    ("engine_class", "penalty"),
    [
        (VLLMEngine, "repetition_penalty"),
        (LlamaCppEngine, "repeat_penalty"),
        (LMStudioEngine, "repeat_penalty"),
        (LemonadeEngine, "repeat_penalty"),
    ],
)
def test_openai_compatible_servers_name_the_penalty_differently(
    engine_class, penalty
) -> None:
    answer = {"choices": [{"message": {"content": "ok"}}]}
    body = _wire_body(engine_class(host="http://testhost"), answer, **_OPTIONS)
    assert body[penalty] == 1.33
    assert {"repetition_penalty", "repeat_penalty"} & body.keys() == {penalty}
    assert (body["top_p"], body["top_k"], body["stop"]) == (0.22, 3, ["END"])


@pytest.mark.parametrize(
    ("model", "provider", "sent", "extra_body"),
    [
        (
            "gpt-6.2-sol",
            "openai",
            _only("top_p", "stop", "frequency_penalty", "presence_penalty"),
            None,
        ),
        ("o3", "openai", {}, None),
        (
            "openrouter/x/y",
            "openrouter",
            _only("top_p", "stop", "frequency_penalty", "presence_penalty"),
            _only("top_k", "min_p", "repetition_penalty"),
        ),
        (
            "atlascloud/x/y",
            "atlascloud",
            _only("top_p"),
            _only("top_k", "repetition_penalty"),
        ),
        ("deepseek-v4-pro", "deepseek", _only("top_p", "stop"), None),
        ("MiniMax-M4", "minimax", {}, None),
    ],
)
def test_chat_providers_get_only_what_they_support(
    model, provider, sent, extra_body
) -> None:
    client = mock.MagicMock()
    engine = CloudEngine()
    setattr(engine, f"_{provider}_client", client)
    engine.generate(_PROMPT, model=model, **_OPTIONS)
    request = client.chat.completions.create.call_args.kwargs
    assert {key: request[key] for key in _OPTIONS if key in request} == sent
    assert request.get("extra_body") == extra_body


def test_a_model_that_refuses_top_p_is_asked_without_it() -> None:
    requests: list[dict] = []

    def create(**kwargs):
        requests.append(kwargs)
        if "top_p" in kwargs:
            raise Exception("Unsupported parameter: 'top_p' is not supported.")
        return mock.MagicMock()

    client = mock.MagicMock()
    client.chat.completions.create.side_effect = create
    engine = CloudEngine()
    engine._openai_client = client
    engine.generate(_PROMPT, model="gpt-6.2-sol", **_only("top_p", "stop"))
    assert ["top_p" in request for request in requests] == [True, False]
    assert requests[1]["stop"] == ["END"]
    assert "temperature" in requests[1]


def test_anthropic_supports_only_stop_sequences() -> None:
    client = mock.MagicMock()
    client.messages.create.return_value = SimpleNamespace(
        content=[], usage=None, model="m", stop_reason="end_turn"
    )
    engine = CloudEngine()
    engine._anthropic_client = client
    engine.generate(_PROMPT, model="claude-opus-5-5", **_OPTIONS)
    assert client.messages.create.call_args.kwargs == {
        "model": "claude-opus-5-5",
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 1024,
        "stop_sequences": ["END"],
    }


def test_google_has_no_repetition_penalty(monkeypatch: pytest.MonkeyPatch) -> None:
    types = ModuleType("google.genai.types")
    types.GenerateContentConfig = SimpleNamespace
    genai = ModuleType("google.genai")
    genai.types = types
    google = ModuleType("google")
    google.genai = genai
    for module in (google, genai, types):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    client = mock.MagicMock()
    client.models.generate_content.return_value = SimpleNamespace(text="ok")
    engine = CloudEngine()
    engine._google_client = client
    engine.generate(_PROMPT, model="gemini-3.8-flash", **_OPTIONS)
    assert vars(client.models.generate_content.call_args.kwargs["config"]) == {
        "temperature": 0.7,
        "max_output_tokens": 1024,
        "top_p": 0.22,
        "top_k": 3,
        "frequency_penalty": 0.1,
        "presence_penalty": 0.2,
        "stop_sequences": ["END"],
    }


def test_litellm_drops_what_the_provider_does_not_support() -> None:
    litellm = mock.MagicMock()
    with mock.patch.dict("sys.modules", {"litellm": litellm}):
        LiteLLMEngine().generate(_PROMPT, model="groq/m", **_only("top_p", "stop"))
        LiteLLMEngine().generate(_PROMPT, model="groq/m")
    tuned, plain = (call.kwargs for call in litellm.completion.call_args_list)
    assert (tuned["top_p"], tuned["stop"]) == (0.22, ["END"])
    assert tuned["drop_params"] is True
    assert "drop_params" not in plain
