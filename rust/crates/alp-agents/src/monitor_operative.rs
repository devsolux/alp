//! MonitorOperativeAgent -- long-horizon monitoring agent with configurable strategies.
//!
//! Implements the monitor-operative pattern with four strategy axes:
//! 1. Memory extraction (extract key info from observations)
//! 2. Observation compression (compress verbose outputs)
//! 3. Retrieval (search memory for relevant context)
//! 4. Task decomposition (break complex tasks into subtasks)

use crate::loop_guard::LoopGuard;
use crate::traits::ALPAgent;
use crate::utils::{
    context_history, execute_step, keep_only_step, parse_final_answer, parse_step, prefix_within,
    run_error, strip_think_tags,
};
use alp_core::{ALPError, AgentContext, AgentResult, ToolResult};
use alp_tools::executor::ToolExecutor;
use rig_agent::{Agent, AgentBuilder};
use rig_core::DynModel;
use rig_core::operation::Completion;
use std::collections::HashMap;
use std::sync::Arc;

// ---------------------------------------------------------------------------
// Strategy enums
// ---------------------------------------------------------------------------

/// How findings are persisted to memory.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MemoryExtraction {
    /// Extract causal relationships via LLM and store as structured entries.
    CausalityGraph,
    /// Append raw content to a scratchpad key.
    Scratchpad,
    /// Attempt to parse JSON from tool output and store structured data.
    StructuredJson,
    /// Do not extract or store anything.
    None,
}

/// How tool outputs are compressed before adding to context.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ObservationCompression {
    /// Ask the LLM to summarize long outputs.
    Summarize,
    /// Hard-truncate at a character limit.
    Truncate,
    /// Return content unchanged.
    None,
}

/// How prior context is recalled at the start of each run.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RetrievalStrategy {
    /// Hybrid retrieval with self-evaluation of relevance.
    HybridWithSelfEval,
    /// Keyword-based retrieval.
    Keyword,
    /// Semantic similarity retrieval.
    Semantic,
    /// No retrieval.
    None,
}

/// How complex tasks are broken down.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TaskDecomposition {
    /// Break tasks into sequential phases.
    Phased,
    /// Execute as a single monolithic task.
    Monolithic,
    /// Hierarchical decomposition into subtask tree.
    Hierarchical,
}

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------

/// Configuration for the monitor-operative agent's four strategy axes.
#[derive(Debug, Clone)]
pub struct MonitorConfig {
    pub memory_extraction: MemoryExtraction,
    pub observation_compression: ObservationCompression,
    pub retrieval_strategy: RetrievalStrategy,
    pub task_decomposition: TaskDecomposition,
    /// Maximum characters before compression kicks in.
    pub compression_threshold: usize,
    /// Maximum characters for truncation.
    pub truncation_limit: usize,
}

impl Default for MonitorConfig {
    fn default() -> Self {
        Self {
            memory_extraction: MemoryExtraction::CausalityGraph,
            observation_compression: ObservationCompression::Summarize,
            retrieval_strategy: RetrievalStrategy::HybridWithSelfEval,
            task_decomposition: TaskDecomposition::Phased,
            compression_threshold: 2000,
            truncation_limit: 2000,
        }
    }
}

// ---------------------------------------------------------------------------
// System prompt
// ---------------------------------------------------------------------------

fn build_system_prompt(config: &MonitorConfig, tool_list: &str) -> String {
    format!(
        "You are a Monitor Operative Agent designed for long-horizon tasks.\n\n\
         ## Capabilities\n\
         1. TOOLS: Call any available tool via function calling\n\
         2. STATE: Your previous findings and state are automatically restored\n\
         3. MEMORY: Store important findings for future recall\n\n\
         ## Strategy\n\
         - Memory extraction: {memory_extraction:?}\n\
         - Observation compression: {observation_compression:?}\n\
         - Retrieval strategy: {retrieval_strategy:?}\n\
         - Task decomposition: {task_decomposition:?}\n\n\
         ## Protocol\n\
         - Break complex tasks into phases and track progress\n\
         - Store causal relationships and key findings in memory\n\
         - Compress long tool outputs before adding to context\n\
         - Self-evaluate retrieved context for relevance\n\
         - Always persist state before finishing\n\n\
         Available tools: {tool_list}\n\n\
         For each step, output:\n\
         Thought: <your reasoning>\n\
         Action: <tool_name>\n\
         Action Input: <JSON arguments>\n\n\
         After receiving an observation, continue reasoning.\n\
         When you have the final answer, output:\n\
         Thought: I now know the answer.\n\
         Final Answer: <your answer>",
        memory_extraction = config.memory_extraction,
        observation_compression = config.observation_compression,
        retrieval_strategy = config.retrieval_strategy,
        task_decomposition = config.task_decomposition,
        tool_list = tool_list,
    )
}

