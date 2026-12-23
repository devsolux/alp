//! NativeOpenHandsAgent -- CodeAct-style agent that uses code actions.
//!
//! Generates and dispatches code (Python blocks) and tool calls to accomplish
//! tasks.  Mirrors the Python ``NativeOpenHandsAgent`` which supports both
//! ``Action: / Action Input:`` structured tool calls and fenced
//! ````python`` code blocks executed via the ``code_interpreter`` tool.

use crate::loop_guard::LoopGuard;
use crate::traits::ALPAgent;
use crate::utils::{
    context_history, execute_step, execute_tool, find_action, prefix_within, run_error,
    strip_think_tags,
};
use alp_core::{ALPError, AgentContext, AgentResult, ToolResult};
use alp_tools::executor::ToolExecutor;
use regex::Regex;
use rig_agent::{Agent, AgentBuilder};
use rig_core::DynModel;
use rig_core::operation::Completion;
use std::collections::HashMap;
use std::sync::Arc;

// ---------------------------------------------------------------------------
// System prompt
// ---------------------------------------------------------------------------

const OPENHANDS_SYSTEM_PROMPT: &str = "\
You are an AI assistant with access to tools. \
You MUST use tools when they would help answer the user's question.

## How to use tools

To call a tool, write on its own lines:

Action: <tool_name>
Action Input: <json_arguments>

You will receive the result, then continue your response.

## Available tools

{tool_list}

## Important rules

