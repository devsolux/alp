//! NativeReActAgent — Thought-Action-Observation loop with regex parsing.
//!
//! Keeps custom ReAct loop (rig has no built-in ReAct).
//! Uses a rig agent's `chat()` for generation.

use crate::loop_guard::LoopGuard;
use crate::traits::ALPAgent;
use crate::utils::{
    context_history, execute_step, keep_only_step, parse_final_answer, parse_step, run_error,
    strip_think_tags,
};
use alp_core::{ALPError, AgentContext, AgentResult};
use alp_tools::executor::ToolExecutor;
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

            if let Some(answer) = parse_final_answer(&text) {
                return Ok(AgentResult {
                    content: answer,
                    tool_results: all_tool_results,
                    turns: turn,
                    metadata: HashMap::new(),
                });
            }

            if let Some(step) = parse_step(&text) {
                if let Some(loop_msg) = guard.check(&step.action, &step.input) {
                    return Ok(AgentResult {
                        content: format!("Agent stopped: {loop_msg}"),
                        tool_results: all_tool_results,
                        turns: turn,
                        metadata: HashMap::new(),
                    });
                }

                keep_only_step(&mut history, &step);

                let tool_result =
                    execute_step(&self.executor, &step.action, &step.input, "native_react").await;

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
        let step = parse_step(text).unwrap();
        assert_eq!(step.action, "calculator");
        assert!(step.input.contains("2+2"));
    }

    #[test]
    fn test_parse_final_answer() {
        let text = "Thought: I know the answer\nFinal Answer: 42";
        let answer = parse_final_answer(text).unwrap();
        assert_eq!(answer, "42");
    }

    #[tokio::test]
    async fn test_an_answer_made_up_before_the_tool_ran_is_not_final() {
        // The model wrote the result of its own action and answered from it.
        // That answer used to come back, and the tool never ran.
        let step = "Action: calculator\nAction Input: {\"expression\": \"17*23\"}";
        let reply = format!("<think>easy</think>{step}\nObservation: 400\nFinal Answer: 400");
        let engine = ScriptedEngine::replying([reply.as_str(), "Final Answer: 391"]);
        let agent = NativeReActAgent::new(engine.model(), calculator_executor(), 5, 0.7);

        let result = agent.run("17*23?", None).await.unwrap();

        assert_eq!(result.content, "391");
        assert_eq!(result.tool_results.len(), 1);
        assert_eq!(result.tool_results[0].content, "391");
        // The next turn must not see the made-up result either.
        assert_eq!(
            transcript(&engine.calls()[1].messages[1..]),
            [
                pair("user", "17*23?"),
                pair("assistant", step),
                pair("user", "Observation: 391"),
            ]
        );
    }

    #[tokio::test]
    async fn test_a_multi_line_action_input_reaches_the_tool() {
        // Only its first line, `{`, used to be read, and the tool ran with
        // empty arguments.
        let engine = ScriptedEngine::replying([
            "Thought: multiply\nAction: calculator\nAction Input: {\n  \"expression\": \"6*7\"\n}",
            "Final Answer: 42",
        ]);
        let agent = NativeReActAgent::new(engine.model(), calculator_executor(), 5, 0.7);

        let result = agent.run("6*7?", None).await.unwrap();

        assert!(result.tool_results[0].success);
        assert_eq!(result.tool_results[0].content, "42");
    }

    #[tokio::test]
    async fn test_the_model_learns_that_its_arguments_are_invalid() {
        // Such a call used to run the tool with empty arguments.
        for input in ["{\"expression\": \"6*7\"", "[1]", "6*7"] {
            let reply = format!("Action: calculator\nAction Input: {input}");
            let engine = ScriptedEngine::replying([reply.as_str(), "Final Answer: 42"]);
            let agent = NativeReActAgent::new(engine.model(), calculator_executor(), 5, 0.7);

            let result = agent.run("6*7?", None).await.unwrap();

            assert_eq!(result.content, "42");
            assert!(!result.tool_results[0].success);
            let calls = engine.calls();
            let observation = &calls[1].messages.last().unwrap().content;
            assert!(
                observation.starts_with("Observation: Invalid arguments JSON: "),
                "{input}: {observation}"
            );
        }
    }

    #[tokio::test]
    async fn test_run_returns_every_line_of_the_final_answer() {
        // Only the first line used to come back.
        let engine = ScriptedEngine::replying([
            "Thought: done\nFinal Answer: Here are the steps:\n1. first\n2. second\n",
        ]);
        let agent = NativeReActAgent::new(engine.model(), calculator_executor(), 5, 0.7);

        let result = agent.run("How?", None).await.unwrap();

        assert_eq!(result.content, "Here are the steps:\n1. first\n2. second");
        assert_eq!(result.turns, 1);
    }
}