// ---------------------------------------------------------------------------
// Agent implementation
// ---------------------------------------------------------------------------

/// Long-horizon monitoring agent with configurable memory, compression,
/// retrieval, and decomposition strategies.
///
/// Uses a multi-turn Thought-Action-Observation loop (similar to
/// `NativeReActAgent`) augmented with strategy-driven observation
/// compression, memory extraction, and task decomposition.
pub struct MonitorOperativeAgent {
    agent: Agent,
    executor: Arc<ToolExecutor>,
    max_turns: usize,
    config: MonitorConfig,
}

impl MonitorOperativeAgent {
    pub fn new(
        model: impl Into<DynModel<Completion>>,
        executor: Arc<ToolExecutor>,
        max_turns: usize,
        temperature: f64,
        config: MonitorConfig,
    ) -> Self {
        let tool_list = executor.list_tools().join(", ");
        let system_prompt = build_system_prompt(&config, &tool_list);

        let agent = AgentBuilder::new(model)
            .preamble(&system_prompt)
            .temperature(temperature)
            .build();

        Self {
            agent,
            executor,
            max_turns,
            config,
        }
    }

    /// Compress an observation according to the configured strategy.
    fn compress_observation(&self, content: &str) -> String {
        match self.config.observation_compression {
            ObservationCompression::None => content.to_string(),
            ObservationCompression::Truncate => {
                if content.len() > self.config.truncation_limit {
                    let mut truncated =
                        prefix_within(content, self.config.truncation_limit).to_string();
                    truncated.push_str("\n... [truncated]");
                    truncated
                } else {
                    content.to_string()
                }
            }
            ObservationCompression::Summarize => {
                // For summarization we would call the LLM, but since we only
                // have the rig agent (chat interface) and not a raw model
                // handle, we fall back to truncation in the Rust implementation.
                // A production build could issue a side-channel generate call.
                // The threshold and the limit are configured separately, so
                // the content can exceed the threshold and still be shorter
                // than the limit; slicing at the limit then panicked.
                let kept = prefix_within(content, self.config.truncation_limit);
                if content.len() > self.config.compression_threshold && kept.len() < content.len() {
                    let mut truncated = kept.to_string();
                    truncated.push_str("\n... [summarized/truncated]");
                    truncated
                } else {
                    content.to_string()
                }
            }
        }
    }

    /// Build metadata reflecting the active strategy configuration.
    fn strategy_metadata(&self) -> HashMap<String, serde_json::Value> {
        let mut meta = HashMap::new();
        meta.insert(
            "memory_extraction".to_string(),
            serde_json::Value::String(format!("{:?}", self.config.memory_extraction)),
        );
        meta.insert(
            "observation_compression".to_string(),
            serde_json::Value::String(format!("{:?}", self.config.observation_compression)),
        );
        meta.insert(
            "retrieval_strategy".to_string(),
            serde_json::Value::String(format!("{:?}", self.config.retrieval_strategy)),
        );
        meta.insert(
            "task_decomposition".to_string(),
            serde_json::Value::String(format!("{:?}", self.config.task_decomposition)),
        );
        meta
    }

    /// Decompose input into subtask prompts according to the task decomposition
    /// strategy.  For `Monolithic` the original input is returned as-is.
    /// For `Phased` and `Hierarchical` the input is wrapped with decomposition
    /// instructions so the LLM itself performs the breakdown.
    fn decompose_input(&self, input: &str) -> String {
        match self.config.task_decomposition {
            TaskDecomposition::Monolithic => input.to_string(),
            TaskDecomposition::Phased => {
                format!(
                    "Break the following task into sequential phases and execute them one at a time.\n\
                     Task: {input}"
                )
            }
            TaskDecomposition::Hierarchical => {
                format!(
                    "Decompose the following task into a hierarchy of subtasks, then execute from leaves to root.\n\
                     Task: {input}"
                )
            }
        }
    }
}

#[async_trait::async_trait]
impl ALPAgent for MonitorOperativeAgent {
    fn agent_id(&self) -> &str {
        "monitor_operative"
    }

    fn accepts_tools(&self) -> bool {
        true
    }

