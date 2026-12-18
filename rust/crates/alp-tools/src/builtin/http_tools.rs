//! HTTP request tool.

use crate::traits::BaseTool;
use alp_core::{ALPError, ToolResult, ToolSpec};
use alp_security::ssrf::{check_connect_addrs, check_ssrf};
use serde_json::Value;
use std::collections::HashMap;
use std::io::Read;
use std::net::{IpAddr, SocketAddr, ToSocketAddrs};
use std::sync::{Arc, LazyLock};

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

/// Bytes of response body kept in the tool output. The rest is never read.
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

type BoxError = Box<dyn std::error::Error + Send + Sync>;

/// Looks up the addresses of a host name.
type Lookup = dyn Fn(&str) -> std::io::Result<Vec<IpAddr>> + Send + Sync;

fn system_lookup(host: &str) -> std::io::Result<Vec<IpAddr>> {
    Ok((host, 0).to_socket_addrs()?.map(|addr| addr.ip()).collect())
}

/// Resolve `host` once and return its addresses if every one may be reached.
///
/// The port is 0, so the connector uses the URL's port.
fn checked_addrs(lookup: &Lookup, host: &str) -> Result<Vec<SocketAddr>, BoxError> {
    let answers = lookup(host).unwrap_or_default();
    if let Some(reason) = check_connect_addrs(host, &answers) {
        return Err(reason.into());
    }
    Ok(answers
        .into_iter()
        .map(|ip| SocketAddr::new(ip, 0))
        .collect())
}

/// The resolver reqwest connects with: it checks every answer first.
///
/// `check_ssrf` resolves the host for the URL check, and reqwest resolves it
/// again to connect, so a DNS server could answer the second lookup with a
/// private address (DNS rebinding). reqwest connects only to the addresses
/// this resolver returns, after `check_connect_addrs` approved them. An
/// IP-literal URL never reaches a resolver; `check_ssrf` checked it.
struct GuardedResolver {
    lookup: Arc<Lookup>,
}

impl reqwest::dns::Resolve for GuardedResolver {
    fn resolve(&self, name: reqwest::dns::Name) -> reqwest::dns::Resolving {
        let lookup = Arc::clone(&self.lookup);
        let host = name.as_str().to_owned();
        Box::pin(async move {
            let addrs = tokio::task::spawn_blocking(move || checked_addrs(lookup.as_ref(), &host))
                .await??;
            let addrs: reqwest::dns::Addrs = Box::new(addrs.into_iter());
            Ok::<_, BoxError>(addrs)
        })
    }
}

fn build_client() -> Result<reqwest::blocking::Client, ALPError> {
    build_client_with(Arc::new(system_lookup))
}

fn build_client_with(lookup: Arc<Lookup>) -> Result<reqwest::blocking::Client, ALPError> {
    reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(30))
        .redirect(ssrf_checked_redirects())
        // A proxy resolves and connects on our behalf, where neither check
        // can see the destination, so HTTP(S)_PROXY and ALL_PROXY are ignored.
        .no_proxy()
        .dns_resolver(Arc::new(GuardedResolver { lookup }))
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

/// Read the part of `body` the tool keeps, and one byte more to know whether
/// it was cut; the rest is never read.
fn read_body(body: impl Read) -> String {
    let mut bytes = Vec::new();
    // A body that fails part-way keeps what arrived.
    if let Err(error) = body.take(MAX_BODY_BYTES as u64 + 1).read_to_end(&mut bytes) {
        tracing::debug!(%error, "http_request: response body ended early");
    }
    truncate_body(&String::from_utf8_lossy(&bytes))
}

