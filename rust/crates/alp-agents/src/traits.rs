//! ALPAgent trait — interface for all agent implementations.

use alp_core::{ALPError, AgentContext, AgentResult};

/// Core agent trait for all ALP agents.
///
/// Named `ALPAgent` rather than `Agent` to avoid collision with `rig_agent::Agent`.
/// Async to support rig's async model.
#[async_trait::async_trait]
pub trait ALPAgent: Send + Sync {
    fn agent_id(&self) -> &str;
    fn accepts_tools(&self) -> bool {
        false
    }
    async fn run(
        &self,
        input: &str,
        context: Option<&AgentContext>,
    ) -> Result<AgentResult, ALPError>;
}
