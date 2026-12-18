//! PyO3 bindings for agent types.
//!
//! Uses `AgentEnum` for static dispatch instead of `Box<dyn ALPAgent>`.

use crate::RUNTIME;
use crate::core::PyAgentResult;
use alp_agents::ALPAgent;
use alp_engine::Engine;
use alp_engine::rig_adapter::{EngineModel, engine_model};
use pyo3::prelude::*;
use std::sync::Arc;

enum AgentEnum {
    Simple(alp_agents::SimpleAgent),
    Orchestrator(alp_agents::OrchestratorAgent),
    NativeReAct(alp_agents::NativeReActAgent),
}

impl AgentEnum {
    fn agent_id(&self) -> &str {
        match self {
            AgentEnum::Simple(a) => a.agent_id(),
            AgentEnum::Orchestrator(a) => a.agent_id(),
            AgentEnum::NativeReAct(a) => a.agent_id(),
        }
    }

    fn accepts_tools(&self) -> bool {
        match self {
            AgentEnum::Simple(a) => a.accepts_tools(),
            AgentEnum::Orchestrator(a) => a.accepts_tools(),
            AgentEnum::NativeReAct(a) => a.accepts_tools(),
        }
    }

    async fn run(
        &self,
        input: &str,
        context: Option<&alp_core::AgentContext>,
    ) -> Result<alp_core::AgentResult, alp_core::ALPError> {
        match self {
            AgentEnum::Simple(a) => a.run(input, context).await,
            AgentEnum::Orchestrator(a) => a.run(input, context).await,
            AgentEnum::NativeReAct(a) => a.run(input, context).await,
        }
    }
}

fn make_model(engine_key: &str, host: Option<&str>, model: &str) -> PyResult<EngineModel<Engine>> {
    let mut config = alp_core::ALPConfig::default();
    if let Some(host) = host {
        match engine_key {
            "ollama" => config.engine.ollama.host = host.to_string(),
            "vllm" => config.engine.vllm.host = host.to_string(),
            "sglang" => config.engine.sglang.host = host.to_string(),
            "llamacpp" => config.engine.llamacpp.host = host.to_string(),
            "mlx" => config.engine.mlx.host = host.to_string(),
            "lmstudio" => config.engine.lmstudio.host = host.to_string(),
            "exo" => config.engine.exo.host = host.to_string(),
            "nexa" => config.engine.nexa.host = host.to_string(),
            "uzu" => config.engine.uzu.host = host.to_string(),
            "apple_fm" => config.engine.apple_fm.host = host.to_string(),
            _ => {}
        }
    }
    let engine = alp_engine::get_engine_static(&config, Some(engine_key))
        .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))?;
    Ok(engine_model(Arc::new(engine), model))
}

#[pyclass(name = "SimpleAgent")]
pub struct PySimpleAgent {
    inner: AgentEnum,
}

#[pymethods]
impl PySimpleAgent {
    #[new]
    #[pyo3(signature = (engine_key="ollama", host=None, model="qwen3.5:9b", system_prompt="You are a helpful assistant.", temperature=0.7))]
    fn new(
        engine_key: &str,
        host: Option<&str>,
        model: &str,
        system_prompt: &str,
        temperature: f64,
    ) -> PyResult<Self> {
        let _guard = crate::RUNTIME.enter();
        let model = make_model(engine_key, host, model)?;
        let agent = alp_agents::SimpleAgent::new(model, system_prompt, temperature);
        Ok(Self {
            inner: AgentEnum::Simple(agent),
        })
    }

    fn agent_id(&self) -> &str {
        self.inner.agent_id()
    }

    fn accepts_tools(&self) -> bool {
        self.inner.accepts_tools()
    }

    fn run(&self, py: Python<'_>, input: &str) -> PyResult<PyAgentResult> {
        let result = py
            .detach(|| RUNTIME.block_on(self.inner.run(input, None)))
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))?;
        Ok(PyAgentResult {
            content: result.content,
            turns: result.turns,
        })
    }
}

#[pyclass(name = "OrchestratorAgent")]
pub struct PyOrchestratorAgent {
    inner: AgentEnum,
}