/// An error and its causes, which carry the guard's reason.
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
                let content = format!("Status: {status}\n{}", read_body(resp));
                if status < 400 {
                    Ok(ToolResult::success("http_request", content))
                } else {
                    Ok(ToolResult::failure("http_request", content))
                }
            }
            Err(e) => Ok(ToolResult::failure(
                "http_request",
                format!("Request failed: {}", error_chain(&e)),
            )),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::net::TcpListener;
    use std::sync::atomic::{AtomicUsize, Ordering};

    /// A lookup that answers call `n` with `answers[n]` (the last repeats),
    /// like a DNS server that rebinds a name between check and connect.
    fn rebinding_lookup(answers: &'static [&'static str]) -> Arc<Lookup> {
        let calls = AtomicUsize::new(0);
        Arc::new(move |_host: &str| {
            let call = calls.fetch_add(1, Ordering::SeqCst);
            let answer = answers[call.min(answers.len() - 1)];
            Ok(vec![answer.parse().expect("test address")])
        })
    }

    #[test]
    fn test_each_connect_lookup_is_checked() {
        let lookup = rebinding_lookup(&["93.184.216.34", "127.0.0.1"]);
        let first = checked_addrs(lookup.as_ref(), "rebind.test").unwrap();
        assert_eq!(first, vec!["93.184.216.34:0".parse().unwrap()]);
        let second = checked_addrs(lookup.as_ref(), "rebind.test").unwrap_err();
        assert!(
            second.to_string().contains("private IP: 127.0.0.1"),
            "{second}"
        );
    }

    #[test]
    fn test_rebound_answer_at_connect_is_never_contacted() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let lookup = rebinding_lookup(&["93.184.216.34", "127.0.0.1"]);
        // The URL check's lookup sees the public answer...
        assert!(checked_addrs(lookup.as_ref(), "rebind.test").is_ok());

        // ...and the connect's lookup sees loopback, which is refused.
        let error = build_client_with(lookup)
            .unwrap()
            .get(format!("http://rebind.test:{port}/v1/approvals/pending"))
            .send()
            .unwrap_err();

        let chain = error_chain(&error);
        assert!(chain.contains("private IP: 127.0.0.1"), "{chain}");
        listener.set_nonblocking(true).unwrap();
        assert!(
            listener.accept().is_err(),
            "the rebound address must not be contacted"
        );
    }

    /// The request `test_proxy_variables_are_ignored` runs in a child process
    /// with proxy variables set (setting them here would race other tests).
    #[test]
    #[ignore = "run by test_proxy_variables_are_ignored"]
    fn proxy_child() {
        let lookup = rebinding_lookup(&["127.0.0.1"]);
        let error = build_client_with(lookup)
            .unwrap()
            .get("http://internal.test/")
            .send()
            .unwrap_err();
        let chain = error_chain(&error);
        assert!(chain.contains("private IP"), "{chain}");
    }

    #[test]
    fn test_proxy_variables_are_ignored() {
        let proxy = TcpListener::bind("127.0.0.1:0").unwrap();
        let proxy_url = format!("http://{}", proxy.local_addr().unwrap());
        let output = std::process::Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "builtin::http_tools::tests::proxy_child",
                "--ignored",
                "--test-threads=1",
            ])
            .env("HTTP_PROXY", &proxy_url)
            .env("http_proxy", &proxy_url)
            .env("ALL_PROXY", &proxy_url)
            .env("all_proxy", &proxy_url)
            .env_remove("NO_PROXY")
            .env_remove("no_proxy")
            .output()
            .unwrap();
        let stdout = String::from_utf8_lossy(&output.stdout);
        assert!(output.status.success(), "{stdout}");
        assert!(stdout.contains("1 passed"), "{stdout}");
        proxy.set_nonblocking(true).unwrap();
        assert!(
            proxy.accept().is_err(),
            "the request must not go through the proxy"
        );
    }

    #[test]
    fn test_body_read_stops_after_the_kept_bytes() {
        // An endless body: reading it whole would never return.
        let body = read_body(std::io::repeat(b'a'));
        assert_eq!(
            body,
            format!("{}...(truncated)", "a".repeat(MAX_BODY_BYTES))
        );
        assert_eq!(read_body("short".as_bytes()), "short");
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
