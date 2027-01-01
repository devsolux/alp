"""High-level Python SDK for ALP."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import alp
from alp.core.config import ALPConfig, load_config
from alp.core.events import EventBus
from alp.core.types import Message, Role
from alp.engine import configured_sampling
from alp.engine._discovery import get_engine
from alp.system import ALPSystem, SystemBuilder
from alp.telemetry.instrumented_engine import InstrumentedEngine
from alp.telemetry.store import TelemetryStore

logger = logging.getLogger(__name__)


class MemoryHandle:
    """Proxy for memory operations. Lazily initializes backend."""

    def __init__(self, config: ALPConfig) -> None:
        self._config = config
        self._backend: Any = None

    def _get_backend(self) -> Any:
        if self._backend is not None:
            return self._backend

        from alp.tools.storage.factory import create_memory_backend

        try:
            self._backend = create_memory_backend(self._config)
        except KeyError as exc:
            raise RuntimeError(str(exc.args[0])) from exc
        return self._backend

    def index(
        self,
        path: str,
        *,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
    ) -> dict[str, Any]:
        """Index a file or directory into memory.

        The chunk sizes default to the ones in ``[tools.storage]``.
        Indexing a file again replaces what it had stored before, where the
        backend can do that (``replace_source``).
        """
        from alp.tools.storage.chunking import ChunkConfig
        from alp.tools.storage.ingest import ingest_path

        backend = self._get_backend()
        storage = self._config.tools.storage
        cfg = ChunkConfig(
            chunk_size=storage.chunk_size if chunk_size is None else chunk_size,
            chunk_overlap=(
                storage.chunk_overlap if chunk_overlap is None else chunk_overlap
            ),
        )
        chunks = ingest_path(Path(path), config=cfg)

        by_source: dict[str, list[tuple[str, dict[str, Any] | None]]] = {}
        for chunk in chunks:
            metadata = {"offset": chunk.offset, "index": chunk.index}
            by_source.setdefault(chunk.source, []).append((chunk.content, metadata))

        doc_ids: list[str] = []
        replace_source = getattr(backend, "replace_source", None)
        for source, documents in by_source.items():
            if callable(replace_source):
                doc_ids.extend(replace_source(source, documents))
                continue
            for content, metadata in documents:
                doc_ids.append(backend.store(content, source=source, metadata=metadata))

        return {
            "chunks": len(chunks),
            "doc_ids": doc_ids,
            "path": path,
        }

    def search(self, query: str, *, top_k: int = 5) -> list[dict[str, Any]]:
        """Search memory for relevant chunks."""
        backend = self._get_backend()
        results = backend.retrieve(query, top_k=top_k)
        return [
            {
                "content": r.content,
                "score": r.score,
                "source": r.source,
                "metadata": r.metadata,
            }
            for r in results
        ]

    def stats(self) -> dict[str, Any]:
        """Return memory backend statistics."""
        backend = self._get_backend()
        if hasattr(backend, "count"):
            return {
                "count": backend.count(),
                "backend": self._config.tools.storage.default_backend,
            }
        return {"backend": self._config.tools.storage.default_backend}

    def close(self) -> None:
        """Release the memory backend."""
        if self._backend is not None:
            if hasattr(self._backend, "close"):
                self._backend.close()
            self._backend = None

    def __enter__(self) -> MemoryHandle:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class ALP:
    """High-level ALP SDK.

    Usage::

        from alp import ALP

        with ALP() as j:
            response = j.ask("Hello, what can you do?")
            print(response)

        # Streaming:
        import asyncio

        async def main():
            j = ALP()
            async for token in j.ask_stream("Tell me a joke"):
                print(token, end="", flush=True)
            j.close()

        asyncio.run(main())

        # Or without context manager:
        j = ALP()
        response = j.ask("Hello")
        j.close()
    """

    def __init__(
        self,
        *,
        config: ALPConfig | None = None,
        config_path: str | None = None,
        engine_key: str | None = None,
        model: str | None = None,
    ) -> None:
        if config is not None:
            self._config = config
        elif config_path is not None:
            self._config = load_config(Path(config_path))
        else:
            self._config = load_config()

        self._engine_key = engine_key
        self._model_override = model
        self._engine: Any = None
        self._energy_monitor: Any = None
        self._resolved_engine_key: str | None = None
        self._bus = EventBus()
        self._telem_store: TelemetryStore | None = None
        self._audit_logger: Any = None
        self._capability_policy: Any = None
        self._rate_limiter: Any = None
        self.memory = MemoryHandle(self._config)

        # Set up telemetry
        if self._config.telemetry.enabled:
            try:
                self._telem_store = TelemetryStore(self._config.telemetry.db_path)
                self._telem_store.subscribe_to_bus(self._bus)
            except Exception as exc:
                logger.warning("Failed to initialize telemetry store: %s", exc)

    @property
    def config(self) -> ALPConfig:
        """Return the active configuration."""
        return self._config

    @property
    def version(self) -> str:
        """Return the ALP version string."""
        return alp.__version__

    def _ensure_engine(self) -> None:
        """Lazily initialize the inference engine."""
        if self._engine is not None:
            return

        # Import engines to trigger registration
        try:
            import alp.engine  # noqa: F401
        except ImportError:
            pass

        pref = self._config.intelligence.preferred_engine
        engine_key = self._engine_key or pref or None
        resolved = get_engine(self._config, engine_key)
        if resolved is None:
            raise RuntimeError(
                "No inference engine available. "
                "Make sure an engine is running (e.g. ollama serve)."
            )
        self._resolved_engine_key, engine = resolved

        # Apply security guardrails
        from alp.security import setup_security

        sec = setup_security(self._config, engine, self._bus)
        engine = sec.engine
        self._audit_logger = sec.audit_logger
        self._capability_policy = sec.capability_policy
        self._rate_limiter = sec.rate_limiter

        # Wrap engine with InstrumentedEngine for telemetry + energy
        energy_monitor = None
        if self._config.telemetry.gpu_metrics:
            try:
                from alp.telemetry.energy_monitor import create_energy_monitor

                energy_monitor = create_energy_monitor(
                    prefer_vendor=self._config.telemetry.energy_vendor or None,
                    allow_estimates=self._config.telemetry.allow_energy_estimates,
                )
            except Exception as exc:
                logger.debug("Failed to create energy monitor: %s", exc)
        self._energy_monitor = energy_monitor
        self._engine = InstrumentedEngine(
            engine,
            self._bus,
            energy_monitor=energy_monitor,
        )

    def ask(
        self,
        query: str,
        *,
        model: str | None = None,
        agent: str | None = None,
        tools: list[str] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: bool = True,
        channel: Any | None = None,
    ) -> str:
        """Send a query and return the response text."""
        result = self.ask_full(
            query,
            model=model,
            agent=agent,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            context=context,
            channel=channel,
        )
        return result["content"]

    def ask_full(
        self,
        query: str,
        *,
        model: str | None = None,
        agent: str | None = None,
        tools: list[str] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: bool = True,
        channel: Any | None = None,
    ) -> dict[str, Any]:
        """Send a query and return the full result dict.

        Returns a dict with keys: content, usage, tool_results (if agent mode).
        """
        self._ensure_engine()
        if temperature is None:
            temperature = self._config.intelligence.temperature
        if max_tokens is None:
            max_tokens = self._config.intelligence.max_tokens

        model_name = model or self._model_override

        # Resolve model via router if not specified
        if model_name is None:
            model_name = self._resolve_model(query)

        if not model_name:
            models = self._engine.list_models()
            model_name = models[0] if models else "default"

        # Agent mode
        if agent is not None:
            return self._run_agent(
                agent,
                query,
                model_name,
                tools=tools or [],
                temperature=temperature,
                max_tokens=max_tokens,
                context=context,
                channel=channel,
            )

        # Direct engine mode
        messages = [Message(role=Role.USER, content=query)]

        # Memory context injection
        if context and self._config.agent.context_from_memory:
            messages = self._inject_context(query, messages)

        # InstrumentedEngine handles telemetry + energy recording
        result = self._engine.generate(
            messages,
            model=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            **configured_sampling(self._config.intelligence),
        )

        return {
            "content": result.get("content", ""),
            "usage": result.get("usage", {}),
            "model": model_name,
            "engine": self._resolved_engine_key,
        }

    async def ask_stream(
        self,
        query: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: bool = True,
    ) -> AsyncIterator[str]:
        """Stream tokens as they are generated. Yields token strings."""
        self._ensure_engine()
        if temperature is None:
            temperature = self._config.intelligence.temperature
        if max_tokens is None:
            max_tokens = self._config.intelligence.max_tokens

        model_name = model or self._model_override

        if model_name is None:
            model_name = self._resolve_model(query)

        if not model_name:
            models = self._engine.list_models()
            model_name = models[0] if models else "default"

        messages = [Message(role=Role.USER, content=query)]

        if context and self._config.agent.context_from_memory:
            messages = self._inject_context(query, messages)

        async for token in self._engine.stream(
            messages,
            model=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            **configured_sampling(self._config.intelligence),
        ):
            yield token

    async def ask_full_stream(
        self,
        query: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: bool = True,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream token dicts with metadata.

        Yields dicts with ``token`` and ``index`` keys for each token.
        The final dict has ``done: True`` along with the full concatenated
        ``content``, ``model``, and ``engine`` keys.
        """
        self._ensure_engine()
        if temperature is None:
            temperature = self._config.intelligence.temperature
        if max_tokens is None:
            max_tokens = self._config.intelligence.max_tokens

        model_name = model or self._model_override

        if model_name is None:
            model_name = self._resolve_model(query)

        if not model_name:
            models = self._engine.list_models()
            model_name = models[0] if models else "default"

        messages = [Message(role=Role.USER, content=query)]

        if context and self._config.agent.context_from_memory:
            messages = self._inject_context(query, messages)

        parts: list[str] = []
        i = 0
        async for token in self._engine.stream(
            messages,
            model=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            **configured_sampling(self._config.intelligence),
        ):
            parts.append(token)
            yield {"token": token, "index": i}
            i += 1

        yield {
            "done": True,
            "content": "".join(parts),
            "model": model_name,
            "engine": self._resolved_engine_key,
        }

    def _resolve_model(self, query: str) -> str | None:
        """Resolve model using config fallback chain."""
        if self._config.intelligence.default_model:
            return self._config.intelligence.default_model
        # Try first available from engine
        try:
            models = self._engine.list_models()
            if models:
                return models[0]
        except Exception as exc:
            logger.warning("Failed to list models from engine: %s", exc)
        return self._config.intelligence.fallback_model or None

    def _run_agent(
        self,
        agent_name: str,
        query: str,
        model_name: str,
        *,
        tools: list[str],
        temperature: float,
        max_tokens: int,
        context: bool,
        channel: Any | None = None,
    ) -> dict[str, Any]:
        """Run an agent and return the result dict."""
        import alp.agents  # noqa: F401
        from alp.agents._stubs import AgentContext
        from alp.agents.construction import (
            names_parameter,
            place_system_prompt,
            result_usage,
        )
        from alp.agents.prompt_loader import configured_system_prompt
        from alp.core.registry import AgentRegistry

        if not AgentRegistry.contains(agent_name):
            raise ValueError(
                f"Unknown agent: {agent_name}. "
                f"Available: {', '.join(AgentRegistry.keys())}"
            )

        agent_cls = AgentRegistry.get(agent_name)

        # Build tools
        tool_objects: list[Any] = []
        if tools:
            import alp.tools  # noqa: F401
            from alp.cli.ask import _build_tools

            tool_objects = _build_tools(
                tools,
                self._config,
                self._engine,
                model_name,
                channel=channel,
            )

        agent_kwargs: dict[str, Any] = {
            "bus": self._bus,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if getattr(agent_cls, "accepts_tools", False):
            agent_kwargs["tools"] = tool_objects
            agent_kwargs["max_turns"] = self._config.agent.max_turns
        from alp.security.runtime import agent_security_kwargs

        agent_kwargs.update(
            agent_security_kwargs(
                agent_cls,
                capability_policy=self._capability_policy,
                rate_limiter=self._rate_limiter,
                agent_id=agent_name,
            )
        )

        # Inject DigestConfig for morning_digest agent
        if agent_name == "morning_digest" and hasattr(self._config, "digest"):
            dc = self._config.digest
            section_sources: dict[str, Any] = {}
            for s in dc.sections:
                sc = getattr(dc, s, None)
                if sc and hasattr(sc, "sources"):
                    section_sources[s] = sc.sources
            agent_kwargs.update(
                {
                    "persona": dc.persona,
                    "sections": dc.sections,
                    "section_sources": section_sources,
                    "timezone": dc.timezone,
                    "voice_id": dc.voice_id,
                    "voice_speed": dc.voice_speed,
                    "tts_backend": dc.tts_backend,
                    "honorific": dc.honorific,
                }
            )
            # Ensure digest agent always has its required tools
            from alp.tools.digest_collect import DigestCollectTool
            from alp.tools.text_to_speech import TextToSpeechTool

            digest_tools = [DigestCollectTool(), TextToSpeechTool()]
            existing = agent_kwargs.get("tools", [])
            agent_kwargs["tools"] = digest_tools + list(existing)

        # Wire the SystemPromptBuilder so SOUL.md / MEMORY.md / USER.md reach
        # the model — mirrors ``cli/ask.py`` and ``cli/serve.py``. Guarded so
        # agents whose ``__init__`` doesn't accept the kwarg opt out. An
        # ``[agent]`` system prompt replaces the default one in the builder.
        system_prompt = configured_system_prompt(self._config)
        if names_parameter(agent_cls, "prompt_builder"):
            from alp.prompt.builder import SystemPromptBuilder

            agent_kwargs["prompt_builder"] = SystemPromptBuilder(
                agent_template=(
                    system_prompt or self._config.agent.default_system_prompt or ""
                ),
                memory_files_config=self._config.memory_files,
                system_prompt_config=self._config.system_prompt,
            )
        ctx = AgentContext()
        if system_prompt:
            place_system_prompt(agent_cls, system_prompt, agent_kwargs, ctx)

        agent_obj = agent_cls(self._engine, model_name, **agent_kwargs)
        agent_obj._sampler_params = configured_sampling(self._config.intelligence)
        from alp.security.runtime import wire_agent_security

        wire_agent_security(
            agent_obj,
            bus=self._bus,
            capability_policy=self._capability_policy,
            rate_limiter=self._rate_limiter,
            agent_id=agent_name,
        )

        # Context injection
        if context and self._config.agent.context_from_memory:
            try:
                from alp.cli.ask import _get_memory_backend, _get_memory_facts
                from alp.tools.storage.context import (
                    ContextConfig,
                    inject_context,
                )

                backend = _get_memory_backend(self._config)
                facts = _get_memory_facts(self._config)
                if backend is not None or facts:
                    ctx_cfg = ContextConfig(
                        top_k=self._config.tools.storage.context_top_k,
                        min_score=self._config.tools.storage.context_min_score,
                        max_context_tokens=self._config.tools.storage.context_max_tokens,
                    )
                    context_messages = inject_context(
                        query,
                        [],
                        backend,
                        config=ctx_cfg,
                        facts=facts,
                    )
                    for msg in context_messages:
                        ctx.conversation.add(msg)
            except Exception as exc:
                logger.warning("Failed to inject memory context for agent: %s", exc)

        result = agent_obj.run(query, context=ctx)
        return {
            "content": result.content,
            "usage": result_usage(result),
            "tool_results": [
                {
                    "tool_name": tr.tool_name,
                    "content": tr.content,
                    "success": tr.success,
                }
                for tr in result.tool_results
            ],
            "turns": result.turns,
            "model": model_name,
            "engine": self._resolved_engine_key,
        }

    def _inject_context(
        self,
        query: str,
        messages: list[Message],
    ) -> list[Message]:
        """Inject memory context into messages."""
        try:
            from alp.cli.ask import _get_memory_backend, _get_memory_facts
            from alp.tools.storage.context import ContextConfig, inject_context

            backend = _get_memory_backend(self._config)
            facts = _get_memory_facts(self._config)
            if backend is not None or facts:
                ctx_cfg = ContextConfig(
                    top_k=self._config.tools.storage.context_top_k,
                    min_score=self._config.tools.storage.context_min_score,
                    max_context_tokens=self._config.tools.storage.context_max_tokens,
                )
                return inject_context(
                    query,
                    messages,
                    backend,
                    config=ctx_cfg,
                    facts=facts,
                )
        except Exception as exc:
            logger.warning("Failed to inject memory context: %s", exc)
        return messages

    def list_models(self) -> list[str]:
        """Return a list of available model identifiers."""
        self._ensure_engine()
        return self._engine.list_models()

    def list_engines(self) -> list[str]:
        """Return a list of registered engine keys."""
        from alp.core.registry import EngineRegistry

        return list(EngineRegistry.keys())

    def close(self) -> None:
        """Release all resources."""
        self.memory.close()
        if self._energy_monitor is not None:
            try:
                self._energy_monitor.close()
            except Exception as exc:
                logger.debug("Error closing energy monitor: %s", exc)
            self._energy_monitor = None
        if self._telem_store is not None:
            try:
                self._telem_store.close()
            except Exception as exc:
                logger.debug("Error closing telemetry store: %s", exc)
            self._telem_store = None
        if self._audit_logger is not None:
            try:
                self._audit_logger.close()
            except Exception as exc:
                logger.debug("Error closing audit logger: %s", exc)
            self._audit_logger = None
        if self._engine is not None:
            try:
                self._engine.close()
            except Exception as exc:
                logger.debug("Error closing engine: %s", exc)
            finally:
                self._engine = None

    def __enter__(self) -> ALP:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = ["ALP", "ALPSystem", "MemoryHandle", "SystemBuilder"]
