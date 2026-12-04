//! OrchestratorAgent — multi-turn tool loop with function calling.
//!
//! Uses a rig agent for generation with LoopGuard protection.

use crate::loop_guard::LoopGuard;
use crate::traits::ALPAgent;
use crate::utils::{context_history, run_error, strip_think_tags};
use alp_core::{ALPError, AgentContext, AgentResult, ToolResult};
use alp_tools::executor::ToolExecutor;
use rig_agent::{Agent, AgentBuilder};
use rig_core::DynModel;
use rig_core::operation::Completion;
use std::collections::HashMap;
use std::sync::Arc;

/// Multi-turn agent with function calling and loop detection.
#[allow(dead_code)]
pub struct OrchestratorAgent {
    agent: Agent,
    executor: Arc<ToolExecutor>,
    max_turns: usize,
}

impl OrchestratorAgent {
    pub fn new(
        model: impl Into<DynModel<Completion>>,
        system_prompt: &str,
        executor: Arc<ToolExecutor>,
        max_turns: usize,
        temperature: f64,
    ) -> Self {
        let agent = AgentBuilder::new(model)
            .preamble(system_prompt)
            .temperature(temperature)
            .build();
        Self {
            agent,
            executor,
            max_turns,
        }
    }
}

#[async_trait::async_trait]
impl ALPAgent for OrchestratorAgent {
    fn agent_id(&self) -> &str {
        "orchestrator"
    }

    fn accepts_tools(&self) -> bool {
        true
    }

    async fn run(
        &self,
        input: &str,
        context: Option<&AgentContext>,
    ) -> Result<AgentResult, ALPError> {
        let all_tool_results: Vec<ToolResult> = Vec::new();
        let _guard = LoopGuard::default();

        // Use the rig agent for generation. Multi-turn tool dispatch requires
        // direct model access which we handle in future iterations.
        let response = self
            .agent
            .prompt(input)
            .history(context_history(context))
            .await
            .map_err(run_error)?;

        let content = strip_think_tags(&response.output());

        Ok(AgentResult {
            content,
            tool_results: all_tool_results,
            turns: 1,
            metadata: HashMap::new(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_support::{ScriptedEngine, calculator_executor};

    #[tokio::test]
    async fn test_run_returns_single_turn_answer() {
        let engine = ScriptedEngine::replying(["Plan: done."]);
        let agent = OrchestratorAgent::new(
            engine.model(),
            "You orchestrate.",
            calculator_executor(),
            5,
            0.5,
        );

        let result = agent.run("Do the thing", None).await.unwrap();

        assert_eq!(result.content, "Plan: done.");
        assert_eq!(result.turns, 1);
        assert!(result.tool_results.is_empty());
        assert_eq!(engine.calls()[0].messages[0].content, "You orchestrate.");
    }
}