#[pymethods]
impl PyOrchestratorAgent {
    #[new]
    #[pyo3(signature = (engine_key="ollama", host=None, model="qwen3.5:9b", system_prompt="You are a helpful orchestrator agent.", max_turns=10, temperature=0.7))]
    fn new(
        engine_key: &str,
        host: Option<&str>,
        model: &str,
        system_prompt: &str,
        max_turns: usize,
        temperature: f64,
    ) -> PyResult<Self> {
        let _guard = crate::RUNTIME.enter();
        let model = make_model(engine_key, host, model)?;
        let executor = Arc::new(alp_tools::ToolExecutor::new(None, None));
        let agent = alp_agents::OrchestratorAgent::new(
            model,
            system_prompt,
            executor,
            max_turns,
            temperature,
        );
        Ok(Self {
            inner: AgentEnum::Orchestrator(agent),
        })
    }

    fn agent_id(&self) -> &str {
        self.inner.agent_id()
    }

    fn accepts_tools(&self) -> bool {
        self.inner.accepts_tools()
    }

    fn run(&self, py: Python<'_>, input: &str) -> PyResult<PyAgentResult> {
        let result = py
            .detach(|| RUNTIME.block_on(self.inner.run(input, None)))
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))?;
        Ok(PyAgentResult {
            content: result.content,
            turns: result.turns,
        })
    }
}

#[pyclass(name = "NativeReActAgent")]
pub struct PyNativeReActAgent {
    inner: AgentEnum,
}

#[pymethods]
impl PyNativeReActAgent {
    #[new]
    #[pyo3(signature = (engine_key="ollama", host=None, model="qwen3.5:9b", max_turns=10, temperature=0.7))]
    fn new(
        engine_key: &str,
        host: Option<&str>,
        model: &str,
        max_turns: usize,
        temperature: f64,
    ) -> PyResult<Self> {
        let _guard = crate::RUNTIME.enter();
        let model = make_model(engine_key, host, model)?;
        let executor = Arc::new(alp_tools::ToolExecutor::new(None, None));
        let agent = alp_agents::NativeReActAgent::new(model, executor, max_turns, temperature);
        Ok(Self {
            inner: AgentEnum::NativeReAct(agent),
        })
    }

    fn agent_id(&self) -> &str {
        self.inner.agent_id()
    }

    fn accepts_tools(&self) -> bool {
        self.inner.accepts_tools()
    }

    fn run(&self, py: Python<'_>, input: &str) -> PyResult<PyAgentResult> {
        let result = py
            .detach(|| RUNTIME.block_on(self.inner.run(input, None)))
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))?;
        Ok(PyAgentResult {
            content: result.content,
            turns: result.turns,
        })
    }
}

/// Python wrapper for NativeOpenHandsAgent.
#[pyclass(name = "NativeOpenHandsAgent")]
pub struct PyNativeOpenHandsAgent {
    inner: Box<dyn ALPAgent>,
}

#[pymethods]
impl PyNativeOpenHandsAgent {
    #[new]
    #[pyo3(signature = (engine_key="ollama", host=None, model="qwen3.5:9b", max_turns=10, temperature=0.7))]
    fn new(
        engine_key: &str,
        host: Option<&str>,
        model: &str,
        max_turns: usize,
        temperature: f64,
    ) -> PyResult<Self> {
        let _guard = crate::RUNTIME.enter();
        let model = make_model(engine_key, host, model)?;
        let executor = Arc::new(alp_tools::ToolExecutor::new(None, None));
        let agent = alp_agents::NativeOpenHandsAgent::new(model, executor, max_turns, temperature);
        Ok(Self {
            inner: Box::new(agent),
        })
    }

    fn agent_id(&self) -> &str {
        self.inner.agent_id()
    }

    fn accepts_tools(&self) -> bool {
        self.inner.accepts_tools()
    }

    fn run(&self, py: Python<'_>, input: &str) -> PyResult<PyAgentResult> {
        let result = py
            .detach(|| RUNTIME.block_on(self.inner.run(input, None)))
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))?;
        Ok(PyAgentResult {
            content: result.content,
            turns: result.turns,
        })
    }
}

/// Python wrapper for MonitorOperativeAgent.
#[pyclass(name = "MonitorOperativeAgent")]
pub struct PyMonitorOperativeAgent {
    inner: Box<dyn ALPAgent>,
}

