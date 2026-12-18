//! MCP wire contract for the one protocol revision ALP speaks.
//!
//! ALP implements exactly one Model Context Protocol revision,
//! [`PROTOCOL_VERSION`]. It has no handshake: every request carries its
//! protocol version and the client's capabilities in `params._meta`, servers
//! answer `server/discover`, and nothing depends on an earlier request on the
//! same connection. Older revisions (the `initialize` handshake, `ping`,
//! sessions) are rejected, never negotiated down to.
//!
//! This module holds the constants, the JSON-RPC message types and the
//! request validation. The Python package keeps the same contract in
//! `alp.mcp.protocol`.

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

/// The single protocol revision ALP sends and accepts.
pub const PROTOCOL_VERSION: &str = "2026-07-28";

/// `_meta` key carrying the request's protocol revision.
pub const META_PROTOCOL_VERSION: &str = "io.modelcontextprotocol/protocolVersion";
/// `_meta` key carrying the client's capabilities.
pub const META_CLIENT_CAPABILITIES: &str = "io.modelcontextprotocol/clientCapabilities";
/// `_meta` key carrying the client's `Implementation` (optional).
pub const META_CLIENT_INFO: &str = "io.modelcontextprotocol/clientInfo";
/// `_meta` key carrying the server's `Implementation` on every result.
pub const META_SERVER_INFO: &str = "io.modelcontextprotocol/serverInfo";

/// `resultType` of a finished result.
pub const RESULT_COMPLETE: &str = "complete";

// JSON-RPC 2.0 error codes.
pub const PARSE_ERROR: i64 = -32700;
pub const INVALID_REQUEST: i64 = -32600;
pub const METHOD_NOT_FOUND: i64 = -32601;
pub const INVALID_PARAMS: i64 = -32602;
/// MCP's code for a request in a revision the server does not speak.
pub const UNSUPPORTED_PROTOCOL_VERSION: i64 = -32022;

/// Methods of the earlier, handshake-based revisions. A request for one of
/// them is answered with an UnsupportedProtocolVersion error that names the
/// revision ALP supports; nothing else about it is processed.
pub const LEGACY_HANDSHAKE_METHODS: &[&str] = &["initialize"];

/// A JSON-RPC 2.0 request, or a notification when `id` is `None`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpRequest {
    pub jsonrpc: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub id: Option<Value>,
    pub method: String,
    #[serde(default)]
    pub params: Value,
}

impl McpRequest {
    pub fn new(method: &str, params: Value, id: Value) -> Self {
        Self {
            jsonrpc: "2.0".into(),
            id: Some(id),
            method: method.to_string(),
            params,
        }
    }
}

/// A JSON-RPC 2.0 response: a `result` or an `error`.
///
/// `id` is `None` only for an error answering a message whose id could not
/// be read; it is then left out of the JSON.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpResponse {
    pub jsonrpc: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub id: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<McpError>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpError {
    pub code: i64,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub data: Option<Value>,
}

impl McpResponse {
    pub fn success(id: Value, result: Value) -> Self {
        Self {
            jsonrpc: "2.0".into(),
            id: Some(id),
            result: Some(result),
            error: None,
        }
    }

    pub fn error(id: Option<Value>, code: i64, message: impl Into<String>) -> Self {
        Self::error_with_data(id, code, message, None)
    }

    pub fn error_with_data(
        id: Option<Value>,
        code: i64,
        message: impl Into<String>,
        data: Option<Value>,
    ) -> Self {
        Self {
            jsonrpc: "2.0".into(),
            id,
            result: None,
            error: Some(McpError {
                code,
                message: message.into(),
                data,
            }),
        }
    }

    pub fn method_not_found(id: Value, method: &str) -> Self {
        Self::error(
            Some(id),
            METHOD_NOT_FOUND,
            format!("Method not found: {}", char_prefix(method, 100)),
        )
    }

    pub fn invalid_params(id: Value, problem: &str) -> Self {
        Self::error(
            Some(id),
            INVALID_PARAMS,
            format!("Invalid params: {problem}"),
        )
    }

    /// An UnsupportedProtocolVersion error naming the one supported revision.
    pub fn unsupported_version(id: Value, requested: &str) -> Self {
        Self::error_with_data(
            Some(id),
            UNSUPPORTED_PROTOCOL_VERSION,
            "Unsupported protocol version",
            Some(json!({
                "supported": [PROTOCOL_VERSION],
                "requested": char_prefix(requested, 64),
            })),
        )
    }
}

/// What a decoded JSON-RPC message is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MessageKind {
    Request,
    Notification,
    Response,
    Invalid,
}

/// Whether `value` is a valid MCP request id (a string or an integer).
pub fn is_request_id(value: &Value) -> bool {
    match value {
        Value::String(_) => true,
        Value::Number(n) => n.is_i64() || n.is_u64(),
        _ => false,
    }
}

