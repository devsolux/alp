//! MCP (Model Context Protocol) — a JSON-RPC server for tool exposure.
//!
//! Speaks only MCP revision [`PROTOCOL_VERSION`], with no fallback to
//! earlier revisions.

pub mod identity;
pub mod protocol;
pub mod server;

pub use protocol::{McpRequest, McpResponse, PROTOCOL_VERSION};
pub use server::McpServer;
