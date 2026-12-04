//! SimpleAgent — single-turn generation without tools.
//!
//! Wraps a rig `Agent` for single-turn completion.

use crate::traits::ALPAgent;
use crate::utils::{context_history, run_error, strip_think_tags};
use alp_core::{ALPError, AgentContext, AgentResult};
use rig_agent::{Agent, AgentBuilder};
use rig_core::DynModel;
use rig_core::operation::Completion;
use std::collections::HashMap;

/// Single-turn agent that delegates to a rig agent.
pub struct SimpleAgent {
    agent: Agent,
}

impl SimpleAgent {
    pub fn new(
        model: impl Into<DynModel<Completion>>,
        system_prompt: &str,
        temperature: f64,
    ) -> Self {
        let agent = AgentBuilder::new(model)
            .preamble(system_prompt)
            .temperature(temperature)
            .build();
        Self { agent }
    }
}

#[async_trait::async_trait]
impl ALPAgent for SimpleAgent {
    fn agent_id(&self) -> &str {
        "simple"
    }

    fn accepts_tools(&self) -> bool {
        false
    }

    async fn run(
        &self,
        input: &str,
        context: Option<&AgentContext>,
    ) -> Result<AgentResult, ALPError> {
        let response = self
            .agent
            .prompt(input)
            .history(context_history(context))
            .await
            .map_err(run_error)?;

        let content = strip_think_tags(&response.output());

        Ok(AgentResult {
            content,
            tool_results: vec![],
            turns: 1,
            metadata: HashMap::new(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_support::{ScriptedEngine, transcript};
    use alp_core::{Conversation, Message};

    fn pair(role: &str, content: &str) -> (String, String) {
        (role.to_string(), content.to_string())
    }

    #[tokio::test]
    async fn test_run_sends_history_and_strips_think_tags() {
        let engine = ScriptedEngine::replying(["<think>be kind</think>I am well."]);
        let agent = SimpleAgent::new(engine.model(), "You are terse.", 0.3);
        let mut conversation = Conversation::default();
        conversation.add(Message::user("Hi"));
        conversation.add(Message::assistant("Hello"));
        conversation.add(Message::system("dropped: not a user or assistant turn"));
        let context = AgentContext {
            conversation,
            ..Default::default()
        };

        let result = agent.run("How are you?", Some(&context)).await.unwrap();

        assert_eq!(result.content, "I am well.");
        assert_eq!(result.turns, 1);
        let calls = engine.calls();
        assert_eq!(calls.len(), 1);
        assert_eq!(calls[0].temperature, 0.3);
        assert_eq!(
            transcript(&calls[0].messages),
            [
                pair("system", "You are terse."),
                pair("user", "Hi"),
                pair("assistant", "Hello"),
                pair("user", "How are you?"),
            ]
        );
    }

    #[tokio::test]
    async fn test_engine_failure_is_execution_error() {
        let engine = ScriptedEngine::failing("model crashed");
        let agent = SimpleAgent::new(engine.model(), "You are terse.", 0.7);

        let error = agent.run("Hi", None).await.unwrap_err();

        assert!(matches!(
            error,
            ALPError::Agent(alp_core::error::AgentError::Execution(ref message))
                if message.contains("model crashed")
        ));
    }
}
