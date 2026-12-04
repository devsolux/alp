//! NativeReActAgent — Thought-Action-Observation loop with regex parsing.
//!
//! Keeps custom ReAct loop (rig has no built-in ReAct).
//! Uses a rig agent's `chat()` for generation.

use crate::loop_guard::LoopGuard;
use crate::traits::ALPAgent;
use crate::utils::{context_history, execute_tool, run_error, strip_think_tags};
use alp_core::{ALPError, AgentContext, AgentResult};
use alp_tools::executor::ToolExecutor;
use regex::Regex;
use rig_agent::{Agent, AgentBuilder};
use rig_core::DynModel;
use rig_core::operation::Completion;
use std::collections::HashMap;
use std::sync::Arc;

/// ReAct agent with Thought-Action-Observation loop.
pub struct NativeReActAgent {
    agent: Agent,
    executor: Arc<ToolExecutor>,
    max_turns: usize,
}

impl NativeReActAgent {
    pub fn new(
        model: impl Into<DynModel<Completion>>,
        executor: Arc<ToolExecutor>,
        max_turns: usize,
        temperature: f64,
    ) -> Self {
        let system_prompt = format!(
            "You are a helpful assistant that uses the ReAct framework.\n\
             Available tools: {}\n\n\
             For each step, output:\n\
             Thought: <your reasoning>\n\
             Action: <tool_name>\n\
             Action Input: <JSON arguments>\n\n\
             After receiving an observation, continue reasoning.\n\
             When you have the final answer, output:\n\
             Thought: I now know the answer.\n\
             Final Answer: <your answer>",
            executor.list_tools().join(", ")
        );

        let agent = AgentBuilder::new(model)
            .preamble(&system_prompt)
            .temperature(temperature)
            .build();
        Self {
            agent,
            executor,
            max_turns,
        }
    }

    fn parse_action(text: &str) -> Option<(String, String)> {
        let action_re = Regex::new(r"(?m)^Action:\s*(.+)$").unwrap();
        let input_re = Regex::new(r"(?m)^Action Input:\s*(.+)$").unwrap();

        let action = action_re
            .captures(text)?
            .get(1)?
            .as_str()
            .trim()
            .to_string();
        let input = input_re
            .captures(text)
            .and_then(|c| c.get(1))
            .map(|m| m.as_str().trim().to_string())
            .unwrap_or_else(|| "{}".to_string());

        Some((action, input))
    }

    fn parse_final_answer(text: &str) -> Option<String> {
        let re = Regex::new(r"(?m)^Final Answer:\s*(.+)").unwrap();
        re.captures(text)
            .and_then(|c| c.get(1))
            .map(|m| m.as_str().trim().to_string())
    }
}

