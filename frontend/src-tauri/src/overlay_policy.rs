//! The macOS overlay's page and what it may ask of the native shell.
//!
//! The overlay is a WKWebView that renders model output in the origin of the
//! local ALP server (`http://127.0.0.1:<port>`), so its messages are untrusted
//! input. This module, free of AppKit so it is tested on every platform:
//!
//! - fills the page template: a per-launch CSP nonce, the API origin for
//!   `connect-src`, and the saved conversation, escaped for a script block;
//! - parses `window.webkit.messageHandlers.overlay` messages into
//!   [`OverlayMessage`], rejecting anything malformed or oversized;
//! - validates and re-encodes the saved conversation before it is written to
//!   disk or handed back to a webview;
//! - allows only `https:` links to be opened, in the default browser;
//! - decides whether the panel may open at all (see [`quick_chat`]).

use std::path::Path;

/// The largest conversation the overlay may save, and the largest message.
pub(crate) const MAX_CONVERSATION_BYTES: usize = 4 * 1024 * 1024;
const MAX_MESSAGES: usize = 1000;
const MAX_ID_CHARS: usize = 64;
const MAX_MESSAGE_ID_CHARS: usize = 128;
const MAX_TITLE_CHARS: usize = 200;
const MAX_MODEL_CHARS: usize = 256;
/// The longest link the overlay may ask the shell to open.
const MAX_LINK_CHARS: usize = 2048;
/// One mouse move never moves the panel further than this.
const MAX_DRAG_DELTA: f64 = 4096.0;
/// Bytes of OS randomness in the page's CSP nonce.
const NONCE_BYTES: usize = 16;

/// What `load_conversation` returns when there is none: the overlay and the
/// main window both read it as "nothing saved".
pub(crate) const NO_CONVERSATION: &str = "[]";

/// What the quick-chat shortcut brings up.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum QuickChat {
    /// Show the panel, or hide it when it is open.
    Panel,
    /// Show the main window instead: it says how far setup is, or what went wrong.
    MainWindow,
}

/// The panel sends what the person types to the port of the API server, so it opens only while
/// the app has accepted the server there.
pub(crate) fn quick_chat(server_ready: bool) -> QuickChat {
    if server_ready {
        QuickChat::Panel
    } else {
        QuickChat::MainWindow
    }
}

/// A request from the overlay page.
#[derive(Debug, PartialEq)]
pub(crate) enum OverlayMessage {
    Hide,
    /// The conversation, validated and re-encoded.
    Save(String),
    Drag {
        dx: f64,
        dy: f64,
    },
    /// An `https:` URL, normalized, for the default browser.
    Open(String),
}

/// Parse one message body. `None` for anything the shell does not do.
pub(crate) fn parse_message(body: &str) -> Option<OverlayMessage> {
    if body.len() > MAX_CONVERSATION_BYTES + "save:".len() {
        return None;
    }
    if body == "hide" {
        return Some(OverlayMessage::Hide);
    }
    if let Some(json) = body.strip_prefix("save:") {
        return validate_conversation(json).map(OverlayMessage::Save);
    }
    if let Some(coords) = body.strip_prefix("drag:") {
        return parse_drag(coords).map(|(dx, dy)| OverlayMessage::Drag { dx, dy });
    }
    if let Some(url) = body.strip_prefix("open:") {
        return external_link(url).map(OverlayMessage::Open);
    }
    None
}

fn parse_drag(coords: &str) -> Option<(f64, f64)> {
    let (dx, dy) = coords.split_once(',')?;
    let delta = |text: &str| {
        text.parse::<f64>()
            .ok()
            .filter(|value| value.is_finite() && value.abs() <= MAX_DRAG_DELTA)
    };
    Some((delta(dx)?, delta(dy)?))
}

/// `raw` as a normalized `https:` URL with a host and no credentials, or
/// `None`. Every other scheme (`javascript:`, `file:`, `http:`, custom app
/// schemes) is refused.
pub(crate) fn external_link(raw: &str) -> Option<String> {
    if raw.is_empty()
        || raw.len() > MAX_LINK_CHARS
        || raw.chars().any(|c| c.is_control() || c.is_whitespace())
    {
        return None;
    }
    let url = reqwest::Url::parse(raw).ok()?;
    let allowed = url.scheme() == "https"
        && url.host_str().is_some_and(|host| !host.is_empty())
        && url.username().is_empty()
        && url.password().is_none();
    allowed.then(|| url.into())
}

