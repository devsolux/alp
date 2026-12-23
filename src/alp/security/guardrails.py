"""GuardrailsEngine — security-aware inference engine wrapper."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from alp.core.events import EventBus, EventType
from alp.core.types import Message
from alp.engine._stubs import InferenceEngine, StreamChunk
from alp.security._stubs import BaseScanner
from alp.security.scanner import PIIScanner, SecretScanner
from alp.security.types import RedactionMode, ScanResult


class SecurityBlockError(Exception):
    """Raised when mode is BLOCK and security findings are detected."""


class GuardrailsEngine(InferenceEngine):
    """Wraps an existing ``InferenceEngine`` with security scanning.

    Not registered in ``EngineRegistry`` — instantiated dynamically to wrap
    any engine at runtime.

    Parameters
    ----------
    engine:
        The wrapped inference engine.
    scanners:
        List of scanners to run.  Defaults to ``SecretScanner`` + ``PIIScanner``.
    mode:
        Action taken on findings: WARN, REDACT, or BLOCK.
    scan_input:
        Whether to scan input messages.
    scan_output:
        Whether to scan output content.
    bus:
        Optional event bus for publishing security events.
    """

    def __init__(
        self,
        engine: InferenceEngine,
        *,
        scanners: list[BaseScanner] | None = None,
        mode: RedactionMode = RedactionMode.WARN,
        scan_input: bool = True,
        scan_output: bool = True,
        bus: EventBus | None = None,
    ) -> None:
        self._engine = engine
        self._scanners: list[BaseScanner] = (
            scanners
            if scanners is not None
            else [
                SecretScanner(),
                PIIScanner(),
            ]
        )
        self._mode = mode
        self._scan_input = scan_input
        self._scan_output = scan_output
        self._bus = bus

    # -- properties ----------------------------------------------------------

    @property
    def engine_id(self) -> str:  # type: ignore[override]
        """Delegate to the wrapped engine."""
        return self._engine.engine_id

    # -- scanning helpers ----------------------------------------------------

    def _scan_text(self, text: str) -> ScanResult:
        """Run all scanners on *text* and merge findings."""
        merged = ScanResult()
        for scanner in self._scanners:
            result = scanner.scan(text)
            merged.findings.extend(result.findings)
        return merged

    def _redact_text(self, text: str) -> str:
        """Run all scanners' redact() on *text*."""
        result = text
        for scanner in self._scanners:
            result = scanner.redact(result)
        return result

    def _handle_findings(
        self,
        text: str,
        result: ScanResult,
        direction: str,
    ) -> str:
        """Apply the configured mode to findings.

        Parameters
        ----------
        text:
            The original text.
        result:
            Scan result containing findings.
        direction:
            ``"input"`` or ``"output"`` — used in event data.

        Returns
        -------
        str
            Possibly modified text (unchanged for WARN, redacted for REDACT).

        Raises
        ------
        SecurityBlockError
            If mode is BLOCK.
        """
        finding_dicts = [
            {
                "pattern": f.pattern_name,
                "threat": f.threat_level.value,
                "description": f.description,
            }
            for f in result.findings
        ]

        if self._mode == RedactionMode.WARN:
            if self._bus:
                self._bus.publish(
                    EventType.SECURITY_ALERT,
                    {
                        "direction": direction,
                        "findings": finding_dicts,
                        "mode": "warn",
                    },
                )
            return text

        if self._mode == RedactionMode.REDACT:
            if self._bus:
                self._bus.publish(
                    EventType.SECURITY_ALERT,
                    {
                        "direction": direction,
                        "findings": finding_dicts,
                        "mode": "redact",
                    },
                )
            return self._redact_text(text)

        # BLOCK mode
        if self._bus:
            self._bus.publish(
                EventType.SECURITY_BLOCK,
                {
                    "direction": direction,
                    "findings": finding_dicts,
                    "mode": "block",
                },
            )
        raise SecurityBlockError(
            f"Security scan blocked {direction}: "
            f"{len(result.findings)} finding(s) detected"
        )

    def _prepare_messages(self, messages: Sequence[Message]) -> Sequence[Message]:
        """Apply input policy without mutating the caller's messages."""
        # Scan input messages
        if self._scan_input:
            processed = list(messages)
            for i, msg in enumerate(processed):
                if msg.content:
                    result = self._scan_text(msg.content)
                    if not result.clean:
                        processed[i] = Message(
                            role=msg.role,
                            content=self._handle_findings(
                                msg.content,
                                result,
                                "input",
                            ),
                            name=msg.name,
                            tool_calls=msg.tool_calls,
                            tool_call_id=msg.tool_call_id,
                            metadata=msg.metadata,
                            images=msg.images,
                        )
            return processed

        return messages

    def check_input(self, messages: Sequence[Message]) -> None:
        """Raise ``SecurityBlockError`` when BLOCK mode refuses *messages*.

        A streaming caller asks before it sends the response headers, while it
        can still answer with an error status. The other modes never refuse a
        prompt, so they are left to the call itself.
        """
        if self._mode == RedactionMode.BLOCK:
            self._prepare_messages(messages)

    def _alert_on_streamed_output(self, text: str, mode: str) -> None:
        """Scan a finished stream; its tokens are out, so only report findings."""
        if not self._scan_output or not text or self._bus is None:
            return
        result = self._scan_text(text)
        if result.clean:
            return
        self._bus.publish(
            EventType.SECURITY_ALERT,
            {
                "direction": "output",
                "findings": [
                    {
                        "pattern": f.pattern_name,
                        "threat": f.threat_level.value,
                        "description": f.description,
                    }
                    for f in result.findings
                ],
                "mode": mode,
            },
        )

    async def guard_stream(
        self,
        messages: Sequence[Message],
        source: Callable[[Sequence[Message]], AsyncIterator[StreamChunk]],
    ) -> AsyncIterator[StreamChunk]:
        """Apply the input and output policy around any stream of chunks.

        *source* receives the prepared messages. ``stream_full()`` uses it for
        the wrapped engine; the server also uses it when it streams straight
        from a provider instead of through the engine.
        """
        accumulated = []
        async for chunk in source(self._prepare_messages(messages)):
            if chunk.content:
                accumulated.append(chunk.content)
            yield chunk
        self._alert_on_streamed_output("".join(accumulated), "stream_full_post_hoc")

    # -- InferenceEngine interface -------------------------------------------

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Scan input, call wrapped engine, scan output."""
        messages = self._prepare_messages(messages)

        # Call wrapped engine
        response = self._engine.generate(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

        # Scan output
        if self._scan_output:
            content = response.get("content", "")
            if content:
                result = self._scan_text(content)
                if not result.clean:
                    response["content"] = self._handle_findings(
                        content, result, "output"
                    )

        return response

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Scan input before yielding tokens; scan output post-hoc for alerts."""
        accumulated = []
        async for token in self._engine.stream(
            self._prepare_messages(messages),
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        ):
            accumulated.append(token)
            yield token
        self._alert_on_streamed_output("".join(accumulated), "stream_post_hoc")

    async def stream_full(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Scan input before yielding chunks; scan output post-hoc for alerts."""

        def source(prepared: Sequence[Message]) -> AsyncIterator[StreamChunk]:
            return self._engine.stream_full(
                prepared,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )

        async for chunk in self.guard_stream(messages, source):
            yield chunk

    def list_models(self) -> list[str]:
        """Delegate to wrapped engine."""
        return self._engine.list_models()

    def health(self) -> bool:
        """Delegate to wrapped engine."""
        return self._engine.health()

    def close(self) -> None:
        """Release resources held by the wrapped engine."""
        self._engine.close()


def find_guard(engine: Any) -> GuardrailsEngine | None:
    """Return the guard that every call to *engine* passes through, if any.

    Looks through the telemetry wrapper only. An engine that is guarded inside
    a ``MultiEngine`` does not count: its siblings are not.
    """
    from alp.telemetry.instrumented_engine import InstrumentedEngine

    while isinstance(engine, InstrumentedEngine):
        engine = engine._inner
    return engine if isinstance(engine, GuardrailsEngine) else None


__all__ = ["GuardrailsEngine", "SecurityBlockError", "find_guard"]
