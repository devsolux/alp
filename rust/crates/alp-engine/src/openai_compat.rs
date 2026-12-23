//! Generic OpenAI-compatible inference engine (llama.cpp, MLX, LM Studio, etc.).

use crate::http::{json_headers, openai_event, token_stream};
use crate::traits::{InferenceEngine, TokenStream};
use alp_core::error::{ALPError, EngineError};
use alp_core::{GenerateResult, Message, ToolCall, Usage};
use serde_json::Value;

/// Generic OpenAI-compatible engine backend.
///
/// Works with any server exposing `/v1/chat/completions` and `/v1/models`
/// (llama.cpp, MLX, LM Studio, Exo, Nexa, Uzu, Apple FM). vLLM and SGLang
/// have dedicated engines (`VLLMEngine`, `SGLangEngine`).
pub struct OpenAICompatEngine {
    engine_name: String,
    host: String,
    client: reqwest::blocking::Client,
    api_key: Option<String>,
    timeout: std::time::Duration,
}

impl OpenAICompatEngine {
    pub fn new(engine_name: &str, host: &str, api_key: Option<String>, timeout_secs: f64) -> Self {
        let host = host.trim_end_matches('/').to_string();
        let timeout = std::time::Duration::from_secs_f64(timeout_secs);
        let client = reqwest::blocking::Client::builder()
            .timeout(timeout)
            .build()
            .unwrap_or_default();
        Self {
            engine_name: engine_name.to_string(),
            host,
            client,
            api_key,
            timeout,
        }
    }

    pub fn llamacpp(host: &str) -> Self {
        Self::new("llamacpp", host, None, 120.0)
    }

    pub fn mlx(host: &str) -> Self {
        Self::new("mlx", host, None, 120.0)
    }

    pub fn lmstudio(host: &str) -> Self {
        Self::new("lmstudio", host, None, 120.0)
    }

    pub fn exo(host: &str) -> Self {
        Self::new("exo", host, None, 120.0)
    }

    pub fn nexa(host: &str) -> Self {
        Self::new("nexa", host, None, 120.0)
    }

    pub fn uzu(host: &str) -> Self {
        Self::new("uzu", host, None, 120.0)
    }

    pub fn apple_fm(host: &str) -> Self {
        Self::new("apple_fm", host, None, 120.0)
    }

    fn headers(&self) -> Result<reqwest::header::HeaderMap, ALPError> {
        json_headers(self.api_key.as_deref())
    }
}

#[async_trait::async_trait]
impl InferenceEngine for OpenAICompatEngine {
    fn engine_id(&self) -> &str {
        &self.engine_name
    }

    fn generate(
        &self,
        messages: &[Message],
        model: &str,
        temperature: f64,
        max_tokens: i64,
        extra: Option<&Value>,
    ) -> Result<GenerateResult, ALPError> {
        let msg_dicts = crate::traits::messages_to_dicts(messages);
        let mut payload = serde_json::json!({
            "model": model,
            "messages": msg_dicts,
            "temperature": temperature,
            "max_tokens": max_tokens,
        });

        if let Some(extra_val) = extra {
            if let Some(tools) = extra_val.get("tools") {
                payload["tools"] = tools.clone();
            }
            if let Some(obj) = extra_val.as_object() {
                for (k, v) in obj {
                    if k != "tools" {
                        payload[k] = v.clone();
                    }
                }
            }
        }

        let resp = self
            .client
            .post(format!("{}/v1/chat/completions", self.host))
            .headers(self.headers()?)
            .json(&payload)
            .send()
            .map_err(|e| {
                ALPError::Engine(EngineError::Connection(format!(
                    "{} not reachable at {}: {}",
                    self.engine_name, self.host, e
                )))
            })?;

        if !resp.status().is_success() {
            let status = resp.status();
            let body = resp.text().unwrap_or_default();
            return Err(ALPError::Engine(EngineError::Http(format!(
                "{} returned {}: {}",
                self.engine_name, status, body
            ))));
        }

        let data: Value = resp
            .json()
            .map_err(|e| ALPError::Engine(EngineError::Deserialization(e.to_string())))?;

        let choice = &data["choices"][0];
        let content = choice["message"]["content"]
            .as_str()
            .unwrap_or("")
            .to_string();
        let finish_reason = choice["finish_reason"]
            .as_str()
            .unwrap_or("stop")
            .to_string();

        let usage_obj = &data["usage"];
        let usage = Usage {
            prompt_tokens: usage_obj["prompt_tokens"].as_i64().unwrap_or(0),
            completion_tokens: usage_obj["completion_tokens"].as_i64().unwrap_or(0),
            total_tokens: usage_obj["total_tokens"].as_i64().unwrap_or(0),
        };

        let model_name = data["model"].as_str().unwrap_or(model).to_string();

        let tool_calls = choice["message"]["tool_calls"].as_array().map(|arr| {
            arr.iter()
                .map(|tc| {
                    let func = &tc["function"];
                    ToolCall {
                        id: tc["id"].as_str().unwrap_or("").to_string(),
                        name: func["name"].as_str().unwrap_or("").to_string(),
                        arguments: func["arguments"].as_str().unwrap_or("{}").to_string(),
                    }
                })
                .collect()
        });

        Ok(GenerateResult {
            content,
            usage,
            model: model_name,
            finish_reason,
            tool_calls,
            ttft: 0.0,
            metadata: std::collections::HashMap::new(),
        })
    }

