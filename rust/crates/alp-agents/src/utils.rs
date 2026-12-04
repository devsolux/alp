//! Agent utilities — shared helper functions for all agent implementations.

use alp_core::error::AgentError;
use alp_core::{ALPError, AgentContext, GenerateResult, Role, ToolResult};
use alp_tools::executor::ToolExecutor;
use regex::Regex;
use rig_agent::completion::{Message, PromptError};
use std::sync::Arc;

/// Strip `<think>...</think>` tags from model output.
pub fn strip_think_tags(text: &str) -> String {
    let re = Regex::new(r"(?s)<think>.*?</think>").unwrap();
    re.replace_all(text, "").trim().to_string()
}

/// Check if generation was cut off and needs continuation.
pub fn check_continuation(result: &GenerateResult) -> bool {
    result.finish_reason == "length"
}

/// The user and assistant turns of the conversation in `context`, as rig
/// messages. Messages with other roles are left out.
pub(crate) fn context_history(context: Option<&AgentContext>) -> Vec<Message> {
    context
        .map(|ctx| {
            ctx.conversation
                .messages
                .iter()
                .filter_map(|m| match m.role {
                    Role::User => Some(Message::user(&m.content)),
                    Role::Assistant => Some(Message::assistant(&m.content)),
                    _ => None,
                })
                .collect()
        })
        .unwrap_or_default()
}

/// The longest prefix of `text` that is at most `max_bytes` long and ends on
/// a character boundary, so cutting tool output never splits a UTF-8
/// character (which panics when slicing a `str`).
pub(crate) fn prefix_within(text: &str, max_bytes: usize) -> &str {
    &text[..text.floor_char_boundary(max_bytes)]
}

/// Run one tool call for `agent_id` on tokio's blocking pool. The builtin
/// tools block on files, processes and the network, and the HTTP tool's
/// blocking reqwest client panics when it runs on an async runtime thread.
/// An executor error becomes a failed `ToolResult` the model can read.
pub(crate) async fn execute_tool(
    executor: &Arc<ToolExecutor>,
    tool_name: &str,
    params: &serde_json::Value,
    agent_id: &'static str,
) -> ToolResult {
    let executor = Arc::clone(executor);
    let name = tool_name.to_string();
    let params = params.clone();
    let outcome =
        tokio::task::spawn_blocking(move || executor.execute(&name, &params, Some(agent_id), None))
            .await;
    match outcome {
        Ok(Ok(result)) => result,
        Ok(Err(error)) => ToolResult::failure(tool_name, error.to_string()),
        Err(join_error) => ToolResult::failure(tool_name, join_error.to_string()),
    }
}

/// A failed rig agent run as an agent execution error.
pub(crate) fn run_error(error: PromptError) -> ALPError {
    ALPError::Agent(AgentError::Execution(error.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_strip_think_tags() {
        let input = "Hello <think>internal reasoning</think> world";
        assert_eq!(strip_think_tags(input), "Hello  world");
    }

    #[test]
    fn test_prefix_within_respects_character_boundaries() {
        // "é" occupies bytes 1..3, so a 2-byte cut must stop before it.
        assert_eq!(prefix_within("aé", 2), "a");
        assert_eq!(prefix_within("aé", 3), "aé");
        assert_eq!(prefix_within("abc", 10), "abc");
        assert_eq!(prefix_within("", 0), "");
    }

    #[test]
    fn test_strip_think_tags_multiline() {
        let input = "<think>\nstep 1\nstep 2\n</think>\nAnswer: 42";
        assert_eq!(strip_think_tags(input), "Answer: 42");
    }
}
