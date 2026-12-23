//! Rig tool adapters — typed Args structs implementing rig's `Tool` trait.
//!
//! Each builtin tool gets a rig adapter whose parameter schema is derived from
//! its `Args` type (`schemars::JsonSchema`) by `rig_core::tool::args_schema`.

use crate::traits::BaseTool;
use rig_core::tool::{Tool as RigTool, ToolContext, ToolExecutionError, args_schema};
use schemars::JsonSchema;
use serde::Deserialize;

/// The output of a successful run, or the failure message of a failed one.
fn execute<T: BaseTool>(tool: &T, params: &serde_json::Value) -> Result<String, String> {
    let result = tool.execute(params).map_err(|e| e.to_string())?;
    if result.success {
        Ok(result.content)
    } else {
        Err(result.content)
    }
}

/// [`execute`] on tokio's blocking pool. The file, shell, git and HTTP
/// tools block the calling thread, and the HTTP tool's blocking reqwest
/// client panics outright when it runs on an async runtime thread.
async fn execute_blocking<T>(tool: T, params: serde_json::Value) -> Result<String, String>
where
    T: BaseTool + 'static,
{
    tokio::task::spawn_blocking(move || execute(&tool, &params))
        .await
        .map_err(|e| e.to_string())?
}

/// `error` with its message shown to the model. By default rig shows only
/// "the tool failed", so the model could not correct its call.
fn readable_error<E>(error: E) -> ToolExecutionError
where
    E: std::error::Error + Send + Sync + 'static,
{
    ToolExecutionError::other(error.to_string()).with_source(error)
}

// ---------------------------------------------------------------------------
// Calculator
// ---------------------------------------------------------------------------

#[derive(Deserialize, JsonSchema)]
pub struct CalculatorArgs {
    /// Mathematical expression to evaluate.
    pub expression: String,
}

#[derive(Debug, thiserror::Error)]
#[error("Calculator error: {0}")]
pub struct CalculatorError(String);

pub struct RigCalculatorTool;

impl RigTool for RigCalculatorTool {
    type Error = CalculatorError;
    type Args = CalculatorArgs;
    type Output = String;

    const NAME: &'static str = "calculator";

    fn description(&self) -> String {
        "Evaluate a mathematical expression".into()
    }

    fn parameters(&self) -> serde_json::Value {
        args_schema::<CalculatorArgs>()
    }

    fn map_error(&self, error: Self::Error) -> ToolExecutionError {
        readable_error(error)
    }

    async fn call(
        &self,
        _context: &mut ToolContext,
        args: Self::Args,
    ) -> Result<Self::Output, Self::Error> {
        use crate::builtin::calculator::CalculatorTool;
        let params = serde_json::json!({"expression": args.expression});
        execute(&CalculatorTool, &params).map_err(CalculatorError)
    }
}

// ---------------------------------------------------------------------------
// Think
// ---------------------------------------------------------------------------

#[derive(Deserialize, JsonSchema)]
pub struct ThinkArgs {
    /// Internal reasoning thought to record.
    pub thought: String,
}

#[derive(Debug, thiserror::Error)]
#[error("Think error: {0}")]
pub struct ThinkError(String);

pub struct RigThinkTool;

impl RigTool for RigThinkTool {
    type Error = ThinkError;
    type Args = ThinkArgs;
    type Output = String;

    const NAME: &'static str = "think";

    fn description(&self) -> String {
        "Record an internal reasoning step".into()
    }

    fn parameters(&self) -> serde_json::Value {
        args_schema::<ThinkArgs>()
    }

    fn map_error(&self, error: Self::Error) -> ToolExecutionError {
        readable_error(error)
    }

    async fn call(
        &self,
        _context: &mut ToolContext,
        args: Self::Args,
    ) -> Result<Self::Output, Self::Error> {
        use crate::builtin::think::ThinkTool;
        let params = serde_json::json!({"thought": args.thought});
        execute(&ThinkTool, &params).map_err(ThinkError)
    }
}

// ---------------------------------------------------------------------------
// FileRead
// ---------------------------------------------------------------------------

#[derive(Deserialize, JsonSchema)]
pub struct FileReadArgs {
    /// Path to the file to read.
    pub path: String,
}

#[derive(Debug, thiserror::Error)]
#[error("FileRead error: {0}")]
pub struct FileReadError(String);

pub struct RigFileReadTool;

impl RigTool for RigFileReadTool {
    type Error = FileReadError;
    type Args = FileReadArgs;
    type Output = String;