- When the user asks you to look up, search, fetch, or summarize a URL or \
topic, you MUST use web_search. Do NOT say you cannot browse the web.
- When the user provides a URL, pass the FULL URL (including https://) as the \
query to web_search. Do NOT rewrite URLs into search keywords.
- When the user asks a math question, use calculator.
- When the user asks to read a file, use file_read.
- You CAN write Python code in ```python blocks and it will be executed. Use \
this for computation, data processing, or when no specific tool fits.
- If no tool or code is needed, respond directly with your answer.
- Do NOT include <think> tags or internal reasoning in your response. Respond \
directly.";

// ---------------------------------------------------------------------------
// Agent implementation
// ---------------------------------------------------------------------------

/// Native CodeAct agent -- generates and executes code actions (shell commands,
/// file edits) and structured tool calls to accomplish tasks.
///
/// Supports two action formats:
/// 1. `Action: tool_name` / `Action Input: {json}` -- dispatched to the
///    `ToolExecutor`.
/// 2. Fenced ````python` code blocks -- dispatched to the `code_interpreter`
///    tool.
pub struct NativeOpenHandsAgent {
    agent: Agent,
    executor: Arc<ToolExecutor>,
    max_turns: usize,
}

impl NativeOpenHandsAgent {
    pub fn new(
        model: impl Into<DynModel<Completion>>,
        executor: Arc<ToolExecutor>,
        max_turns: usize,
        temperature: f64,
    ) -> Self {
        let tool_list = executor.list_tools().join(", ");
        let system_prompt = OPENHANDS_SYSTEM_PROMPT.replace("{tool_list}", &tool_list);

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

    /// Parse an `Action:` line and its `Action Input:` from model output. The
    /// input ends at a blank line or with the text.
    fn parse_action(text: &str) -> Option<(String, String)> {
        let input_re = Regex::new(r"(?is)Action Input:\s*(.+?)(?:\n\n|\z)").unwrap();

        let action = find_action(text)?.0.to_string();
        let input = input_re
            .captures(text)
            .and_then(|c| c.get(1))
            .map(|m| m.as_str().trim().to_string())
            .unwrap_or_else(|| "{}".to_string());

        Some((action, input))
    }

    /// Extract Python code from fenced ````python` blocks.
    fn extract_code(text: &str) -> Option<String> {
        let re = Regex::new(r"(?s)```python\n(.*?)```").unwrap();
        re.captures(text)
            .and_then(|c| c.get(1))
            .map(|m| m.as_str().trim().to_string())
    }

    /// Remove raw tool-call artifacts from final output text.
    fn strip_tool_call_text(text: &str) -> String {
        // Remove Action: ... Action Input: ... blocks, where find_action() sees
        // one; "Recommended action: restart it." is part of the answer.
        let action_re =
            Regex::new(r"(?sim)(?:^[ \t]*Action:|\bAction:[^\n]+\n\s*Action Input:).+?(?:\n\n|\z)")
                .unwrap();
        let cleaned = action_re.replace_all(text, "");
        // Remove <tool_call>...</tool_name> XML blocks
        let xml_re = Regex::new(r"(?s)<tool_call>.*?</\w+>").unwrap();
        let cleaned = xml_re.replace_all(&cleaned, "");
        cleaned.trim().to_string()
    }

    /// Truncate observation text if it exceeds 4000 characters.
    fn truncate_observation(content: &str, limit: usize) -> String {
        if content.len() > limit {
            let mut truncated = prefix_within(content, limit).to_string();
            truncated.push_str("\n\n[Output truncated]");
            truncated
        } else {
            content.to_string()
        }
    }
}

#[async_trait::async_trait]
impl ALPAgent for NativeOpenHandsAgent {
    fn agent_id(&self) -> &str {
        "native_openhands"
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
        let mut current_input = input.to_string();

        for turn in 1..=self.max_turns {
            let response = self
                .agent
                .chat(current_input.as_str(), &mut history)
                .await
                .map_err(run_error)?;

            let text = strip_think_tags(&response.output());

            // 1. Try to extract a Python code block -> execute via code_interpreter
            if let Some(code) = Self::extract_code(&text) {
                let tool_name = "code_interpreter";
                let args = serde_json::json!({"code": code});
                let args_str = args.to_string();

                if let Some(loop_msg) = guard.check(tool_name, &args_str) {
                    return Ok(AgentResult {
                        content: format!("Agent stopped: {loop_msg}"),
                        tool_results: all_tool_results,
                        turns: turn,
                        metadata: HashMap::new(),
                    });
                }

                let tool_result =
                    execute_tool(&self.executor, tool_name, &args, "native_openhands").await;

                let obs = Self::truncate_observation(&tool_result.content, 4000);
                current_input = format!("Output:\n{obs}");

                all_tool_results.push(tool_result);
                continue;
            }

            // 2. Try to extract a structured tool call (Action: / Action Input:)
            if let Some((action, action_input)) = Self::parse_action(&text) {
                if let Some(loop_msg) = guard.check(&action, &action_input) {
                    return Ok(AgentResult {
                        content: format!("Agent stopped: {loop_msg}"),
                        tool_results: all_tool_results,
                        turns: turn,
                        metadata: HashMap::new(),
                    });
                }

                let tool_result =
                    execute_step(&self.executor, &action, &action_input, "native_openhands").await;

                let obs = Self::truncate_observation(&tool_result.content, 4000);
                current_input = format!("Result: {obs}");

                all_tool_results.push(tool_result);
                continue;
            }

            // 3. No code or tool call -- this is the final answer
            let cleaned = Self::strip_tool_call_text(&text);
            return Ok(AgentResult {
                content: cleaned,
                tool_results: all_tool_results,
                turns: turn,
                metadata: HashMap::new(),
            });
        }

        // Max turns exceeded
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

    #[tokio::test]
    async fn test_run_dispatches_tool_call_then_answers() {
        let first = "Action: calculator\nAction Input: {\"expression\": \"6*7\"}";
        let engine = ScriptedEngine::replying([first, "The answer is 42."]);
        let agent = NativeOpenHandsAgent::new(engine.model(), calculator_executor(), 5, 0.7);

        let result = agent.run("What is 6*7?", None).await.unwrap();

        assert_eq!(result.content, "The answer is 42.");
        assert_eq!(result.turns, 2);
        assert_eq!(result.tool_results[0].content, "42");
        let calls = engine.calls();
        assert!(calls[0].messages[0].content.contains("calculator"));
        assert_eq!(
            transcript(&calls[1].messages[1..]),
            [
                ("user".to_string(), "What is 6*7?".to_string()),
                ("assistant".to_string(), first.to_string()),
                ("user".to_string(), "Result: 42".to_string()),
            ]
        );
    }

    #[tokio::test]
    async fn test_a_multi_line_action_input_reaches_the_tool() {
        // Such an input used to be dropped, and the tool ran without
        // arguments. As in the Python agent, it ends at a blank line.
        let call = "Action: calculator\nAction Input: {\n  \"expression\": \"6*7\"\n}";
        for reply in [
            call.to_string(),
            format!("{call}\n\nThat gives the answer."),
        ] {
            let engine = ScriptedEngine::replying([reply.as_str(), "The answer is 42."]);
            let agent = NativeOpenHandsAgent::new(engine.model(), calculator_executor(), 5, 0.7);

            let result = agent.run("What is 6*7?", None).await.unwrap();

            assert_eq!(result.content, "The answer is 42.");
            assert_eq!(result.tool_results[0].content, "42", "{reply}");
        }
    }

    #[tokio::test]
    async fn test_the_model_learns_that_its_arguments_are_invalid() {
        // Such a call used to run the tool with empty arguments.
        for input in [
            "{\"expression\": \"6*7\"",
            "[1]",
            "6*7",
            "{\"expression\": \"6*7\"}\nObservation: 41",
        ] {
            let reply = format!("Action: calculator\nAction Input: {input}");
            let engine = ScriptedEngine::replying([reply.as_str(), "The answer is 42."]);
            let agent = NativeOpenHandsAgent::new(engine.model(), calculator_executor(), 5, 0.7);

            let result = agent.run("What is 6*7?", None).await.unwrap();

            assert_eq!(result.content, "The answer is 42.");
            assert!(!result.tool_results[0].success);
            let calls = engine.calls();
            let observation = &calls[1].messages.last().unwrap().content;
            assert!(
                observation.starts_with("Result: Invalid arguments JSON: "),
                "{input}: {observation}"
            );
        }
    }

    #[tokio::test]
    async fn test_code_block_goes_to_code_interpreter() {
        let engine =
            ScriptedEngine::replying(["Let me compute.\n```python\nprint(6*7)\n```", "Done."]);
        // No code_interpreter is registered, so the call fails without running code.
        let agent = NativeOpenHandsAgent::new(engine.model(), calculator_executor(), 5, 0.7);

        let result = agent.run("Compute 6*7", None).await.unwrap();

        assert_eq!(result.content, "Done.");
        assert_eq!(result.tool_results.len(), 1);
        assert_eq!(result.tool_results[0].tool_name, "code_interpreter");
        assert!(!result.tool_results[0].success);
        let calls = engine.calls();
        let observation = &calls[1].messages.last().unwrap().content;
        assert!(observation.starts_with("Output:\n"));
    }

    #[tokio::test]
    async fn test_a_sentence_about_an_action_is_the_answer() {
        // It lost everything from "action:" on.
        let answer = "Recommended action: restart the router.";
        let engine = ScriptedEngine::replying([answer]);
        let agent = NativeOpenHandsAgent::new(engine.model(), calculator_executor(), 5, 0.7);

        let result = agent.run("What now?", None).await.unwrap();

        assert_eq!(result.content, answer);
        assert!(result.tool_results.is_empty());
    }

    #[test]
    fn test_parse_action() {
        let text =
            "I need to search.\nAction: web_search\nAction Input: {\"query\": \"rust lang\"}";
        let (action, input) = NativeOpenHandsAgent::parse_action(text).unwrap();
        assert_eq!(action, "web_search");
        assert!(input.contains("rust lang"));
    }

    #[test]
    fn test_parse_action_missing_input() {
        let text = "Action: calculator\n\nSome other text";
        let (action, input) = NativeOpenHandsAgent::parse_action(text).unwrap();
        assert_eq!(action, "calculator");
        assert_eq!(input, "{}");
    }

    #[test]
    fn test_extract_code() {
        let text = "Let me compute that:\n```python\nprint(2 + 2)\n```\nDone.";
        let code = NativeOpenHandsAgent::extract_code(text).unwrap();
        assert_eq!(code, "print(2 + 2)");
    }

    #[test]
    fn test_extract_code_none() {
        let text = "No code here, just text.";
        assert!(NativeOpenHandsAgent::extract_code(text).is_none());
    }

    #[test]
    fn test_strip_tool_call_text() {
        let text = "Here is the answer.\nAction: calc\nAction Input: {\"x\": 1}\n\nFinal part.";
        let cleaned = NativeOpenHandsAgent::strip_tool_call_text(text);
        assert!(!cleaned.contains("Action:"));
        assert!(cleaned.contains("Final part"));
    }

    #[test]
    fn test_truncate_observation() {
        let short = "hello";
        assert_eq!(
            NativeOpenHandsAgent::truncate_observation(short, 100),
            "hello"
        );

        let long = "x".repeat(5000);
        let truncated = NativeOpenHandsAgent::truncate_observation(&long, 100);
        assert!(truncated.len() < 200);
        assert!(truncated.contains("[Output truncated]"));
    }

    #[test]
    fn test_truncate_observation_multibyte_boundary() {
        // Byte 100 falls inside the three-byte "€"; slicing there panicked.
        let content = format!("{}€{}", "x".repeat(99), "y".repeat(50));
        let truncated = NativeOpenHandsAgent::truncate_observation(&content, 100);
        assert_eq!(
            truncated,
            format!("{}\n\n[Output truncated]", "x".repeat(99))
        );
    }
}
