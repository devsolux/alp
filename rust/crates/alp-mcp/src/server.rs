//! MCP server core: ALP tools for MCP clients over JSON-RPC.
//!
//! It speaks only [`PROTOCOL_VERSION`], like the Python server
//! (`alp.mcp.server`):
//!
//! * every request must carry `_meta` with that protocol version and the
//!   client's capabilities; nothing depends on an earlier request;
//! * `server/discover`, `tools/list` and `tools/call` are implemented;
//!   `initialize` is answered with an UnsupportedProtocolVersion error naming
//!   the supported revision, and every other method (`ping` included) with
//!   `Method not found`;
//! * every result carries ALP's identity in
//!   `_meta["io.modelcontextprotocol/serverInfo"]` ([`crate::identity`]).
//!
//! The server is transport-independent: [`McpServer::handle_json`] takes one
//! JSON-RPC message and returns the reply, or `None` when there is none.
//! Tool calls run through the executor's capability policy as agent `mcp`.

use crate::identity;
use crate::protocol::{
    INVALID_PARAMS, INVALID_REQUEST, META_SERVER_INFO, McpResponse, MessageKind, PARSE_ERROR,
    PROTOCOL_VERSION, RESULT_COMPLETE, char_prefix, check_request, is_request_id, message_kind,
};
use alp_core::error::{ALPError, ToolError};
use alp_tools::{BaseTool, ToolExecutor};
use serde_json::{Map, Value, json};
use std::collections::BTreeSet;
use std::sync::Arc;

/// Cache hint for `server/discover` and `tools/list`, in milliseconds. The
/// tool set is fixed for the server's lifetime, but a restart with other
/// tools changes it, so clients re-read it every five minutes.
pub const LIST_TTL_MS: u64 = 300_000;
/// `private`: a shared cache must not hand one caller's list to another.
pub const CACHE_SCOPE: &str = "private";
/// Upper bound, in characters, for the text one tool result returns.
pub const MAX_RESULT_CHARS: usize = 1_000_000;
/// Agent id the executor's capability policy sees for MCP calls.
pub const AGENT_ID: &str = "mcp";

pub struct McpServer {
    executor: Arc<ToolExecutor>,
    /// Names of the served tools.
    served: BTreeSet<String>,
    /// The `tools/list` entries, sorted by name.
    tool_list: Vec<Value>,
    server_info: Value,
}

impl McpServer {
    /// Serve the executor's tools. A tool whose input schema is not an
    /// object schema, as MCP requires, is left out.
    pub fn new(executor: Arc<ToolExecutor>) -> Self {
        let mut names = executor.list_tools();
        names.sort();
        let mut served = BTreeSet::new();
        let mut tool_list = Vec::new();
        for name in names {
            let Some(tool) = executor.get_tool(&name) else {
                continue;
            };
            let spec = tool.spec();
            if spec.parameters.get("type").and_then(Value::as_str) != Some("object") {
                tracing::warn!(
                    tool = %name,
                    "Not serving tool over MCP: its input schema root must have type \"object\""
                );
                continue;
            }
            tool_list.push(json!({
                "name": name,
                "description": spec.description,
                "inputSchema": spec.parameters,
            }));
            served.insert(name);
        }
        Self {
            executor,
            served,
            tool_list,
            server_info: identity::server_info(),
        }
    }

    /// Names of the served tools, sorted.
    pub fn tool_names(&self) -> Vec<String> {
        self.served.iter().cloned().collect()
    }

    /// Process one JSON-RPC message string; `None` means no reply.
    ///
    /// Notifications and stray responses get no reply.
    pub fn handle_json(&self, json_str: &str) -> Option<String> {
        let response = match serde_json::from_str::<Value>(json_str) {
            Ok(message) => self.handle(&message)?,
            Err(_) => McpResponse::error(None, PARSE_ERROR, "Parse error"),
        };
        serde_json::to_string(&response).ok()
    }

    /// Process one decoded JSON-RPC message; `None` means no reply.
    pub fn handle(&self, message: &Value) -> Option<McpResponse> {
        match message_kind(message) {
            MessageKind::Invalid => {
                let id = message.get("id").filter(|id| is_request_id(id)).cloned();
                Some(McpResponse::error(id, INVALID_REQUEST, "Invalid Request"))
            }
            MessageKind::Notification | MessageKind::Response => None,
            MessageKind::Request => Some(self.handle_request(message)),
        }
    }

