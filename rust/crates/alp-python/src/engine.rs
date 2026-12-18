//! PyO3 bindings for engine types.

use crate::core::PyMessage;
use alp_engine::InferenceEngine;
use pyo3::prelude::*;

/// Wraps the Engine enum (static dispatch internally, opaque to Python).
#[pyclass(name = "Engine")]
pub struct PyEngine {
    pub inner: alp_engine::Engine,
}

#[pymethods]
impl PyEngine {
    /// Create an engine by key: "ollama", "vllm", "sglang", "llamacpp",
    /// "llamacpp_native", "mlx", "lmstudio", "exo", "nexa", "uzu", "apple_fm".
    ///
    /// "llamacpp" uses llama.cpp's OpenAI-compatible API; "llamacpp_native"
    /// uses its prompt-based `/completion` API.
    #[new]
    #[pyo3(signature = (engine_key="ollama", host=None))]
    fn new(engine_key: &str, host: Option<&str>) -> PyResult<Self> {
        Ok(Self {
            inner: build_engine(engine_key, host)?,
        })
    }

    fn engine_id(&self) -> &str {
        self.inner.engine_id()
    }

    fn variant_key(&self) -> &str {
        self.inner.variant_key()
    }

    fn health(&self, py: Python<'_>) -> bool {
        py.detach(|| self.inner.health())
    }

    fn list_models(&self, py: Python<'_>) -> PyResult<Vec<String>> {
        py.detach(|| self.inner.list_models())
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))
    }

    #[pyo3(signature = (messages, model, temperature=0.7, max_tokens=1024))]
    fn generate(
        &self,
        py: Python<'_>,
        messages: Vec<PyMessage>,
        model: &str,
        temperature: f64,
        max_tokens: i64,
    ) -> PyResult<String> {
        let core_msgs: Vec<alp_core::Message> = messages.iter().map(|m| m.to_core()).collect();
        let result = py
            .detach(|| {
                self.inner
                    .generate(&core_msgs, model, temperature, max_tokens, None)
            })
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))?;
        Ok(serde_json::to_string(&result).unwrap_or_default())
    }

    fn __repr__(&self) -> String {
        format!("Engine({})", self.inner.variant_key())
    }
}

/// Build an engine by key. `host` defaults to the engine's usual local
/// address, the same one `ALPConfig::default()` uses.
pub(crate) fn build_engine(engine_key: &str, host: Option<&str>) -> PyResult<alp_engine::Engine> {
    let engine =
        match engine_key {
            "ollama" => alp_engine::Engine::Ollama(alp_engine::OllamaEngine::new(
                host.unwrap_or("http://localhost:11434"),
                120.0,
            )),
            "vllm" => alp_engine::Engine::VLLM(alp_engine::VLLMEngine::from_host(
                host.unwrap_or("http://localhost:8000"),
            )),
            "sglang" => alp_engine::Engine::SGLang(alp_engine::SGLangEngine::from_host(
                host.unwrap_or("http://localhost:30000"),
            )),
            "llamacpp" => alp_engine::Engine::LlamaCpp(alp_engine::OpenAICompatEngine::llamacpp(
                host.unwrap_or("http://localhost:8080"),
            )),
            "mlx" => alp_engine::Engine::Mlx(alp_engine::OpenAICompatEngine::mlx(
                host.unwrap_or("http://localhost:8080"),
            )),
            "lmstudio" => alp_engine::Engine::LmStudio(alp_engine::OpenAICompatEngine::lmstudio(
                host.unwrap_or("http://localhost:1234"),
            )),
            "exo" => alp_engine::Engine::Exo(alp_engine::OpenAICompatEngine::exo(
                host.unwrap_or("http://localhost:52415"),
            )),
            "nexa" => alp_engine::Engine::Nexa(alp_engine::OpenAICompatEngine::nexa(
                host.unwrap_or("http://localhost:18181"),
            )),
            "uzu" => alp_engine::Engine::Uzu(alp_engine::OpenAICompatEngine::uzu(
                host.unwrap_or("http://localhost:8080"),
            )),
            "apple_fm" => alp_engine::Engine::AppleFm(alp_engine::OpenAICompatEngine::apple_fm(
                host.unwrap_or("http://localhost:8079"),
            )),
            "llamacpp_native" => alp_engine::Engine::LlamaCppNative(
                alp_engine::LlamaCppEngine::new(host.unwrap_or("http://localhost"), 8080, 120.0),
            ),
            other => {
                return Err(PyErr::new::<pyo3::exceptions::PyValueError, _>(format!(
                    "Unknown engine: {other}"
                )));
            }
        };
    Ok(engine)
}
