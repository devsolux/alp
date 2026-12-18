//! Proof that the server on the ALP port is the `alp serve` this app started.
//!
//! Any local program can bind `127.0.0.1:8000` before our child does and
//! answer `/health`. Only the child holds the operator credential the app
//! generated for it, so the app sends a fresh random nonce and trusts the
//! listener only when it answers `HMAC-SHA256(credential, CONTEXT || nonce)`
//! (`alp.server.operator.OperatorAuthority.ownership_proof`). A nonce is never
//! reused, the answer does not reveal the credential, and the server answers
//! only while it listens on a loopback address.
//!
//! The same module holds the operator session the app keeps for its own
//! requests to that server, such as `POST /v1/cloud/reload`.

use std::time::Duration;

use hmac::{Hmac, KeyInit, Mac};
use sha2::Sha256;

type HmacSha256 = Hmac<Sha256>;

/// Where `alp serve` answers the challenge. It is outside `/v1`, so the API
/// key gate leaves it open, like `/health`.
pub(crate) const OWNERSHIP_PROOF_PATH: &str = "/health/operator-proof";

/// Separates this MAC from every other use of the credential.
const PROOF_CONTEXT: &[u8] = b"alp-operator-proof\n";

/// Bytes of OS randomness in a challenge.
const NONCE_BYTES: usize = 32;

/// `{"proof": "<64 hex>"}` fits many times over.
const MAX_PROOF_BODY_BYTES: usize = 1024;

/// Longest session token the app keeps (`alp_op_` plus 43 characters today).
const MAX_SESSION_CHARS: usize = 512;

/// The header that carries an operator session (`OPERATOR_HEADER`).
pub(crate) const OPERATOR_HEADER: &str = "X-ALP-Operator";

/// A client for requests that carry a credential to the local server: no
/// proxy, no redirects, a short timeout.
pub(crate) fn owned_server_client(timeout: Duration) -> Option<reqwest::Client> {
    reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(timeout)
        .build()
        .ok()
}

/// One challenge: a fresh nonce and the MAC that answers it.
pub(crate) struct ProofChallenge {
    nonce: String,
    expected: HmacSha256,
}

impl std::fmt::Debug for ProofChallenge {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("ProofChallenge(<redacted>)")
    }
}

impl ProofChallenge {
    /// A challenge only the holder of `credential` can answer.
    pub(crate) fn new(credential: &str) -> Option<Self> {
        let mut bytes = [0u8; NONCE_BYTES];
        getrandom::fill(&mut bytes).ok()?;
        Self::with_nonce(credential, crate::hex_lower(&bytes))
    }

    fn with_nonce(credential: &str, nonce: String) -> Option<Self> {
        let mut expected = HmacSha256::new_from_slice(credential.as_bytes()).ok()?;
        expected.update(PROOF_CONTEXT);
        expected.update(nonce.as_bytes());
        Some(Self { nonce, expected })
    }

    /// Whether `proof_hex` answers this challenge, compared in constant time.
    fn accepts(self, proof_hex: &str) -> bool {
        decode_hex_32(proof_hex).is_some_and(|tag| self.expected.verify_slice(&tag).is_ok())
    }

    /// Ask the server at `base` (`http://127.0.0.1:<port>`) to answer.
    pub(crate) async fn check(self, base: &str) -> bool {
        let Some(client) = owned_server_client(Duration::from_secs(2)) else {
            return false;
        };
        let url = format!(
            "{}{OWNERSHIP_PROOF_PATH}?nonce={}",
            base.trim_end_matches('/'),
            self.nonce
        );
        let Ok(resp) = client.get(&url).send().await else {
            return false;
        };
        if !resp.status().is_success() {
            return false;
        }
        let Some(body) = crate::read_body_capped(resp, MAX_PROOF_BODY_BYTES).await else {
            return false;
        };
        let Ok(answer) = serde_json::from_slice::<ProofAnswer>(&body) else {
            return false;
        };
        self.accepts(&answer.proof)
    }
}

#[derive(serde::Deserialize)]
struct ProofAnswer {
    proof: String,
}

