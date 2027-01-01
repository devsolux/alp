//! Taint tracking — information flow control.

use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub enum TaintLabel {
    Pii,
    Secret,
    UserPrivate,
    External,
}

impl std::fmt::Display for TaintLabel {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            TaintLabel::Pii => write!(f, "pii"),
            TaintLabel::Secret => write!(f, "secret"),
            TaintLabel::UserPrivate => write!(f, "user_private"),
            TaintLabel::External => write!(f, "external"),
        }
    }
}

/// Immutable set of taint labels attached to data.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct TaintSet {
    labels: HashSet<TaintLabel>,
}

impl TaintSet {
    pub fn new() -> Self {
        Self {
            labels: HashSet::new(),
        }
    }

    pub fn from_labels(labels: &[TaintLabel]) -> Self {
        Self {
            labels: labels.iter().copied().collect(),
        }
    }

    pub fn union(&self, other: &TaintSet) -> TaintSet {
        TaintSet {
            labels: self.labels.union(&other.labels).copied().collect(),
        }
    }

    pub fn has(&self, label: TaintLabel) -> bool {
        self.labels.contains(&label)
    }

    pub fn is_empty(&self) -> bool {
        self.labels.is_empty()
    }

    pub fn labels(&self) -> &HashSet<TaintLabel> {
        &self.labels
    }

    pub fn remove(&self, label: TaintLabel) -> TaintSet {
        let mut new_labels = self.labels.clone();
        new_labels.remove(&label);
        TaintSet { labels: new_labels }
    }
}

/// Sink policy: which taint labels are forbidden for each tool. Mirrors
/// `SINK_POLICY` in src/alp/security/taint.py.
static SINK_POLICY: LazyLock<HashMap<&'static str, HashSet<TaintLabel>>> = LazyLock::new(|| {
    let mut m = HashMap::new();
    for tool in ["web_search", "http_request"] {
        m.insert(tool, HashSet::from([TaintLabel::Pii, TaintLabel::Secret]));
    }
    for tool in [
        "browser_navigate",
        "browser_type",
        "image_generate",
        "mcp_directory_search",
        "channel_send",
        "code_interpreter",
        "repl",
        "shell_exec",
        "file_write",
        "apply_patch",
    ] {
        m.insert(tool, HashSet::from([TaintLabel::Secret]));
    }
    m
});

static PII_PATTERNS: LazyLock<Vec<Regex>> = LazyLock::new(|| {
    vec![
        Regex::new(r"\b\d{3}-\d{2}-\d{4}\b").unwrap(),
        Regex::new(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b").unwrap(),
        Regex::new(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b").unwrap(),
        Regex::new(r"\b\+?1?\s*\(?[2-9]\d{2}\)?\s*[-.\s]?\d{3}\s*[-.\s]?\d{4}\b").unwrap(),
    ]
});

/// Scanner patterns that also match ordinary pages. The patterns below are
/// narrower forms of them.
const NARROWED: [&str; 3] = ["openai_key", "db_connection_string", "generic_api_key"];

static SECRET_PATTERNS: LazyLock<Vec<Regex>> = LazyLock::new(|| {
    vec![
        // Not "risk-assessment-and-planning".
        Regex::new(r"(?:^|[^aeiou])sk-[A-Za-z0-9_-]{20,}").unwrap(),
        // Only with a password in it.
        Regex::new(
            r"(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?)://[^\s:/@]*:[^\s/@]+@",
        )
        .unwrap(),
        Regex::new(r"(?i)password\s*[=:]\s*\S{8,}").unwrap(),
    ]
});

/// Values that count as a secret from a shorter length on when they hold a
/// digit: not "key: Anthropic" or "api-getdynamictimezoneinformation".
static VALUES_WITH_DIGIT: LazyLock<Vec<Regex>> = LazyLock::new(|| {
    vec![
        Regex::new(r"(?i)(?:bearer|token|secret|key)\s*[=:]\s*(\S{8,})").unwrap(),
        Regex::new(r"(?:sk|pk|api)[_-]([a-zA-Z0-9]{20,})").unwrap(),
    ]
});

/// A value of 16 characters or more, which needs no digit.
static LONG_VALUES: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r#"(?i)(?:bearer|token|secret|key)\s*[=:]\s*["']?([^\s"'`<>(){}\[\],;&|\\]{16,})([(\[]?)"#,
    )
    .unwrap()
});

/// Text that only stands for a value: an operator, `$TOKEN`, `API_KEY_HERE`,
/// `your-api-key` or `self.token`.
static NO_VALUE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"^(?:[=:$]|[A-Z]+[-_][A-Z_-]*(?:[^A-Za-z]|$)|(?:self|this|process\.env)\.|(?i:(?:(?:insert|enter|paste|replace[-_]with)[-_])?your[-_]))",
    )
    .unwrap()
});

fn is_mask(value: &str) -> bool {
    let mut letters = value.chars();
    letters
        .next()
        .is_some_and(|first| letters.take(3).all(|next| next == first))
}

