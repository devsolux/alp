//! HTTP request tool.

use crate::traits::BaseTool;
use alp_core::{ALPError, ToolResult, ToolSpec};
use alp_security::ssrf::check_ssrf;
use serde_json::Value;
use std::collections::HashMap;
use std::sync::LazyLock;

static SPEC: LazyLock<ToolSpec> = LazyLock::new(|| ToolSpec {
    name: "http_request".into(),
    description: "Make an HTTP request".into(),
    parameters: serde_json::json!({
        "type": "object",
        "properties": {
            "url": { "type": "string", "description": "URL to request" },
            "method": { "type": "string", "description": "HTTP method (GET, POST, etc.)" },
            "body": { "type": "string", "description": "Request body (optional)" },
            "headers": { "type": "object", "description": "HTTP headers (optional)" }
        },
        "required": ["url"]
    }),
    category: "network".into(),
    latency_estimate: 0.0,
    requires_confirmation: false,
    timeout_seconds: 30.0,
    required_capabilities: vec!["network:fetch".into()],
    metadata: HashMap::new(),
});

/// Bytes of response body kept in the tool output.
const MAX_BODY_BYTES: usize = 10_000;

/// Redirect hops followed before the request fails (reqwest's default).
const MAX_REDIRECTS: usize = 10;

/// Follow redirects only to targets that pass the same SSRF check as the
/// first URL, so a public page cannot bounce the request to a private or
/// cloud-metadata address.
fn ssrf_checked_redirects() -> reqwest::redirect::Policy {
    reqwest::redirect::Policy::custom(|attempt| {
        if attempt.previous().len() >= MAX_REDIRECTS {
            return attempt.error(format!("too many redirects (max {MAX_REDIRECTS})"));
        }
        match check_ssrf(attempt.url().as_str()) {
            Some(reason) => attempt.error(format!("redirect blocked: {reason}")),
            None => attempt.follow(),
        }
    })
}

fn build_client() -> Result<reqwest::blocking::Client, ALPError> {
    reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(30))
        .redirect(ssrf_checked_redirects())
        .build()
        .map_err(|e| ALPError::Io(std::io::Error::other(e.to_string())))
}

/// Keep at most `MAX_BODY_BYTES` of `body`, cut on a UTF-8 character boundary.
fn truncate_body(body: &str) -> String {
    if body.len() > MAX_BODY_BYTES {
        let end = body.floor_char_boundary(MAX_BODY_BYTES);
        format!("{}...(truncated)", &body[..end])
    } else {
        body.to_string()
    }
}

pub struct HttpRequestTool;

impl BaseTool for HttpRequestTool {
    fn tool_id(&self) -> &str {
        "http_request"
    }
    fn spec(&self) -> &ToolSpec {
        &SPEC
    }
    fn execute(&self, params: &Value) -> Result<ToolResult, ALPError> {
        let url = params["url"].as_str().unwrap_or("");
        let method = params["method"].as_str().unwrap_or("GET").to_uppercase();

        if let Some(ssrf_error) = check_ssrf(url) {
            return Ok(ToolResult::failure("http_request", ssrf_error));
        }

        let client = build_client()?;

        let mut request = match method.as_str() {
            "POST" => client.post(url),
            "PUT" => client.put(url),
            "DELETE" => client.delete(url),
            "PATCH" => client.patch(url),
            "HEAD" => client.head(url),
            _ => client.get(url),
        };

        if let Some(body) = params["body"].as_str() {
            request = request.body(body.to_string());
        }

        if let Some(headers) = params["headers"].as_object() {
            for (k, v) in headers {
                if let Some(val) = v.as_str() {
                    request = request.header(k.as_str(), val);
                }
            }
        }

        match request.send() {
            Ok(resp) => {
                let status = resp.status().as_u16();
                let body = resp.text().unwrap_or_default();
                let content = format!("Status: {status}\n{}", truncate_body(&body));
                if status < 400 {
                    Ok(ToolResult::success("http_request", content))
                } else {
                    Ok(ToolResult::failure("http_request", content))
                }
            }
            Err(e) => Ok(ToolResult::failure(
                "http_request",
                format!("Request failed: {e}"),
            )),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;

    fn error_chain(error: &dyn std::error::Error) -> String {
        let mut text = error.to_string();
        let mut source = error.source();
        while let Some(cause) = source {
            text.push_str(": ");
            text.push_str(&cause.to_string());
            source = cause.source();
        }
        text
    }

    #[test]
    fn test_truncate_body_keeps_multibyte_character_whole() {
        // Byte MAX_BODY_BYTES falls inside the two-byte "é"; slicing there
        // would panic.
        let body = format!("{}é{}", "a".repeat(MAX_BODY_BYTES - 1), "b".repeat(10));
        let truncated = truncate_body(&body);
        assert_eq!(
            truncated,
            format!("{}...(truncated)", "a".repeat(MAX_BODY_BYTES - 1))
        );
        assert_eq!(truncate_body("short"), "short");
    }

    /// Serve one redirect to `location(port)` and assert the client refuses
    /// to follow it without contacting the target.
    fn assert_redirect_blocked(location: fn(u16) -> String) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let target = location(port);
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut request = [0u8; 1024];
            let _ = stream.read(&mut request).unwrap();
            let response = format!(
                "HTTP/1.1 302 Found\r\nLocation: {target}\r\n\
                 Content-Length: 0\r\nConnection: close\r\n\r\n"
            );
            stream.write_all(response.as_bytes()).unwrap();
            listener
        });

        // The first hop is sent directly so the test can use a loopback
        // server; `execute` would refuse it before any request is made.
        let error = build_client()
            .unwrap()
            .get(format!("http://127.0.0.1:{port}/"))
            .send()
            .unwrap_err();

        let chain = error_chain(&error);
        assert!(chain.contains("redirect blocked"), "{chain}");
        let listener = server.join().unwrap();
        listener.set_nonblocking(true).unwrap();
        assert!(
            listener.accept().is_err(),
            "the private redirect target must not be contacted"
        );
    }

    #[test]
    fn test_redirect_to_private_address_is_blocked() {
        assert_redirect_blocked(|port| format!("http://127.0.0.1:{port}/secret"));
    }

    #[test]
    fn test_redirect_to_ipv4_mapped_loopback_is_blocked() {
        assert_redirect_blocked(|port| format!("http://[::ffff:127.0.0.1]:{port}/secret"));
    }

    #[test]
    fn test_redirect_with_credentials_is_blocked() {
        assert_redirect_blocked(|port| format!("http://user:pw@127.0.0.1:{port}/secret"));
    }

    #[test]
    fn test_execute_refuses_parser_differential_url() {
        for url in [
            r"http://8.8.8.8\@127.0.0.1:9/v1/x",
            "http://8.8.8.8%5C@127.0.0.1:9/",
            "http://user:pass@127.0.0.1:9/",
            "http://[::ffff:127.0.0.1]:9/",
        ] {
            let result = HttpRequestTool
                .execute(&serde_json::json!({"url": url}))
                .unwrap();
            assert!(!result.success, "{url}: {}", result.content);
        }
    }
}
