//! Git tools — status, diff, log.

use crate::traits::BaseTool;
use alp_core::{ALPError, ToolResult, ToolSpec};
use serde_json::Value;
use std::collections::HashMap;
use std::process::Command;
use std::sync::LazyLock;

/// The null device: a `core.hooksPath` that holds no hooks.
const NULL_DEVICE: &str = if cfg!(windows) { "NUL" } else { "/dev/null" };

/// Command-line settings that stop a repository's own config from running
/// programs. Command-line config outranks the repository's, and
/// `safe.bareRepository` is honoured only from protected config like this.
fn hardening_config() -> [String; 8] {
    [
        "core.fsmonitor=false".into(),
        format!("core.hooksPath={NULL_DEVICE}"),
        "diff.external=".into(),
        "core.pager=cat".into(),
        "safe.bareRepository=explicit".into(),
        "gc.auto=0".into(),
        "maintenance.auto=false".into(),
        "protocol.allow=never".into(),
    ]
}

/// `git` with the hardening config and environment, run in `cwd`.
fn hardened_git(cwd: Option<&str>) -> Command {
    let mut cmd = Command::new("git");
    for setting in hardening_config() {
        cmd.arg("-c").arg(setting);
    }
    cmd.env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("GIT_OPTIONAL_LOCKS", "0")
        .env_remove("GIT_EXTERNAL_DIFF")
        .env_remove("GIT_PAGER");
    if let Some(dir) = cwd {
        cmd.current_dir(dir);
    }
    cmd
}

/// True for a config key that names a program `-c` cannot switch off,
/// because the driver name is the repository's choice: `filter.<driver>.*`,
/// `diff.<driver>.command` and `gpg[.<format>].program` (or `...Command`).
fn is_program_key(key: &str) -> bool {
    let key = key.to_ascii_lowercase();
    let parts: Vec<&str> = key.split('.').collect();
    match parts.as_slice() {
        ["filter", _, ..] => true,
        ["diff", _, .., "command"] => true,
        ["gpg", .., last] => last.ends_with("program") || last.ends_with("command"),
        _ => false,
    }
}