    const NAME: &'static str = "file_read";

    fn description(&self) -> String {
        "Read the contents of a file".into()
    }

    fn parameters(&self) -> serde_json::Value {
        args_schema::<FileReadArgs>()
    }

    fn map_error(&self, error: Self::Error) -> ToolExecutionError {
        readable_error(error)
    }

    async fn call(
        &self,
        _context: &mut ToolContext,
        args: Self::Args,
    ) -> Result<Self::Output, Self::Error> {
        use crate::builtin::file_tools::FileReadTool;
        let params = serde_json::json!({"path": args.path});
        execute_blocking(FileReadTool, params)
            .await
            .map_err(FileReadError)
    }
}

// ---------------------------------------------------------------------------
// FileWrite
// ---------------------------------------------------------------------------

#[derive(Deserialize, JsonSchema)]
pub struct FileWriteArgs {
    /// Path to the file to write.
    pub path: String,
    /// Content to write to the file.
    pub content: String,
}

#[derive(Debug, thiserror::Error)]
#[error("FileWrite error: {0}")]
pub struct FileWriteError(String);

pub struct RigFileWriteTool;

impl RigTool for RigFileWriteTool {
    type Error = FileWriteError;
    type Args = FileWriteArgs;
    type Output = String;

    const NAME: &'static str = "file_write";

    fn description(&self) -> String {
        "Write content to a file".into()
    }

    fn parameters(&self) -> serde_json::Value {
        args_schema::<FileWriteArgs>()
    }

    fn map_error(&self, error: Self::Error) -> ToolExecutionError {
        readable_error(error)
    }

    async fn call(
        &self,
        _context: &mut ToolContext,
        args: Self::Args,
    ) -> Result<Self::Output, Self::Error> {
        use crate::builtin::file_tools::FileWriteTool;
        let params = serde_json::json!({"path": args.path, "content": args.content});
        execute_blocking(FileWriteTool, params)
            .await
            .map_err(FileWriteError)
    }
}

// ---------------------------------------------------------------------------
// ShellExec
// ---------------------------------------------------------------------------

#[derive(Deserialize, JsonSchema)]
pub struct ShellExecArgs {
    /// Shell command to execute.
    pub command: String,
    /// Optional working directory.
    pub cwd: Option<String>,
}

#[derive(Debug, thiserror::Error)]
#[error("ShellExec error: {0}")]
pub struct ShellExecError(String);

pub struct RigShellExecTool;

impl RigTool for RigShellExecTool {
    type Error = ShellExecError;
    type Args = ShellExecArgs;
    type Output = String;

    const NAME: &'static str = "shell_exec";

    fn description(&self) -> String {
        "Execute a shell command".into()
    }

    fn parameters(&self) -> serde_json::Value {
        args_schema::<ShellExecArgs>()
    }

    fn map_error(&self, error: Self::Error) -> ToolExecutionError {
        readable_error(error)
    }

    async fn call(
        &self,
        _context: &mut ToolContext,
        args: Self::Args,
    ) -> Result<Self::Output, Self::Error> {
        use crate::builtin::shell::ShellExecTool;
        let mut params = serde_json::json!({"command": args.command});
        if let Some(cwd) = args.cwd {
            params["cwd"] = serde_json::Value::String(cwd);
        }
        execute_blocking(ShellExecTool, params)
            .await
            .map_err(ShellExecError)
    }
}

// ---------------------------------------------------------------------------
// HttpRequest
// ---------------------------------------------------------------------------

#[derive(Deserialize, JsonSchema)]
pub struct HttpRequestArgs {
    /// URL to send the request to.
    pub url: String,
    /// HTTP method (GET, POST, PUT, DELETE, PATCH). Defaults to GET.
    pub method: Option<String>,
    /// Optional request body (JSON string).
    pub body: Option<String>,
    /// Optional request headers as JSON object.
    pub headers: Option<serde_json::Value>,
}

#[derive(Debug, thiserror::Error)]
#[error("HttpRequest error: {0}")]
pub struct HttpRequestError(String);

pub struct RigHttpRequestTool;

impl RigTool for RigHttpRequestTool {
    type Error = HttpRequestError;
    type Args = HttpRequestArgs;
    type Output = String;

    const NAME: &'static str = "http_request";

    fn description(&self) -> String {
        "Send an HTTP request".into()
    }

    fn parameters(&self) -> serde_json::Value {
        args_schema::<HttpRequestArgs>()
    }

    fn map_error(&self, error: Self::Error) -> ToolExecutionError {
        readable_error(error)
    }