#[derive(serde::Deserialize, serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct SavedConversation {
    id: String,
    #[serde(default)]
    title: String,
    #[serde(default)]
    created_at: u64,
    #[serde(default)]
    updated_at: u64,
    #[serde(default)]
    model: String,
    #[serde(default)]
    messages: Vec<SavedMessage>,
}

#[derive(serde::Deserialize, serde::Serialize)]
#[serde(rename_all = "lowercase")]
enum Role {
    User,
    Assistant,
}

#[derive(serde::Deserialize, serde::Serialize)]
struct SavedMessage {
    #[serde(default)]
    id: String,
    role: Role,
    content: String,
    #[serde(default)]
    timestamp: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    usage: Option<serde_json::Map<String, serde_json::Value>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    telemetry: Option<serde_json::Map<String, serde_json::Value>>,
}

fn within(text: &str, max_chars: usize) -> bool {
    text.chars().count() <= max_chars
}

/// The conversation the overlay sent, checked and re-encoded with only the
/// fields ALP uses, or `None`.
pub(crate) fn validate_conversation(json: &str) -> Option<String> {
    if json.len() > MAX_CONVERSATION_BYTES {
        return None;
    }
    let conversation: SavedConversation = serde_json::from_str(json).ok()?;
    let id_ok = !conversation.id.is_empty()
        && within(&conversation.id, MAX_ID_CHARS)
        && conversation
            .id
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_');
    let fields_ok = within(&conversation.title, MAX_TITLE_CHARS)
        && within(&conversation.model, MAX_MODEL_CHARS)
        && conversation.messages.len() <= MAX_MESSAGES
        && conversation
            .messages
            .iter()
            .all(|message| within(&message.id, MAX_MESSAGE_ID_CHARS));
    if !(id_ok && fields_ok) {
        return None;
    }
    serde_json::to_string(&conversation).ok()
}

/// JSON made safe to place between `<script type="application/json">` tags:
/// `<`, `>` and `&` become `\u003c`, `\u003e` and `\u0026`, so the text can
/// never close the element or open a comment (`<!--`) that swallows the
/// page's script, and U+2028/U+2029 are escaped too. Outside strings JSON has
/// none of these characters, so the result parses to the same value.
pub(crate) fn script_block_json(json: &str) -> String {
    let mut out = String::with_capacity(json.len());
    for c in json.chars() {
        match c {
            '<' => out.push_str("\\u003c"),
            '>' => out.push_str("\\u003e"),
            '&' => out.push_str("\\u0026"),
            '\u{2028}' => out.push_str("\\u2028"),
            '\u{2029}' => out.push_str("\\u2029"),
            _ => out.push(c),
        }
    }
    out
}

/// A fresh nonce for the page's `script-src` and `style-src`.
pub(crate) fn csp_nonce() -> Option<String> {
    let mut bytes = [0u8; NONCE_BYTES];
    getrandom::fill(&mut bytes).ok()?;
    Some(crate::hex_lower(&bytes))
}

/// The overlay page: `template` with its CSP nonce, API origin and saved
/// conversation filled in. The conversation goes in last, so nothing in it
/// can be taken for a placeholder.
pub(crate) fn render_page(template: &str, saved_json: &str, api_port: u16, nonce: &str) -> String {
    template
        .replace("__CSP_NONCE__", nonce)
        .replace("__API_ORIGIN__", &format!("http://127.0.0.1:{api_port}"))
        .replacen("__SAVED_MESSAGES__", &script_block_json(saved_json), 1)
}

/// The saved conversation at `path`, validated, or [`NO_CONVERSATION`].
pub(crate) fn load_conversation_at(path: &Path) -> String {
    let fits = std::fs::metadata(path)
        .is_ok_and(|meta| meta.is_file() && meta.len() <= MAX_CONVERSATION_BYTES as u64);
    if !fits {
        return NO_CONVERSATION.into();
    }
    std::fs::read_to_string(path)
        .ok()
        .and_then(|text| validate_conversation(&text))
        .unwrap_or_else(|| NO_CONVERSATION.into())
}

