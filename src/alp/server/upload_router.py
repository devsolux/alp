"""Upload / Paste router for ingesting documents into the knowledge store."""

from __future__ import annotations

import logging
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.routing import APIRoute
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from alp.connectors.store import KnowledgeStore
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.server.body_limit import limit_body
from alp.tools.storage.ingest import read_document

logger = logging.getLogger(__name__)

# One request, with all its files.
_MAX_UPLOAD_BYTES = 100 * 1024 * 1024


class _LimitedRoute(APIRoute):
    """Limits the body. FastAPI has parsed the form when the route starts."""

    def get_route_handler(self) -> Callable[[Request], Any]:
        handle = super().get_route_handler()

        async def handle_limited(request: Request) -> Any:
            detail = "The upload is larger than 100 MiB. Add fewer files at a time."
            return await handle(limit_body(request, _MAX_UPLOAD_BYTES, detail))

        return handle_limited


router = APIRouter(
    prefix="/v1/connectors/upload", tags=["upload"], route_class=_LimitedRoute
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ALLOWED_EXTENSIONS = {".txt", ".md", ".csv", ".pdf", ".docx"}


def _chunk_text(text: str, max_chars: int = 1000) -> list[str]:
    """Split *text* into ~max_chars pieces at paragraph boundaries."""
    paragraphs = text.split("\n\n")
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        if current and len(current) + len(para) + 2 > max_chars:
            chunks.append(current.strip())
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current.strip():
        chunks.append(current.strip())
    # Guard against very large paragraphs that exceed max_chars
    final: list[str] = []
    for chunk in chunks:
        while len(chunk) > max_chars:
            # Find last space within limit
            split_at = chunk.rfind(" ", 0, max_chars)
            if split_at == -1:
                split_at = max_chars
            final.append(chunk[:split_at].strip())
            chunk = chunk[split_at:].strip()
        if chunk:
            final.append(chunk)
    return final


def _extract_text(ext: str, data: bytes) -> str:
    """Parse an uploaded document with the readers ``alp memory index`` uses.

    *ext* comes from ``_ALLOWED_EXTENSIONS``, never from the client's file
    name, so the temporary path is fixed. Blocking: call from a worker thread.
    """
    with tempfile.TemporaryDirectory(prefix="alp-upload-") as tmp:
        path = Path(tmp) / f"upload{ext}"
        path.write_bytes(data)
        text, _meta = read_document(path)
    return text


def _get_store() -> KnowledgeStore:
    """Return a KnowledgeStore pointing at the default knowledge DB."""
    db_path = DEFAULT_CONFIG_DIR / "knowledge.db"
    return KnowledgeStore(db_path=db_path)


def _store_documents(documents: list[tuple[str, str, str]]) -> int:
    """Chunk and store ``(text, doc_type, title)`` documents; return chunk count.

    Blocking SQLite work: call from a worker thread.
    """
    total = 0
    with _get_store() as store:
        for text, doc_type, title in documents:
            doc_id = str(uuid.uuid4())
            chunks = _chunk_text(text)
            for idx, chunk in enumerate(chunks):
                store.store(
                    chunk,
                    source="upload",
                    doc_type=doc_type,
                    doc_id=doc_id,
                    title=title,
                    chunk_index=idx,
                )
            logger.info(
                "Ingested %d chunks from %s (doc_id=%s)", len(chunks), title, doc_id
            )
            total += len(chunks)
    return total


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class PasteRequest(BaseModel):
    title: str = ""
    content: str


class IngestResponse(BaseModel):
    chunks_added: int
    source: str = "upload"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("/ingest", response_model=IngestResponse)
async def ingest_paste(body: PasteRequest) -> IngestResponse:
    """Ingest pasted text into the knowledge store."""
    text = body.content.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Content is empty")

    chunks_added = await run_in_threadpool(
        _store_documents, [(text, "paste", body.title or "Pasted text")]
    )
    return IngestResponse(chunks_added=chunks_added)


@router.post("/ingest/files", response_model=IngestResponse)
async def ingest_files(
    files: list[UploadFile] = File(...),
    title: str | None = Form(None),
) -> IngestResponse:
    """Ingest uploaded files into the knowledge store.

    The batch is all or nothing: every file is checked and parsed before any
    is stored, so a 400 never leaves part of the batch behind.
    """
    allowed = ", ".join(sorted(_ALLOWED_EXTENSIONS))
    typed: list[tuple[UploadFile, str, str]] = []
    for upload in files:
        filename = upload.filename or "untitled"
        ext = ""
        if "." in filename:
            ext = "." + filename.rsplit(".", 1)[-1].lower()
        if ext not in _ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=(f"Unsupported file type: {ext}. Allowed: {allowed}"),
            )
        typed.append((upload, filename, ext))

    documents: list[tuple[str, str, str]] = []
    for upload, filename, ext in typed:
        data = await upload.read()
        try:
            text = await run_in_threadpool(_extract_text, ext, data)
        except ImportError as exc:
            # An optional parser (pdfplumber) is not installed on the server.
            raise HTTPException(status_code=500, detail=str(exc))
        except Exception as exc:
            logger.info("Could not parse uploaded file %s: %s", filename, exc)
            raise HTTPException(
                status_code=400,
                detail=f"Could not read {filename} as {ext.lstrip('.')}",
            )
        text = text.strip()
        if text:
            documents.append((text, ext.lstrip("."), title or filename))

    chunks_added = await run_in_threadpool(_store_documents, documents)
    return IngestResponse(chunks_added=chunks_added)
