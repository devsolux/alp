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

/// The final answer in a ReAct reply: everything after the first
/// `Final Answer:`, wherever it stands and in any case.
///
/// An answer that follows an `Action:` line does not count, because the model
/// wrote it before the tool ran. `Action: None` calls no tool. These are the
/// rules of `NativeReActAgent._parse_response` in
/// `src/alp/agents/native_react.py`.
pub(crate) fn parse_final_answer(text: &str) -> Option<String> {
    let answer_re = Regex::new(r"(?is)Final Answer:\s*(.+)").unwrap();
    // Group 1 matches when the line names no tool.
    let action_re = Regex::new(r"(?im)^[ \t]*Action:\s*(?:((?:none|n/a)\b)|\S)").unwrap();

    let answer = answer_re.captures(text)?;
    let before = &text[..answer.get_match().start()];
    let calls_tool = action_re
        .captures_iter(before)
        .any(|action| action.get(1).is_none());
    (!calls_tool).then(|| answer[1].trim().to_string())
}

/// The tool call in a ReAct reply.
#[derive(Debug, PartialEq)]
pub(crate) struct ReactStep {
    pub action: String,
    /// The arguments as the model wrote them, `{}` without any.
    pub input: String,
    /// The reply up to the end of the call. The model may write on, with a
    /// made-up result and an answer built on it.
    pub text: String,
}

/// The tool named by the first `Action:` in `text`, and where it ends.
///
/// `Action:` starts a line, or its input follows on the next one. Elsewhere it
/// is part of a sentence, such as "Recommended action: restart the router."
/// These are the rules of `find_action` in `src/alp/agents/_text_calls.py`.
pub(crate) fn find_action(text: &str) -> Option<(&str, usize)> {
    let action_re =
        Regex::new(r"(?im)^[ \t]*Action:\s*(.+)|\bAction:\s*(.+)\n\s*Action Input:").unwrap();
    let call = action_re.captures(text)?;
    let name = call.get(1).or_else(|| call.get(2))?;
    Some((name.as_str().trim(), name.end()))
}

/// The first tool call in a ReAct reply without a final answer, by the rules
/// of `NativeReActAgent._parse_response` in `src/alp/agents/native_react.py`.
pub(crate) fn parse_step(reply: &str) -> Option<ReactStep> {
    let next_step_re =
        Regex::new(r"(?i)\n[ \t]*(?:Observation|Thought|Action|Final Answer):").unwrap();
    let input_re = Regex::new(r"(?is)Action Input:\s*(.+?)(?:\n\n|\nThought:|\z)").unwrap();

    let (action, action_end) = find_action(reply)?;
    if action.is_empty() {
        return None;
    }
    let text = match next_step_re.find_at(reply, action_end) {
        Some(next) => &reply[..next.start()],
        None => reply,
    };
    let input = input_re
        .captures(text)
        .and_then(|captures| captures.get(1))
        .map_or("{}", |input| input.as_str().trim());
    Some(ReactStep {
        action: action.to_string(),
        input: input.to_string(),
        text: text.to_string(),
    })
}

/// Replace the reply that `chat` appended to `history` with the step in it,
/// so the model does not take what it wrote after its tool call for a result.
pub(crate) fn keep_only_step(history: &mut [Message], step: &ReactStep) {
    if let Some(reply) = history.last_mut() {
        *reply = Message::assistant(step.text.as_str());
    }
}

/// Run a tool call the model wrote as `Action:` and `Action Input:`, like
/// [`execute_tool`]. An input that is not a JSON object becomes a failed
/// `ToolResult` the model can read.
pub(crate) async fn execute_step(
    executor: &Arc<ToolExecutor>,
    action: &str,
    input: &str,
    agent_id: &'static str,
) -> ToolResult {
    match serde_json::from_str::<serde_json::Map<_, _>>(input) {
        Ok(params) => execute_tool(executor, action, &params.into(), agent_id).await,
        Err(error) => ToolResult::failure(action, format!("Invalid arguments JSON: {error}")),
    }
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
    fn test_parse_final_answer_follows_the_python_agent() {
        // Expected values come from `_parse_response` in
        // src/alp/agents/native_react.py.
        let made_up = "Action: calculator\nAction Input: {}\nObservation: 4\nFinal Answer: 4";
        for (text, expected) in [
            ("Final Answer:\n\n- a\n- b", Some("- a\n- b")),
            ("So the final answer: 42\nCheers", Some("42\nCheers")),
            (
                "Final Answer: a\nFinal Answer: b",
                Some("a\nFinal Answer: b"),
            ),
            ("Thought: no marker", None),
            ("Final Answer:", None),
            (made_up, None),
            ("Action: nonetheless\nFinal Answer: 4", None),
            ("  action: calculator\nFinal Answer: 4", None),
            ("Thought: no tool\nAction: None\nFinal Answer: 4", Some("4")),
            ("Action: N/A (done)\nFinal Answer: 4", Some("4")),
            ("Action:\nFinal Answer: 4", Some("4")),
            ("The best Action: answer\nFinal Answer: 4", Some("4")),
            (
                "Final Answer: 4\nAction: calculator",
                Some("4\nAction: calculator"),
            ),
        ] {
            assert_eq!(parse_final_answer(text).as_deref(), expected, "{text:?}");
        }
    }

    #[test]
    fn test_parse_step_follows_the_python_agent() {
        // Expected values come from `_parse_response` in
        // src/alp/agents/native_react.py.
        for (reply, action, input, text) in [
            (
                "Thought: go\nAction: t\nAction Input: {\n\"a\": 1\n}",
                "t",
                "{\n\"a\": 1\n}",
                "Thought: go\nAction: t\nAction Input: {\n\"a\": 1\n}",
            ),
            (
                "Action: t\nAction Input: {}\n  observation: x",
                "t",
                "{}",
                "Action: t\nAction Input: {}",
            ),
            (
                "Action: t\nAction Input: {}\n\nThat should do.",
                "t",
                "{}",
                "Action: t\nAction Input: {}\n\nThat should do.",
            ),
            (
                "Action: a\nAction: b\nAction Input: {}",
                "a",
                "{}",
                "Action: a",
            ),
            (
                "I need it. Action: t\nAction Input: {}",
                "t",
                "{}",
                "I need it. Action: t\nAction Input: {}",
            ),
        ] {
            let step = ReactStep {
                action: action.into(),
                input: input.into(),
                text: text.into(),
            };
            assert_eq!(parse_step(reply), Some(step), "{reply:?}");
        }
        assert_eq!(parse_step("Just an answer."), None);
        assert_eq!(parse_step("Recommended action: restart the router."), None);
        assert_eq!(parse_step("Action:"), None);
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