    fn handle_request(&self, message: &Value) -> McpResponse {
        let id = message.get("id").cloned().unwrap_or(Value::Null);
        let method = message
            .get("method")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let params = message.get("params");
        if let Some(rejection) = check_request(&id, method, params) {
            return rejection;
        }
        // check_request admits only object params.
        let empty = Map::new();
        let params = params.and_then(Value::as_object).unwrap_or(&empty);
        match method {
            "server/discover" => McpResponse::success(id, self.discover()),
            "tools/list" => self.tools_list(id, params),
            "tools/call" => self.tools_call(id, params),
            _ => McpResponse::method_not_found(id, method),
        }
    }

    /// A finished result: `resultType`, the fields, and ALP's identity.
    fn complete(&self, fields: Value) -> Value {
        let mut result = Map::new();
        result.insert("resultType".into(), RESULT_COMPLETE.into());
        if let Value::Object(mut fields) = fields {
            result.append(&mut fields);
        }
        let mut meta = Map::new();
        meta.insert(META_SERVER_INFO.into(), self.server_info.clone());
        result.insert("_meta".into(), Value::Object(meta));
        Value::Object(result)
    }

    fn discover(&self) -> Value {
        self.complete(json!({
            "supportedVersions": [PROTOCOL_VERSION],
            "capabilities": { "tools": {} },
            "ttlMs": LIST_TTL_MS,
            "cacheScope": CACHE_SCOPE,
        }))
    }

    fn tools_list(&self, id: Value, params: &Map<String, Value>) -> McpResponse {
        if params.get("cursor").is_some_and(|cursor| !cursor.is_null()) {
            // Every tool fits on one page, so the server never issues a cursor.
            return McpResponse::invalid_params(id, "unknown cursor");
        }
        McpResponse::success(
            id,
            self.complete(json!({
                "tools": self.tool_list,
                "ttlMs": LIST_TTL_MS,
                "cacheScope": CACHE_SCOPE,
            })),
        )
    }

    fn tools_call(&self, id: Value, params: &Map<String, Value>) -> McpResponse {
        let Some(name) = params
            .get("name")
            .and_then(Value::as_str)
            .filter(|name| !name.is_empty())
        else {
            return McpResponse::invalid_params(id, "name must be a string");
        };
        if params.contains_key("inputResponses") || params.contains_key("requestState") {
            return McpResponse::invalid_params(id, "this server never asks for input");
        }
        let empty = Value::Object(Map::new());
        let arguments = match params.get("arguments") {
            None | Some(Value::Null) => &empty,
            Some(arguments @ Value::Object(_)) => arguments,
            Some(_) => return McpResponse::invalid_params(id, "arguments must be an object"),
        };
        if !self.served.contains(name) {
            return McpResponse::error(
                Some(id),
                INVALID_PARAMS,
                format!("Unknown tool: {}", char_prefix(name, 100)),
            );
        }

        let (text, is_error) = match self.executor.execute(name, arguments, Some(AGENT_ID), None) {
            Ok(result) if result.success => (result.content, false),
            Ok(result) if result.content.is_empty() => (format!("'{name}' failed."), true),
            Ok(result) => (result.content, true),
            // A failure inside the tool: its text may hold paths or
            // internals, so the caller gets a fixed message.
            Err(ALPError::Tool(ToolError::Execution(_))) => {
                (format!("'{name}' failed with an internal error."), true)
            }
            // ALP's own refusal (capability, taint, timeout, parameters):
            // written for the caller and safe to return.
            Err(ALPError::Tool(refusal)) => (refusal.to_string(), true),
            Err(_) => (format!("'{name}' failed with an internal error."), true),
        };
        self.tool_result(id, text, is_error)
    }

