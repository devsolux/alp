//! Git tools — status, diff, log.

use crate::traits::BaseTool;
use alp_core::{ALPError, ToolResult, ToolSpec};
use serde_json::Value;
use std::collections::HashMap;
use std::process::Command;
use std::sync::LazyLock;

fn run_git(args: &[&str], cwd: Option<&str>) -> Result<String, String> {
    let mut cmd = Command::new("git");
    cmd.args(args);
    if let Some(dir) = cwd {
        cmd.current_dir(dir);
    }
    match cmd.output() {
        Ok(output) => {
            if output.status.success() {
                Ok(String::from_utf8_lossy(&output.stdout).to_string())
            } else {
                Err(String::from_utf8_lossy(&output.stderr).to_string())
            }
        }
        Err(e) => Err(format!("Failed to run git: {e}")),
    }
}

macro_rules! git_tool {
    ($struct_name:ident, $tool_id:expr_2021, $desc:expr_2021, $git_cmd:expr_2021) => {
        static $struct_name: LazyLock<ToolSpec> = LazyLock::new(|| ToolSpec {
            name: $tool_id.into(),
            description: $desc.into(),
            parameters: serde_json::json!({
                "type": "object",
                "properties": {
                    "cwd": { "type": "string", "description": "Repository directory (optional)" }
                }
            }),
            category: "git".into(),
            cost_estimate: 0.0,
            latency_estimate: 0.0,
            requires_confirmation: false,
            timeout_seconds: 10.0,
            required_capabilities: vec!["file:read".into()],
            metadata: HashMap::new(),
        });
    };
}

git_tool!(GIT_STATUS_SPEC, "git_status", "Show git status", "status");
git_tool!(GIT_DIFF_SPEC, "git_diff", "Show git diff", "diff");

static GIT_LOG_SPEC: LazyLock<ToolSpec> = LazyLock::new(|| ToolSpec {
    name: "git_log".into(),
    description: "Show git log".into(),
    parameters: serde_json::json!({
        "type": "object",
        "properties": {
            "cwd": { "type": "string", "description": "Repository directory (optional)" },
            "count": { "type": "integer", "description": "Number of commits to show (default 10)" }
        }
    }),
    category: "git".into(),
    cost_estimate: 0.0,
    latency_estimate: 0.0,
    requires_confirmation: false,
    timeout_seconds: 10.0,
    required_capabilities: vec!["file:read".into()],
    metadata: HashMap::new(),
});

pub struct GitStatusTool;
impl BaseTool for GitStatusTool {
    fn tool_id(&self) -> &str {
        "git_status"
    }
    fn spec(&self) -> &ToolSpec {
        &GIT_STATUS_SPEC
    }
    fn execute(&self, params: &Value) -> Result<ToolResult, ALPError> {
        let cwd = params["cwd"].as_str();
        match run_git(&["status", "--short"], cwd) {
            Ok(output) => Ok(ToolResult::success("git_status", output)),
            Err(e) => Ok(ToolResult::failure("git_status", e)),
        }
    }
}

pub struct GitDiffTool;
impl BaseTool for GitDiffTool {
    fn tool_id(&self) -> &str {
        "git_diff"
    }
    fn spec(&self) -> &ToolSpec {
        &GIT_DIFF_SPEC
    }
    fn execute(&self, params: &Value) -> Result<ToolResult, ALPError> {
        let cwd = params["cwd"].as_str();
        match run_git(&["diff"], cwd) {
            Ok(output) => Ok(ToolResult::success("git_diff", output)),
            Err(e) => Ok(ToolResult::failure("git_diff", e)),
        }
    }
}

pub struct GitLogTool;
impl BaseTool for GitLogTool {
    fn tool_id(&self) -> &str {
        "git_log"
    }
    fn spec(&self) -> &ToolSpec {
        &GIT_LOG_SPEC
    }
    fn execute(&self, params: &Value) -> Result<ToolResult, ALPError> {
        let cwd = params["cwd"].as_str();
        // `count` is the key the PyO3 binding, the rig adapter and the
        // Python tool use; a non-integer or negative value keeps the default.
        let count = params["count"].as_u64().unwrap_or(10);
        match run_git(&["log", "--oneline", &format!("-{count}")], cwd) {
            Ok(output) => Ok(ToolResult::success("git_log", output)),
            Err(e) => Ok(ToolResult::failure("git_log", e)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn git(dir: &std::path::Path, args: &[&str]) {
        let status = Command::new("git")
            .args(args)
            .current_dir(dir)
            .status()
            .unwrap();
        assert!(status.success(), "git {args:?} failed");
    }

    #[test]
    fn test_git_log_honours_count() {
        let dir = tempfile::tempdir().unwrap();
        git(dir.path(), &["init", "-q"]);
        for message in ["one", "two", "three"] {
            git(
                dir.path(),
                &[
                    "-c",
                    "user.name=ALP",
                    "-c",
                    "user.email=alp@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-q",
                    "--allow-empty",
                    "-m",
                    message,
                ],
            );
        }
        let cwd = dir.path().to_str().unwrap();

        let result = GitLogTool
            .execute(&serde_json::json!({"cwd": cwd, "count": 2}))
            .unwrap();
        assert!(result.success, "{}", result.content);
        assert_eq!(result.content.lines().count(), 2, "{}", result.content);

        let default = GitLogTool
            .execute(&serde_json::json!({"cwd": cwd}))
            .unwrap();
        assert_eq!(default.content.lines().count(), 3, "{}", default.content);
    }

    #[test]
    fn test_git_log_spec_advertises_count() {
        assert_eq!(
            GitLogTool.spec().parameters["properties"]["count"]["type"],
            "integer"
        );
    }
}
