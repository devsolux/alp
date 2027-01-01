//! Concrete security scanners — secrets and PII detection.

use crate::types::{ScanFinding, ScanResult, ThreatLevel};
use regex::Regex;
use std::sync::LazyLock;

struct PatternDef {
    name: &'static str,
    regex: Regex,
    threat: ThreatLevel,
    description: &'static str,
    /// Optional post-filter for matches the regex engine cannot express (no look-around).
    check: Option<fn(&str, usize, usize) -> bool>,
}

/// True when `text[start..end]` is a real dotted-quad: every octet <= 255 and the match is not
/// part of a longer dotted number (e.g. "2.432.902.008.176.640.000" or a version like "1.2.3.4.5").
fn is_standalone_ipv4(text: &str, start: usize, end: usize) -> bool {
    let m = &text[start..end];
    if m.split('.')
        .any(|o| o.parse::<u16>().map_or(true, |n| n > 255))
    {
        return false;
    }
    let b = text.as_bytes();
    let joined_before = start >= 2 && b[start - 1] == b'.' && b[start - 2].is_ascii_digit();
    let joined_after = end + 1 < b.len() && b[end] == b'.' && b[end + 1].is_ascii_digit();
    !(joined_before || joined_after)
}

macro_rules! pattern {
    ($name:expr_2021, $pat:expr_2021, $threat:expr_2021, $desc:expr_2021) => {
        PatternDef {
            name: $name,
            regex: Regex::new($pat).unwrap(),
            threat: $threat,
            description: $desc,
            check: None,
        }
    };
    ($name:expr_2021, $pat:expr_2021, $threat:expr_2021, $desc:expr_2021, $check:expr_2021) => {
        PatternDef {
            name: $name,
            regex: Regex::new($pat).unwrap(),
            threat: $threat,
            description: $desc,
            check: Some($check),
        }
    };
}

static SECRET_PATTERNS: LazyLock<Vec<PatternDef>> = LazyLock::new(|| {
    vec![
        pattern!(
            "openai_key",
            r"sk-[A-Za-z0-9_-]{20,}",
            ThreatLevel::Critical,
            "OpenAI API key"
        ),
        pattern!(
            "anthropic_key",
            r"sk-ant-[A-Za-z0-9_-]{20,}",
            ThreatLevel::Critical,
            "Anthropic API key"
        ),
        pattern!(
            "aws_access_key",
            r"AKIA[0-9A-Z]{16}",
            ThreatLevel::Critical,
            "AWS access key"
        ),
        pattern!(
            "github_token",
            r"(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{36,}",
            ThreatLevel::Critical,
            "GitHub token"
        ),
        pattern!(
            "password_assignment",
            r#"(?i:password|passwd|pwd)\s*[=:]\s*['"]([^'"]{4,})['"]"#,
            ThreatLevel::High,
            "Password assignment"
        ),
        pattern!(
            "db_connection_string",
            r"(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?)://[^\s]{10,}",
            ThreatLevel::High,
            "Database connection string"
        ),
        // The whole PEM block, header to footer. The body cannot contain
        // "-----", so a header without a footer fails at the next dash run
        // instead of scanning to the end of the text. A truncated key (no
        // footer) still loses its header and the base64 lines after it.
        pattern!(
            "private_key",
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:(?:[^-]|-{1,4}[^-])*-----END [A-Z0-9 ]*PRIVATE KEY-----|(?:\s*(?:(?:Proc-Type|DEK-Info):[^\r\n]*|[A-Za-z0-9+/=]{16,}))*)",
            ThreatLevel::Critical,
            "Private key"
        ),
        pattern!(
            "slack_token",
            r"xox[bpors]-[A-Za-z0-9\-]{10,}",
            ThreatLevel::High,
            "Slack token"
        ),
        pattern!(
            "stripe_key",
            r"(?:sk|pk)_(?:test|live)_[A-Za-z0-9]{20,}",
            ThreatLevel::Critical,
            "Stripe key"
        ),
        pattern!(
            "alp_api_key",
            r"alp_(?:sk|op)_[A-Za-z0-9_-]{20,}",
            ThreatLevel::Critical,
            "ALP API key or operator token"
        ),
        pattern!(
            "google_api_key",
            r"AIza[0-9A-Za-z_-]{35}",
            ThreatLevel::Critical,
            "Google API key"
        ),
        pattern!(
            "huggingface_token",
            r"hf_[A-Za-z0-9]{30,}",
            ThreatLevel::Critical,
            "Hugging Face token"
        ),
        pattern!(
            "generic_api_key",
            r#"(?:api_key|secret_key|auth_token)\s*[=:]\s*['"]([^'"]{8,})['"]"#,
            ThreatLevel::High,
            "Generic API key/secret"
        ),
    ]
});

/// Name and regex of every credential format, for the taint check.
pub(crate) fn secret_patterns() -> impl Iterator<Item = (&'static str, &'static Regex)> {
    SECRET_PATTERNS.iter().map(|p| (p.name, &p.regex))
}

