//! What the HTTP engines share: request headers and streamed replies.

use crate::traits::{StreamItem, TokenStream};
use alp_core::error::{ALPError, EngineError};
use reqwest::header::{AUTHORIZATION, CONTENT_TYPE, HeaderMap, HeaderValue};
use serde_json::Value;
use std::collections::VecDeque;

/// The base URL of the server at `host`. A host without a scheme gets
/// `http`, and one without a port gets `port`.
pub(crate) fn base_url(host: &str, port: u16) -> String {
    let (scheme, address) = host.split_once("://").unwrap_or(("http", host));
    let address = address.trim_end_matches('/');
    let (server, path) = address.split_at(address.find('/').unwrap_or(address.len()));
    // Credentials and an IPv6 address contain colons too, but they end in
    // `@` and `]`.
    let has_port = server
        .rsplit(['@', ']'])
        .next()
        .is_some_and(|end| end.contains(':'));
    if has_port {
        format!("{scheme}://{server}{path}")
    } else {
        format!("{scheme}://{server}:{port}{path}")
    }
}

/// The headers of a JSON request, with `api_key` as the bearer token.
pub(crate) fn json_headers(api_key: Option<&str>) -> Result<HeaderMap, ALPError> {
    let mut headers = HeaderMap::new();
    headers.insert(CONTENT_TYPE, HeaderValue::from_static("application/json"));
    if let Some(key) = api_key {
        // The message must not repeat the key: it ends up in logs.
        let bearer = HeaderValue::from_str(&format!("Bearer {key}")).map_err(|_| {
            ALPError::Engine(EngineError::Http(
                "the API key cannot be sent in an HTTP header; check it for line breaks".into(),
            ))
        })?;
        headers.insert(AUTHORIZATION, bearer);
    }
    Ok(headers)
}

/// What one event of a streamed reply carries.
pub(crate) struct StreamEvent {
    /// The generated text, empty for an event without any.
    pub text: String,
    /// Whether the reply ends here.
    pub done: bool,
}

/// Reads an event of the OpenAI-compatible `/v1/chat/completions` stream,
/// which ends with `[DONE]`.
pub(crate) fn openai_event(event: &Value) -> StreamEvent {
    StreamEvent {
        text: text_of(&event["choices"][0]["delta"]["content"]),
        done: false,
    }
}

/// The text in `value`, empty when it holds none.
pub(crate) fn text_of(value: &Value) -> String {
    value.as_str().unwrap_or_default().to_string()
}

/// The generated text of a streamed reply that carries one JSON event per
/// line, either bare (Ollama) or in the `data:` lines of server-sent events.
/// `read_event` reads the engine's event format.
///
/// The stream ends with the reply, with the first error the server reports
/// in it, or with the error that interrupted it.
pub(crate) fn token_stream(
    response: reqwest::Response,
    read_event: fn(&Value) -> StreamEvent,
) -> TokenStream {
    let reply = StreamedReply {
        response,
        read_event,
        line: Vec::new(),
        ready: VecDeque::new(),
        ended: false,
    };
    Box::pin(futures::stream::unfold(reply, |mut reply| async move {
        let item = reply.next_item().await?;
        Some((item, reply))
    }))
}

struct StreamedReply {
    response: reqwest::Response,
    read_event: fn(&Value) -> StreamEvent,
    /// The line received so far. The network cuts a reply anywhere, also
    /// inside an event or a UTF-8 character, so only whole lines are read.
    line: Vec<u8>,
    /// Items read but not yet yielded: one network chunk can hold many.
    ready: VecDeque<StreamItem>,
    ended: bool,
}

impl StreamedReply {
    async fn next_item(&mut self) -> Option<StreamItem> {
        while self.ready.is_empty() && !self.ended {
            match self.response.chunk().await {
                Ok(Some(bytes)) => self.read_bytes(&bytes),
                Ok(None) => {
                    // The last line may lack its newline.
                    self.end_line();
                    self.ended = true;
                }
                Err(error) => self.fail(error.to_string()),
            }
        }
        self.ready.pop_front()
    }

    fn read_bytes(&mut self, mut bytes: &[u8]) {
        while !self.ended
            && let Some(end) = bytes.iter().position(|byte| *byte == b'\n')
        {
            self.line.extend_from_slice(&bytes[..end]);
            self.end_line();
            bytes = &bytes[end + 1..];
        }
        self.line.extend_from_slice(bytes);
    }

    /// Read the event in the finished line.
    fn end_line(&mut self) {
        let line = std::mem::take(&mut self.line);
        let line = String::from_utf8_lossy(&line);
        let data = line.trim().trim_prefix("data:").trim_start();
        if data == "[DONE]" {
            self.ended = true;
            return;
        }
        // Blank lines, comments and the other fields of server-sent events
        // are not JSON.
        let Ok(event) = serde_json::from_str::<Value>(data) else {
            return;
        };
        if let Some(message) = error_message(&event) {
            self.fail(message);
            return;
        }
        let StreamEvent { text, done } = (self.read_event)(&event);
        if !text.is_empty() {
            self.ready.push_back(Ok(text));
        }
        self.ended = done;
    }

    fn fail(&mut self, message: String) {
        self.ready
            .push_back(Err(ALPError::Engine(EngineError::Streaming(message))));
        self.ended = true;
    }
}

/// The error a server reports inside a reply: `{"error": {"message": ...}}`
/// from the OpenAI-compatible servers and llama.cpp, `{"error": "..."}` from
/// Ollama.
fn error_message(event: &Value) -> Option<String> {
    match &event["error"] {
        Value::String(message) if !message.is_empty() => Some(message.clone()),
        error @ Value::Object(fields) => Some(
            fields
                .get("message")
                .and_then(Value::as_str)
                .map_or_else(|| error.to_string(), String::from),
        ),
        _ => None,
    }
}
