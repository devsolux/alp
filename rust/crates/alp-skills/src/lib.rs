//! ALP Skills — skill manifests, execution results, and signature verification.

use ed25519_dalek::{Signature, VerifyingKey};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::collections::BTreeMap;

/// Decode a hex string of either case. Any odd length or non-hex character,
/// including a sign or a multi-byte character, gives `None`.
fn decode_hex(s: &str) -> Option<Vec<u8>> {
    let (pairs, rest) = s.as_bytes().as_chunks::<2>();
    if !rest.is_empty() {
        return None;
    }
    pairs
        .iter()
        .map(|&[high, low]| Some((hex_digit(high)? << 4) | hex_digit(low)?))
        .collect()
}

fn hex_digit(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        b'A'..=b'F' => Some(byte - b'A' + 10),
        _ => None,
    }
}

/// A single step within a skill: invoke a tool with templated arguments.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillStep {
    pub tool_name: String,
    pub arguments_template: String,
    pub output_key: String,
}

/// Full skill manifest loaded from TOML (signature excluded from verification payload).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillManifest {
    pub name: String,
    pub version: String,
    pub description: String,
    pub author: String,
    pub steps: Vec<SkillStep>,
    pub required_capabilities: Vec<String>,
    #[serde(default)]
    pub signature: String,
    #[serde(default)]
    pub metadata: BTreeMap<String, Value>,
}

impl SkillManifest {
    /// The bytes a skill signature covers: every field except `signature`, as
    /// compact JSON with the keys of every object sorted.
    ///
    /// JSON quoting keeps field boundaries unambiguous, so two different
    /// manifests never produce the same bytes, and sorting makes the bytes
    /// independent of key order in the TOML and in memory. For example:
    ///
    /// `{"author":"a","description":"d","metadata":{},"name":"x",`
    /// `"required_capabilities":["file_read"],"steps":[{"arguments_template":"{}",`
    /// `"output_key":"out","tool_name":"file_read"}],"version":"1"}`
    pub fn manifest_bytes(&self) -> Vec<u8> {
        let string = |s: &str| Value::String(s.to_owned());
        let steps = self
            .steps
            .iter()
            .map(|step| {
                Value::Object(Map::from_iter([
                    (
                        "arguments_template".to_owned(),
                        string(&step.arguments_template),
                    ),
                    ("output_key".to_owned(), string(&step.output_key)),
                    ("tool_name".to_owned(), string(&step.tool_name)),
                ]))
            })
            .collect();
        let capabilities = self
            .required_capabilities
            .iter()
            .map(|cap| string(cap))
            .collect();
        let metadata = self
            .metadata
            .iter()
            .map(|(key, value)| (key.clone(), value.clone()))
            .collect();
        let payload = Value::Object(Map::from_iter([
            ("author".to_owned(), string(&self.author)),
            ("description".to_owned(), string(&self.description)),
            ("metadata".to_owned(), Value::Object(metadata)),
            ("name".to_owned(), string(&self.name)),
            (
                "required_capabilities".to_owned(),
                Value::Array(capabilities),
            ),
            ("steps".to_owned(), Value::Array(steps)),
            ("version".to_owned(), string(&self.version)),
        ]));
        let mut out = Vec::new();
        write_canonical_json(&payload, &mut out);
        out
    }
}