#[pymethods]
impl PyMonitorOperativeAgent {
    /// Create a MonitorOperativeAgent.
    ///
    /// Strategy parameters are strings:
    /// - `memory_extraction`: "causality_graph" | "scratchpad" | "structured_json" | "none"
    /// - `observation_compression`: "summarize" | "truncate" | "none"
    /// - `retrieval_strategy`: "hybrid_with_self_eval" | "keyword" | "semantic" | "none"
    /// - `task_decomposition`: "phased" | "monolithic" | "hierarchical"
    #[new]
    #[pyo3(signature = (
        engine_key="ollama",
        host=None,
        model="qwen3.5:9b",
        max_turns=10,
        temperature=0.7,
        memory_extraction="causality_graph",
        observation_compression="summarize",
        retrieval_strategy="hybrid_with_self_eval",
        task_decomposition="phased",
        compression_threshold=2000,
        truncation_limit=2000
    ))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        engine_key: &str,
        host: Option<&str>,
        model: &str,
        max_turns: usize,
        temperature: f64,
        memory_extraction: &str,
        observation_compression: &str,
        retrieval_strategy: &str,
        task_decomposition: &str,
        compression_threshold: usize,
        truncation_limit: usize,
    ) -> PyResult<Self> {
        let _guard = crate::RUNTIME.enter();
        let model = make_model(engine_key, host, model)?;
        let executor = Arc::new(alp_tools::ToolExecutor::new(None, None));

        let mem_ext = match memory_extraction {
            "scratchpad" => alp_agents::MemoryExtraction::Scratchpad,
            "structured_json" => alp_agents::MemoryExtraction::StructuredJson,
            "none" => alp_agents::MemoryExtraction::None,
            _ => alp_agents::MemoryExtraction::CausalityGraph,
        };
        let obs_comp = match observation_compression {
            "truncate" => alp_agents::ObservationCompression::Truncate,
            "none" => alp_agents::ObservationCompression::None,
            _ => alp_agents::ObservationCompression::Summarize,
        };
        let ret_strat = match retrieval_strategy {
            "keyword" => alp_agents::RetrievalStrategy::Keyword,
            "semantic" => alp_agents::RetrievalStrategy::Semantic,
            "none" => alp_agents::RetrievalStrategy::None,
            _ => alp_agents::RetrievalStrategy::HybridWithSelfEval,
        };
        let task_dec = match task_decomposition {
            "monolithic" => alp_agents::TaskDecomposition::Monolithic,
            "hierarchical" => alp_agents::TaskDecomposition::Hierarchical,
            _ => alp_agents::TaskDecomposition::Phased,
        };

        let monitor_config = alp_agents::MonitorConfig {
            memory_extraction: mem_ext,
            observation_compression: obs_comp,
            retrieval_strategy: ret_strat,
            task_decomposition: task_dec,
            compression_threshold,
            truncation_limit,
        };

        let agent = alp_agents::MonitorOperativeAgent::new(
            model,
            executor,
            max_turns,
            temperature,
            monitor_config,
        );
        Ok(Self {
            inner: Box::new(agent),
        })
    }

    fn agent_id(&self) -> &str {
        self.inner.agent_id()
    }

    fn accepts_tools(&self) -> bool {
        self.inner.accepts_tools()
    }

    fn run(&self, py: Python<'_>, input: &str) -> PyResult<PyAgentResult> {
        let result = py
            .detach(|| RUNTIME.block_on(self.inner.run(input, None)))
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))?;
        Ok(PyAgentResult {
            content: result.content,
            turns: result.turns,
        })
    }
}

/// Python wrapper for LoopGuard.
#[pyclass(name = "LoopGuard")]
pub struct PyLoopGuard {
    inner: alp_agents::LoopGuard,
}

#[pymethods]
impl PyLoopGuard {
    #[new]
    #[pyo3(signature = (
        max_identical=alp_agents::loop_guard::DEFAULT_MAX_IDENTICAL,
        max_ping_pong=alp_agents::loop_guard::DEFAULT_MAX_PING_PONG,
        poll_budget=alp_agents::loop_guard::DEFAULT_POLL_BUDGET,
    ))]
    fn new(max_identical: usize, max_ping_pong: usize, poll_budget: usize) -> Self {
        Self {
            inner: alp_agents::LoopGuard::new(max_identical, max_ping_pong, poll_budget),
        }
    }

    fn check(&mut self, tool_name: &str, arguments: &str) -> Option<String> {
        self.inner.check(tool_name, arguments)
    }

    fn reset(&mut self) {
        self.inner.reset()
    }
}