/// Classify a decoded JSON-RPC message.
pub fn message_kind(message: &Value) -> MessageKind {
    let Some(obj) = message.as_object() else {
        return MessageKind::Invalid;
    };
    if obj.get("jsonrpc").and_then(Value::as_str) != Some("2.0") {
        return MessageKind::Invalid;
    }
    if let Some(method) = obj.get("method") {
        if !method.is_string() {
            return MessageKind::Invalid;
        }
        return match obj.get("id") {
            None => MessageKind::Notification,
            Some(id) if is_request_id(id) => MessageKind::Request,
            Some(_) => MessageKind::Invalid,
        };
    }
    let has_result = obj.contains_key("result");
    let has_error = obj.contains_key("error");
    if has_result == has_error || (has_error && !obj["error"].is_object()) {
        return MessageKind::Invalid;
    }
    match obj.get("id") {
        Some(id) if id.is_null() || is_request_id(id) => MessageKind::Response,
        _ => MessageKind::Invalid,
    }
}

/// Check a request's params for the metadata every request must carry.
///
/// The protocol version and the client capabilities are required;
/// `clientInfo` is optional but must be an `Implementation` when sent. The
/// error names the problem; the caller answers it with `-32602`.
pub fn check_request_meta(params: Option<&Value>) -> Result<(), String> {
    let Some(params) = params else {
        return Err("params._meta is required".into());
    };
    let Some(params) = params.as_object() else {
        return Err("params must be an object carrying _meta".into());
    };
    let Some(meta) = params.get("_meta").and_then(Value::as_object) else {
        return Err("params._meta is required".into());
    };
    if !meta
        .get(META_PROTOCOL_VERSION)
        .and_then(Value::as_str)
        .is_some_and(|version| !version.is_empty())
    {
        return Err(format!("_meta['{META_PROTOCOL_VERSION}'] is required"));
    }
    if !meta
        .get(META_CLIENT_CAPABILITIES)
        .is_some_and(Value::is_object)
    {
        return Err(format!("_meta['{META_CLIENT_CAPABILITIES}'] is required"));
    }
    if let Some(info) = meta.get(META_CLIENT_INFO)
        && !info.is_null()
        && !is_implementation(info)
    {
        return Err(format!(
            "_meta['{META_CLIENT_INFO}'] must have a string name and version"
        ));
    }
    Ok(())
}

fn is_implementation(value: &Value) -> bool {
    value.get("name").is_some_and(Value::is_string)
        && value.get("version").is_some_and(Value::is_string)
}

/// Check a request's method, metadata and protocol version.
///
/// Returns the error response for a request that must not be dispatched:
/// a legacy handshake method, missing metadata, or any revision other than
/// [`PROTOCOL_VERSION`].
pub fn check_request(id: &Value, method: &str, params: Option<&Value>) -> Option<McpResponse> {
    if LEGACY_HANDSHAKE_METHODS.contains(&method) {
        let requested = params
            .and_then(|p| p.get("protocolVersion"))
            .and_then(Value::as_str)
            .unwrap_or_default();
        return Some(McpResponse::unsupported_version(id.clone(), requested));
    }
    if let Err(problem) = check_request_meta(params) {
        return Some(McpResponse::invalid_params(id.clone(), &problem));
    }
    let version = params
        .and_then(|p| p.get("_meta"))
        .and_then(|meta| meta.get(META_PROTOCOL_VERSION))
        .and_then(Value::as_str)
        .unwrap_or_default();
    if version != PROTOCOL_VERSION {
        return Some(McpResponse::unsupported_version(id.clone(), version));
    }
    None
}

