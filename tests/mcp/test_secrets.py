"""Owner-only storage of managed MCP server secrets."""

from __future__ import annotations

import json
import stat
import sys

import pytest

from alp.mcp.secrets import McpSecretStore
from alp.mcp.specs import ServerSecrets


def test_put_get_delete(tmp_path):
    store = McpSecretStore(tmp_path / "secrets.json")
    assert store.get(None).is_empty()
    assert store.get("missing").is_empty()

    ref = store.new_ref("srv1")
    assert ref.startswith("srv1.")
    store.put(ref, ServerSecrets(token="tok", env={"K": "v"}))
    assert store.get(ref) == ServerSecrets(token="tok", env={"K": "v"})

    store.delete(ref, None, "unknown")
    assert store.get(ref).is_empty()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_file_is_owner_only(tmp_path):
    store = McpSecretStore(tmp_path / "secrets.json")
    store.put("a.1", ServerSecrets(token="t"))
    assert stat.S_IMODE((tmp_path / "secrets.json").stat().st_mode) == 0o600


def test_new_refs_are_unique():
    refs = {McpSecretStore.new_ref("s") for _ in range(100)}
    assert len(refs) == 100


def test_collect_garbage_keeps_live_refs(tmp_path):
    store = McpSecretStore(tmp_path / "secrets.json")
    for ref in ("a.1", "b.1", "c.1"):
        store.put(ref, ServerSecrets(token=ref))
    assert store.collect_garbage({"b.1"}) == 2
    assert store.get("b.1").token == "b.1"
    assert store.get("a.1").is_empty()
    assert store.collect_garbage({"b.1"}) == 0


def test_corrupt_file_fails_loudly_and_is_kept(tmp_path):
    path = tmp_path / "secrets.json"
    path.write_text("{oops", encoding="utf-8")
    store = McpSecretStore(path)
    with pytest.raises(json.JSONDecodeError):
        store.get("a.1")
    with pytest.raises(json.JSONDecodeError):
        store.put("a.1", ServerSecrets(token="t"))
    # Cleanup never wipes a file it cannot read.
    assert store.collect_garbage(set()) == 0
    assert path.read_text(encoding="utf-8") == "{oops"
