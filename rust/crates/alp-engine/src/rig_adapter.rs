//! Rig model adapter: any [`InferenceEngine`] as a rig completion model.
//!
//! rig calls a model through a [`Model`]: a [`Wire`] that encodes the request
//! and decodes the reply, bound to a [`Transport`] that delivers it.
//! [`EngineWire`] turns a rig [`CompletionRequest`] into the messages and
//! sampling parameters `InferenceEngine::generate` takes, and
//! [`EngineTransport`] runs that blocking call on Tokio's blocking pool.
//!
//! An engine answers in one piece, so every reply is a single frame, the
//! engine's [`GenerateResult`]. A unary call and a stream decode it the same
//! way; a stream yields the whole answer as one event once generation ends.

use crate::traits::InferenceEngine;
use alp_core::{GenerateResult, Message};
use rig_core::Model;
use rig_core::completion::message::{Api, AssistantContent, UserContent};
use rig_core::completion::options::{Mapping, OptionFields, OptionMap};
use rig_core::completion::{
    Accepts, AssistantMessage, CompletionRequest, FinishReason, ReplayTarget, ToolDefinition, Usage,
};
use rig_core::driver::{Exchange, Opened, Opening, Transport};
use rig_core::error::{EncodeError, ProviderError};
use rig_core::operation::{Block, Completion, Finish};
use rig_core::wire::document::{Reassemble, Serves};
use rig_core::wire::{Decoder, Descriptor, Flow, Mode, Out, Wire, WireEvent};
use serde_json::Value;
use std::sync::Arc;

/// The provider name rig records for engine replies. It names no vendor in
/// rig's model catalog, so no catalog rule or price applies to them.
pub const ENGINE_PROVIDER: &str = "alp";

/// The wire format rig records for engine replies.
pub const ENGINE_API: Api = Api::from_static("alp.engine");

/// Sampling temperature when the request sets none.
const DEFAULT_TEMPERATURE: f64 = 0.7;

/// Output-token cap when the request sets none.
const DEFAULT_MAX_TOKENS: i64 = 2048;

/// Why the wire refuses every generation option.
const OPTION_REFUSAL: &str = "InferenceEngine::generate takes only temperature and max_tokens";

/// A rig completion model backed by the engine `E`.
pub type EngineModel<E> = Model<EngineWire, EngineTransport<E>>;

/// An engine as a rig completion model addressing `model`.
///
/// The model has no stream idle timeout: an engine sends its reply whole, so
/// a stream gets no frame until generation ends, however long that takes.
pub fn engine_model<E: InferenceEngine + 'static>(
    engine: Arc<E>,
    model: impl Into<String>,
) -> EngineModel<E> {
    Model::new(EngineWire::new(model), EngineTransport::new(engine)).with_idle_timeout(None)
}

/// The arguments of one `InferenceEngine::generate` call: what
/// [`EngineWire`] encodes a request into.
#[derive(Debug, Clone)]
pub struct EngineRequest {
    pub messages: Vec<Message>,
    pub model: String,
    pub temperature: f64,
    pub max_tokens: i64,
    pub extra: Option<Value>,
}

/// The completion wire of an engine model: plain data naming the model id.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EngineWire {
    model: String,
}

impl EngineWire {
    pub fn new(model: impl Into<String>) -> Self {
        Self {
            model: model.into(),
        }
    }
}

impl ReplayTarget for EngineWire {
    fn api(&self) -> Api {
        ENGINE_API
    }

    fn provider(&self) -> &str {
        ENGINE_PROVIDER
    }

    fn model(&self) -> &str {
        &self.model
    }

    /// Text only. The encoder sends no media, and the decoder reads no tool
    /// calls, so tool calls and results in the history are replayed as text.
    fn accepts(&self, _model: &str) -> Accepts {
        Accepts {
            tools: false,
            ..Accepts::TEXT
        }
    }

