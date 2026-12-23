"""Storage MCP tools — expose MemoryBackend operations as BaseTool instances.

These tools wrap the ``MemoryBackend`` ABC so that memory operations
(store, retrieve, search, index) are discoverable and callable via MCP.
"""

from __future__ import annotations

import os
from typing import Any

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.storage._stubs import MemoryBackend
from alp.tools.storage.chunking import Chunk, ChunkConfig


@ToolRegistry.register("memory_store")
class MemoryStoreTool(BaseTool):
    """MCP-exposed tool: store content into memory backend."""

    tool_id = "memory_store"

    def __init__(self, backend: MemoryBackend | None = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_store",
            description="Store content in the memory backend for later retrieval.",
            parameters={
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "The text content to store.",
                    },
                    "source": {
                        "type": "string",
                        "description": "Optional source identifier for the content.",
                    },
                },
                "required": ["content"],
            },
            category="storage",
        )

    def execute(self, **params: Any) -> ToolResult:
        if self._backend is None:
            return ToolResult(
                tool_name="memory_store",
                content="No memory backend configured.",
                success=False,
            )
        content = params.get("content", "")
        if not content:
            return ToolResult(
                tool_name="memory_store",
                content="No content provided.",
                success=False,
            )
        try:
            doc_id = self._backend.store(
                content,
                source=params.get("source", ""),
            )
            return ToolResult(
                tool_name="memory_store",
                content=f"Stored as {doc_id}",
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="memory_store",
                content=f"Store error: {exc}",
                success=False,
            )


@ToolRegistry.register("memory_retrieve")
class MemoryRetrieveTool(BaseTool):
    """MCP-exposed tool: retrieve from memory backend."""

    tool_id = "memory_retrieve"

    def __init__(self, backend: MemoryBackend | None = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_retrieve",
            description="Retrieve relevant content from the memory backend.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Number of results to return (default 5).",
                    },
                },
                "required": ["query"],
            },
            category="storage",
        )

    def execute(self, **params: Any) -> ToolResult:
        if self._backend is None:
            return ToolResult(
                tool_name="memory_retrieve",
                content="No memory backend configured.",
                success=False,
            )
        query = params.get("query", "")
        if not query:
            return ToolResult(
                tool_name="memory_retrieve",
                content="No query provided.",
                success=False,
            )
        try:
            top_k = int(params.get("top_k", 5))
            results = self._backend.retrieve(query, top_k=top_k)
            if not results:
                return ToolResult(
                    tool_name="memory_retrieve",
                    content="No results found.",
                    success=True,
                )
            formatted = "\n---\n".join(f"[{r.score:.2f}] {r.content}" for r in results)
            return ToolResult(
                tool_name="memory_retrieve",
                content=formatted,
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="memory_retrieve",
                content=f"Retrieve error: {exc}",
                success=False,
            )


@ToolRegistry.register("memory_search")
class MemorySearchTool(BaseTool):
    """MCP-exposed tool: search memory with agent-friendly formatting."""

    tool_id = "memory_search"

    def __init__(self, backend: MemoryBackend | None = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_search",
            description=(
                "Search memory for content relevant to a query."
                " Returns results with scores and sources."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Number of results (default 5).",
                    },
                },
                "required": ["query"],
            },
            category="storage",
        )

    def execute(self, **params: Any) -> ToolResult:
        if self._backend is None:
            return ToolResult(
                tool_name="memory_search",
                content="No memory backend configured.",
                success=False,
            )
        query = params.get("query", "")
        if not query:
            return ToolResult(
                tool_name="memory_search",
                content="No query provided.",
                success=False,
            )
        try:
            top_k = int(params.get("top_k", 5))
            results = self._backend.retrieve(query, top_k=top_k)
            if not results:
                return ToolResult(
                    tool_name="memory_search",
                    content="No results found.",
                    success=True,
                )
            lines = []
            for i, r in enumerate(results, 1):
                source = f" (source: {r.source})" if r.source else ""
                lines.append(f"{i}. [{r.score:.2f}]{source} {r.content}")
            return ToolResult(
                tool_name="memory_search",
                content="\n".join(lines),
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="memory_search",
                content=f"Search error: {exc}",
                success=False,
            )


@ToolRegistry.register("memory_index")
class MemoryIndexTool(BaseTool):
    """MCP-exposed tool: index a file or directory into memory."""

    tool_id = "memory_index"

    def __init__(self, backend: MemoryBackend | None = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_index",
            description="Index a file or directory into the memory backend.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path to file or directory to index.",
                    },
                    "chunk_size": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Chunk size in words (default 512).",
                    },
                    "chunk_overlap": {
                        "type": "integer",
                        "minimum": 0,
                        "description": (
                            "Overlap between chunks in words (default 64)."
                        ),
                    },
                },
                "required": ["path"],
            },
            category="storage",
        )

    def execute(self, **params: Any) -> ToolResult:
        if self._backend is None:
            return ToolResult(
                tool_name="memory_index",
                content="No memory backend configured.",
                success=False,
            )
        path = params.get("path", "")
        if not path:
            return ToolResult(
                tool_name="memory_index",
                content="No path provided.",
                success=False,
            )
        if not os.path.exists(path):
            return ToolResult(
                tool_name="memory_index",
                content=f"Path does not exist: {path}",
                success=False,
            )
        from alp.security.file_policy import is_sensitive_file

        # The directory walk skips secrets; naming one directly must not
        # copy it into memory, where memory_search would hand it back.
        if os.path.isfile(path) and is_sensitive_file(path):
            return ToolResult(
                tool_name="memory_index",
                content=f"Access denied: {path} is a sensitive file.",
                success=False,
            )
        try:
            from pathlib import Path

            from alp.tools.storage.ingest import ingest_path

            chunk_size = params.get("chunk_size", 512)
            chunk_overlap = params.get("chunk_overlap", 64)
            chunk_cfg = ChunkConfig(
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
            )
            chunks = ingest_path(Path(path), config=chunk_cfg)
            if not chunks:
                return ToolResult(
                    tool_name="memory_index",
                    content=f"No indexable text found in {path}",
                    success=False,
                )
            self._store_chunks(chunks)
            return ToolResult(
                tool_name="memory_index",
                content=f"Indexed {len(chunks)} chunks from {path}",
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="memory_index",
                content=f"Index error: {exc}",
                success=False,
            )

    def _store_chunks(self, chunks: list[Chunk]) -> None:
        """Store *chunks* in place of what their files had stored before."""
        by_source: dict[str, list[tuple[str, dict[str, Any] | None]]] = {}
        for chunk in chunks:
            metadata = {"offset": chunk.offset, "index": chunk.index}
            by_source.setdefault(chunk.source, []).append((chunk.content, metadata))
        replace_source = getattr(self._backend, "replace_source", None)
        for source, documents in by_source.items():
            if callable(replace_source):
                replace_source(source, documents)
                continue
            for content, metadata in documents:
                self._backend.store(content, source=source, metadata=metadata)


__all__ = [
    "MemoryIndexTool",
    "MemoryRetrieveTool",
    "MemorySearchTool",
    "MemoryStoreTool",
]