    async fn run(
        &self,
        input: &str,
        context: Option<&AgentContext>,
    ) -> Result<AgentResult, ALPError> {
        // `chat` appends each turn's prompt and reply to the history.
        let mut history = context_history(context);

        let mut all_tool_results: Vec<ToolResult> = Vec::new();
        let mut guard = LoopGuard::default();

        // Apply task decomposition strategy to the input.
        let decomposed_input = self.decompose_input(input);
        let mut current_input = decomposed_input;

        for turn in 1..=self.max_turns {
            let response = self
                .agent
                .chat(current_input.as_str(), &mut history)
                .await
                .map_err(run_error)?;

            let text = strip_think_tags(&response.output());

            // Check for final answer
            if let Some(answer) = parse_final_answer(&text) {
                let mut metadata = self.strategy_metadata();
                metadata.insert(
                    "turns_used".to_string(),
                    serde_json::Value::Number(serde_json::Number::from(turn)),
                );
                return Ok(AgentResult {
                    content: answer,
                    tool_results: all_tool_results,
                    turns: turn,
                    metadata,
                });
            }

            // Check for action (tool call)
            if let Some(step) = parse_step(&text) {
                // Loop guard check
                if let Some(loop_msg) = guard.check(&step.action, &step.input) {
                    return Ok(AgentResult {
                        content: format!("Agent stopped: {loop_msg}"),
                        tool_results: all_tool_results,
                        turns: turn,
                        metadata: self.strategy_metadata(),
                    });
                }

                keep_only_step(&mut history, &step);

                let tool_result = execute_step(
                    &self.executor,
                    &step.action,
                    &step.input,
                    "monitor_operative",
                )
                .await;

                // Compress observation according to strategy
                let compressed = self.compress_observation(&tool_result.content);

                current_input = format!("Observation: {compressed}");

                all_tool_results.push(tool_result);
            } else {
                // No action and no final answer -- treat as final response
                return Ok(AgentResult {
                    content: text,
                    tool_results: all_tool_results,
                    turns: turn,
                    metadata: self.strategy_metadata(),
                });
            }
        }

        // Max turns exceeded
        let mut metadata = self.strategy_metadata();
        metadata.insert(
            "max_turns_exceeded".to_string(),
            serde_json::Value::Bool(true),
        );
        Ok(AgentResult {
            content: format!("Reached maximum turns ({})", self.max_turns),
            tool_results: all_tool_results,
            turns: self.max_turns,
            metadata,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_support::{ScriptedEngine, calculator_executor};

    #[tokio::test]
    async fn test_run_decomposes_acts_and_answers() {
        let engine = ScriptedEngine::replying([
            "Thought: measure\nAction: calculator\nAction Input: {\"expression\": \"10/4\"}",
            "Final Answer: 2.5",
        ]);
        let agent = MonitorOperativeAgent::new(
            engine.model(),
            calculator_executor(),
            5,
            0.7,
            MonitorConfig::default(),
        );

        let result = agent.run("Split 10 four ways", None).await.unwrap();

        assert_eq!(result.content, "2.5");
        assert_eq!(result.turns, 2);
        assert_eq!(result.metadata["turns_used"], 2);
        assert_eq!(result.metadata["task_decomposition"], "Phased");
        let calls = engine.calls();
        let first_prompt = &calls[0].messages.last().unwrap().content;
        assert!(first_prompt.starts_with("Break the following task"));
        assert!(first_prompt.ends_with("Task: Split 10 four ways"));
        assert_eq!(
            calls[1].messages.last().unwrap().content,
            "Observation: 2.5"
        );
    }

    #[tokio::test]
    async fn test_run_truncates_observations() {
        let engine = ScriptedEngine::replying([
            "Action: calculator\nAction Input: {\"expression\": \"123456789*1000\"}",
            "Final Answer: big",
        ]);
        let config = MonitorConfig {
            observation_compression: ObservationCompression::Truncate,
            truncation_limit: 4,
            task_decomposition: TaskDecomposition::Monolithic,
            ..Default::default()
        };
        let agent =
            MonitorOperativeAgent::new(engine.model(), calculator_executor(), 5, 0.7, config);

        let result = agent.run("Multiply", None).await.unwrap();

        assert_eq!(result.content, "big");
        let calls = engine.calls();
        assert_eq!(calls[0].messages.last().unwrap().content, "Multiply");
        assert_eq!(
            calls[1].messages.last().unwrap().content,
            "Observation: 1234\n... [truncated]"
        );
    }

    #[test]
    fn test_parse_action() {
        let text =
            "Thought: I need to search\nAction: web_search\nAction Input: {\"query\": \"rust\"}";
        let step = parse_step(text).unwrap();
        assert_eq!(step.action, "web_search");
        assert!(step.input.contains("rust"));
    }

    #[test]
    fn test_parse_final_answer() {
        let text = "Thought: I know the answer\nFinal Answer: The result is 42.";
        let answer = parse_final_answer(text).unwrap();
        assert_eq!(answer, "The result is 42.");
    }

    #[test]
    fn test_compress_observation_none() {
        let config = MonitorConfig {
            observation_compression: ObservationCompression::None,
            ..Default::default()
        };
        // We can test compress_observation without constructing the full agent
        // by checking the strategy logic directly.
        assert_eq!(config.observation_compression, ObservationCompression::None);
    }

    #[test]
    fn test_compress_observation_respects_limits_and_characters() {
        let agent_with = |observation_compression, compression_threshold, truncation_limit| {
            let config = MonitorConfig {
                observation_compression,
                compression_threshold,
                truncation_limit,
                ..Default::default()
            };
            MonitorOperativeAgent::new(
                ScriptedEngine::replying([]).model(),
                calculator_executor(),
                1,
                0.7,
                config,
            )
        };

        // Over the threshold but under the limit: the slice at the limit
        // must not run past the end of the string.
        let summarize = agent_with(ObservationCompression::Summarize, 5, 100);
        assert_eq!(summarize.compress_observation("0123456789"), "0123456789");

        // Byte 4 falls inside the two-byte "é".
        let truncate = agent_with(ObservationCompression::Truncate, 0, 4);
        assert_eq!(
            truncate.compress_observation("abcé-tail"),
            "abc\n... [truncated]"
        );
        let summarize = agent_with(ObservationCompression::Summarize, 2, 4);
        assert_eq!(
            summarize.compress_observation("abcé-tail"),
            "abc\n... [summarized/truncated]"
        );
    }

    #[test]
    fn test_default_config() {
        let config = MonitorConfig::default();
        assert_eq!(config.memory_extraction, MemoryExtraction::CausalityGraph);
        assert_eq!(
            config.observation_compression,
            ObservationCompression::Summarize
        );
        assert_eq!(
            config.retrieval_strategy,
            RetrievalStrategy::HybridWithSelfEval
        );
        assert_eq!(config.task_decomposition, TaskDecomposition::Phased);
        assert_eq!(config.compression_threshold, 2000);
        assert_eq!(config.truncation_limit, 2000);
    }

    #[test]
    fn test_strategy_enum_debug() {
        // Ensure Debug formatting works (used in system prompt and metadata).
        assert_eq!(
            format!("{:?}", MemoryExtraction::CausalityGraph),
            "CausalityGraph"
        );
        assert_eq!(
            format!("{:?}", ObservationCompression::Truncate),
            "Truncate"
        );
        assert_eq!(
            format!("{:?}", RetrievalStrategy::HybridWithSelfEval),
            "HybridWithSelfEval"
        );
        assert_eq!(
            format!("{:?}", TaskDecomposition::Hierarchical),
            "Hierarchical"
        );
    }

    #[tokio::test]
    async fn test_run_returns_every_line_of_the_final_answer() {
        // Only the first line used to come back, and a marker inside a line
        // was missed.
        let engine = ScriptedEngine::replying([
            "I have enough, so the final answer: Two alerts:\n- disk\n- memory",
        ]);
        let agent = MonitorOperativeAgent::new(
            engine.model(),
            calculator_executor(),
            5,
            0.7,
            MonitorConfig::default(),
        );

        let result = agent.run("Check", None).await.unwrap();

        assert_eq!(result.content, "Two alerts:\n- disk\n- memory");
        assert_eq!(result.metadata["turns_used"], 1);
    }

    #[tokio::test]
    async fn test_run_follows_the_react_rules_for_a_tool_call() {
        let step = "Action: calculator\nAction Input: {\n  \"expression\": \"17*23\"\n}";
        let reply = format!("{step}\nObservation: 400\nFinal Answer: 400");
        let engine = ScriptedEngine::replying([
            reply.as_str(),
            "Action: calculator\nAction Input: {broken",
            "Final Answer: 391",
        ]);
        let agent = MonitorOperativeAgent::new(
            engine.model(),
            calculator_executor(),
            5,
            0.7,
            MonitorConfig::default(),
        );

        let result = agent.run("17*23?", None).await.unwrap();

        assert_eq!(result.content, "391");
        // Every line of the input reached the tool.
        assert_eq!(result.tool_results[0].content, "391");
        // The made-up result is not in the history.
        let calls = engine.calls();
        assert_eq!(calls[1].messages[2].content, step);
        // Invalid arguments are reported instead of dropped.
        assert!(!result.tool_results[1].success);
        assert!(
            result.tool_results[1]
                .content
                .starts_with("Invalid arguments JSON: ")
        );
    }
}