/// 64 hex digits (either case) as 32 bytes.
fn decode_hex_32(text: &str) -> Option<[u8; 32]> {
    fn nibble(byte: u8) -> Option<u8> {
        match byte {
            b'0'..=b'9' => Some(byte - b'0'),
            b'a'..=b'f' => Some(byte - b'a' + 10),
            b'A'..=b'F' => Some(byte - b'A' + 10),
            _ => None,
        }
    }
    let bytes = text.as_bytes();
    if bytes.len() != 64 {
        return None;
    }
    let mut out = [0u8; 32];
    for (slot, [high, low]) in out.iter_mut().zip(bytes.as_chunks::<2>().0) {
        *slot = (nibble(*high)? << 4) | nibble(*low)?;
    }
    Some(out)
}

/// An operator session the app holds for its own server. It never reaches
/// the webview; `Debug` redacts it, and it has no `Clone` or `Serialize`.
pub(crate) struct OperatorSession(String);

impl std::fmt::Debug for OperatorSession {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("OperatorSession(<redacted>)")
    }
}

impl OperatorSession {
    pub(crate) fn expose(&self) -> &str {
        &self.0
    }
}

#[derive(serde::Deserialize)]
struct SessionAnswer {
    session: String,
}

/// Exchange `credential` for an operator session at `base`
/// (`POST /v1/operator/session`). Call it only after the server proved
/// itself, while still holding the backend lock.
pub(crate) async fn exchange_operator_session(
    client: &reqwest::Client,
    base: &str,
    credential: &str,
) -> Option<OperatorSession> {
    let url = format!("{}/v1/operator/session", base.trim_end_matches('/'));
    let resp = client
        .post(&url)
        .json(&serde_json::json!({ "token": credential }))
        .send()
        .await
        .ok()?;
    if !resp.status().is_success() {
        return None;
    }
    let body = crate::read_body_capped(resp, 4096).await?;
    let answer: SessionAnswer = serde_json::from_slice(&body).ok()?;
    let token = answer.session;
    // It goes into a header: printable ASCII only.
    let usable = !token.is_empty()
        && token.len() <= MAX_SESSION_CHARS
        && token.bytes().all(|b| b.is_ascii_graphic());
    usable.then_some(OperatorSession(token))
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::sync::{Arc, Mutex};
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    // Shared with tests/server/test_operator.py: both sides must compute the
    // same proof for the same credential and nonce.
    const PROOF_BOOTSTRAP: &str =
        "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    const PROOF_NONCE: &str = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210";
    const PROOF_VECTOR: &str = "c7ad20235209ccea20db918fd5b1227dcf530d66e34748074d72ad4f3ce7fd14";

    /// What `alp serve` answers for `credential` and `nonce`.
    pub(crate) fn proof_for(credential: &str, nonce: &str) -> String {
        let mut mac = HmacSha256::new_from_slice(credential.as_bytes()).unwrap();
        mac.update(PROOF_CONTEXT);
        mac.update(nonce.as_bytes());
        crate::hex_lower(&mac.finalize().into_bytes())
    }

    #[test]
    fn hmac_sha256_matches_rfc_4231() {
        // RFC 4231 test case 2.
        let mut mac = HmacSha256::new_from_slice(b"Jefe").unwrap();
        mac.update(b"what do ya want for nothing?");
        assert_eq!(
            crate::hex_lower(&mac.finalize().into_bytes()),
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
        );
    }

    #[test]
    fn the_proof_matches_the_servers_vector() {
        assert_eq!(proof_for(PROOF_BOOTSTRAP, PROOF_NONCE), PROOF_VECTOR);
        let challenge =
            ProofChallenge::with_nonce(PROOF_BOOTSTRAP, PROOF_NONCE.to_owned()).unwrap();
        assert!(challenge.accepts(PROOF_VECTOR));
        let challenge =
            ProofChallenge::with_nonce(PROOF_BOOTSTRAP, PROOF_NONCE.to_owned()).unwrap();
        assert!(challenge.accepts(&PROOF_VECTOR.to_uppercase()));
    }

    #[test]
    fn wrong_or_malformed_proofs_are_refused() {
        let wrong_key = proof_for("someone-else", PROOF_NONCE);
        let wrong_nonce = proof_for(PROOF_BOOTSTRAP, &"0".repeat(64));
        let mut flipped = PROOF_VECTOR.to_owned();
        flipped.replace_range(63.., "5");
        for answer in [
            wrong_key.as_str(),
            wrong_nonce.as_str(),
            flipped.as_str(),
            "",
            &PROOF_VECTOR[..62],
            &format!("{PROOF_VECTOR}00"),
            &format!("{}zz", &PROOF_VECTOR[..62]),
            // The credential itself is not a proof.
            PROOF_BOOTSTRAP,
        ] {
            let challenge =
                ProofChallenge::with_nonce(PROOF_BOOTSTRAP, PROOF_NONCE.to_owned()).unwrap();
            assert!(!challenge.accepts(answer), "{answer:?}");
        }
    }

    #[test]
    fn every_challenge_has_a_new_nonce() {
        let first = ProofChallenge::new(PROOF_BOOTSTRAP).unwrap();
        let second = ProofChallenge::new(PROOF_BOOTSTRAP).unwrap();
        assert_eq!(first.nonce.len(), NONCE_BYTES * 2);
        assert_ne!(first.nonce, second.nonce);
        assert!(!format!("{first:?}").contains(&first.nonce));
    }

    #[test]
    fn debug_output_never_shows_the_session() {
        let session = OperatorSession("alp_op_secret".into());
        assert!(!format!("{session:?}").contains("secret"));
    }

    /// One request the fake server saw.
    #[derive(Clone, Debug)]
    pub(crate) struct SeenRequest {
        pub(crate) method: String,
        pub(crate) path: String,
        pub(crate) query: String,
        pub(crate) headers: Vec<(String, String)>,
        pub(crate) body: String,
    }

    impl SeenRequest {
        pub(crate) fn header(&self, name: &str) -> Option<&str> {
            self.headers
                .iter()
                .find(|(key, _)| key.eq_ignore_ascii_case(name))
                .map(|(_, value)| value.as_str())
        }
    }

    pub(crate) type Seen = Arc<Mutex<Vec<SeenRequest>>>;

    /// A local HTTP server that answers each request with `respond` and
    /// records it. Returns the base URL and the record. For a 3xx status the
    /// body is the `Location` and the response body is empty.
    pub(crate) async fn fake_server<F>(respond: F) -> (String, Seen)
    where
        F: Fn(&SeenRequest) -> (u16, String) + Send + Sync + 'static,
    {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let seen: Seen = Arc::default();
        let record = seen.clone();
        let respond = Arc::new(respond);
        tokio::spawn(async move {
            while let Ok((mut socket, _)) = listener.accept().await {
                let Some(request) = read_request(&mut socket).await else {
                    continue;
                };
                record.lock().unwrap().push(request.clone());
                let (status, body) = respond(&request);
                let response = if (300..400).contains(&status) {
                    format!(
                        "HTTP/1.1 {status} X\r\nLocation: {body}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                    )
                } else {
                    format!(
                        "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                        body.len()
                    )
                };
                let _ = socket.write_all(response.as_bytes()).await;
                let _ = socket.shutdown().await;
            }
        });
        (base, seen)
    }

    async fn read_request(socket: &mut tokio::net::TcpStream) -> Option<SeenRequest> {
        let mut data = Vec::new();
        let mut chunk = [0u8; 4096];
        let head_end = loop {
            let n = socket.read(&mut chunk).await.ok()?;
            if n == 0 {
                return None;
            }
            data.extend_from_slice(&chunk[..n]);
            if let Some(i) = data.windows(4).position(|w| w == b"\r\n\r\n") {
                break i + 4;
            }
        };
        let head = String::from_utf8_lossy(&data[..head_end]).into_owned();
        let mut lines = head.split("\r\n");
        let mut first = lines.next()?.split(' ');
        let method = first.next()?.to_owned();
        let target = first.next()?;
        let (path, query) = target.split_once('?').unwrap_or((target, ""));
        let headers: Vec<(String, String)> = lines
            .filter_map(|line| line.split_once(':'))
            .map(|(k, v)| (k.trim().to_owned(), v.trim().to_owned()))
            .collect();
        let length = headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case("content-length"))
            .and_then(|(_, v)| v.parse::<usize>().ok())
            .unwrap_or(0);
        while data.len() < head_end + length {
            let n = socket.read(&mut chunk).await.ok()?;
            if n == 0 {
                break;
            }
            data.extend_from_slice(&chunk[..n]);
        }
        let end = data.len().min(head_end + length);
        Some(SeenRequest {
            method,
            path: path.to_owned(),
            query: query.to_owned(),
            headers,
            body: String::from_utf8_lossy(&data[head_end..end]).into_owned(),
        })
    }

    /// The nonce a proof request carries.
    pub(crate) fn nonce_of(request: &SeenRequest) -> &str {
        request.query.strip_prefix("nonce=").unwrap_or_default()
    }

    /// Answers proof requests as `alp serve` would with `credential`.
    pub(crate) fn honest_proof(credential: &str, request: &SeenRequest) -> (u16, String) {
        let proof = proof_for(credential, nonce_of(request));
        (200, format!(r#"{{"proof":"{proof}"}}"#))
    }

    #[tokio::test]
    async fn the_holder_of_the_credential_passes_the_check() {
        let (base, seen) = fake_server(|request| honest_proof(PROOF_BOOTSTRAP, request)).await;
        let challenge = ProofChallenge::new(PROOF_BOOTSTRAP).unwrap();
        let nonce = challenge.nonce.clone();
        assert!(challenge.check(&base).await);

        let seen = seen.lock().unwrap();
        assert_eq!(seen.len(), 1);
        assert_eq!(seen[0].method, "GET");
        assert_eq!(seen[0].path, OWNERSHIP_PROOF_PATH);
        assert_eq!(nonce_of(&seen[0]), nonce);
        // The credential never leaves the app during the check.
        assert!(!format!("{:?}", seen[0]).contains(PROOF_BOOTSTRAP));
    }

    #[tokio::test]
    async fn a_listener_without_the_credential_fails_the_check() {
        type Responder = fn(&SeenRequest) -> (u16, String);
        let responders: [Responder; 4] = [
            |_: &SeenRequest| (200, r#"{"status":"ok"}"#.to_owned()),
            |_: &SeenRequest| (200, format!(r#"{{"proof":"{}"}}"#, "0".repeat(64))),
            |request: &SeenRequest| honest_proof("another-credential", request),
            |request: &SeenRequest| {
                let body = format!(
                    r#"{{"proof":"{}"}}"#,
                    proof_for(PROOF_BOOTSTRAP, nonce_of(request))
                );
                (404, body)
            },
        ];
        for respond in responders {
            let (base, _) = fake_server(respond).await;
            let challenge = ProofChallenge::new(PROOF_BOOTSTRAP).unwrap();
            assert!(!challenge.check(&base).await);
        }
    }

    #[tokio::test]
    async fn a_closed_port_fails_the_check() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        drop(listener);
        let challenge = ProofChallenge::new(PROOF_BOOTSTRAP).unwrap();
        assert!(!challenge.check(&base).await);
    }

    #[tokio::test]
    async fn sessions_are_exchanged_and_validated() {
        let (base, seen) = fake_server(|request| {
            let body: serde_json::Value = serde_json::from_str(&request.body).unwrap();
            if body["token"] == PROOF_BOOTSTRAP {
                (
                    200,
                    r#"{"session":"alp_op_abc","header":"X-ALP-Operator"}"#.into(),
                )
            } else {
                (401, r#"{"detail":"Invalid operator token."}"#.into())
            }
        })
        .await;
        let client = owned_server_client(Duration::from_secs(2)).unwrap();
        let session = exchange_operator_session(&client, &base, PROOF_BOOTSTRAP)
            .await
            .unwrap();
        assert_eq!(session.expose(), "alp_op_abc");
        assert!(
            exchange_operator_session(&client, &base, "wrong")
                .await
                .is_none()
        );
        {
            let seen = seen.lock().unwrap();
            assert_eq!(seen[0].method, "POST");
            assert_eq!(seen[0].path, "/v1/operator/session");
        }

        // A session that can't go in a header is not kept.
        for bad in [
            r#"{"session":""}"#,
            r#"{"session":"a b"}"#,
            r#"{"other":1}"#,
        ] {
            let (base, _) = fake_server(move |_| (200, bad.to_owned())).await;
            assert!(
                exchange_operator_session(&client, &base, PROOF_BOOTSTRAP)
                    .await
                    .is_none(),
                "{bad}"
            );
        }
    }
}
