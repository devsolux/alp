"""Cloud streams leave the event loop free, end when asked to, and report usage.

These run the real OpenAI and Anthropic SDKs against a server on loopback.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from alp.core.types import Message, Role
from alp.engine._base import EngineConnectionError
from alp.engine.cloud import CloudEngine
from alp.engine.multi import MultiEngine

pytest.importorskip("openai")
pytest.importorskip("anthropic")

_PROMPT = [Message(role=Role.USER, content="hi")]
_MODELS = ["gpt-6.2-sol", "claude-opus-5-5"]
_USAGE = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}


class _Provider(ThreadingHTTPServer):
    """Speaks both streaming APIs. Tests set how it behaves."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.pause = 0.0
        self.tokens = 3
        self.knows_stream_options = True
        self.stops_early = False
        self.fails = False
        self.requests: list[dict] = []
        self.client_left = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    server: _Provider

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        length = int(self.headers["content-length"])
        body = json.loads(self.rfile.read(length))
        self.server.requests.append(body)
        if "stream_options" in body and not self.server.knows_stream_options:
            self._head(400, "application/json")
            self.wfile.write(b'{"error": {"message": "unexpected field"}}')
            return
        self._head(200, "text/event-stream")
        events = (
            self._openai_events(body)
            if self.path.endswith("/chat/completions")
            else self._anthropic_events()
        )
        try:
            for event in events:
                if self._is_end(event):
                    if self.server.stops_early:
                        return
                    if self.server.fails:
                        event = {"type": "error", "error": {"message": "overloaded"}}
                name = event.get("type")
                prefix = f"event: {name}\n" if name else ""
                self.wfile.write(f"{prefix}data: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
        except OSError:
            self.server.client_left.set()

    @staticmethod
    def _is_end(event: dict) -> bool:
        choices = event.get("choices") or [{}]
        return event.get("type") == "message_delta" or bool(
            choices[0].get("finish_reason")
        )

    def _head(self, status: int, content_type: str) -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("connection", "close")
        self.end_headers()

    def _tokens(self) -> Iterator[str]:
        for _ in range(self.server.tokens):
            time.sleep(self.server.pause)
            yield "tok "

    def _openai_events(self, body: dict) -> Iterator[dict]:
        base = {"id": "c", "object": "chat.completion.chunk", "created": 1}
        base["model"] = body["model"]
        for token in self._tokens():
            delta = {"index": 0, "delta": {"content": token}, "finish_reason": None}
            yield {**base, "choices": [delta]}
        yield {
            **base,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "length"}],
        }
        if (body.get("stream_options") or {}).get("include_usage"):
            yield {**base, "choices": [], "usage": _USAGE}

    def _anthropic_events(self) -> Iterator[dict]:
        yield {
            "type": "message_start",
            "message": {
                "id": "m",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 12, "output_tokens": 1},
            },
        }
        yield {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        }
        for token in self._tokens():
            yield {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": token},
            }
        yield {"type": "content_block_stop", "index": 0}
        yield {
            "type": "message_delta",
            "delta": {"stop_reason": "max_tokens", "stop_sequence": None},
            "usage": {"output_tokens": 3},
        }
        yield {"type": "message_stop"}


@pytest.fixture()
def provider() -> Iterator[_Provider]:
    server = _Provider()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture()
def engine(provider: _Provider, monkeypatch: pytest.MonkeyPatch) -> CloudEngine:
    address = f"http://127.0.0.1:{provider.server_port}"
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", f"{address}/v1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", address)
    return CloudEngine()


# Regression: the synchronous SDK clients held the event loop between tokens,
# so one cloud answer froze every other request of the server.
@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.parametrize("method", ["stream", "stream_full"])
@pytest.mark.asyncio
async def test_other_work_goes_on_between_tokens(provider, engine, model, method):
    provider.pause = 0.3
    beats = 0

    async def heartbeat() -> None:
        nonlocal beats
        while True:
            await asyncio.sleep(0.01)
            beats += 1

    beat = asyncio.create_task(heartbeat())
    # Count the beats before each token, not the time: a busy machine is slow too.
    texts, beats_before = [], [beats]
    async for chunk in getattr(engine, method)(_PROMPT, model=model):
        if text := chunk if method == "stream" else chunk.content:
            texts.append(text)
            beats_before.append(beats)
    beat.cancel()

    assert texts == ["tok "] * 3
    assert all(a < b for a, b in itertools.pairwise(beats_before)), beats_before


@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.parametrize("method", ["stream", "stream_full"])
@pytest.mark.asyncio
async def test_a_reader_that_stops_ends_the_providers_stream(
    provider, engine, model, method
):
    provider.pause = 0.02
    provider.tokens = 1000
    multi = MultiEngine([("cloud", engine)])

    stream = getattr(multi, method)(_PROMPT, model=model)
    await anext(stream)
    await stream.aclose()

    assert await asyncio.to_thread(provider.client_left.wait, 5)


@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.asyncio
async def test_a_stream_reports_its_usage_and_that_it_was_cut_short(
    provider, engine, model
):
    chunks = [chunk async for chunk in engine.stream_full(_PROMPT, model=model)]
    assert [chunk.usage for chunk in chunks if chunk.usage] == [_USAGE]
    reasons = [chunk.finish_reason for chunk in chunks if chunk.finish_reason]
    assert reasons == ["length"]


@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.parametrize("method", ["stream", "stream_full"])
@pytest.mark.asyncio
async def test_an_answer_that_stops_before_its_end_raises(
    provider, engine, model, method
):
    """Regression: the text so far looked like a whole answer."""
    provider.stops_early = True
    chunks = []

    with pytest.raises(EngineConnectionError, match="stopped before its end"):
        async for chunk in getattr(engine, method)(_PROMPT, model=model):
            chunks.append(chunk)

    assert len(chunks) == 3


@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.asyncio
async def test_an_error_in_mid_stream_raises(provider, engine, model):
    """The SDKs do this. ALP relies on it."""
    provider.fails = True
    with pytest.raises(Exception, match="overloaded"):
        async for _ in engine.stream(_PROMPT, model=model):
            pass


@pytest.mark.asyncio
async def test_a_server_that_refuses_stream_options_still_answers(provider, engine):
    provider.knows_stream_options = False
    tokens = [token async for token in engine.stream(_PROMPT, model="gpt-6.2-sol")]
    assert "".join(tokens) == "tok tok tok "
    assert ["stream_options" in body for body in provider.requests] == [True, False]


def test_one_engine_streams_on_several_event_loops(provider, engine):
    """The CLI runs a new event loop for every turn."""

    async def turn() -> str:
        return "".join([t async for t in engine.stream(_PROMPT, model=_MODELS[0])])

    assert [asyncio.run(turn()) for _ in range(2)] == ["tok tok tok "] * 2
    engine.close()