fn has_secret(text: &str) -> bool {
    crate::scanner::secret_patterns()
        .any(|(name, regex)| !NARROWED.contains(&name) && regex.is_match(text))
        || SECRET_PATTERNS.iter().any(|regex| regex.is_match(text))
        || VALUES_WITH_DIGIT.iter().any(|regex| {
            regex.captures_iter(text).any(|found| {
                found[1]
                    .chars()
                    .take(65)
                    .any(|letter| letter.is_ascii_digit())
            })
        })
        || LONG_VALUES.captures_iter(text).any(|found| {
            // A bracket right after the value makes it a call: `load_token()`.
            found[2].is_empty() && !is_mask(&found[1]) && !NO_VALUE.is_match(&found[1])
        })
}

/// Check if taint labels violate the sink policy for a tool.
/// Returns a violation description, or None if clean.
pub fn check_taint(tool_name: &str, taint: &TaintSet) -> Option<String> {
    let forbidden = SINK_POLICY.get(tool_name)?;
    let violations: Vec<_> = taint.labels.intersection(forbidden).collect();
    if violations.is_empty() {
        return None;
    }
    let mut sorted: Vec<_> = violations.iter().map(|v| v.to_string()).collect();
    sorted.sort();
    Some(format!(
        "Data with labels [{}] cannot be sent to '{}'.",
        sorted.join(", "),
        tool_name
    ))
}

/// Auto-detect taint labels in text content.
pub fn auto_detect_taint(text: &str) -> TaintSet {
    let mut labels = HashSet::new();

    for pat in PII_PATTERNS.iter() {
        if pat.is_match(text) {
            labels.insert(TaintLabel::Pii);
            break;
        }
    }

    if has_secret(text) {
        labels.insert(TaintLabel::Secret);
    }

    TaintSet { labels }
}

/// Propagate taint: union of input taint with auto-detected output taint.
pub fn propagate_taint(input_taint: &TaintSet, output_text: &str) -> TaintSet {
    let output_taint = auto_detect_taint(output_text);
    input_taint.union(&output_taint)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_taint_set_operations() {
        let t1 = TaintSet::from_labels(&[TaintLabel::Pii]);
        let t2 = TaintSet::from_labels(&[TaintLabel::Secret]);
        let merged = t1.union(&t2);
        assert!(merged.has(TaintLabel::Pii));
        assert!(merged.has(TaintLabel::Secret));
    }

    #[test]
    fn test_check_taint_violation() {
        let taint = TaintSet::from_labels(&[TaintLabel::Pii, TaintLabel::Secret]);
        let result = check_taint("web_search", &taint);
        assert!(result.is_some());
    }

    #[test]
    fn test_check_taint_clean() {
        let taint = TaintSet::from_labels(&[TaintLabel::External]);
        let result = check_taint("web_search", &taint);
        assert!(result.is_none());
    }

    #[test]
    fn test_auto_detect_pii() {
        let taint = auto_detect_taint("SSN: 123-45-6789");
        assert!(taint.has(TaintLabel::Pii));
    }

    #[test]
    fn test_auto_detect_secret() {
        let taint = auto_detect_taint("key: sk-abcdefghijklmnopqrstuvwxyz");
        assert!(taint.has(TaintLabel::Secret));
    }

    #[test]
    fn test_browser_sinks_block_only_secrets() {
        let secret = TaintSet::from_labels(&[TaintLabel::Secret]);
        let pii = TaintSet::from_labels(&[TaintLabel::Pii]);
        for tool in ["browser_navigate", "browser_type"] {
            assert!(check_taint(tool, &secret).is_some());
            assert!(check_taint(tool, &pii).is_none());
        }
    }

    #[test]
    fn test_secret_formats() {
        for secret in [
            format!("sk-proj-{}", "aB3_".repeat(12)),
            format!("AKIA{}", "ABCDEFGH23456789"),
            format!("github_pat_{}", "aB3_".repeat(20)),
            format!("alp_op_{}", "aB3".repeat(10)),
            format!("-----BEGIN OPENSSH {}-----", "PRIVATE KEY"),
            "postgresql://admin:hunter2@db.internal/app".into(),
            "password = correcthorse".into(),
            "auth_token: 9f8e7d6c5b".into(),
            "token=synthetic-secret-value".into(),
            "SECRET=correct.horse.battery.staple".into(),
            format!("api_key: {}", "abcdEFGH+ijkl/MNOPqrst=="),
        ] {
            assert!(
                auto_detect_taint(&secret).has(TaintLabel::Secret),
                "{secret}"
            );
        }
        for text in [
            "/docs/risk-assessment-and-management-plan",
            "REDIS_URL=redis://localhost:6379/0",
            "key: Anthropic, token: required",
            "api_key=YOUR_API_KEY_GOES_HERE",
            "token=$GITHUB_TOKEN_FROM_VAULT",
            "token: your-access-token-goes-here",
            "secret=xxxxxxxxxxxxxxxxxxxxxxxx",
            "token = self.configured_token_value",
            "key = load_signing_key_from_disk()",
            "Key::from_seed_and_params",
            "nf-timezone-api-getdynamictimezoneinformation",
        ] {
            assert!(!auto_detect_taint(text).has(TaintLabel::Secret), "{text}");
        }
        assert!(!auto_detect_taint("user@example.c|").has(TaintLabel::Pii));
    }

    #[test]
    fn test_propagate() {
        let input = TaintSet::from_labels(&[TaintLabel::External]);
        let result = propagate_taint(&input, "SSN: 123-45-6789");
        assert!(result.has(TaintLabel::External));
        assert!(result.has(TaintLabel::Pii));
    }
}