static PII_PATTERNS: LazyLock<Vec<PatternDef>> = LazyLock::new(|| {
    vec![
        pattern!(
            "email",
            r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",
            ThreatLevel::Medium,
            "Email address"
        ),
        pattern!(
            "us_ssn",
            r"\b\d{3}-\d{2}-\d{4}\b",
            ThreatLevel::Critical,
            "US Social Security Number"
        ),
        pattern!(
            "credit_card_visa",
            r"\b4\d{3}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b",
            ThreatLevel::Critical,
            "Visa credit card"
        ),
        pattern!(
            "credit_card_mastercard",
            r"\b5[1-5]\d{2}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b",
            ThreatLevel::Critical,
            "Mastercard credit card"
        ),
        pattern!(
            "credit_card_amex",
            r"\b3[47]\d{2}[\s-]?\d{6}[\s-]?\d{5}\b",
            ThreatLevel::Critical,
            "Amex credit card"
        ),
        pattern!(
            "us_phone",
            r"\b(?:\+1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b",
            ThreatLevel::Medium,
            "US phone number"
        ),
        pattern!(
            "ipv4_address",
            r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
            ThreatLevel::Low,
            "IPv4 address",
            is_standalone_ipv4
        ),
    ]
});

fn scan_with_patterns(text: &str, patterns: &[PatternDef]) -> ScanResult {
    let mut findings = Vec::new();
    for p in patterns {
        for m in p.regex.find_iter(text) {
            if let Some(check) = p.check
                && !check(text, m.start(), m.end())
            {
                continue;
            }
            findings.push(ScanFinding {
                pattern_name: p.name.to_string(),
                matched_text: m.as_str().to_string(),
                threat_level: p.threat,
                start: m.start(),
                end: m.end(),
                description: p.description.to_string(),
            });
        }
    }
    ScanResult { findings }
}

fn redact_with_patterns(text: &str, patterns: &[PatternDef]) -> String {
    let mut result = text.to_string();
    for p in patterns {
        let marker = format!("[REDACTED:{}]", p.name);
        let mut out = String::with_capacity(result.len());
        let mut last = 0;
        for m in p.regex.find_iter(&result) {
            if let Some(check) = p.check
                && !check(&result, m.start(), m.end())
            {
                continue;
            }
            out.push_str(&result[last..m.start()]);
            out.push_str(&marker);
            last = m.end();
        }
        out.push_str(&result[last..]);
        result = out;
    }
    result
}

/// Detect API keys, tokens, passwords, and other secrets.
pub struct SecretScanner;

impl SecretScanner {
    pub fn new() -> Self {
        Self
    }

    pub fn scan(&self, text: &str) -> ScanResult {
        scan_with_patterns(text, &SECRET_PATTERNS)
    }

    pub fn redact(&self, text: &str) -> String {
        redact_with_patterns(text, &SECRET_PATTERNS)
    }
}

impl Default for SecretScanner {
    fn default() -> Self {
        Self::new()
    }
}

/// Detect personally identifiable information.
pub struct PIIScanner;

impl PIIScanner {
    pub fn new() -> Self {
        Self
    }

    pub fn scan(&self, text: &str) -> ScanResult {
        scan_with_patterns(text, &PII_PATTERNS)
    }

    pub fn redact(&self, text: &str) -> String {
        redact_with_patterns(text, &PII_PATTERNS)
    }
}

impl Default for PIIScanner {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_secret_scanner_openai_key() {
        let scanner = SecretScanner::new();
        let text = "My key is sk-abcdefghijklmnopqrstuvwxyz1234";
        let result = scanner.scan(text);
        assert!(!result.clean());
        assert_eq!(result.findings[0].pattern_name, "openai_key");
    }

    #[test]
    fn test_secret_scanner_redact() {
        let scanner = SecretScanner::new();
        let text = "key: sk-abcdefghijklmnopqrstuvwxyz1234";
        let redacted = scanner.redact(text);
        assert!(redacted.contains("[REDACTED:openai_key]"));
        assert!(!redacted.contains("sk-"));
    }

    #[test]
    fn test_pii_scanner_email() {
        let scanner = PIIScanner::new();
        let result = scanner.scan("Contact user@example.com for info");
        assert!(!result.clean());
        assert_eq!(result.findings[0].pattern_name, "email");
    }

    #[test]
    fn test_pii_scanner_ssn() {
        let scanner = PIIScanner::new();
        let result = scanner.scan("SSN: 123-45-6789");
        assert!(!result.clean());
        assert_eq!(result.findings[0].pattern_name, "us_ssn");
        assert_eq!(result.highest_threat(), Some(ThreatLevel::Critical));
    }

    #[test]
    fn test_ipv4_real_and_false_positives() {
        let scanner = PIIScanner::new();
        assert!(!scanner.scan("server 200.10.20.30 ok").clean());
        assert!(
            scanner
                .scan("factorial of 21 is 51.090.942.171.709.440.000")
                .clean()
        );
        assert!(scanner.scan("version 1.2.3.4.5").clean());
        assert!(scanner.scan("999.1.1.1").clean());
        assert_eq!(
            scanner.redact("a 2.432.902.008.176.640.000 b 8.8.8.8"),
            "a 2.432.902.008.176.640.000 b [REDACTED:ipv4_address]"
        );
    }