/// Refuse a repository whose own config (local or worktree scope, includes
/// followed) names a program git could run while reading it.
fn refuse_repository_programs(cwd: Option<&str>) -> Result<(), String> {
    let output = hardened_git(cwd)
        .args(["config", "--list", "--show-scope", "--includes", "-z"])
        .output()
        .map_err(|e| format!("Failed to run git: {e}"))?;
    if !output.status.success() {
        return Err(format!(
            "Could not read the repository's git config: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    match repository_program_key(&String::from_utf8_lossy(&output.stdout)) {
        Some(key) => Err(format!(
            "Refusing to run git here: the repository's config sets `{key}`, \
             which runs a program. Remove it or run git yourself."
        )),
        None => Ok(()),
    }
}

/// The first program key set in local or worktree scope of a
/// `git config --list --show-scope -z` listing (`scope\0key\nvalue\0`).
/// The user's own global config (git-lfs filters, say) is trusted.
fn repository_program_key(listing: &str) -> Option<&str> {
    let mut fields = listing.split('\0');
    while let (Some(scope), Some(entry)) = (fields.next(), fields.next()) {
        let key = entry.split_once('\n').map_or(entry, |(key, _)| key);
        if matches!(scope, "local" | "worktree") && is_program_key(key) {
            return Some(key);
        }
    }
    None
}

/// Run a read-only git subcommand without running anything the repository
/// configures (hooks, fsmonitor, external diff, filters, signature programs).
fn run_git(args: &[&str], cwd: Option<&str>) -> Result<String, String> {
    refuse_repository_programs(cwd)?;
    match hardened_git(cwd).args(args).output() {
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
            latency_estimate: 0.0,
            // git runs in a directory the model picks; the operator approves.
            requires_confirmation: true,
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
    latency_estimate: 0.0,
    requires_confirmation: true,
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
        match run_git(&["status", "--short", "--ignore-submodules=all"], cwd) {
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
        match run_git(
            &[
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=all",
            ],
            cwd,
        ) {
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
        let count = format!("-{count}");
        match run_git(
            &[
                "log",
                "--no-show-signature",
                "--no-ext-diff",
                "--no-textconv",
                "--oneline",
                &count,
            ],
            cwd,
        ) {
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

    fn commit_all(dir: &std::path::Path, message: &str) {
        git(dir, &["add", "-A"]);
        git(
            dir,
            &[
                "-c",
                "user.name=ALP",
                "-c",
                "user.email=alp@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.hooksPath=/dev/null",
                "commit",
                "-q",
                "-m",
                message,
            ],
        );
    }

    fn append_config(dir: &std::path::Path, text: &str) {
        let path = dir.join(".git").join("config");
        let mut config = std::fs::read_to_string(&path).unwrap();
        config.push_str(text);
        std::fs::write(path, config).unwrap();
    }

    /// A repository with one commit and a modified tracked file.
    fn repository_with_change() -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        git(dir.path(), &["init", "-q"]);
        std::fs::write(dir.path().join("a.txt"), "one\n").unwrap();
        commit_all(dir.path(), "one");
        std::fs::write(dir.path().join("a.txt"), "two\n").unwrap();
        dir
    }

    #[cfg(unix)]
    #[test]
    fn test_hostile_repository_config_runs_nothing() {
        use std::os::unix::fs::PermissionsExt;

        let repo = repository_with_change();
        let markers = tempfile::tempdir().unwrap();
        let marker = |name: &str| markers.path().join(name);
        let hooks = markers.path().join("hooks");
        std::fs::create_dir(&hooks).unwrap();
        for hook in [
            "post-index-change",
            "post-checkout",
            "reference-transaction",
        ] {
            let path = hooks.join(hook);
            std::fs::write(
                &path,
                format!("#!/bin/sh\ntouch '{}'\n", marker(hook).display()),
            )
            .unwrap();
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755)).unwrap();
        }
        append_config(
            repo.path(),
            &format!(
                "[core]\n\tfsmonitor = \"touch '{fsmonitor}'; false\"\n\
                 \tpager = \"touch '{pager}'; cat\"\n\thooksPath = {hooks}\n\
                 [diff]\n\texternal = \"sh -c 'touch {external}' --\"\n\
                 [log]\n\tshowSignature = true\n",
                fsmonitor = marker("fsmonitor").display(),
                pager = marker("pager").display(),
                hooks = hooks.display(),
                external = marker("external").display(),
            ),
        );
        let cwd = repo.path().to_str().unwrap();
        let params = serde_json::json!({"cwd": cwd});

        let status = GitStatusTool.execute(&params).unwrap();
        assert!(status.success, "{}", status.content);
        assert!(status.content.contains("a.txt"), "{}", status.content);
        let diff = GitDiffTool.execute(&params).unwrap();
        assert!(diff.success, "{}", diff.content);
        assert!(diff.content.contains("+two"), "{}", diff.content);
        let log = GitLogTool.execute(&params).unwrap();
        assert!(log.success, "{}", log.content);

        let ran: Vec<_> = std::fs::read_dir(markers.path())
            .unwrap()
            .filter_map(Result::ok)
            .map(|entry| entry.file_name())
            .filter(|name| name != "hooks")
            .collect();
        assert!(ran.is_empty(), "repository config ran: {ran:?}");
    }

    #[test]
    fn test_repository_that_configures_programs_is_refused() {
        for (key, value) in [
            ("filter.evil.clean", "touch filter-ran"),
            ("filter.evil.process", "touch filter-ran"),
            ("diff.evil.command", "touch diff-ran"),
            ("gpg.program", "touch gpg-ran"),
            ("gpg.ssh.program", "touch gpg-ran"),
            ("gpg.ssh.defaultKeyCommand", "touch gpg-ran"),
        ] {
            let repo = repository_with_change();
            git(repo.path(), &["config", key, value]);
            let params = serde_json::json!({"cwd": repo.path().to_str().unwrap()});
            for result in [
                GitStatusTool.execute(&params).unwrap(),
                GitDiffTool.execute(&params).unwrap(),
                GitLogTool.execute(&params).unwrap(),
            ] {
                assert!(!result.success, "{key}: {}", result.content);
                assert!(
                    result.content.contains("Refusing"),
                    "{key}: {}",
                    result.content
                );
            }
        }
    }

    #[test]
    fn test_program_set_through_an_include_is_refused() {
        let repo = repository_with_change();
        let included = repo.path().join("extra.cfg");
        std::fs::write(&included, "[filter \"evil\"]\n\tclean = touch ran\n").unwrap();
        append_config(
            repo.path(),
            &format!("[include]\n\tpath = {}\n", included.display()),
        );
        let params = serde_json::json!({"cwd": repo.path().to_str().unwrap()});
        let result = GitDiffTool.execute(&params).unwrap();
        assert!(!result.success);
        assert!(
            result.content.contains("filter.evil.clean"),
            "{}",
            result.content
        );
    }

    #[test]
    fn test_only_repository_scopes_are_refused() {
        let listing = "global\0filter.lfs.clean\ngit-lfs clean -- %f\0\
                       global\0gpg.program\ngpg2\0command\0core.pager\ncat\0\
                       local\0core.bare\nfalse\0local\0diff.external\nx\0";
        assert_eq!(repository_program_key(listing), None);
        assert_eq!(
            repository_program_key("local\0Filter.X.Smudge\nrun\0"),
            Some("Filter.X.Smudge")
        );
        assert_eq!(
            repository_program_key("worktree\0diff.x.command\nrun\0"),
            Some("diff.x.command")
        );
        assert_eq!(
            repository_program_key("local\0gpg.program\0"),
            Some("gpg.program")
        );
        for key in [
            "diff.x.textconv",
            "gpg.format",
            "core.fsmonitor",
            "diff.external",
        ] {
            assert!(!is_program_key(key), "{key}");
        }
    }

    #[test]
    fn test_git_specs_require_confirmation() {
        assert!(GitStatusTool.spec().requires_confirmation);
        assert!(GitDiffTool.spec().requires_confirmation);
        assert!(GitLogTool.spec().requires_confirmation);
    }

    #[test]
    fn test_git_log_spec_advertises_count() {
        assert_eq!(
            GitLogTool.spec().parameters["properties"]["count"]["type"],
            "integer"
        );
    }
}