    fn map_options(&self, _request: &CompletionRequest, fields: OptionFields<'_>) -> OptionMap {
        let OptionFields {
            reasoning,
            cache,
            service_tier,
            verbosity,
            parallel_tool_calls,
            top_p,
            seed,
            stop,
            cache_key,
        } = fields;
        OptionMap {
            reasoning: Mapping::of(reasoning, refuse),
            cache: Mapping::of(cache, refuse),
            service_tier: Mapping::of(service_tier, refuse),
            verbosity: Mapping::of(verbosity, refuse),
            parallel_tool_calls: Mapping::of(parallel_tool_calls, refuse),
            top_p: Mapping::of(top_p, refuse),
            seed: Mapping::of(seed, refuse),
            stop: Mapping::of_stop(stop, |_| Mapping::unsupported(OPTION_REFUSAL)),
            cache_key: Mapping::unrouted(cache_key),
        }
    }

    /// Engines are not held to a finish vocabulary: a reply without a
    /// reason is a normal stop.
    fn states_finish_reason(&self) -> bool {
        false
    }

    /// Engines run locally or on the user's own servers: no API prices.
    fn catalog_priced(&self) -> bool {
        false
    }
}

fn refuse<T>(_option: T) -> Mapping {
    Mapping::unsupported(OPTION_REFUSAL)
}

impl Wire for EngineWire {
    type Op = Completion;
    type Payload = EngineRequest;
    type Frame = GenerateResult;
    type Event = GenerateResult;
    type Decoder<'id> = EngineDecoder;
    type Reassembler = EngineDocument;

    fn describe(&self) -> Descriptor<'_> {
        Descriptor::new(ENGINE_PROVIDER)
            .model(self.model.as_str())
            .replay(self)
    }

    /// The request after rig prepared it: the preamble is the leading system
    /// message, documents are part of the history, and `model` is resolved.
    fn encode(
        &self,
        request: CompletionRequest,
        _mode: Mode,
    ) -> Result<EngineRequest, EncodeError> {
        let max_tokens = match request.max_tokens {
            Some(max_tokens) => i64::try_from(max_tokens).map_err(|_| {
                EncodeError::request(format!("max_tokens {max_tokens} exceeds the engine limit"))
            })?,
            None => DEFAULT_MAX_TOKENS,
        };
        Ok(EngineRequest {
            messages: alp_messages(&request),
            model: request.model.unwrap_or_else(|| self.model.clone()),
            temperature: request.temperature.unwrap_or(DEFAULT_TEMPERATURE),
            max_tokens,
            extra: tools_to_extra(&request.tools),
        })
    }

    fn decoder<'id>(&self) -> Self::Decoder<'id> {
        EngineDecoder
    }
}

/// The request's history as alp messages: the text of each message.
fn alp_messages(request: &CompletionRequest) -> Vec<Message> {
    request
        .chat_history
        .iter()
        .map(|message| match message.as_ref() {
            rig_core::completion::Message::System { content } => Message::system(content),
            rig_core::completion::Message::User { content } => Message::user(
                content
                    .iter()
                    .filter_map(UserContent::as_text)
                    .collect::<Vec<_>>()
                    .join("\n"),
            ),
            rig_core::completion::Message::Assistant(AssistantMessage { content, .. }) => {
                Message::assistant(
                    content
                        .iter()
                        .filter_map(AssistantContent::as_text)
                        .collect::<Vec<_>>()
                        .join("\n"),
                )
            }
        })
        .collect()
}

/// The request's tools in OpenAI function format, as the engine's `extra`.
fn tools_to_extra(tools: &[Arc<ToolDefinition>]) -> Option<Value> {
    if tools.is_empty() {
        return None;
    }
    let tool_specs: Vec<Value> = tools
        .iter()
        .map(|t| {
            serde_json::json!({
                "type": "function",
                "function": {
                    "name": t.name.as_str(),
                    "description": t.description,
                    "parameters": t.parameters,
                }
            })
        })
        .collect();
    Some(serde_json::json!({ "tools": tool_specs }))
}

/// Writes an engine reply: its text as one block, then its end.
#[derive(Debug, Default)]
pub struct EngineDecoder;

