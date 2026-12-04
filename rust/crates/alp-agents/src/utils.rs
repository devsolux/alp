//! Agent utilities — shared helper functions for all agent implementations.

use alp_core::error::AgentError;
use alp_core::{ALPError, AgentContext, GenerateResult, Role};
use regex::Regex;
use rig_agent::completion::{Message, PromptError};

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
    fn test_strip_think_tags_multiline() {
        let input = "<think>\nstep 1\nstep 2\n</think>\nAnswer: 42";
        assert_eq!(strip_think_tags(input), "Answer: 42");
    }
}
