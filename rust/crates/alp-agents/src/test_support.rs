//! Test support: a scripted inference engine behind the real rig adapter, so
//! agent tests run the same path as `alp_rust` without a model server.

use alp_core::error::EngineError;
use alp_core::{ALPError, GenerateResult, Message, Usage};
use alp_engine::InferenceEngine;
use alp_engine::rig_adapter::engine_model;
use alp_engine::traits::TokenStream;
use alp_tools::builtin::{BuiltinTool, CalculatorTool};
use alp_tools::executor::ToolExecutor;
use rig_core::DynModel;
use rig_core::operation::Completion;
use serde_json::Value;
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};

/// One recorded `generate` call.
#[derive(Debug, Clone)]
pub(crate) struct Call {
    pub messages: Vec<Message>,
    pub temperature: f64,
}

/// An engine that answers from a script and records each call.
pub(crate) struct ScriptedEngine {
    replies: Mutex<VecDeque<Result<GenerateResult, ALPError>>>,
    calls: Mutex<Vec<Call>>,
}

impl ScriptedEngine {
    /// An engine answering each call with the next of `replies`.
    pub fn replying<'a>(replies: impl IntoIterator<Item = &'a str>) -> Arc<Self> {
        Self::scripted(replies.into_iter().map(|content| Ok(reply(content))))
    }

    /// An engine whose only call fails.
    pub fn failing(message: &str) -> Arc<Self> {
        Self::scripted([Err(ALPError::Engine(EngineError::Generation(
            message.to_string(),
        )))])
    }

    fn scripted(replies: impl IntoIterator<Item = Result<GenerateResult, ALPError>>) -> Arc<Self> {
        Arc::new(Self {
            replies: Mutex::new(replies.into_iter().collect()),
            calls: Mutex::new(Vec::new()),
        })
    }

    /// The engine as the rig model an agent is built on.
    pub fn model(self: &Arc<Self>) -> DynModel<Completion> {
        engine_model(Arc::clone(self), "scripted-model").erase()
    }

    pub fn calls(&self) -> Vec<Call> {
        self.calls.lock().unwrap().clone()
    }
}

fn reply(content: &str) -> GenerateResult {
    GenerateResult {
        content: content.to_string(),
        usage: Usage::default(),
        model: "scripted-model".into(),
        finish_reason: "stop".into(),
        tool_calls: None,
        ttft: 0.0,
        cost_usd: 0.0,
        metadata: HashMap::new(),
    }
}

#[async_trait::async_trait]
impl InferenceEngine for ScriptedEngine {
    fn engine_id(&self) -> &str {
        "scripted"
    }

    fn generate(
        &self,
        messages: &[Message],
        _model: &str,
        temperature: f64,
        _max_tokens: i64,
        _extra: Option<&Value>,
    ) -> Result<GenerateResult, ALPError> {
        self.calls.lock().unwrap().push(Call {
            messages: messages.to_vec(),
            temperature,
        });
        self.replies
            .lock()
            .unwrap()
            .pop_front()
            .expect("the script has a reply for every call")
    }

    async fn stream(
        &self,
        _messages: &[Message],
        _model: &str,
        _temperature: f64,
        _max_tokens: i64,
        _extra: Option<&Value>,
    ) -> Result<TokenStream, ALPError> {
        Err(ALPError::Engine(EngineError::Streaming(
            "the scripted engine does not stream".into(),
        )))
    }

    fn list_models(&self) -> Result<Vec<String>, ALPError> {
        Ok(vec!["scripted-model".into()])
    }

    fn health(&self) -> bool {
        true
    }
}

/// A tool executor holding only the calculator.
pub(crate) fn calculator_executor() -> Arc<ToolExecutor> {
    let mut executor = ToolExecutor::new(None, None);
    executor.register(BuiltinTool::Calculator(CalculatorTool));
    Arc::new(executor)
}

/// The role and content of each message, for compact assertions.
pub(crate) fn transcript(messages: &[Message]) -> Vec<(String, String)> {
    messages
        .iter()
        .map(|m| (m.role.to_string(), m.content.clone()))
        .collect()
}