    async fn stream(
        &self,
        messages: &[Message],
        model: &str,
        temperature: f64,
        max_tokens: i64,
        extra: Option<&Value>,
    ) -> Result<TokenStream, ALPError> {
        let msg_dicts = crate::traits::messages_to_dicts(messages);
        let mut payload = serde_json::json!({
            "model": model,
            "messages": msg_dicts,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": true,
        });

        if let Some(extra_val) = extra
            && let Some(tools) = extra_val.get("tools")
        {
            payload["tools"] = tools.clone();
        }

        let async_client = reqwest::Client::builder()
            .timeout(self.timeout)
            .build()
            .map_err(|e| ALPError::Engine(EngineError::Connection(e.to_string())))?;

        let resp = async_client
            .post(format!("{}/v1/chat/completions", self.host))
            .headers(self.headers()?)
            .json(&payload)
            .send()
            .await
            .map_err(|e| {
                ALPError::Engine(EngineError::Connection(format!(
                    "{} not reachable: {}",
                    self.engine_name, e
                )))
            })?;

        if !resp.status().is_success() {
            return Err(ALPError::Engine(EngineError::Http(format!(
                "{} returned {}",
                self.engine_name,
                resp.status()
            ))));
        }

        Ok(token_stream(resp, openai_event))
    }

    fn list_models(&self) -> Result<Vec<String>, ALPError> {
        let resp = self
            .client
            .get(format!("{}/v1/models", self.host))
            .headers(self.headers()?)
            .send()
            .map_err(|_| {
                ALPError::Engine(EngineError::Connection(format!(
                    "{} not reachable",
                    self.engine_name
                )))
            })?;

        if !resp.status().is_success() {
            return Ok(vec![]);
        }

        let data: Value = resp.json().unwrap_or(Value::Null);
        let models = data["data"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter_map(|m| m["id"].as_str().map(String::from))
                    .collect()
            })
            .unwrap_or_default();
        Ok(models)
    }

    fn health(&self) -> bool {
        let Ok(headers) = self.headers() else {
            return false;
        };
        self.client
            .get(format!("{}/v1/models", self.host))
            .headers(headers)
            .timeout(std::time::Duration::from_secs(2))
            .send()
            .map(|r| r.status().is_success())
            .unwrap_or(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_llamacpp_factory() {
        let engine = OpenAICompatEngine::llamacpp("http://localhost:8080");
        assert_eq!(engine.engine_id(), "llamacpp");
    }

    #[test]
    fn test_exo_factory() {
        let engine = OpenAICompatEngine::exo("http://localhost:52415");
        assert_eq!(engine.engine_id(), "exo");
    }

    #[test]
    fn test_nexa_factory() {
        let engine = OpenAICompatEngine::nexa("http://localhost:18181");
        assert_eq!(engine.engine_id(), "nexa");
    }

    #[test]
    fn test_uzu_factory() {
        let engine = OpenAICompatEngine::uzu("http://localhost:8080");
        assert_eq!(engine.engine_id(), "uzu");
    }

    #[test]
    fn test_apple_fm_factory() {
        let engine = OpenAICompatEngine::apple_fm("http://localhost:8079");
        assert_eq!(engine.engine_id(), "apple_fm");
    }
}