/// Write `value` as compact JSON with every object's keys in byte order.
/// `serde_json::Map` keeps insertion order when any crate in the build enables
/// its `preserve_order` feature, so the keys are sorted here explicitly. The
/// recursion follows the value's nesting, which the TOML and JSON parsers
/// limit to about 100 levels.
fn write_canonical_json(value: &Value, out: &mut Vec<u8>) {
    match value {
        Value::Null => out.extend_from_slice(b"null"),
        Value::Bool(true) => out.extend_from_slice(b"true"),
        Value::Bool(false) => out.extend_from_slice(b"false"),
        Value::Number(number) => out.extend_from_slice(number.to_string().as_bytes()),
        Value::String(text) => write_json_string(text, out),
        Value::Array(items) => {
            out.push(b'[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(b',');
                }
                write_canonical_json(item, out);
            }
            out.push(b']');
        }
        Value::Object(map) => {
            let mut entries: Vec<(&String, &Value)> = map.iter().collect();
            entries.sort_unstable_by(|a, b| a.0.cmp(b.0));
            out.push(b'{');
            for (i, (key, item)) in entries.into_iter().enumerate() {
                if i > 0 {
                    out.push(b',');
                }
                write_json_string(key, out);
                out.push(b':');
                write_canonical_json(item, out);
            }
            out.push(b'}');
        }
    }
}

/// Write `text` as a JSON string: `"` and `\` escaped, control characters as
/// `\b \f \n \r \t` or `\u00XX`, everything else as UTF-8, the same bytes as
/// `serde_json` and Python's `json.dumps(..., ensure_ascii=False)`.
fn write_json_string(text: &str, out: &mut Vec<u8>) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    out.push(b'"');
    for byte in text.bytes() {
        match byte {
            b'"' => out.extend_from_slice(b"\\\""),
            b'\\' => out.extend_from_slice(b"\\\\"),
            0x08 => out.extend_from_slice(b"\\b"),
            0x0c => out.extend_from_slice(b"\\f"),
            b'\n' => out.extend_from_slice(b"\\n"),
            b'\r' => out.extend_from_slice(b"\\r"),
            b'\t' => out.extend_from_slice(b"\\t"),
            0x00..=0x1f => out.extend_from_slice(&[
                b'\\',
                b'u',
                b'0',
                b'0',
                HEX[usize::from(byte >> 4)],
                HEX[usize::from(byte & 0x0f)],
            ]),
            _ => out.push(byte),
        }
    }
    out.push(b'"');
}

/// Result of executing a skill.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillResult {
    pub name: String,
    pub success: bool,
    pub outputs: Vec<String>,
    pub duration_seconds: f64,
}

/// Parse a TOML string into a `SkillManifest`.
pub fn load_skill(toml_str: &str) -> Result<SkillManifest, String> {
    toml::from_str(toml_str).map_err(|e| format!("Failed to parse skill TOML: {e}"))
}