/// Write a conversation [`validate_conversation`] produced, replacing the file
/// in one step so a crash never leaves half of it.
pub(crate) fn save_conversation_at(path: &Path, validated_json: &str) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, validated_json)?;
    std::fs::rename(&tmp, path)
}

#[cfg(test)]
mod tests {
    use super::*;

    const TEMPLATE: &str = include_str!("overlay.html");

    fn conversation(content: &str) -> String {
        serde_json::json!({
            "id": "m3abc12def",
            "title": "Overlay chat",
            "createdAt": 1_734_000_000_000u64,
            "updatedAt": 1_734_000_001_000u64,
            "model": "qwen3.5:4b",
            "messages": [
                {"id": "m3abc12def_0", "role": "user", "content": "hi", "timestamp": 1},
                {
                    "id": "m3abc12def_1",
                    "role": "assistant",
                    "content": content,
                    "timestamp": 2,
                    "usage": {"completion_tokens": 3},
                    "telemetry": {"engine": "ollama", "tokens_per_sec": 1.5}
                }
            ]
        })
        .to_string()
    }

    // ---- messages --------------------------------------------------

    #[test]
    fn known_messages_parse() {
        assert_eq!(parse_message("hide"), Some(OverlayMessage::Hide));
        assert_eq!(
            parse_message("drag:3,-4.5"),
            Some(OverlayMessage::Drag { dx: 3.0, dy: -4.5 })
        );
        assert_eq!(
            parse_message("open:https://example.com/a?b=1"),
            Some(OverlayMessage::Open("https://example.com/a?b=1".into()))
        );
        assert!(matches!(
            parse_message(&format!("save:{}", conversation("ok"))),
            Some(OverlayMessage::Save(_))
        ));
    }

    #[test]
    fn unknown_or_malformed_messages_are_ignored() {
        for body in [
            "",
            "Hide",
            "hide ",
            "exec:rm -rf",
            "save:",
            "save:{}",
            "save:PWNED",
            "drag:",
            "drag:1",
            "drag:NaN,1",
            "drag:inf,0",
            "drag:1e9,0",
            "drag:1,2,3",
            "open:",
            "open:javascript:alert(1)",
        ] {
            assert_eq!(parse_message(body), None, "{body:?}");
        }
        let huge = format!("save:{}", "x".repeat(MAX_CONVERSATION_BYTES + 1));
        assert_eq!(parse_message(&huge), None);
    }

    #[test]
    fn only_https_links_open() {
        for (raw, expected) in [
            ("https://example.com", Some("https://example.com/")),
            ("https://example.com/a b", None),
            ("HTTPS://Example.COM/x", Some("https://example.com/x")),
            (
                "https://example.com/p?q=\"x\"",
                Some("https://example.com/p?q=%22x%22"),
            ),
        ] {
            assert_eq!(external_link(raw).as_deref(), expected, "{raw:?}");
        }
        for raw in [
            "javascript:alert(1)",
            "JavaScript:alert(1)",
            "http://example.com",
            "file:///etc/passwd",
            "data:text/html,hi",
            "vbscript:x",
            "alp://settings",
            "x-apple.systempreferences:com.apple.preference",
            "//example.com",
            "/relative",
            "https://user:pass@example.com",
            "https://user@example.com",
            "https://exa\nmple.com",
            "https://example.com/\u{0}",
            "",
        ] {
            assert_eq!(external_link(raw), None, "{raw:?}");
        }
        let long = format!("https://example.com/{}", "a".repeat(MAX_LINK_CHARS));
        assert_eq!(external_link(&long), None);
    }

    // ---- saved conversation ---------------------------------------

    #[test]
    fn a_conversation_is_reencoded_with_known_fields_only() {
        let mut value: serde_json::Value = serde_json::from_str(&conversation("ok")).unwrap();
        value["extra"] = serde_json::json!("<script>");
        value["messages"][0]["html"] = serde_json::json!("<b>");
        let saved = validate_conversation(&value.to_string()).unwrap();
        let back: serde_json::Value = serde_json::from_str(&saved).unwrap();
        assert!(back.get("extra").is_none());
        assert!(back["messages"][0].get("html").is_none());
        assert_eq!(back["id"], "m3abc12def");
        assert_eq!(back["createdAt"], 1_734_000_000_000u64);
        assert_eq!(back["messages"][1]["content"], "ok");
        assert_eq!(back["messages"][1]["telemetry"]["tokens_per_sec"], 1.5);
    }

