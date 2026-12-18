//! PyO3 bindings for the MCP server.

use crate::tools::PyToolExecutor;
use pyo3::prelude::*;
use std::sync::Arc;

#[pyclass(name = "McpServer")]
pub struct PyMcpServer {
    inner: alp_mcp::McpServer,
}

#[pymethods]
impl PyMcpServer {
    #[new]
    fn new(executor: &PyToolExecutor) -> Self {
        Self {
            inner: alp_mcp::McpServer::new(Arc::clone(&executor.inner)),
        }
    }

    /// Process one JSON-RPC message string (MCP 2026-07-28 only) and return
    /// the JSON-RPC response string, or `None` for a notification or a
    /// response, which get no reply.
    fn handle_json(&self, py: Python<'_>, json_str: &str) -> Option<String> {
        py.detach(|| self.inner.handle_json(json_str))
    }
}
