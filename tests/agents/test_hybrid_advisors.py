"""AdvisorsAgent probes only http(s) model endpoints."""

from __future__ import annotations

import io
import json

import pytest

from alp.agents.hybrid import advisors


def _refuse_urlopen(*args, **kwargs):
    raise AssertionError("urlopen must not be called")


@pytest.mark.parametrize("endpoint", ["file:///etc", "ftp://host/v1", "/v1"])
def test_resolve_local_model_skips_non_http_endpoints(monkeypatch, endpoint):
    monkeypatch.setattr(advisors.urllib.request, "urlopen", _refuse_urlopen)

    assert advisors._resolve_local_model(endpoint, "registry-model") == (
        "registry-model"
    )


def test_resolve_local_model_falls_back_to_the_served_model(monkeypatch):
    opened: list[str] = []

    def fake_urlopen(url, timeout):
        opened.append(url)
        return io.BytesIO(json.dumps({"data": [{"id": "served"}]}).encode())

    monkeypatch.setattr(advisors.urllib.request, "urlopen", fake_urlopen)

    assert advisors._resolve_local_model("http://127.0.0.1:8000/v1/", "gone") == (
        "served"
    )
    assert opened == ["http://127.0.0.1:8000/v1/models"]
