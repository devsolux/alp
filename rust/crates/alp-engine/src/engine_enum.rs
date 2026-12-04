//! Engine enum — static dispatch over all engine backends.
//!
//! Avoids `dyn InferenceEngine` for the hot path. Each variant holds a
//! concrete engine so the compiler can inline and devirtualize.

use crate::llamacpp::LlamaCppEngine;
use crate::ollama::OllamaEngine;
use crate::openai_compat::OpenAICompatEngine;
use crate::sglang::SGLangEngine;
use crate::traits::{InferenceEngine, TokenStream};
use crate::vllm::VLLMEngine;
use alp_core::error::ALPError;
use alp_core::{GenerateResult, Message};
use serde_json::Value;

/// Closed enum of all supported inference engine backends.
///
/// Static dispatch at compile-time — no vtable overhead on the hot path.
pub enum Engine {
    Ollama(OllamaEngine),
    /// Dedicated vLLM engine with OpenAI-compatible API.
    VLLM(VLLMEngine),
    /// Dedicated SGLang engine with OpenAI-compatible API.
    SGLang(SGLangEngine),
    /// llama.cpp server via its OpenAI-compatible `/v1/chat/completions`
    /// API (supports chat templates and tool calls). Default for `llamacpp`.
    LlamaCpp(OpenAICompatEngine),
    /// llama.cpp server via its native prompt-based `/completion` API
    /// (no tool calls).
    LlamaCppNative(LlamaCppEngine),
    Mlx(OpenAICompatEngine),
    LmStudio(OpenAICompatEngine),
    Exo(OpenAICompatEngine),
    Nexa(OpenAICompatEngine),
    Uzu(OpenAICompatEngine),
    AppleFm(OpenAICompatEngine),
}

macro_rules! delegate_engine {
    ($self:expr_2021, $method:ident $(, $arg:expr_2021)*) => {
        match $self {
            Engine::Ollama(e) => e.$method($($arg),*),
            Engine::VLLM(e) => e.$method($($arg),*),
            Engine::SGLang(e) => e.$method($($arg),*),
            Engine::LlamaCppNative(e) => e.$method($($arg),*),
            Engine::LlamaCpp(e) => e.$method($($arg),*),
            Engine::Mlx(e) => e.$method($($arg),*),
            Engine::LmStudio(e) => e.$method($($arg),*),
            Engine::Exo(e) => e.$method($($arg),*),
            Engine::Nexa(e) => e.$method($($arg),*),
            Engine::Uzu(e) => e.$method($($arg),*),
            Engine::AppleFm(e) => e.$method($($arg),*),
        }
    };
}

#[async_trait::async_trait]
impl InferenceEngine for Engine {
    fn engine_id(&self) -> &str {
        delegate_engine!(self, engine_id)
    }

    fn generate(
        &self,
        messages: &[Message],
        model: &str,
        temperature: f64,
        max_tokens: i64,
        extra: Option<&Value>,
    ) -> Result<GenerateResult, ALPError> {
        delegate_engine!(
            self,
            generate,
            messages,
            model,
            temperature,
            max_tokens,
            extra
        )
    }

    async fn stream(
        &self,
        messages: &[Message],
        model: &str,
        temperature: f64,
        max_tokens: i64,
        extra: Option<&Value>,
    ) -> Result<TokenStream, ALPError> {
        match self {
            Engine::Ollama(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::VLLM(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::SGLang(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::LlamaCppNative(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::LlamaCpp(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::Mlx(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::LmStudio(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::Exo(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::Nexa(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::Uzu(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
            Engine::AppleFm(e) => {
                e.stream(messages, model, temperature, max_tokens, extra)
                    .await
            }
        }
    }

    fn list_models(&self) -> Result<Vec<String>, ALPError> {
        delegate_engine!(self, list_models)
    }

    fn health(&self) -> bool {
        delegate_engine!(self, health)
    }

    fn close(&self) {
        delegate_engine!(self, close)
    }

    fn prepare(&self, model: &str) {
        delegate_engine!(self, prepare, model)
    }
}

impl Engine {
    /// Convenience: identify the engine variant key (e.g. "ollama", "vllm").
    pub fn variant_key(&self) -> &str {
        match self {
            Engine::Ollama(_) => "ollama",
            Engine::VLLM(_) => "vllm",
            Engine::SGLang(_) => "sglang",
            Engine::LlamaCppNative(_) => "llamacpp",
            Engine::LlamaCpp(_) => "llamacpp",
            Engine::Mlx(_) => "mlx",
            Engine::LmStudio(_) => "lmstudio",
            Engine::Exo(_) => "exo",
            Engine::Nexa(_) => "nexa",
            Engine::Uzu(_) => "uzu",
            Engine::AppleFm(_) => "apple_fm",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_engine_variant_key() {
        let e = Engine::Ollama(OllamaEngine::with_defaults());
        assert_eq!(e.variant_key(), "ollama");
        assert_eq!(e.engine_id(), "ollama");
    }

    #[test]
    fn test_engine_llamacpp_variant() {
        let e = Engine::LlamaCpp(OpenAICompatEngine::llamacpp("http://localhost:8080"));
        assert_eq!(e.variant_key(), "llamacpp");
        assert_eq!(e.engine_id(), "llamacpp");
    }

    #[test]
    fn test_engine_exo_variant() {
        let e = Engine::Exo(OpenAICompatEngine::exo("http://localhost:52415"));
        assert_eq!(e.variant_key(), "exo");
        assert_eq!(e.engine_id(), "exo");
    }

    #[test]
    fn test_engine_nexa_variant() {
        let e = Engine::Nexa(OpenAICompatEngine::nexa("http://localhost:18181"));
        assert_eq!(e.variant_key(), "nexa");
        assert_eq!(e.engine_id(), "nexa");
    }

    #[test]
    fn test_engine_uzu_variant() {
        let e = Engine::Uzu(OpenAICompatEngine::uzu("http://localhost:8080"));
        assert_eq!(e.variant_key(), "uzu");
        assert_eq!(e.engine_id(), "uzu");
    }

    #[test]
    fn test_engine_apple_fm_variant() {
        let e = Engine::AppleFm(OpenAICompatEngine::apple_fm("http://localhost:8079"));
        assert_eq!(e.variant_key(), "apple_fm");
        assert_eq!(e.engine_id(), "apple_fm");
    }

    #[test]
    fn test_engine_vllm_variant() {
        let e = Engine::VLLM(VLLMEngine::with_defaults());
        assert_eq!(e.variant_key(), "vllm");
        assert_eq!(e.engine_id(), "vllm");
    }

    #[test]
    fn test_engine_sglang_variant() {
        let e = Engine::SGLang(SGLangEngine::with_defaults());
        assert_eq!(e.variant_key(), "sglang");
        assert_eq!(e.engine_id(), "sglang");
    }

    #[test]
    fn test_engine_llamacpp_native_variant() {
        let e = Engine::LlamaCppNative(LlamaCppEngine::with_defaults());
        assert_eq!(e.variant_key(), "llamacpp");
        assert_eq!(e.engine_id(), "llamacpp");
    }
}
