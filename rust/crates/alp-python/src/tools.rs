//! PyO3 bindings for tool types.
//!
//! The single-tool classes run the tool without holding the GIL and raise
//! when the tool reports a failure: `ValueError` for the calculator (as the
//! Python fallback does), `RuntimeError` for every other tool. On success
//! they return the tool output as a string.

use alp_core::ToolResult;
use alp_tools::traits::BaseTool;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use std::sync::Arc;

/// Run `tool` with the GIL released; tools block on files, subprocesses or
/// the network.
fn run_tool<T: BaseTool>(
    py: Python<'_>,
    tool: &T,
    params: serde_json::Value,
) -> PyResult<ToolResult> {
    py.detach(|| tool.execute(&params))
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
}

/// The output of a successful run, or the tool's failure message.
fn tool_output(result: ToolResult) -> Result<String, String> {
    if result.success {
        Ok(result.content)
    } else {
        Err(result.content)
    }
}

/// Run `tool` and return its output, raising `RuntimeError` on failure.
fn run_tool_output<T: BaseTool>(
    py: Python<'_>,
    tool: &T,
    params: serde_json::Value,
) -> PyResult<String> {
    tool_output(run_tool(py, tool, params)?).map_err(PyRuntimeError::new_err)
}

#[pyclass(name = "ToolExecutor")]
pub struct PyToolExecutor {
    pub inner: Arc<alp_tools::ToolExecutor>,
}

#[pymethods]
impl PyToolExecutor {
    #[new]
    fn new() -> Self {
        Self {
            inner: Arc::new(alp_tools::ToolExecutor::new(None, None)),
        }
    }

    fn list_tools(&self) -> Vec<String> {
        self.inner.list_tools()
    }

    fn execute(&self, py: Python<'_>, tool_name: &str, params_json: &str) -> PyResult<String> {
        let params: serde_json::Value = serde_json::from_str(params_json)
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyValueError, _>(e.to_string()))?;
        let result = py
            .detach(|| self.inner.execute(tool_name, &params, None, None))
            .map_err(|e| PyErr::new::<pyo3::exceptions::PyRuntimeError, _>(e.to_string()))?;
        Ok(serde_json::to_string(&result).unwrap_or_default())
    }
}

#[pyclass(name = "CalculatorTool")]
pub struct PyCalculatorTool;

#[pymethods]
impl PyCalculatorTool {
    #[new]
    fn new() -> Self {
        Self
    }

    fn execute(&self, py: Python<'_>, expression: &str) -> PyResult<String> {
        let tool = alp_tools::builtin::calculator::CalculatorTool;
        let params = serde_json::json!({"expression": expression});
        tool_output(run_tool(py, &tool, params)?).map_err(PyValueError::new_err)
    }
}

#[pyclass(name = "ThinkTool")]
pub struct PyThinkTool;

#[pymethods]
impl PyThinkTool {
    #[new]
    fn new() -> Self {
        Self
    }

    fn execute(&self, py: Python<'_>, thought: &str) -> PyResult<String> {
        let tool = alp_tools::builtin::think::ThinkTool;
        let params = serde_json::json!({"thought": thought});
        run_tool_output(py, &tool, params)
    }
}

#[pyclass(name = "FileReadTool")]
pub struct PyFileReadTool;

#[pymethods]
impl PyFileReadTool {
    #[new]
    fn new() -> Self {
        Self
    }

    fn execute(&self, py: Python<'_>, path: &str) -> PyResult<String> {
        let tool = alp_tools::builtin::file_tools::FileReadTool;
        let params = serde_json::json!({"path": path});
        run_tool_output(py, &tool, params)
    }
}

#[pyclass(name = "FileWriteTool")]
pub struct PyFileWriteTool;

#[pymethods]
impl PyFileWriteTool {
    #[new]
    fn new() -> Self {
        Self
    }

    fn execute(&self, py: Python<'_>, path: &str, content: &str) -> PyResult<String> {
        let tool = alp_tools::builtin::file_tools::FileWriteTool;
        let params = serde_json::json!({"path": path, "content": content});
        run_tool_output(py, &tool, params)
    }
}

#[pyclass(name = "ShellExecTool")]
pub struct PyShellExecTool;