    async fn call(
        &self,
        _context: &mut ToolContext,
        args: Self::Args,
    ) -> Result<Self::Output, Self::Error> {
        use crate::builtin::http_tools::HttpRequestTool;
        let mut params = serde_json::json!({"url": args.url});
        if let Some(method) = args.method {
            params["method"] = serde_json::Value::String(method);
        }
        if let Some(body) = args.body {
            params["body"] = serde_json::Value::String(body);
        }
        if let Some(headers) = args.headers {
            params["headers"] = headers;
        }
        execute_blocking(HttpRequestTool, params)
            .await
            .map_err(HttpRequestError)
    }
}

// ---------------------------------------------------------------------------
// Git tools
// ---------------------------------------------------------------------------

#[derive(Deserialize, JsonSchema)]
pub struct GitStatusArgs {
    /// Optional working directory for git.
    pub cwd: Option<String>,
}

#[derive(Debug, thiserror::Error)]
#[error("GitStatus error: {0}")]
pub struct GitStatusError(String);

pub struct RigGitStatusTool;

impl RigTool for RigGitStatusTool {
    type Error = GitStatusError;
    type Args = GitStatusArgs;
    type Output = String;

    const NAME: &'static str = "git_status";

    fn description(&self) -> String {
        "Show git working tree status".into()
    }

    fn parameters(&self) -> serde_json::Value {
        args_schema::<GitStatusArgs>()
    }

    fn map_error(&self, error: Self::Error) -> ToolExecutionError {
        readable_error(error)
    }

    async fn call(
        &self,
        _context: &mut ToolContext,
        args: Self::Args,
    ) -> Result<Self::Output, Self::Error> {
        use crate::builtin::git_tools::GitStatusTool;
        let mut params = serde_json::json!({});
        if let Some(cwd) = args.cwd {
            params["cwd"] = serde_json::Value::String(cwd);
        }
        execute_blocking(GitStatusTool, params)
            .await
            .map_err(GitStatusError)
    }
}

#[derive(Deserialize, JsonSchema)]
pub struct GitDiffArgs {
    /// Optional working directory for git.
    pub cwd: Option<String>,
}

#[derive(Debug, thiserror::Error)]
#[error("GitDiff error: {0}")]
pub struct GitDiffError(String);

pub struct RigGitDiffTool;

impl RigTool for RigGitDiffTool {
    type Error = GitDiffError;
    type Args = GitDiffArgs;
    type Output = String;

    const NAME: &'static str = "git_diff";

    fn description(&self) -> String {
        "Show git diff of changes".into()
    }

    fn parameters(&self) -> serde_json::Value {
        args_schema::<GitDiffArgs>()
    }

    fn map_error(&self, error: Self::Error) -> ToolExecutionError {
        readable_error(error)
    }

    async fn call(
        &self,
        _context: &mut ToolContext,
        args: Self::Args,
    ) -> Result<Self::Output, Self::Error> {
        use crate::builtin::git_tools::GitDiffTool;
        let mut params = serde_json::json!({});
        if let Some(cwd) = args.cwd {
            params["cwd"] = serde_json::Value::String(cwd);
        }
        execute_blocking(GitDiffTool, params)
            .await
            .map_err(GitDiffError)
    }
}

#[derive(Deserialize, JsonSchema)]
pub struct GitLogArgs {
    /// Optional working directory for git.
    pub cwd: Option<String>,
    /// Number of commits to show.
    pub count: Option<u32>,
}

#[derive(Debug, thiserror::Error)]
#[error("GitLog error: {0}")]
pub struct GitLogError(String);

pub struct RigGitLogTool;

impl RigTool for RigGitLogTool {
    type Error = GitLogError;
    type Args = GitLogArgs;
    type Output = String;

    const NAME: &'static str = "git_log";

    fn description(&self) -> String {
        "Show git commit log".into()
    }

    fn parameters(&self) -> serde_json::Value {
        args_schema::<GitLogArgs>()
    }

    fn map_error(&self, error: Self::Error) -> ToolExecutionError {
        readable_error(error)
    }

