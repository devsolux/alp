//! llama.cpp inference engine backend.
//!
//! llama.cpp server exposes `/completion` (not `/v1/chat/completions`)
//! with a different request/response format.

use crate::http::{StreamEvent, base_url, text_of, token_stream};
use crate::traits::{InferenceEngine, TokenStream};
use alp_core::error::{ALPError, EngineError};
use alp_core::{GenerateResult, Message, Usage};
use serde_json::Value;

/// llama.cpp server backend via its native HTTP API.
///
/// Unlike vLLM/SGLang, llama.cpp uses `/completion` with a prompt-based
/// request format rather than the OpenAI chat completions format.
pub struct LlamaCppEngine {
    host: String,
    client: reqwest::blocking::Client,
    timeout: std::time::Duration,
}

impl LlamaCppEngine {
    /// `port` applies when `host` names none.
    pub fn new(host: &str, port: u16, timeout_secs: f64) -> Self {
        let host = base_url(host, port);
        let timeout = std::time::Duration::from_secs_f64(timeout_secs);
        let client = reqwest::blocking::Client::builder()
            .timeout(timeout)
            .build()
            .unwrap_or_default();
        Self {
            host,
            client,
            timeout,
        }
    }

    pub fn with_defaults() -> Self {
        Self::new("http://localhost", 8080, 120.0)
    }

    pub fn from_host(host: &str) -> Self {
        let host = host.trim_end_matches('/').to_string();
        let timeout = std::time::Duration::from_secs_f64(120.0);
        let client = reqwest::blocking::Client::builder()
            .timeout(timeout)
            .build()
            .unwrap_or_default();
        Self {
            host,
            client,
            timeout,
        }
    }

    /// Format chat messages into a single prompt string for llama.cpp.
    ///
    /// Uses a simple ChatML-style format:
    /// `<|system|>\n{content}\n<|user|>\n{content}\n<|assistant|>\n`
    fn messages_to_prompt(messages: &[Message]) -> String {
        let mut prompt = String::new();
        for msg in messages {
            let role = msg.role.to_string();
            prompt.push_str(&format!("<|{}|>\n{}\n", role, msg.content));
        }
        prompt.push_str("<|assistant|>\n");
        prompt
    }
}

impl Default for LlamaCppEngine {
    fn default() -> Self {
        Self::with_defaults()
    }
}

#[async_trait::async_trait]
impl InferenceEngine for LlamaCppEngine {
    fn engine_id(&self) -> &str {
        "llamacpp"
    }

    fn generate(
        &self,
        messages: &[Message],
        model: &str,
        temperature: f64,
        max_tokens: i64,
        _extra: Option<&Value>,
    ) -> Result<GenerateResult, ALPError> {
        let prompt = Self::messages_to_prompt(messages);
        let payload = serde_json::json!({
            "prompt": prompt,
            "n_predict": max_tokens,
            "temperature": temperature,
            "stream": false,
        });

        let resp = self
            .client
            .post(format!("{}/completion", self.host))
            .json(&payload)
            .send()
            .map_err(|e| {
                ALPError::Engine(EngineError::Connection(format!(
                    "llama.cpp not reachable at {}: {}",
                    self.host, e
                )))
            })?;

        if !resp.status().is_success() {
            let status = resp.status();
            let body = resp.text().unwrap_or_default();
            return Err(ALPError::Engine(EngineError::Http(format!(
                "llama.cpp returned {status}: {body}"
            ))));
        }

        let data: Value = resp
            .json()
            .map_err(|e| ALPError::Engine(EngineError::Deserialization(e.to_string())))?;

        let content = data["content"].as_str().unwrap_or("").to_string();
        let tokens_evaluated = data["tokens_evaluated"].as_i64().unwrap_or(0);
        let tokens_predicted = data["tokens_predicted"].as_i64().unwrap_or(0);

        let stop_type = data["stop_type"].as_str().unwrap_or("stop");
        let finish_reason = if stop_type == "limit" {
            "length".to_string()
        } else {
            "stop".to_string()
        };

        Ok(GenerateResult {
            content,
            usage: Usage {
                prompt_tokens: tokens_evaluated,
                completion_tokens: tokens_predicted,
                total_tokens: tokens_evaluated + tokens_predicted,
            },
            model: model.to_string(),
            finish_reason,
            tool_calls: None,
            ttft: 0.0,
            metadata: std::collections::HashMap::new(),
        })
    }