#[pymethods]
impl PyShellExecTool {
    #[new]
    fn new() -> Self {
        Self
    }

    #[pyo3(signature = (command, cwd=None))]
    fn execute(&self, py: Python<'_>, command: &str, cwd: Option<&str>) -> PyResult<String> {
        let tool = alp_tools::builtin::shell::ShellExecTool;
        let mut params = serde_json::json!({"command": command});
        if let Some(cwd) = cwd {
            params["cwd"] = serde_json::Value::String(cwd.to_string());
        }
        run_tool_output(py, &tool, params)
    }
}

#[pyclass(name = "HttpRequestTool")]
pub struct PyHttpRequestTool;

#[pymethods]
impl PyHttpRequestTool {
    #[new]
    fn new() -> Self {
        Self
    }

    #[pyo3(signature = (url, method="GET", body=None))]
    fn execute(
        &self,
        py: Python<'_>,
        url: &str,
        method: &str,
        body: Option<&str>,
    ) -> PyResult<String> {
        let tool = alp_tools::builtin::http_tools::HttpRequestTool;
        let mut params = serde_json::json!({"url": url, "method": method});
        if let Some(body) = body {
            params["body"] = serde_json::Value::String(body.to_string());
        }
        run_tool_output(py, &tool, params)
    }
}

#[pyclass(name = "GitStatusTool")]
pub struct PyGitStatusTool;

#[pymethods]
impl PyGitStatusTool {
    #[new]
    fn new() -> Self {
        Self
    }

    #[pyo3(signature = (cwd=None))]
    fn execute(&self, py: Python<'_>, cwd: Option<&str>) -> PyResult<String> {
        let tool = alp_tools::builtin::git_tools::GitStatusTool;
        let mut params = serde_json::json!({});
        if let Some(cwd) = cwd {
            params["cwd"] = serde_json::Value::String(cwd.to_string());
        }
        run_tool_output(py, &tool, params)
    }
}

#[pyclass(name = "GitDiffTool")]
pub struct PyGitDiffTool;

#[pymethods]
impl PyGitDiffTool {
    #[new]
    fn new() -> Self {
        Self
    }

    #[pyo3(signature = (cwd=None))]
    fn execute(&self, py: Python<'_>, cwd: Option<&str>) -> PyResult<String> {
        let tool = alp_tools::builtin::git_tools::GitDiffTool;
        let mut params = serde_json::json!({});
        if let Some(cwd) = cwd {
            params["cwd"] = serde_json::Value::String(cwd.to_string());
        }
        run_tool_output(py, &tool, params)
    }
}

#[pyclass(name = "GitLogTool")]
pub struct PyGitLogTool;

#[pymethods]
impl PyGitLogTool {
    #[new]
    fn new() -> Self {
        Self
    }

    #[pyo3(signature = (cwd=None, count=None))]
    fn execute(&self, py: Python<'_>, cwd: Option<&str>, count: Option<u32>) -> PyResult<String> {
        let tool = alp_tools::builtin::git_tools::GitLogTool;
        let mut params = serde_json::json!({});
        if let Some(cwd) = cwd {
            params["cwd"] = serde_json::Value::String(cwd.to_string());
        }
        if let Some(count) = count {
            params["count"] = serde_json::Value::Number(count.into());
        }
        run_tool_output(py, &tool, params)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn failed_tool_runs_are_errors_not_output() {
        // A refused write used to come back as an ordinary string, so the
        // Python `file_write` tool reported success.
        let dir = std::env::temp_dir().join("alp-python-tool-output");
        let path = dir.join(".env");
        let refused = alp_tools::builtin::file_tools::FileWriteTool
            .execute(&serde_json::json!({
                "path": path.to_string_lossy(),
                "content": "SECRET=1",
            }))
            .unwrap();
        let error = tool_output(refused).unwrap_err();
        assert!(error.contains("sensitive file"), "{error}");
        assert!(!path.exists());

        let thought = alp_tools::builtin::think::ThinkTool
            .execute(&serde_json::json!({"thought": "plan"}))
            .unwrap();
        assert_eq!(tool_output(thought), Ok("plan".to_string()));
    }
}
