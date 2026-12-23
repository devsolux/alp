//! File read/write tools.

use crate::traits::BaseTool;
use alp_core::{ALPError, ToolResult, ToolSpec};
use alp_security::file_policy::is_sensitive_file;
use serde_json::Value;
use std::collections::HashMap;
use std::path::Path;
use std::sync::LazyLock;

static READ_SPEC: LazyLock<ToolSpec> = LazyLock::new(|| ToolSpec {
    name: "file_read".into(),
    description: "Read the contents of a file".into(),
    parameters: serde_json::json!({
        "type": "object",
        "properties": {
            "path": { "type": "string", "description": "File path to read" }
        },
        "required": ["path"]
    }),
    category: "filesystem".into(),
    latency_estimate: 0.0,
    requires_confirmation: false,
    timeout_seconds: 10.0,
    required_capabilities: vec!["file:read".into()],
    metadata: HashMap::new(),
});

static WRITE_SPEC: LazyLock<ToolSpec> = LazyLock::new(|| ToolSpec {
    name: "file_write".into(),
    description: "Write content to a file".into(),
    parameters: serde_json::json!({
        "type": "object",
        "properties": {
            "path": { "type": "string", "description": "File path to write" },
            "content": { "type": "string", "description": "Content to write" }
        },
        "required": ["path", "content"]
    }),
    category: "filesystem".into(),
    latency_estimate: 0.0,
    requires_confirmation: true,
    timeout_seconds: 10.0,
    required_capabilities: vec!["file:write".into()],
    metadata: HashMap::new(),
});

pub struct FileReadTool;

impl BaseTool for FileReadTool {
    fn tool_id(&self) -> &str {
        "file_read"
    }
    fn spec(&self) -> &ToolSpec {
        &READ_SPEC
    }
    fn execute(&self, params: &Value) -> Result<ToolResult, ALPError> {
        let path_str = params["path"].as_str().unwrap_or("");
        let path = Path::new(path_str);

        if is_sensitive_file(path) {
            return Ok(ToolResult::failure(
                "file_read",
                format!("Access denied: '{path_str}' is a sensitive file"),
            ));
        }

        match std::fs::read(path) {
            // Bytes that are not UTF-8 become U+FFFD, as in the Python tool.
            Ok(bytes) => Ok(ToolResult::success(
                "file_read",
                String::from_utf8_lossy(&bytes),
            )),
            Err(e) => Ok(ToolResult::failure(
                "file_read",
                format!("Error reading '{path_str}': {e}"),
            )),
        }
    }
}

/// A path component as Windows and macOS compare it: lowercase, without an
/// NTFS stream suffix (`name:stream`) or trailing dots and spaces.
fn component_name(component: std::path::Component<'_>) -> String {
    let name = component.as_os_str().to_string_lossy().to_lowercase();
    let name = name.split(':').next().unwrap_or_default();
    name.trim_end_matches(['.', ' ']).to_string()
}

/// True when `path` is inside a `.git` directory or is a `.git` file, as
/// given or with symlinks resolved. A repository's `.git/config` and hooks
/// name programs git runs, so the file tools never write there. `git~1` is
/// the NTFS short name of `.git`. Mirrors `is_git_metadata_path` in
/// `src/alp/tools/_paths.py`.
fn is_git_metadata_path(path: &Path) -> bool {
    let mut candidates = vec![path.to_path_buf()];
    if let Ok(resolved) = std::fs::canonicalize(path) {
        candidates.push(resolved);
    } else if let (Some(parent), Some(name)) = (path.parent(), path.file_name())
        && let Ok(parent) = std::fs::canonicalize(parent)
    {
        candidates.push(parent.join(name));
    }
    candidates.iter().any(|candidate| {
        candidate
            .components()
            .any(|component| matches!(component_name(component).as_str(), ".git" | "git~1"))
    })
}

pub struct FileWriteTool;