    async fn stream(
        &self,
        messages: &[Message],
        _model: &str,
        temperature: f64,
        max_tokens: i64,
        _extra: Option<&Value>,
    ) -> Result<TokenStream, ALPError> {
        let prompt = Self::messages_to_prompt(messages);
        let payload = serde_json::json!({
            "prompt": prompt,
            "n_predict": max_tokens,
            "temperature": temperature,
            "stream": true,
        });

        let async_client = reqwest::Client::builder()
            .timeout(self.timeout)
            .build()
            .map_err(|e| ALPError::Engine(EngineError::Connection(e.to_string())))?;

        let resp = async_client
            .post(format!("{}/completion", self.host))
            .json(&payload)
            .send()
            .await
            .map_err(|e| {
                ALPError::Engine(EngineError::Connection(format!(
                    "llama.cpp not reachable at {}: {}",
                    self.host, e
                )))
            })?;

        if !resp.status().is_success() {
            return Err(ALPError::Engine(EngineError::Http(format!(
                "llama.cpp returned {}",
                resp.status()
            ))));
        }

        // llama.cpp streams SSE lines: `data: {"content": "token", ...}`
        Ok(token_stream(resp, |event| StreamEvent {
            text: text_of(&event["content"]),
            done: event["stop"].as_bool().unwrap_or(false),
        }))
    }

    fn list_models(&self) -> Result<Vec<String>, ALPError> {
        // llama.cpp server loads a single model; try /v1/models first,
        // then fall back to /props which returns model metadata.
        let resp = self.client.get(format!("{}/v1/models", self.host)).send();

        if let Ok(resp) = resp
            && resp.status().is_success()
        {
            let data: Value = resp.json().unwrap_or(Value::Null);
            let models: Vec<String> = data["data"]
                .as_array()
                .map(|arr| {
                    arr.iter()
                        .filter_map(|m| m["id"].as_str().map(String::from))
                        .collect()
                })
                .unwrap_or_default();
            if !models.is_empty() {
                return Ok(models);
            }
        }

        // Fallback: /props endpoint
        let resp = self
            .client
            .get(format!("{}/props", self.host))
            .send()
            .map_err(|_| {
                ALPError::Engine(EngineError::Connection("llama.cpp not reachable".into()))
            })?;

        if !resp.status().is_success() {
            return Ok(vec![]);
        }

        let data: Value = resp.json().unwrap_or(Value::Null);
        if let Some(model) = data["default_generation_settings"]["model"]
            .as_str()
            .map(String::from)
        {
            Ok(vec![model])
        } else {
            Ok(vec![])
        }
    }

    fn health(&self) -> bool {
        self.client
            .get(format!("{}/health", self.host))
            .timeout(std::time::Duration::from_secs(2))
            .send()
            .map(|r| r.status().is_success())
            .unwrap_or(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use alp_core::Message;

    #[test]
    fn test_llamacpp_default_host() {
        let engine = LlamaCppEngine::with_defaults();
        assert_eq!(engine.engine_id(), "llamacpp");
        assert_eq!(engine.host, "http://localhost:8080");
    }

    #[test]
    fn test_llamacpp_from_host() {
        let engine = LlamaCppEngine::from_host("http://gpu-server:8080");
        assert_eq!(engine.engine_id(), "llamacpp");
        assert_eq!(engine.host, "http://gpu-server:8080");
    }

    #[test]
    fn test_messages_to_prompt() {
        let messages = vec![Message::system("You are helpful"), Message::user("Hello")];
        let prompt = LlamaCppEngine::messages_to_prompt(&messages);
        assert!(prompt.contains("<|system|>"));
        assert!(prompt.contains("You are helpful"));
        assert!(prompt.contains("<|user|>"));
        assert!(prompt.contains("Hello"));
        assert!(prompt.ends_with("<|assistant|>\n"));
    }

    #[test]
    fn test_new_completes_the_host() {
        for (host, expected) in [
            ("http://localhost", "http://localhost:8080"),
            ("http://localhost/", "http://localhost:8080"),
            ("localhost", "http://localhost:8080"),
            ("http://127.0.0.1", "http://127.0.0.1:8080"),
            ("10.0.0.12", "http://10.0.0.12:8080"),
            ("https://gpu2", "https://gpu2:8080"),
            ("httpd", "http://httpd:8080"),
            ("http://[::1]", "http://[::1]:8080"),
            ("https://gpu2/llama/", "https://gpu2:8080/llama"),
            // A port in the host is the one to use.
            ("http://gpu2:9000", "http://gpu2:9000"),
            ("127.0.0.1:80", "http://127.0.0.1:80"),
            ("http://[::1]:9000/", "http://[::1]:9000"),
        ] {
            assert_eq!(LlamaCppEngine::new(host, 8080, 5.0).host, expected);
        }
    }
}