    async fn call(
        &self,
        _context: &mut ToolContext,
        args: Self::Args,
    ) -> Result<Self::Output, Self::Error> {
        use crate::builtin::git_tools::GitLogTool;
        let mut params = serde_json::json!({});
        if let Some(cwd) = args.cwd {
            params["cwd"] = serde_json::Value::String(cwd);
        }
        if let Some(count) = args.count {
            params["count"] = serde_json::Value::Number(count.into());
        }
        execute_blocking(GitLogTool, params)
            .await
            .map_err(GitLogError)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rig_core::tool::tool_definition;

    #[test]
    fn test_definition_name_and_description() {
        let definition = tool_definition(&RigCalculatorTool);
        assert_eq!(definition.name.as_str(), "calculator");
        assert_eq!(definition.description, "Evaluate a mathematical expression");
        assert_eq!(tool_definition(&RigGitLogTool).name.as_str(), "git_log");
    }

    #[test]
    fn test_parameters_follow_args_type() {
        let schema = RigShellExecTool.parameters();
        assert_eq!(schema["type"], "object");
        assert_eq!(schema["required"], serde_json::json!(["command"]));
        assert_eq!(schema["properties"]["command"]["type"], "string");
        assert_eq!(
            schema["properties"]["command"]["description"],
            "Shell command to execute."
        );
        assert_eq!(schema["properties"]["cwd"]["type"], "string");
        assert_eq!(schema["additionalProperties"], false);
    }

    #[test]
    fn test_every_adapter_has_object_parameters() {
        for schema in [
            RigCalculatorTool.parameters(),
            RigThinkTool.parameters(),
            RigFileReadTool.parameters(),
            RigFileWriteTool.parameters(),
            RigShellExecTool.parameters(),
            RigHttpRequestTool.parameters(),
            RigGitStatusTool.parameters(),
            RigGitDiffTool.parameters(),
            RigGitLogTool.parameters(),
        ] {
            assert_eq!(schema["type"], "object");
            assert!(schema["properties"].is_object());
        }
    }

    #[tokio::test]
    async fn test_calculator_call() {
        let output = RigCalculatorTool
            .call(
                &mut ToolContext::default(),
                CalculatorArgs {
                    expression: "2 + 2".into(),
                },
            )
            .await
            .unwrap();
        assert_eq!(output, "4");
    }

    #[tokio::test]
    async fn test_think_call() {
        let output = RigThinkTool
            .call(
                &mut ToolContext::default(),
                ThinkArgs {
                    thought: "check the units".into(),
                },
            )
            .await
            .unwrap();
        assert_eq!(output, "check the units");
    }

    #[tokio::test]
    async fn test_file_read_call() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("notes.txt");
        std::fs::write(&path, "hello").unwrap();
        let output = RigFileReadTool
            .call(
                &mut ToolContext::default(),
                FileReadArgs {
                    path: path.to_string_lossy().into_owned(),
                },
            )
            .await
            .unwrap();
        assert_eq!(output, "hello");
    }

    #[tokio::test]
    async fn test_http_call_inside_runtime_does_not_panic() {
        // A blocking reqwest client on the runtime thread panics ("Cannot drop
        // a runtime in a context where blocking is not allowed") as soon as
        // it sends a request. A public IP passes the SSRF
        // check; reqwest then refuses the scheme without touching the network.
        let error = RigHttpRequestTool
            .call(
                &mut ToolContext::default(),
                HttpRequestArgs {
                    url: "ftp://8.8.8.8/".into(),
                    method: None,
                    body: None,
                    headers: None,
                },
            )
            .await
            .unwrap_err()
            .to_string();
        assert!(error.contains("Request failed"), "{error}");
    }

    #[test]
    fn test_args_decode_from_model_json() {
        let args: GitLogArgs =
            rig_core::tool::decode_args(&serde_json::json!({"count": 5})).unwrap();
        assert_eq!(args.count, Some(5));
        assert!(args.cwd.is_none());
    }

    #[tokio::test]
    async fn test_a_failed_run_is_an_error_the_model_can_read() {
        // A failed run used to come back as ordinary output, so rig recorded
        // it as a success.
        let error = RigCalculatorTool
            .call(
                &mut ToolContext::default(),
                CalculatorArgs {
                    expression: "2 +".into(),
                },
            )
            .await
            .unwrap_err();
        let failure = RigCalculatorTool.map_error(error);
        let shown = failure.model_output().as_text().unwrap();
        assert!(shown.contains("Error evaluating '2 +'"), "{shown}");

        let error = RigFileReadTool
            .call(
                &mut ToolContext::default(),
                FileReadArgs {
                    path: "/nonexistent-alp-dir/notes.txt".into(),
                },
            )
            .await
            .unwrap_err();
        let failure = RigFileReadTool.map_error(error);
        let shown = failure.model_output().as_text().unwrap();
        assert!(shown.contains("/nonexistent-alp-dir/notes.txt"), "{shown}");
    }
}