impl<'id> Decoder<'id, Completion, GenerateResult> for EngineDecoder {
    type Event = GenerateResult;

    fn classify(&self, frame: GenerateResult) -> WireEvent<GenerateResult> {
        WireEvent::Known(frame)
    }

    fn decode(
        &mut self,
        result: GenerateResult,
        mut out: Out<'id, Completion>,
    ) -> Result<Flow, ProviderError> {
        let index = out.fresh_index();
        out.whole(index, Block::Text, Value::Null, &result.content)?;
        Ok(out.end(Finish {
            usage: usage(&result),
            reason: finish_reason(&result.finish_reason),
            response_id: None,
            model: Some(result.model).filter(|model| !model.is_empty()),
            error: None,
        }))
    }
}

fn usage(result: &GenerateResult) -> Usage {
    let count = |tokens: i64| u64::try_from(tokens).ok();
    Usage::new()
        .input_tokens(count(result.usage.prompt_tokens))
        .output_tokens(count(result.usage.completion_tokens))
        .total_tokens(count(result.usage.total_tokens))
}

/// The engine's OpenAI-style finish reason. An empty reason is none.
fn finish_reason(reason: &str) -> Option<FinishReason> {
    match reason {
        "" => None,
        "stop" => Some(FinishReason::Stop),
        "length" => Some(FinishReason::Length),
        "tool_calls" => Some(FinishReason::ToolCalls),
        "content_filter" => Some(FinishReason::ContentFilter),
        other => Some(FinishReason::Other(other.to_owned())),
    }
}

/// The reassembler rig requires of a completion wire. [`EngineTransport`]
/// reports every reply whole, its serialized [`GenerateResult`] as the
/// response's `raw`, so there is never a document to rebuild from events.
#[derive(Debug, Default)]
pub struct EngineDocument;

impl Serves<Completion> for EngineDocument {}

impl Reassemble<GenerateResult> for EngineDocument {
    fn absorb(&mut self, _event: &GenerateResult) {}

    fn finish(self) -> Value {
        Value::Null
    }
}

/// Delivers an [`EngineWire`] request by calling `InferenceEngine::generate`
/// on Tokio's blocking pool. It needs a Tokio runtime when polled.
pub struct EngineTransport<E> {
    engine: Arc<E>,
}

impl<E> EngineTransport<E> {
    pub fn new(engine: Arc<E>) -> Self {
        Self { engine }
    }
}

impl<E> Clone for EngineTransport<E> {
    fn clone(&self) -> Self {
        Self {
            engine: Arc::clone(&self.engine),
        }
    }
}