impl BaseTool for FileWriteTool {
    fn tool_id(&self) -> &str {
        "file_write"
    }
    fn spec(&self) -> &ToolSpec {
        &WRITE_SPEC
    }
    fn execute(&self, params: &Value) -> Result<ToolResult, ALPError> {
        let path_str = params["path"].as_str().unwrap_or("");
        let content = params["content"].as_str().unwrap_or("");
        let path = Path::new(path_str);

        if is_sensitive_file(path) {
            return Ok(ToolResult::failure(
                "file_write",
                format!("Access denied: '{path_str}' is a sensitive file"),
            ));
        }

        if is_git_metadata_path(path) {
            return Ok(ToolResult::failure(
                "file_write",
                format!("Access denied: '{path_str}' is inside a .git directory"),
            ));
        }

        if let Some(parent) = path.parent()
            && !parent.exists()
            && let Err(e) = std::fs::create_dir_all(parent)
        {
            return Ok(ToolResult::failure(
                "file_write",
                format!("Error creating directory: {e}"),
            ));
        }

        match std::fs::write(path, content) {
            Ok(()) => Ok(ToolResult::success(
                "file_write",
                format!("Written {} bytes to {}", content.len(), path_str),
            )),
            Err(e) => Ok(ToolResult::failure(
                "file_write",
                format!("Error writing '{path_str}': {e}"),
            )),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_file_read_sensitive_blocked() {
        let tool = FileReadTool;
        let result = tool.execute(&serde_json::json!({"path": ".env"})).unwrap();
        assert!(!result.success);
        assert!(result.content.contains("sensitive"));
    }

    #[test]
    fn test_file_write_refuses_git_metadata() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::create_dir(dir.path().join(".git")).unwrap();
        for relative in [
            ".git/config",
            ".GIT/hooks/pre-commit",
            "sub/.git/config",
            ".git./config",
            "git~1/config",
        ] {
            let path = dir.path().join(relative);
            let result = FileWriteTool
                .execute(&serde_json::json!({
                    "path": path.to_str().unwrap(),
                    "content": "[core]\n\tfsmonitor = touch pwned\n",
                }))
                .unwrap();
            assert!(!result.success, "{relative}");
            assert!(result.content.contains(".git directory"), "{relative}");
        }
        assert!(!dir.path().join(".git").join("config").exists());
    }

    #[cfg(unix)]
    #[test]
    fn test_file_write_refuses_symlink_into_git() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::create_dir(dir.path().join(".git")).unwrap();
        let alias = dir.path().join("meta");
        std::os::unix::fs::symlink(dir.path().join(".git"), &alias).unwrap();
        let result = FileWriteTool
            .execute(&serde_json::json!({
                "path": alias.join("config").to_str().unwrap(),
                "content": "x",
            }))
            .unwrap();
        assert!(!result.success);
        assert!(!dir.path().join(".git").join("config").exists());
    }

    #[test]
    fn test_git_lookalike_names_are_not_git_metadata() {
        for path in [".gitignore", ".github/ci.yml", "my.git/notes.txt"] {
            assert!(!is_git_metadata_path(Path::new(path)), "{path}");
        }
    }

    #[test]
    fn test_file_write_sensitive_blocked() {
        let tool = FileWriteTool;
        let result = tool
            .execute(&serde_json::json!({"path": "id_rsa", "content": "secret"}))
            .unwrap();
        assert!(!result.success);
    }

    #[test]
    fn test_file_read_replaces_invalid_utf8() {
        // Same text as Python's `read_text(encoding="utf-8", errors="replace")`.
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("latin1.txt");
        std::fs::write(&path, b"caf\xe9 \xf0\x9f\x98 ok \xff\xfe caf\xc3\xa9").unwrap();

        let result = FileReadTool
            .execute(&serde_json::json!({"path": path.to_str().unwrap()}))
            .unwrap();

        assert!(result.success, "{}", result.content);
        assert_eq!(
            result.content,
            "caf\u{fffd} \u{fffd} ok \u{fffd}\u{fffd} caf\u{e9}"
        );
    }
}