#[async_trait::async_trait]
impl ALPAgent for NativeReActAgent {
    fn agent_id(&self) -> &str {
        "native_react"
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

        let mut all_tool_results = Vec::new();
        let mut guard = LoopGuard::default();
        let mut current_input = input.to_string();

        for turn in 1..=self.max_turns {
            let response = self
                .agent
                .chat(current_input.as_str(), &mut history)
                .await
                .map_err(run_error)?;

            let text = strip_think_tags(&response.output());

            if let Some(answer) = Self::parse_final_answer(&text) {
                return Ok(AgentResult {
                    content: answer,
                    tool_results: all_tool_results,
                    turns: turn,
                    metadata: HashMap::new(),
                });
            }

            if let Some((action, action_input)) = Self::parse_action(&text) {
                if let Some(loop_msg) = guard.check(&action, &action_input) {
                    return Ok(AgentResult {
                        content: format!("Agent stopped: {loop_msg}"),
                        tool_results: all_tool_results,
                        turns: turn,
                        metadata: HashMap::new(),
                    });
                }

                let params: serde_json::Value =
                    serde_json::from_str(&action_input).unwrap_or(serde_json::json!({}));

                let tool_result =
                    execute_tool(&self.executor, &action, &params, "native_react").await;

                current_input = format!("Observation: {}", tool_result.content);

                all_tool_results.push(tool_result);
            } else {
                return Ok(AgentResult {
                    content: text,
                    tool_results: all_tool_results,
                    turns: turn,
                    metadata: HashMap::new(),
                });
            }
        }

        Ok(AgentResult {
            content: format!("Reached maximum turns ({})", self.max_turns),
            tool_results: all_tool_results,
            turns: self.max_turns,
            metadata: HashMap::new(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_support::{ScriptedEngine, calculator_executor, transcript};

    fn pair(role: &str, content: &str) -> (String, String) {
        (role.to_string(), content.to_string())
    }

    #[tokio::test]
    async fn test_run_acts_then_answers_with_full_trajectory() {
        let first =
            "Thought: add them\nAction: calculator\nAction Input: {\"expression\": \"2+2\"}";
        let second = "Thought: I now know the answer.\nFinal Answer: 4";
        let engine = ScriptedEngine::replying([first, second]);
        let agent = NativeReActAgent::new(engine.model(), calculator_executor(), 5, 0.7);

        let result = agent.run("What is 2+2?", None).await.unwrap();

        assert_eq!(result.content, "4");
        assert_eq!(result.turns, 2);
        assert_eq!(result.tool_results.len(), 1);
        assert!(result.tool_results[0].success);
        assert_eq!(result.tool_results[0].content, "4");

        let calls = engine.calls();
        assert_eq!(calls.len(), 2);
        assert!(
            calls[1].messages[0]
                .content
                .contains("Available tools: calculator")
        );
        assert_eq!(
            transcript(&calls[1].messages[1..]),
            [
                pair("user", "What is 2+2?"),
                pair("assistant", first),
                pair("user", "Observation: 4"),
            ]
        );
    }

    #[tokio::test]
    async fn test_blocking_tool_runs_off_the_runtime_thread() {
        // The HTTP tool's blocking reqwest client panicked when the agent
        // called it directly from its async `run` ("Cannot drop a runtime in
        // a context where blocking is not allowed"). ftp:// to a public IP
        // passes the SSRF check and fails inside reqwest without a network.
        let mut executor = ToolExecutor::new(None, None);
        executor.register(alp_tools::builtin::BuiltinTool::HttpRequest(
            alp_tools::builtin::HttpRequestTool,
        ));
        let engine = ScriptedEngine::replying([
            "Action: http_request\nAction Input: {\"url\": \"ftp://8.8.8.8/\"}",
            "Final Answer: fetched",
        ]);
        let agent = NativeReActAgent::new(engine.model(), Arc::new(executor), 5, 0.7);

        let result = agent.run("Fetch it", None).await.unwrap();

        assert_eq!(result.content, "fetched");
        assert_eq!(result.tool_results.len(), 1);
        assert!(!result.tool_results[0].success);
        assert!(
            result.tool_results[0].content.starts_with("Request failed"),
            "{}",
            result.tool_results[0].content
        );
    }

    #[tokio::test]
    async fn test_reply_without_action_is_final() {
        let engine = ScriptedEngine::replying(["<think>easy</think>It is 4."]);
        let agent = NativeReActAgent::new(engine.model(), calculator_executor(), 5, 0.7);

        let result = agent.run("What is 2+2?", None).await.unwrap();

        assert_eq!(result.content, "It is 4.");
        assert_eq!(result.turns, 1);
        assert!(result.tool_results.is_empty());
    }

    #[tokio::test]
    async fn test_run_stops_at_max_turns() {
        let engine = ScriptedEngine::replying([
            "Action: calculator\nAction Input: {\"expression\": \"1+1\"}",
            "Action: calculator\nAction Input: {\"expression\": \"2+2\"}",
        ]);
        let agent = NativeReActAgent::new(engine.model(), calculator_executor(), 2, 0.7);

        let result = agent.run("Keep going", None).await.unwrap();

        assert_eq!(result.content, "Reached maximum turns (2)");
        assert_eq!(result.turns, 2);
        assert_eq!(result.tool_results.len(), 2);
    }

    #[tokio::test]
    async fn test_unknown_tool_becomes_failed_observation() {
        let engine = ScriptedEngine::replying([
            "Action: web_search\nAction Input: {\"query\": \"rust\"}",
            "Final Answer: no search available",
        ]);
        let agent = NativeReActAgent::new(engine.model(), calculator_executor(), 5, 0.7);

        let result = agent.run("Search rust", None).await.unwrap();

        assert_eq!(result.content, "no search available");
        assert!(!result.tool_results[0].success);
        let calls = engine.calls();
        let observation = &calls[1].messages.last().unwrap().content;
        assert!(observation.starts_with("Observation: "));
    }

    #[test]
    fn test_parse_action() {
        let text = "Thought: I need to calculate\nAction: calculator\nAction Input: {\"expression\": \"2+2\"}";
        let (action, input) = NativeReActAgent::parse_action(text).unwrap();
        assert_eq!(action, "calculator");
        assert!(input.contains("2+2"));
    }

    #[test]
    fn test_parse_final_answer() {
        let text = "Thought: I know the answer\nFinal Answer: 42";
        let answer = NativeReActAgent::parse_final_answer(text).unwrap();
        assert_eq!(answer, "42");
    }
}