impl<E: InferenceEngine + 'static> Transport<EngineWire> for EngineTransport<E> {
    fn send(&self, payload: EngineRequest, _exchange: Exchange) -> Opening<GenerateResult> {
        let engine = Arc::clone(&self.engine);
        Opening::new(async move {
            let result = tokio::task::spawn_blocking(move || {
                engine.generate(
                    &payload.messages,
                    &payload.model,
                    payload.temperature,
                    payload.max_tokens,
                    payload.extra.as_ref(),
                )
            })
            .await
            .map_err(|e| ProviderError::Provider(e.to_string()))?
            .map_err(|e| ProviderError::Provider(e.to_string()))?;
            let document = serde_json::to_value(&result)?;
            Ok(Opened::new(futures::stream::iter([Ok(result)])).with_document(document))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use alp_core::error::EngineError;
    use alp_core::{ALPError, Role};
    use rig_core::completion::{CheckError, GenerationOptions};
    use std::collections::{HashMap, VecDeque};
    use std::sync::Mutex;

    /// One recorded `generate` call.
    #[derive(Debug, Clone)]
    struct Call {
        messages: Vec<Message>,
        model: String,
        temperature: f64,
        max_tokens: i64,
        extra: Option<Value>,
    }

    /// An engine that answers from a script and records each call.
    #[derive(Default)]
    struct ScriptedEngine {
        replies: Mutex<VecDeque<Result<GenerateResult, ALPError>>>,
        calls: Mutex<Vec<Call>>,
    }

    impl ScriptedEngine {
        fn new(replies: impl IntoIterator<Item = Result<GenerateResult, ALPError>>) -> Arc<Self> {
            Arc::new(Self {
                replies: Mutex::new(replies.into_iter().collect()),
                calls: Mutex::new(Vec::new()),
            })
        }

        fn calls(&self) -> Vec<Call> {
            self.calls.lock().unwrap().clone()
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
            model: &str,
            temperature: f64,
            max_tokens: i64,
            extra: Option<&Value>,
        ) -> Result<GenerateResult, ALPError> {
            self.calls.lock().unwrap().push(Call {
                messages: messages.to_vec(),
                model: model.to_string(),
                temperature,
                max_tokens,
                extra: extra.cloned(),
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
        ) -> Result<crate::traits::TokenStream, ALPError> {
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

    fn reply(content: &str, finish_reason: &str) -> GenerateResult {
        GenerateResult {
            content: content.into(),
            usage: alp_core::Usage {
                prompt_tokens: 12,
                completion_tokens: 3,
                total_tokens: 15,
            },
            model: "scripted-model".into(),
            finish_reason: finish_reason.into(),
            tool_calls: None,
            ttft: 0.0,
            cost_usd: 0.0,
            metadata: HashMap::new(),
        }
    }

    fn encode(request: CompletionRequest) -> EngineRequest {
        EngineWire::new("wire-model")
            .encode(request, Mode::Unary)
            .unwrap()
    }

    #[test]
    fn test_encode_preamble_and_prompt() {
        let request = encode(CompletionRequest::new("Hello").preamble("You are helpful"));
        assert_eq!(request.messages.len(), 2);
        assert_eq!(request.messages[0].role, Role::System);
        assert_eq!(request.messages[0].content, "You are helpful");
        assert_eq!(request.messages[1].role, Role::User);
        assert_eq!(request.messages[1].content, "Hello");
        assert_eq!(request.model, "wire-model");
        assert_eq!(request.temperature, DEFAULT_TEMPERATURE);
        assert_eq!(request.max_tokens, DEFAULT_MAX_TOKENS);
        assert!(request.extra.is_none());
    }

    #[test]
    fn test_encode_history_and_sampling() {
        let request = CompletionRequest::new("And now?")
            .messages([
                rig_core::completion::Message::user("First"),
                rig_core::completion::Message::assistant("Answer"),
            ])
            .model("other-model")
            .temperature(0.2)
            .max_tokens(64);
        let request = encode(request);
        let roles: Vec<Role> = request.messages.iter().map(|m| m.role).collect();
        assert_eq!(roles, [Role::User, Role::Assistant, Role::User]);
        assert_eq!(request.messages[1].content, "Answer");
        assert_eq!(request.messages[2].content, "And now?");
        assert_eq!(request.model, "other-model");
        assert_eq!(request.temperature, 0.2);
        assert_eq!(request.max_tokens, 64);
    }

    #[test]
    fn test_encode_rejects_max_tokens_beyond_engine_limit() {
        let request = CompletionRequest::new("Hi").max_tokens(u64::MAX);
        assert!(EngineWire::new("m").encode(request, Mode::Unary).is_err());
    }

    #[test]
    fn test_tools_to_extra() {
        let tools = vec![Arc::new(ToolDefinition::new(
            rig_core::completion::message::ToolName::new("calculator").unwrap(),
            "Compute math",
            serde_json::json!({"type": "object"}),
        ))];
        let v = tools_to_extra(&tools).unwrap();
        assert_eq!(v["tools"][0]["type"], "function");
        assert_eq!(v["tools"][0]["function"]["name"], "calculator");
        assert_eq!(v["tools"][0]["function"]["description"], "Compute math");
    }

    #[test]
    fn test_tools_to_extra_empty() {
        assert!(tools_to_extra(&[]).is_none());
    }

    #[test]
    fn test_finish_reason_mapping() {
        assert_eq!(finish_reason("stop"), Some(FinishReason::Stop));
        assert_eq!(finish_reason("length"), Some(FinishReason::Length));
        assert_eq!(finish_reason("tool_calls"), Some(FinishReason::ToolCalls));
        assert_eq!(
            finish_reason("content_filter"),
            Some(FinishReason::ContentFilter)
        );
        assert_eq!(
            finish_reason("abort"),
            Some(FinishReason::Other("abort".into()))
        );
        assert_eq!(finish_reason(""), None);
    }

    #[test]
    fn test_generation_options_are_refused() {
        let model = engine_model(ScriptedEngine::new([]), "m");
        let request =
            CompletionRequest::new("Hi").options(GenerationOptions::new().seed(7).top_p(0.9));
        match model.check(&request) {
            Err(CheckError::Unsupported(refusals)) => assert_eq!(refusals.len(), 2),
            other => panic!("expected both options refused, got {other:?}"),
        }
        assert!(
            model
                .check(&CompletionRequest::new("Hi").temperature(0.1))
                .is_ok()
        );
    }

    #[tokio::test]
    async fn test_call_returns_engine_reply() {
        let engine = ScriptedEngine::new([Ok(reply("Paris", "stop"))]);
        let model = engine_model(Arc::clone(&engine), "scripted-model");

        let response = model
            .call(CompletionRequest::new("Capital of France?").preamble("Be brief."))
            .await
            .unwrap();

        assert_eq!(response.text(), "Paris");
        assert_eq!(response.finish_reason(), Some(FinishReason::Stop));
        assert_eq!(response.usage.input_tokens, Some(12));
        assert_eq!(response.usage.output_tokens, Some(3));
        assert_eq!(response.usage.total_tokens, Some(15));
        assert_eq!(response.provider(), ENGINE_PROVIDER);
        assert_eq!(response.model(), Some("scripted-model"));
        assert_eq!(response.raw["content"], "Paris");
        assert_eq!(response.raw["finish_reason"], "stop");

        let calls = engine.calls();
        assert_eq!(calls.len(), 1);
        assert_eq!(calls[0].model, "scripted-model");
        assert_eq!(calls[0].messages[0].role, Role::System);
        assert_eq!(calls[0].messages[1].content, "Capital of France?");
        assert_eq!(calls[0].temperature, DEFAULT_TEMPERATURE);
        assert_eq!(calls[0].max_tokens, DEFAULT_MAX_TOKENS);
        assert!(calls[0].extra.is_none());
    }

    #[tokio::test]
    async fn test_call_forwards_tools_as_extra() {
        let engine = ScriptedEngine::new([Ok(reply("ok", "stop"))]);
        let model = engine_model(Arc::clone(&engine), "m");
        let tool = ToolDefinition::new(
            rig_core::completion::message::ToolName::new("think").unwrap(),
            "Record a thought",
            serde_json::json!({"type": "object"}),
        );
        model
            .call(CompletionRequest::new("Hi").tool(tool))
            .await
            .unwrap();
        let extra = engine.calls()[0].extra.clone().unwrap();
        assert_eq!(extra["tools"][0]["function"]["name"], "think");
    }

    #[tokio::test]
    async fn test_engine_error_is_provider_error() {
        let engine = ScriptedEngine::new([Err(ALPError::Engine(EngineError::Connection(
            "refused".into(),
        )))]);
        let error = engine_model(engine, "m")
            .call(CompletionRequest::new("Hi"))
            .await
            .unwrap_err();
        assert!(
            matches!(error, ProviderError::Provider(ref message) if message.contains("refused"))
        );
    }

    #[tokio::test]
    async fn test_stream_yields_whole_reply() {
        let engine = ScriptedEngine::new([Ok(reply("streamed", "length"))]);
        let response = engine_model(engine, "m")
            .stream(CompletionRequest::new("Hi"))
            .unwrap()
            .finish()
            .await
            .unwrap();
        assert_eq!(response.text(), "streamed");
        assert_eq!(response.finish_reason(), Some(FinishReason::Length));
    }
}