/// The first `max_chars` characters of `text`.
pub(crate) fn char_prefix(text: &str, max_chars: usize) -> &str {
    match text.char_indices().nth(max_chars) {
        Some((end, _)) => &text[..end],
        None => text,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn meta_params(version: &str) -> Value {
        json!({
            "_meta": {
                META_PROTOCOL_VERSION: version,
                META_CLIENT_CAPABILITIES: {},
            }
        })
    }

    #[test]
    fn test_request_serde() {
        let req = McpRequest::new("tools/list", meta_params(PROTOCOL_VERSION), json!(1));
        let json = serde_json::to_string(&req).unwrap();
        let parsed: McpRequest = serde_json::from_str(&json).unwrap();
        assert_eq!(parsed.method, "tools/list");
        assert_eq!(
            message_kind(&serde_json::to_value(&req).unwrap()),
            MessageKind::Request
        );
    }

    #[test]
    fn test_response_success() {
        let resp = McpResponse::success(json!(1), json!({"tools": []}));
        assert!(resp.result.is_some());
        assert!(resp.error.is_none());
    }

    #[test]
    fn test_error_without_id_leaves_id_out() {
        let resp = McpResponse::error(None, PARSE_ERROR, "Parse error");
        let value = serde_json::to_value(&resp).unwrap();
        assert!(value.get("id").is_none());
        assert_eq!(value["error"]["code"], PARSE_ERROR);
    }

    #[test]
    fn test_unsupported_version_names_the_one_revision() {
        let long = "x".repeat(200);
        let resp = McpResponse::unsupported_version(json!(7), &long);
        let error = resp.error.unwrap();
        assert_eq!(error.code, UNSUPPORTED_PROTOCOL_VERSION);
        let data = error.data.unwrap();
        assert_eq!(data["supported"], json!(["2026-07-28"]));
        assert_eq!(data["requested"].as_str().unwrap().len(), 64);
    }

    #[test]
    fn test_message_kind() {
        let cases = [
            (
                json!({"jsonrpc": "2.0", "id": 1, "method": "m"}),
                MessageKind::Request,
            ),
            (
                json!({"jsonrpc": "2.0", "id": "a", "method": "m"}),
                MessageKind::Request,
            ),
            (
                json!({"jsonrpc": "2.0", "method": "m"}),
                MessageKind::Notification,
            ),
            (
                json!({"jsonrpc": "2.0", "id": 1, "result": {}}),
                MessageKind::Response,
            ),
            (
                json!({"jsonrpc": "2.0", "id": null, "error": {}}),
                MessageKind::Response,
            ),
            (
                json!({"jsonrpc": "1.0", "id": 1, "method": "m"}),
                MessageKind::Invalid,
            ),
            (
                json!({"jsonrpc": "2.0", "id": 1.5, "method": "m"}),
                MessageKind::Invalid,
            ),
            (
                json!({"jsonrpc": "2.0", "id": true, "method": "m"}),
                MessageKind::Invalid,
            ),
            (
                json!({"jsonrpc": "2.0", "id": null, "method": "m"}),
                MessageKind::Invalid,
            ),
            (
                json!({"jsonrpc": "2.0", "id": 1, "method": 3}),
                MessageKind::Invalid,
            ),
            (
                json!({"jsonrpc": "2.0", "id": 1, "result": {}, "error": {}}),
                MessageKind::Invalid,
            ),
            (
                json!({"jsonrpc": "2.0", "id": 1, "error": "no"}),
                MessageKind::Invalid,
            ),
            (
                json!([{"jsonrpc": "2.0", "id": 1, "method": "m"}]),
                MessageKind::Invalid,
            ),
        ];
        for (message, kind) in cases {
            assert_eq!(message_kind(&message), kind, "{message}");
        }
    }

    #[test]
    fn test_check_request_meta() {
        assert!(check_request_meta(Some(&meta_params(PROTOCOL_VERSION))).is_ok());
        assert!(
            check_request_meta(None)
                .unwrap_err()
                .contains("_meta is required")
        );
        assert!(
            check_request_meta(Some(&json!([])))
                .unwrap_err()
                .contains("must be an object")
        );
        assert!(
            check_request_meta(Some(&json!({"_meta": {META_CLIENT_CAPABILITIES: {}}})))
                .unwrap_err()
                .contains(META_PROTOCOL_VERSION)
        );
        assert!(
            check_request_meta(Some(
                &json!({"_meta": {META_PROTOCOL_VERSION: PROTOCOL_VERSION}})
            ))
            .unwrap_err()
            .contains(META_CLIENT_CAPABILITIES)
        );
        let mut params = meta_params(PROTOCOL_VERSION);
        params["_meta"][META_CLIENT_INFO] = json!({"name": "c"});
        assert!(
            check_request_meta(Some(&params))
                .unwrap_err()
                .contains(META_CLIENT_INFO)
        );
        params["_meta"][META_CLIENT_INFO] = json!({"name": "c", "version": "1"});
        assert!(check_request_meta(Some(&params)).is_ok());
    }

    #[test]
    fn test_check_request_accepts_only_the_current_revision() {
        let id = json!(1);
        assert!(check_request(&id, "tools/list", Some(&meta_params(PROTOCOL_VERSION))).is_none());
        for old in ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"] {
            let resp = check_request(&id, "tools/list", Some(&meta_params(old))).unwrap();
            let error = resp.error.unwrap();
            assert_eq!(error.code, UNSUPPORTED_PROTOCOL_VERSION);
            assert_eq!(error.data.unwrap()["requested"], old);
        }
    }

    #[test]
    fn test_char_prefix_counts_characters() {
        assert_eq!(char_prefix("héllo", 2), "hé");
        assert_eq!(char_prefix("hi", 10), "hi");
    }
}
