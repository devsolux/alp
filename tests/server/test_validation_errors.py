"""The answer to a request body that does not fit its model."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from alp.core.config import ALPConfig  # noqa: E402
from alp.server.app import create_app  # noqa: E402

_JSON = {"Content-Type": "application/json"}


@pytest.fixture
def client():
    engine = MagicMock(engine_id="ollama")
    engine.list_models.return_value = ["m"]
    config = ALPConfig()
    config.traces.enabled = False
    config.telemetry.enabled = False
    app = create_app(engine, "m", config=config)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("number", ["1e999", "-1e999", "NaN"])
def test_a_number_that_json_lacks_gets_422(client, number):
    """Regression: FastAPI's answer repeats the input, and JSON cannot carry an
    infinite number, so a wrong body ended in a 500."""
    response = client.post(
        "/v1/feedback", content=f'{{"score": {number}}}', headers=_JSON
    )

    assert response.status_code == 422
    # The web UI reads ``loc`` and ``msg``.
    assert response.json() == {
        "detail": [
            {"type": "missing", "loc": ["body", "trace_id"], "msg": "Field required"}
        ]
    }


@pytest.mark.parametrize(
    "body",
    ['{"trace_id": {"key": "sk-secret"}, "score": 1}', '{"trace_id": "sk-secret"'],
    ids=["wrong type", "malformed JSON"],
)
def test_the_answer_does_not_repeat_the_input(client, body):
    response = client.post("/v1/feedback", content=body, headers=_JSON)

    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert set(error) == {"type", "loc", "msg"}
    assert "sk-secret" not in response.text