    #[test]
    fn malformed_conversations_are_refused() {
        let base: serde_json::Value = serde_json::from_str(&conversation("ok")).unwrap();
        type Change = Box<dyn Fn(&mut serde_json::Value)>;
        let variants: Vec<Change> = vec![
            Box::new(|v| v["id"] = serde_json::json!("")),
            Box::new(|v| v["id"] = serde_json::json!("a/../b")),
            Box::new(|v| v["id"] = serde_json::json!("x".repeat(MAX_ID_CHARS + 1))),
            Box::new(|v| v["id"] = serde_json::json!(7)),
            Box::new(|v| v["title"] = serde_json::json!("t".repeat(MAX_TITLE_CHARS + 1))),
            Box::new(|v| v["model"] = serde_json::json!("m".repeat(MAX_MODEL_CHARS + 1))),
            Box::new(|v| v["messages"][0]["role"] = serde_json::json!("system")),
            Box::new(|v| v["messages"][0]["content"] = serde_json::json!(5)),
            Box::new(|v| v["messages"][1]["usage"] = serde_json::json!("x")),
            Box::new(|v| v["createdAt"] = serde_json::json!(-1)),
            Box::new(|v| v["messages"] = serde_json::json!({})),
            Box::new(|v| {
                let one = v["messages"][0].clone();
                v["messages"] = serde_json::Value::Array(vec![one; MAX_MESSAGES + 1]);
            }),
        ];
        for (i, change) in variants.iter().enumerate() {
            let mut value = base.clone();
            change(&mut value);
            assert_eq!(
                validate_conversation(&value.to_string()),
                None,
                "variant {i}"
            );
        }
        for text in ["", "[]", "null", "\"x\"", "{", "[{\"id\":\"a\"}]"] {
            assert_eq!(validate_conversation(text), None, "{text:?}");
        }
    }

    #[test]
    fn script_block_json_cannot_end_the_script_or_open_a_comment() {
        let tricky =
            "Use <!--<script> here </script><script>alert(1)</script> & \u{2028}\u{2029} done";
        let saved = validate_conversation(&conversation(tricky)).unwrap();
        let escaped = script_block_json(&saved);
        for needle in ["<", ">", "&", "\u{2028}", "\u{2029}"] {
            assert!(!escaped.contains(needle), "{needle:?} left in {escaped}");
        }
        let back: serde_json::Value = serde_json::from_str(&escaped).unwrap();
        assert_eq!(back["messages"][1]["content"], tricky);
    }

