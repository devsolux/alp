"""Tests for the MCP 2026-07-28 wire contract in ``alp.mcp.protocol``."""

from __future__ import annotations

import json

import pytest

from alp.mcp import protocol
from alp.mcp.protocol import (
    HEADER_MISMATCH,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    META_CLIENT_CAPABILITIES,
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    PARSE_ERROR,
    PROTOCOL_VERSION,
    UNSUPPORTED_PROTOCOL_VERSION,
    MCPError,
    MCPRequest,
    MCPResponse,
    check_request_meta,
    response_kind,
    result_type,
    unsupported_version_error,
)


def _meta(**overrides):
    meta = {META_PROTOCOL_VERSION: PROTOCOL_VERSION, META_CLIENT_CAPABILITIES: {}}
    meta.update(overrides)
    return {"_meta": meta}


class TestVersion:
    def test_exactly_one_revision(self):
        assert PROTOCOL_VERSION == "2026-07-28"

    def test_no_legacy_negotiation_names(self):
        for name in (
            "LATEST_PROTOCOL_VERSION",
            "SUPPORTED_PROTOCOL_VERSIONS",
            "MCPNotification",
        ):
            assert not hasattr(protocol, name)


class TestMCPRequest:
    def test_one_line_compact_json(self):
        req = MCPRequest(method="tools/call", params={"text": "a\nb"}, id=3)
        line = req.to_json()
        assert "\n" not in line
        assert json.loads(line) == {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"text": "a\nb"},
        }

    def test_notification_has_no_id(self):
        req = MCPRequest(method="notifications/cancelled", id=None)
        assert "id" not in req.to_dict()

    def test_header_params_stay_out_of_body(self):
        req = MCPRequest(method="tools/call", id=1, header_params={"Region": "eu"})
        assert "Region" not in req.to_json()

    def test_protocol_version_property(self):
        assert MCPRequest("tools/list", _meta()).protocol_version == PROTOCOL_VERSION
        assert MCPRequest("tools/list").protocol_version is None

    def test_non_ascii_kept(self):
        assert "ü" in MCPRequest("x", {"v": "ü"}).to_json()


class TestMCPResponse:
    def test_success(self):
        parsed = json.loads(MCPResponse(result={"value": 42}, id=5).to_json())
        assert parsed == {"jsonrpc": "2.0", "id": 5, "result": {"value": 42}}

    def test_error_excludes_result(self):
        parsed = json.loads(MCPResponse.error_response(1, PARSE_ERROR, "x").to_json())
        assert "result" not in parsed
        assert parsed["error"] == {"code": PARSE_ERROR, "message": "x"}

    def test_error_with_data(self):
        resp = MCPResponse.error_response(1, INTERNAL_ERROR, "Oops", data={"d": 1})
        assert resp.error["data"] == {"d": 1}

    def test_null_id_error(self):
        parsed = json.loads(
            MCPResponse.error_response(None, PARSE_ERROR, "x").to_json()
        )
        assert "id" not in parsed

    def test_from_dict_ignores_non_object_error(self):
        resp = MCPResponse.from_dict({"jsonrpc": "2.0", "id": 1, "error": "bad"})
        assert resp.error is None

    def test_unsupported_version_error(self):
        resp = unsupported_version_error(7, "2025-11-25")
        assert resp.id == 7
        assert resp.error["code"] == UNSUPPORTED_PROTOCOL_VERSION
        assert resp.error["data"] == {
            "supported": [PROTOCOL_VERSION],
            "requested": "2025-11-25",
        }

    def test_unsupported_version_error_truncates_requested(self):
        resp = unsupported_version_error(1, "x" * 500)
        assert len(resp.error["data"]["requested"]) == 64


class TestResponseKind:
    @pytest.mark.parametrize(
        ("message", "kind"),
        [
            ({"jsonrpc": "2.0", "id": 1, "method": "m"}, "request"),
            ({"jsonrpc": "2.0", "id": "a", "method": "m"}, "request"),
            ({"jsonrpc": "2.0", "method": "m"}, "notification"),
            ({"jsonrpc": "2.0", "id": 1, "result": {}}, "response"),
            ({"jsonrpc": "2.0", "id": None, "error": {"code": 1}}, "response"),
            ({"jsonrpc": "2.0", "id": True, "method": "m"}, "invalid"),
            ({"jsonrpc": "2.0", "id": 1.5, "method": "m"}, "invalid"),
            ({"jsonrpc": "2.0", "id": None, "method": "m"}, "invalid"),
            ({"jsonrpc": "2.0", "id": 1, "method": 5}, "invalid"),
            ({"jsonrpc": "1.0", "id": 1, "method": "m"}, "invalid"),
            ({"jsonrpc": "2.0", "id": 1, "result": {}, "error": {}}, "invalid"),
            ({"jsonrpc": "2.0", "id": 1}, "invalid"),
            ({"jsonrpc": "2.0", "id": 1, "error": "x"}, "invalid"),
            ([{"jsonrpc": "2.0", "id": 1, "method": "m"}], "invalid"),
            ("text", "invalid"),
        ],
    )
    def test_classify(self, message, kind):
        assert response_kind(message) == kind


class TestCheckRequestMeta:
    def test_valid(self):
        assert check_request_meta(_meta()) is None

    def test_valid_with_client_info(self):
        info = {"name": "c", "version": "1"}
        assert check_request_meta(_meta(**{META_CLIENT_INFO: info})) is None

    @pytest.mark.parametrize(
        "params",
        [
            None,
            [],
            {},
            {"_meta": []},
            {"_meta": {META_CLIENT_CAPABILITIES: {}}},
            {"_meta": {META_PROTOCOL_VERSION: "", META_CLIENT_CAPABILITIES: {}}},
            {"_meta": {META_PROTOCOL_VERSION: PROTOCOL_VERSION}},
            {
                "_meta": {
                    META_PROTOCOL_VERSION: PROTOCOL_VERSION,
                    META_CLIENT_CAPABILITIES: [],
                }
            },
            _meta(**{META_CLIENT_INFO: {"name": "c"}}),
        ],
    )
    def test_problems(self, params):
        assert check_request_meta(params)


class TestResultType:
    def test_absent_is_complete(self):
        assert result_type({}) == "complete"

    def test_explicit(self):
        assert result_type({"resultType": "input_required"}) == "input_required"

    def test_invalid(self):
        assert result_type([]) is None
        assert result_type({"resultType": 3}) is None


class TestMCPError:
    def test_error_is_exception(self):
        assert isinstance(MCPError(code=METHOD_NOT_FOUND, message="x"), Exception)

    def test_error_str(self):
        err = MCPError(code=-32601, message="Not found")
        assert "-32601" in str(err)
        assert "Not found" in str(err)


class TestErrorCodes:
    def test_json_rpc_codes(self):
        assert (PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND) == (
            -32700,
            -32600,
            -32601,
        )
        assert (INVALID_PARAMS, INTERNAL_ERROR) == (-32602, -32603)

    def test_mcp_codes(self):
        assert HEADER_MISMATCH == -32020
        assert MISSING_REQUIRED_CLIENT_CAPABILITY == -32021
        assert UNSUPPORTED_PROTOCOL_VERSION == -32022