    fn tool_result(&self, id: Value, text: String, is_error: bool) -> McpResponse {
        let text = match text.char_indices().nth(MAX_RESULT_CHARS) {
            Some((end, _)) => format!("{}\n[truncated]", &text[..end]),
            None => text,
        };
        McpResponse::success(
            id,
            self.complete(json!({
                "content": [{ "type": "text", "text": text }],
                "isError": is_error,
            })),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::{
        META_CLIENT_CAPABILITIES, META_PROTOCOL_VERSION, METHOD_NOT_FOUND, McpRequest,
        UNSUPPORTED_PROTOCOL_VERSION,
    };
    use alp_tools::builtin::calculator::CalculatorTool;
    use alp_tools::builtin::think::ThinkTool;

    fn make_server() -> McpServer {
        let mut exec = ToolExecutor::new(None, None);
        exec.register(alp_tools::builtin::BuiltinTool::Think(ThinkTool));
        exec.register(alp_tools::builtin::BuiltinTool::Calculator(CalculatorTool));
        McpServer::new(Arc::new(exec))
    }

    fn meta(version: &str) -> Value {
        json!({
            META_PROTOCOL_VERSION: version,
            META_CLIENT_CAPABILITIES: {},
        })
    }

    /// A request in the current revision, with `params` plus `_meta`.
    fn request(method: &str, mut params: Value, id: Value) -> Value {
        params["_meta"] = meta(PROTOCOL_VERSION);
        serde_json::to_value(McpRequest::new(method, params, id)).unwrap()
    }

    fn call(server: &McpServer, message: Value) -> Value {
        serde_json::to_value(server.handle(&message).expect("a reply")).unwrap()
    }

    fn assert_complete(result: &Value) {
        assert_eq!(result["resultType"], "complete");
        let info = &result["_meta"][META_SERVER_INFO];
        assert_eq!(info["name"], "alp");
        assert_eq!(info["version"], env!("CARGO_PKG_VERSION"));
    }

    #[test]
    fn test_discover_advertises_only_the_current_revision() {
        let server = make_server();
        let reply = call(&server, request("server/discover", json!({}), json!(1)));
        assert_eq!(reply["id"], 1);
        let result = &reply["result"];
        assert_complete(result);
        assert_eq!(result["supportedVersions"], json!(["2026-07-28"]));
        assert_eq!(result["capabilities"], json!({ "tools": {} }));
        assert_eq!(result["ttlMs"], LIST_TTL_MS);
        assert_eq!(result["cacheScope"], CACHE_SCOPE);
    }

    #[test]
    fn test_initialize_is_rejected_with_the_supported_revision() {
        let server = make_server();
        for version in ["2025-11-25", "2025-06-18", "2026-07-28"] {
            let message = serde_json::to_value(McpRequest::new(
                "initialize",
                json!({
                    "protocolVersion": version,
                    "capabilities": {},
                    "clientInfo": {"name": "old", "version": "1"},
                }),
                json!("init"),
            ))
            .unwrap();
            let reply = call(&server, message);
            assert!(reply.get("result").is_none());
            assert_eq!(reply["id"], "init");
            assert_eq!(reply["error"]["code"], UNSUPPORTED_PROTOCOL_VERSION);
            assert_eq!(reply["error"]["data"]["supported"], json!(["2026-07-28"]));
            assert_eq!(reply["error"]["data"]["requested"], version);
        }
    }

    #[test]
    fn test_older_revisions_are_rejected_on_every_method() {
        let server = make_server();
        for old in ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05", ""] {
            for method in ["server/discover", "tools/list", "tools/call"] {
                let message = serde_json::to_value(McpRequest::new(
                    method,
                    json!({ "name": "calculator", "_meta": meta(old) }),
                    json!(5),
                ))
                .unwrap();
                let reply = call(&server, message);
                assert!(reply.get("result").is_none(), "{method} {old}");
                let code = reply["error"]["code"].as_i64().unwrap();
                if old.is_empty() {
                    assert_eq!(code, INVALID_PARAMS);
                } else {
                    assert_eq!(code, UNSUPPORTED_PROTOCOL_VERSION);
                    assert_eq!(reply["error"]["data"]["requested"], old);
                }
            }
        }
    }

    #[test]
    fn test_request_without_meta_is_invalid_params() {
        let server = make_server();
        let message =
            serde_json::to_value(McpRequest::new("tools/list", json!({}), json!(1))).unwrap();
        let reply = call(&server, message);
        assert_eq!(reply["error"]["code"], INVALID_PARAMS);
        assert!(
            reply["error"]["message"]
                .as_str()
                .unwrap()
                .contains("_meta is required")
        );
    }

    #[test]
    fn test_ping_and_unknown_methods_are_not_found() {
        let server = make_server();
        for method in ["ping", "resources/list", "notifications/initialized"] {
            let reply = call(&server, request(method, json!({}), json!(9)));
            assert_eq!(reply["error"]["code"], METHOD_NOT_FOUND, "{method}");
        }
    }

    #[test]
    fn test_notifications_and_responses_get_no_reply() {
        let server = make_server();
        let notification = json!({"jsonrpc": "2.0", "method": "notifications/cancelled"});
        assert!(server.handle(&notification).is_none());
        let response = json!({"jsonrpc": "2.0", "id": 1, "result": {}});
        assert!(server.handle(&response).is_none());
        assert!(server.handle_json(&notification.to_string()).is_none());
    }

    #[test]
    fn test_invalid_and_unparsable_messages() {
        let server = make_server();
        let reply: Value = serde_json::from_str(&server.handle_json("{not json").unwrap()).unwrap();
        assert_eq!(reply["error"]["code"], PARSE_ERROR);
        assert!(reply.get("id").is_none());

        let reply = call(
            &server,
            json!({"jsonrpc": "1.0", "id": 4, "method": "tools/list"}),
        );
        assert_eq!(reply["error"]["code"], INVALID_REQUEST);
        assert_eq!(reply["id"], 4);

        let reply = call(
            &server,
            json!([{"jsonrpc": "2.0", "id": 4, "method": "tools/list"}]),
        );
        assert_eq!(reply["error"]["code"], INVALID_REQUEST);
        assert!(reply.get("id").is_none());
    }

    #[test]
    fn test_tools_list() {
        let server = make_server();
        let reply = call(&server, request("tools/list", json!({}), json!(2)));
        let result = &reply["result"];
        assert_complete(result);
        assert_eq!(result["ttlMs"], LIST_TTL_MS);
        let tools = result["tools"].as_array().unwrap();
        let names: Vec<&str> = tools.iter().map(|t| t["name"].as_str().unwrap()).collect();
        assert_eq!(names, ["calculator", "think"]);
        for tool in tools {
            assert_eq!(tool["inputSchema"]["type"], "object");
            assert!(tool["description"].is_string());
            assert!(tool.get("type").is_none(), "not an OpenAI function spec");
        }
        assert_eq!(server.tool_names(), ["calculator", "think"]);
    }

    #[test]
    fn test_tools_list_rejects_a_cursor() {
        let server = make_server();
        let reply = call(
            &server,
            request("tools/list", json!({"cursor": "x"}), json!(2)),
        );
        assert_eq!(reply["error"]["code"], INVALID_PARAMS);
    }

    #[test]
    fn test_tools_call() {
        let server = make_server();
        let reply = call(
            &server,
            request(
                "tools/call",
                json!({ "name": "calculator", "arguments": {"expression": "2+2"} }),
                json!(3),
            ),
        );
        let result = &reply["result"];
        assert_complete(result);
        assert_eq!(result["isError"], false);
        assert!(result["content"][0]["text"].as_str().unwrap().contains('4'));
    }

    #[test]
    fn test_tools_call_rejects_bad_params() {
        let server = make_server();
        let cases = [
            json!({ "arguments": {} }),
            json!({ "name": "" }),
            json!({ "name": "calculator", "arguments": [] }),
            json!({ "name": "calculator", "requestState": "s" }),
            json!({ "name": "calculator", "inputResponses": {} }),
            json!({ "name": "shell_exec", "arguments": {} }),
        ];
        for params in cases {
            let reply = call(&server, request("tools/call", params.clone(), json!(3)));
            assert_eq!(reply["error"]["code"], INVALID_PARAMS, "{params}");
        }
    }

    #[test]
    fn test_tool_result_is_truncated() {
        let server = make_server();
        let reply = server.tool_result(json!(1), "é".repeat(MAX_RESULT_CHARS + 5), false);
        let text = reply.result.unwrap()["content"][0]["text"]
            .as_str()
            .unwrap()
            .to_string();
        assert!(text.ends_with("\n[truncated]"));
        assert_eq!(
            text.chars().count(),
            MAX_RESULT_CHARS + "\n[truncated]".len()
        );
    }
}