    #[test]
    fn conversations_round_trip_through_disk() {
        let dir = std::env::temp_dir().join(format!(
            "alp-overlay-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let path = dir.join("overlay-conversation.json");
        assert_eq!(load_conversation_at(&path), NO_CONVERSATION);

        let saved = validate_conversation(&conversation("hello")).unwrap();
        save_conversation_at(&path, &saved).unwrap();
        assert_eq!(load_conversation_at(&path), saved);
        assert!(!path.with_extension("json.tmp").exists());

        // A file someone else wrote is validated on the way in, too.
        std::fs::write(&path, "<script>alert(1)</script>").unwrap();
        assert_eq!(load_conversation_at(&path), NO_CONVERSATION);
        std::fs::write(&path, "x".repeat(MAX_CONVERSATION_BYTES + 1)).unwrap();
        assert_eq!(load_conversation_at(&path), NO_CONVERSATION);

        std::fs::remove_dir_all(dir).unwrap();
    }

    // ---- opening the panel -----------------------------------------

    #[test]
    fn the_panel_opens_only_for_an_accepted_server() {
        assert_eq!(quick_chat(true), QuickChat::Panel);
        assert_eq!(quick_chat(false), QuickChat::MainWindow);
    }

    // ---- the page --------------------------------------------------

    fn csp_of(page: &str) -> String {
        let marker = "http-equiv=\"Content-Security-Policy\" content=\"";
        let start = page.find(marker).unwrap() + marker.len();
        let end = page[start..].find('"').unwrap();
        page[start..start + end].to_owned()
    }

    fn directive(csp: &str, name: &str) -> Vec<String> {
        csp.split(';')
            .map(str::trim)
            .find_map(|d| d.strip_prefix(name).filter(|rest| rest.starts_with(' ')))
            .map(|rest| rest.split_whitespace().map(str::to_owned).collect())
            .unwrap_or_default()
    }

    #[test]
    fn the_page_has_a_strict_csp() {
        let nonce = csp_nonce().unwrap();
        let page = render_page(TEMPLATE, NO_CONVERSATION, 8000, &nonce);
        let csp = csp_of(&page);
        let nonce_only = vec![format!("'nonce-{nonce}'")];

        assert_eq!(directive(&csp, "default-src"), ["'none'"]);
        assert_eq!(directive(&csp, "script-src"), nonce_only);
        assert_eq!(directive(&csp, "style-src"), nonce_only);
        assert_eq!(directive(&csp, "connect-src"), ["http://127.0.0.1:8000"]);
        assert_eq!(directive(&csp, "base-uri"), ["'none'"]);
        assert_eq!(directive(&csp, "form-action"), ["'none'"]);
        for weak in [
            "unsafe-inline",
            "unsafe-eval",
            "unsafe-hashes",
            "*",
            "http:",
            "https:",
        ] {
            assert!(
                !csp.split_whitespace()
                    .any(|token| token.trim_matches('\'') == weak),
                "{weak} in {csp}"
            );
        }
        // The CSP comes before any script or style it governs.
        let csp_at = page.find("Content-Security-Policy").unwrap();
        assert!(csp_at < page.find("<style").unwrap());
        assert!(csp_at < page.find("<script").unwrap());
    }

    #[test]
    fn every_placeholder_is_filled_and_the_nonce_is_fresh() {
        let first = csp_nonce().unwrap();
        let second = csp_nonce().unwrap();
        assert_ne!(first, second);
        assert_eq!(first.len(), NONCE_BYTES * 2);

        let page = render_page(TEMPLATE, NO_CONVERSATION, 8123, &first);
        for placeholder in ["__CSP_NONCE__", "__API_ORIGIN__", "__SAVED_MESSAGES__"] {
            assert!(!page.contains(placeholder), "{placeholder}");
        }
        assert!(page.contains("http://127.0.0.1:8123"));
        // The style block and the one executable script carry the nonce.
        assert!(page.contains(&format!("<style nonce=\"{first}\">")));
        assert!(page.contains(&format!("<script nonce=\"{first}\">")));
    }

    #[test]
    fn saved_text_cannot_inject_into_the_page() {
        let content = "</script><script>alert(1)</script><!--<script> __CSP_NONCE__ __API_ORIGIN__";
        let saved = validate_conversation(&conversation(content)).unwrap();
        let page = render_page(TEMPLATE, &saved, 8000, "abc123");
        // Exactly the template's two script elements, and the data block
        // closes where the template closes it.
        assert_eq!(page.matches("<script").count(), 2);
        let data_start = page.find("id=\"saved-data\">").unwrap();
        let data_end = data_start + page[data_start..].find("</script>").unwrap();
        let data = &page[data_start + "id=\"saved-data\">".len()..data_end];
        let back: serde_json::Value = serde_json::from_str(data).unwrap();
        assert_eq!(back["messages"][1]["content"], content);
    }

    #[test]
    fn the_page_never_parses_strings_as_html() {
        let script_start = TEMPLATE.find("<script nonce=").unwrap();
        let script = &TEMPLATE[script_start..];
        for sink in [
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "createContextualFragment",
            "document.write",
            "DOMParser",
            "eval(",
            "new Function",
            "setTimeout('",
            "srcdoc",
        ] {
            assert!(!script.contains(sink), "{sink} in the overlay script");
        }
        // No inline event handlers or javascript: URLs anywhere in the markup.
        let lower = TEMPLATE.to_ascii_lowercase();
        for attr in [
            " onclick=",
            " onload=",
            " onerror=",
            " onmouse",
            "javascript:",
        ] {
            let hits = lower.matches(attr).count();
            // The head comment names javascript: URLs as forbidden.
            let allowed = usize::from(attr == "javascript:");
            assert!(hits <= allowed, "{attr} in the overlay page");
        }
        // Links are https only, and open through the shell.
        assert!(script.contains("u.protocol==='https:'"));
        assert!(script.contains("post('open:'+href)"));
    }
}