/// Verify the Ed25519 signature on a manifest against the given public key bytes.
pub fn verify_signature(manifest: &SkillManifest, public_key_bytes: &[u8]) -> bool {
    let key_bytes: [u8; 32] = match public_key_bytes.try_into() {
        Ok(b) => b,
        Err(_) => return false,
    };
    let verifying_key = match VerifyingKey::from_bytes(&key_bytes) {
        Ok(k) => k,
        Err(_) => return false,
    };
    let Some(sig_bytes) = decode_hex(&manifest.signature) else {
        return false;
    };
    let sig_array: [u8; 64] = match sig_bytes.try_into() {
        Ok(a) => a,
        Err(_) => return false,
    };
    let signature = Signature::from_bytes(&sig_array);
    let payload = manifest.manifest_bytes();
    verifying_key.verify_strict(&payload, &signature).is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    const SKILL_TOML: &str = r#"
name = "file-organizer"
version = "0.1.0"
description = "Organizes files by extension"
author = "alp"
signature = ""
required_capabilities = ["file_read", "file_write"]

[[steps]]
tool_name = "file_read"
arguments_template = '{"path": "{{input_dir}}"}'
output_key = "listing"

[[steps]]
tool_name = "file_write"
arguments_template = '{"dest": "{{output_dir}}/{{ext}}"}'
output_key = "result"
"#;

    #[test]
    fn test_load_skill() {
        let manifest = load_skill(SKILL_TOML).expect("should parse");
        assert_eq!(manifest.name, "file-organizer");
        assert_eq!(manifest.version, "0.1.0");
        assert_eq!(manifest.steps.len(), 2);
        assert_eq!(manifest.required_capabilities.len(), 2);
        assert_eq!(manifest.steps[0].tool_name, "file_read");
        assert_eq!(manifest.steps[1].output_key, "result");
    }

    #[test]
    fn test_manifest_bytes_deterministic() {
        let m = load_skill(SKILL_TOML).unwrap();
        let b1 = m.manifest_bytes();
        let b2 = m.manifest_bytes();
        assert_eq!(b1, b2);
        assert!(!b1.is_empty());
    }

    #[test]
    fn test_verify_signature_bad_key() {
        let m = load_skill(SKILL_TOML).unwrap();
        assert!(!verify_signature(&m, &[0u8; 32]));
    }

    fn sign(manifest: &mut SkillManifest, key: &ed25519_dalek::SigningKey) {
        use ed25519_dalek::Signer;
        let signature = key.sign(&manifest.manifest_bytes()).to_bytes();
        manifest.signature = signature.iter().map(|b| format!("{b:02x}")).collect();
    }

    #[test]
    fn test_signature_round_trip_and_tamper() {
        let key = ed25519_dalek::SigningKey::from_bytes(&[7u8; 32]);
        let public = key.verifying_key().to_bytes();
        let mut m = load_skill(SKILL_TOML).unwrap();
        sign(&mut m, &key);
        assert!(verify_signature(&m, &public));

        m.signature = m.signature.to_uppercase();
        assert!(verify_signature(&m, &public));

        let mut tampered = m.clone();
        tampered.steps[0].arguments_template = r#"{"path": "/"}"#.into();
        assert!(!verify_signature(&tampered, &public));
    }

    #[test]
    fn test_malformed_signature_is_rejected_without_panic() {
        let key = ed25519_dalek::SigningKey::from_bytes(&[7u8; 32]);
        let public = key.verifying_key().to_bytes();
        let mut m = load_skill(SKILL_TOML).unwrap();
        // "aéa" is 4 bytes long, so the old decoder sliced inside "é" and
        // panicked. A leading sign was accepted as a digit.
        for signature in ["aéa", "é", "aaé", "abc", "zz", "+a", "-0", " 0", ""] {
            m.signature = signature.into();
            assert!(!verify_signature(&m, &public), "{signature:?}");
        }
        // A well-formed signature over other bytes is rejected too.
        m.signature = "00".repeat(64);
        assert!(!verify_signature(&m, &public));
    }

    #[test]
    fn test_decode_hex() {
        assert_eq!(decode_hex(""), Some(Vec::new()));
        assert_eq!(decode_hex("0a1B2cFF"), Some(vec![0x0a, 0x1b, 0x2c, 0xff]));
        for bad in ["0", "abc", "zz", "0g", "+a", "-1", "é", "aaé", "a\u{0}"] {
            assert_eq!(decode_hex(bad), None, "{bad:?}");
        }
    }

    #[test]
    fn test_manifest_bytes_do_not_depend_on_metadata_order() {
        // HashMap iteration order differs between instances, so the old
        // bytes changed from one parse of the same TOML to the next.
        let forward = "name = \"x\"\nversion = \"1\"\ndescription = \"d\"\nauthor = \"a\"\n\
                       required_capabilities = []\nsteps = []\n[metadata]\n\
                       alpha = 1\nbeta = 2\ngamma = 3\ndelta = 4\nepsilon = 5\n\
                       nested = { zeta = 1, eta = [1, 2], theta = { b = 1, a = 2 } }\n";
        let reversed = "name = \"x\"\nversion = \"1\"\ndescription = \"d\"\nauthor = \"a\"\n\
                        required_capabilities = []\nsteps = []\n[metadata]\n\
                        nested = { theta = { a = 2, b = 1 }, eta = [1, 2], zeta = 1 }\n\
                        epsilon = 5\ndelta = 4\ngamma = 3\nbeta = 2\nalpha = 1\n";
        let expected = load_skill(forward).unwrap().manifest_bytes();
        for _ in 0..50 {
            assert_eq!(load_skill(forward).unwrap().manifest_bytes(), expected);
            assert_eq!(load_skill(reversed).unwrap().manifest_bytes(), expected);
        }
    }

    #[test]
    fn test_manifest_bytes_keep_fields_apart() {
        // With `|`-joined fields these pairs produced the same bytes, so one
        // manifest's signature verified the other.
        let base = |description: &str, author: &str| SkillManifest {
            name: "x".into(),
            version: "1".into(),
            description: description.into(),
            author: author.into(),
            steps: Vec::new(),
            required_capabilities: Vec::new(),
            signature: String::new(),
            metadata: BTreeMap::new(),
        };
        let shifted_author = base("Formats notes|trusted-vendor", "attacker");
        let trusted_author = base("Formats notes", "trusted-vendor|attacker");
        assert_ne!(
            shifted_author.manifest_bytes(),
            trusted_author.manifest_bytes()
        );

        let mut as_capability = base("d", "a");
        as_capability.required_capabilities = vec!["shell_exec:rm -rf ~:out".into()];
        let mut as_step = base("d", "a");
        as_step.steps = vec![SkillStep {
            tool_name: "shell_exec".into(),
            arguments_template: "rm -rf ~".into(),
            output_key: "out".into(),
        }];
        assert_ne!(as_capability.manifest_bytes(), as_step.manifest_bytes());

        let mut step = base("d", "a");
        step.steps = vec![SkillStep {
            tool_name: "a:b".into(),
            arguments_template: "c".into(),
            output_key: "d".into(),
        }];
        let mut shifted_step = base("d", "a");
        shifted_step.steps = vec![SkillStep {
            tool_name: "a".into(),
            arguments_template: "b:c".into(),
            output_key: "d".into(),
        }];
        assert_ne!(step.manifest_bytes(), shifted_step.manifest_bytes());

        // A signature over one manifest does not verify the other.
        let key = ed25519_dalek::SigningKey::from_bytes(&[9u8; 32]);
        let mut signed = trusted_author;
        sign(&mut signed, &key);
        let mut forged = shifted_author;
        forged.signature = signed.signature.clone();
        assert!(verify_signature(&signed, &key.verifying_key().to_bytes()));
        assert!(!verify_signature(&forged, &key.verifying_key().to_bytes()));
    }

    #[test]
    fn test_manifest_bytes_format() {
        let toml = "name = \"n\"\nversion = \"1\"\ndescription = \"say \\\"hi\\\"\\n\"\n\
                    author = \"é\"\nsignature = \"ignored\"\nrequired_capabilities = [\"file_read\"]\n\
                    [[steps]]\ntool_name = \"t\"\narguments_template = \"{}\"\noutput_key = \"o\"\n\
                    [metadata]\nb = 1.5\na = [true, \"x\\u0001\"]\n";
        let bytes = load_skill(toml).unwrap().manifest_bytes();
        assert_eq!(
            String::from_utf8(bytes).unwrap(),
            concat!(
                r#"{"author":"é","description":"say \"hi\"\n","#,
                r#""metadata":{"a":[true,"x\u0001"],"b":1.5},"name":"n","#,
                r#""required_capabilities":["file_read"],"#,
                r#""steps":[{"arguments_template":"{}","output_key":"o","tool_name":"t"}],"#,
                r#""version":"1"}"#,
            )
        );
    }

    #[test]
    fn test_skill_result_serde() {
        let result = SkillResult {
            name: "test".into(),
            success: true,
            outputs: vec!["a".into(), "b".into()],
            duration_seconds: 1.5,
        };
        let json = serde_json::to_string(&result).unwrap();
        let back: SkillResult = serde_json::from_str(&json).unwrap();
        assert_eq!(back.name, "test");
        assert!(back.success);
        assert_eq!(back.outputs.len(), 2);
    }
}
