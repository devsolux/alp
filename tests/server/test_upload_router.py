"""Tests for the /v1/connectors/upload ingest routes."""

from __future__ import annotations

import asyncio
import io
import threading
import zipfile

import httpx
import pytest

pytest.importorskip("fastapi", reason="alp[server] not installed")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import alp.server.upload_router as upload_router  # noqa: E402
from alp.connectors.store import KnowledgeStore  # noqa: E402


def _docx_bytes(*paragraphs: str) -> bytes:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    xml = f'<w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return buf.getvalue()


@pytest.fixture
def knowledge_db(tmp_path, monkeypatch):
    db_path = tmp_path / "knowledge.db"
    monkeypatch.setattr(
        upload_router, "_get_store", lambda: KnowledgeStore(db_path=db_path)
    )
    return db_path


@pytest.fixture
def client(knowledge_db):
    app = FastAPI()
    app.include_router(upload_router.router)
    return TestClient(app, raise_server_exceptions=False)


def _chunk_titles(db_path) -> list[str]:
    with KnowledgeStore(db_path=db_path) as store:
        rows = store._conn.execute("SELECT title FROM knowledge_chunks").fetchall()
    return [row[0] for row in rows]


def test_paste_ingests_chunks(client, knowledge_db):
    resp = client.post(
        "/v1/connectors/upload/ingest",
        json={"title": "Notes", "content": "first\n\nsecond"},
    )

    assert resp.status_code == 200
    assert resp.json()["chunks_added"] == 1
    assert _chunk_titles(knowledge_db) == ["Notes"]


def test_docx_upload_uses_builtin_reader(client, knowledge_db):
    """.docx is an accepted type, so it must not need an undeclared package."""
    resp = client.post(
        "/v1/connectors/upload/ingest/files",
        files={"files": ("report.docx", _docx_bytes("Quarterly", "numbers"))},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["chunks_added"] == 1
    assert _chunk_titles(knowledge_db) == ["report.docx"]


def test_unreadable_document_is_400(client, knowledge_db):
    resp = client.post(
        "/v1/connectors/upload/ingest/files",
        files={"files": ("broken.docx", b"this is not a zip archive")},
    )

    assert resp.status_code == 400
    assert "broken.docx" in resp.json()["detail"]
    assert _chunk_titles(knowledge_db) == []


def test_rejected_file_does_not_leave_earlier_files_ingested(client, knowledge_db):
    """A 400 for the batch must mean nothing from the batch was stored."""
    resp = client.post(
        "/v1/connectors/upload/ingest/files",
        files=[
            ("files", ("notes.txt", b"kept only if the batch succeeds")),
            ("files", ("tool.exe", b"MZ")),
        ],
    )

    assert resp.status_code == 400
    assert _chunk_titles(knowledge_db) == []


def test_unreadable_second_file_does_not_leave_first_ingested(client, knowledge_db):
    resp = client.post(
        "/v1/connectors/upload/ingest/files",
        files=[
            ("files", ("notes.txt", b"kept only if the batch succeeds")),
            ("files", ("broken.docx", b"not a zip")),
        ],
    )

    assert resp.status_code == 400
    assert _chunk_titles(knowledge_db) == []


def test_an_upload_over_the_limit_is_refused(client, knowledge_db, monkeypatch):
    monkeypatch.setattr(upload_router, "_MAX_UPLOAD_BYTES", 10_000)
    url = "/v1/connectors/upload/ingest"

    small = client.post(f"{url}/files", files={"files": ("a.txt", b"x" * 1_000)})
    # Two files that fit one by one, but not together.
    files = [("files", (f"{i}.txt", b"y" * 6_000)) for i in range(2)]
    large = client.post(f"{url}/files", files=files)
    pasted = client.post(url, json={"content": "z" * 20_000})

    assert small.status_code == 200
    assert (large.status_code, pasted.status_code) == (413, 413)
    assert "larger than" in large.json()["detail"]
    assert set(_chunk_titles(knowledge_db)) == {"a.txt"}


def test_an_upload_that_hides_its_size_is_not_read_to_the_end(monkeypatch):
    monkeypatch.setattr(upload_router, "_MAX_UPLOAD_BYTES", 10_000)
    sent = 0

    async def body():
        nonlocal sent
        yield (
            b"--b\r\nContent-Disposition: form-data; "
            b'name="files"; filename="a.txt"\r\n\r\n'
        )
        for _ in range(100):
            sent += 1_000
            yield b"x" * 1_000
        yield b"\r\n--b--\r\n"

    async def exercise():
        app = FastAPI()
        app.include_router(upload_router.router)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            return await http.post(
                "/v1/connectors/upload/ingest/files",
                content=body(),
                headers={"Content-Type": "multipart/form-data; boundary=b"},
            )

    response = asyncio.run(exercise())

    assert response.status_code == 413
    assert sent < 20_000


def test_parsing_and_storage_run_off_the_event_loop(knowledge_db, monkeypatch):
    """PDF parsing and SQLite writes block; they must not stall the server."""
    import asyncio

    from starlette.datastructures import Headers, UploadFile

    threads: dict[str, int] = {}
    real_read_document = upload_router.read_document

    def recording_read_document(path):
        threads["parse"] = threading.get_ident()
        return real_read_document(path)

    real_get_store = upload_router._get_store

    def recording_get_store():
        threads["store"] = threading.get_ident()
        return real_get_store()

    monkeypatch.setattr(upload_router, "read_document", recording_read_document)
    monkeypatch.setattr(upload_router, "_get_store", recording_get_store)

    async def exercise() -> int:
        upload = UploadFile(
            io.BytesIO(b"plain text body"),
            filename="a.txt",
            headers=Headers({"content-type": "text/plain"}),
        )
        result = await upload_router.ingest_files(files=[upload], title=None)
        assert result.chunks_added == 1
        return threading.get_ident()

    loop_thread = asyncio.run(exercise())

    assert threads["parse"] != loop_thread
    assert threads["store"] != loop_thread