    /// A fake PEM block, assembled at run time so the source never holds a
    /// complete key block for secret scanners (trivy, gitleaks) to flag.
    fn pem(label: &str, newline: &str, body: &str) -> String {
        let armor = "-----";
        format!("{armor}BEGIN {label}{armor}{newline}{body}{newline}{armor}END {label}{armor}")
    }

    #[test]
    fn test_private_key_body_is_redacted() {
        let scanner = SecretScanner::new();
        for key in [
            pem("RSA PRIVATE KEY", "\n", "MIIEowIBAAKCAQEA7bq9SECRETBODY"),
            pem(
                "OPENSSH PRIVATE KEY",
                "\n",
                "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n\
                 QyNTUxOQAAACBSECRETSECRETSECRETSECRETSECRETSECRETSECRET",
            ),
            pem("EC PRIVATE KEY", "\n", "MHcCAQEEIAbcdefSECRET"),
            pem(
                "ENCRYPTED PRIVATE KEY",
                "\n",
                "MIIFHDBOBgkqhkiG9w0BBQ0wQSECRET",
            ),
            pem("PRIVATE KEY", "\r\n", "MIIEvQIBADANBgkqSECRET"),
            pem(
                "RSA PRIVATE KEY",
                "\n",
                "Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0123456789ABCDEF\n\n\
                 MIIEpQIBAAKCAQEASECRET",
            ),
        ] {
            let text = format!("before\n{key}\nafter");
            assert_eq!(
                scanner.redact(&text),
                "before\n[REDACTED:private_key]\nafter",
                "{key}"
            );
            assert_eq!(scanner.scan(&text).findings[0].pattern_name, "private_key");
        }
    }

    #[test]
    fn test_truncated_private_key_loses_header_and_body() {
        let scanner = SecretScanner::new();
        let text = "-----BEGIN OPENSSH PRIVATE KEY-----\n\
                    b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n\
                    QyNTUxOQAAACBSECRETSECRETSECRETSECRET\n[output truncated]";
        let redacted = scanner.redact(text);
        assert_eq!(redacted, "[REDACTED:private_key]\n[output truncated]");
    }

    #[test]
    fn test_unterminated_headers_stay_linear() {
        // Many headers and no footer: each match attempt stops at the next
        // dash run, so this finishes at once instead of scanning ahead.
        let scanner = SecretScanner::new();
        let text = format!("{0}BEGIN PRIVATE KEY{0}", "-----").repeat(20_000);
        let started = std::time::Instant::now();
        let redacted = scanner.redact(&text);
        assert!(!redacted.contains("BEGIN"));
        assert!(started.elapsed() < std::time::Duration::from_secs(5));
    }

    #[test]
    fn test_more_credential_formats_are_redacted() {
        let scanner = SecretScanner::new();
        for (text, name) in [
            (
                "DATABASE_URL=postgresql://admin:hunter2pass@db.internal:5432/prod",
                "db_connection_string",
            ),
            (
                "MONGO=mongodb+srv://u:secretpw@cluster0.example.net/db",
                "db_connection_string",
            ),
            (
                "REDIS=rediss://:secretpw@cache.example.net:6380",
                "db_connection_string",
            ),
            (
                "BROKER=amqps://u:secretpw@mq.example.net/vhost",
                "db_connection_string",
            ),
            ("PASSWORD = 'hunter2hunter2'", "password_assignment"),
            ("Passwd: \"hunter2hunter2\"", "password_assignment"),
            (
                &format!("ALP_API_KEY=alp_sk_{}", "A".repeat(43)),
                "alp_api_key",
            ),
            (
                &format!("token alp_op_{}", "b-c_".repeat(11)),
                "alp_api_key",
            ),
            (
                &format!("GEMINI_API_KEY=AIzaSy{}", "B".repeat(33)),
                "google_api_key",
            ),
            (
                &format!("HF_TOKEN=hf_{}", "C".repeat(34)),
                "huggingface_token",
            ),
            (
                &format!("user token ghu_{}", "A".repeat(36)),
                "github_token",
            ),
        ] {
            let redacted = scanner.redact(text);
            assert!(
                redacted.contains(&format!("[REDACTED:{name}]")),
                "{text} -> {redacted}"
            );
            assert!(
                !redacted.contains("hunter2")
                    && !redacted.contains("secretpw")
                    && !redacted.contains("AAAA")
                    && !redacted.contains("BBBB")
                    && !redacted.contains("CCCC"),
                "{text} -> {redacted}"
            );
        }
        assert!(scanner.scan("hf_short and AIza-not-a-key").clean());
    }

    #[test]
    fn test_clean_text() {
        let scanner = SecretScanner::new();
        let result = scanner.scan("Hello, this is safe text.");
        assert!(result.clean());
    }
}
