//! File sensitivity policy — block access to secrets, credentials, and keys.

use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

static SENSITIVE_PATTERNS: LazyLock<HashSet<&'static str>> = LazyLock::new(|| {
    HashSet::from([
        ".env",
        ".secret",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "id_ecdsa_sk",
        "id_ed25519_sk",
        ".npmrc",
        ".pypirc",
        ".htpasswd",
        ".pgpass",
        ".netrc",
        ".git-credentials",
        "credentials",
        "shadow",
        "gshadow",
        // Plain-text password files
        "pass.txt",
        "password.txt",
        "passwords.txt",
        // ALP's own secrets, wherever its home directory is.
        "operator-token",
        ".vault_key",
        "mcp-secrets.json",
    ])
});

/// Credential files known by where they live rather than by their name.
///
/// Each rule is a path suffix compared per component, case-insensitively:
/// `*` stands for any one component and `*.ext` for any name ending in
/// `.ext`. Keep equal to `SENSITIVE_PATH_SUFFIXES` in
/// `src/alp/security/file_policy.py`.
const SENSITIVE_PATH_SUFFIXES: &[&[&str]] = &[
    // Another process's environment holds its API keys.
    &["proc", "*", "environ"],
    &["proc", "*", "task", "*", "environ"],
    &["gh", "hosts.yml"],
    &[".docker", "config.json"],
    &[".kube", "config"],
    &["gcloud", "application_default_credentials.json"],
    &["gcloud", "credentials.db"],
    &["gcloud", "access_tokens.db"],
    &[".azure", "msal_token_cache.json"],
    &[".azure", "accesstokens.json"],
];

/// Files in ALP's home directory that hold credentials: provider keys in
/// `config.toml` and `credentials.toml`, the vault key, the operator
/// bootstrap token, MCP server secrets and connector OAuth tokens. Paths
/// are relative to the home directory, with the same pattern syntax as
/// [`SENSITIVE_PATH_SUFFIXES`]. Keep equal to `ALP_HOME_SECRETS` in
/// `src/alp/security/file_policy.py`.
const ALP_HOME_SECRETS: &[&[&str]] = &[
    &["config.toml"],
    &["credentials.toml"],
    &[".vault_key"],
    &["operator-token"],
    &["mcp-secrets.json"],
    &["connectors", "*.json"],
];

static SENSITIVE_EXTENSIONS: LazyLock<Vec<&'static str>> = LazyLock::new(|| {
    vec![
        ".env", ".pem", ".key", ".p12", ".pfx", ".jks", ".secrets", ".kdbx",
    ]
});

static SENSITIVE_PREFIXES: LazyLock<Vec<&'static str>> =
    LazyLock::new(|| vec![".env.", "credentials."]);

/// Resolve a path for policy checks without requiring the final target to exist.
///
/// Preserve sensitive intermediate names before canonicalizing, including
/// dangling targets that `canonicalize` cannot resolve.
fn path_for_policy(path: &Path, homes: &[PathBuf]) -> PathBuf {
    let mut candidate = path.to_path_buf();
    for _ in 0..40 {
        let Ok(target) = std::fs::read_link(&candidate) else {
            break;
        };
        candidate = if target.is_absolute() {
            target
        } else {
            candidate
                .parent()
                .unwrap_or_else(|| Path::new(""))
                .join(target)
        };
        if matches_sensitive(&candidate, homes) {
            return candidate;
        }
    }
    canonicalize_existing_part(candidate)
}

/// `path` with its longest existing part canonicalized. A file that is about
/// to be created then still gets its folders' names as they are on disk.
fn canonicalize_existing_part(path: PathBuf) -> PathBuf {
    let path = std::path::absolute(&path).unwrap_or(path);
    for ancestor in path.ancestors() {
        if let (Ok(real), Ok(rest)) = (std::fs::canonicalize(ancestor), path.strip_prefix(ancestor))
        {
            return real.join(rest);
        }
    }
    path
}

/// Return `true` if path or its resolved target matches a sensitive pattern.
pub fn is_sensitive_file(path: &Path) -> bool {
    let homes = alp_homes();
    matches_sensitive(path, &homes)
        || matches_sensitive(&path_for_policy(path, &homes), &homes)
        || std::path::absolute(path).is_ok_and(|absolute| matches_sensitive(&absolute, &homes))
}

fn matches_sensitive(path: &Path, homes: &[PathBuf]) -> bool {
    matches_sensitive_name(path) || matches_sensitive_location(path, homes)
}

/// `text` as a case-insensitive APFS volume compares names. Lowercasing keeps
/// the characters below, which full case folding turns into ASCII letters:
/// `con\u{fb01}g.toml` and `config.toml` are the same file there.
fn fold_case(text: &str) -> String {
    let mut folded = String::with_capacity(text.len());
    for letter in text.to_lowercase().chars() {
        match letter {
            '\u{17f}' => folded.push('s'),
            '\u{df}' => folded.push_str("ss"),
            '\u{fb00}' => folded.push_str("ff"),
            '\u{fb01}' => folded.push_str("fi"),
            '\u{fb02}' => folded.push_str("fl"),
            '\u{fb03}' => folded.push_str("ffi"),
            '\u{fb04}' => folded.push_str("ffl"),
            '\u{fb05}' | '\u{fb06}' => folded.push_str("st"),
            other => folded.push(other),
        }
    }
    folded
}

/// A file name as macOS and Windows compare it: case-folded, without an NTFS
/// stream suffix (`name:stream`) or trailing dots and spaces.
fn comparable_name(name: &str) -> String {
    fold_case(name)
        .split(':')
        .next()
        .unwrap_or_default()
        .trim_end_matches(['.', ' '])
        .to_string()
}

fn comparable_components(path: &Path) -> Vec<String> {
    path.components()
        .map(|component| comparable_name(&component.as_os_str().to_string_lossy()))
        .collect()
}

fn component_matches(pattern: &str, name: &str) -> bool {
    match pattern.strip_prefix('*') {
        Some("") => !name.is_empty(),
        Some(suffix) => name.len() > suffix.len() && name.ends_with(suffix),
        None => pattern == name,
    }
}

fn components_match(patterns: &[&str], names: &[String]) -> bool {
    patterns.len() == names.len()
        && patterns
            .iter()
            .zip(names)
            .all(|(pattern, name)| component_matches(pattern, name))
}

/// A path suffix rule, or an ALP secret under one of `homes`.
fn matches_sensitive_location(path: &Path, homes: &[PathBuf]) -> bool {
    let names = comparable_components(path);
    let suffix_match = SENSITIVE_PATH_SUFFIXES.iter().any(|rule| {
        names.len() >= rule.len() && components_match(rule, &names[names.len() - rule.len()..])
    });
    suffix_match
        || homes.iter().any(|home| {
            let home = comparable_components(home);
            names.len() > home.len()
                && names[..home.len()] == home[..]
                && ALP_HOME_SECRETS
                    .iter()
                    .any(|rule| components_match(rule, &names[home.len()..]))
        })
}

/// ALP's home directory as `alp.core.paths.get_config_dir` resolves it
/// (`$ALP_HOME`, else `$XDG_DATA_HOME/alp`, else `~/.alp`), plus `~/.alp`
/// itself, each as given and with symlinks resolved.
fn alp_homes() -> Vec<PathBuf> {
    let non_empty = |name: &str| std::env::var_os(name).filter(|value| !value.is_empty());
    alp_homes_from(
        non_empty("ALP_HOME").map(PathBuf::from),
        non_empty("XDG_DATA_HOME").map(PathBuf::from),
        std::env::home_dir(),
    )
}

fn alp_homes_from(
    alp_home: Option<PathBuf>,
    xdg_data_home: Option<PathBuf>,
    user_home: Option<PathBuf>,
) -> Vec<PathBuf> {
    // `~/...` expanded against the user's home directory.
    let expand = |path: PathBuf| match (path.strip_prefix("~"), &user_home) {
        (Ok(rest), Some(home)) => home.join(rest),
        _ => path,
    };
    let default = user_home.as_ref().map(|home| home.join(".alp"));
    let configured = alp_home
        .map(expand)
        .or_else(|| xdg_data_home.map(|data| expand(data).join("alp")));
    let mut homes = Vec::new();
    for home in configured.into_iter().chain(default) {
        let home = std::path::absolute(&home).unwrap_or(home);
        if let Ok(resolved) = std::fs::canonicalize(&home) {
            homes.push(resolved);
        }
        homes.push(home);
    }
    homes
}

fn matches_sensitive_name(path: &Path) -> bool {
    let name = match path.file_name().and_then(|n| n.to_str()) {
        Some(n) => n,
        None => return false,
    };
    // Case-insensitive: on macOS and Windows ".ENV" or "Id_Rsa" name the same
    // file as ".env" / "id_rsa". All patterns are lowercase.
    matches_sensitive_basename(&fold_case(name))
        || matches_sensitive_basename(&comparable_name(name))
}

fn matches_sensitive_basename(name: &str) -> bool {
    if SENSITIVE_PATTERNS.contains(name) {
        return true;
    }

    for ext in SENSITIVE_EXTENSIONS.iter() {
        if name.ends_with(ext) {
            return true;
        }
    }

    for prefix in SENSITIVE_PREFIXES.iter() {
        if name.starts_with(prefix) {
            return true;
        }
    }

    false
}

/// Return only non-sensitive paths.
pub fn filter_sensitive_paths<'a>(paths: &'a [&'a Path]) -> Vec<&'a Path> {
    paths
        .iter()
        .filter(|p| !is_sensitive_file(p))
        .copied()
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn symlink_file(target: &Path, alias: &Path) -> bool {
        #[cfg(unix)]
        let result = std::os::unix::fs::symlink(target, alias);
        #[cfg(windows)]
        let result = std::os::windows::fs::symlink_file(target, alias);
        if let Err(error) = result {
            #[cfg(windows)]
            if error.kind() == std::io::ErrorKind::PermissionDenied {
                return false;
            }
            panic!("failed to create test symlink: {error}");
        }
        true
    }

    #[test]
    fn test_case_insensitive_and_extra_names() {
        for name in [
            ".ENV",
            "Id_Rsa",
            "server.PEM",
            "id_ecdsa",
            "id_dsa",
            ".npmrc",
            ".pypirc",
            "vault.KDBX",
            "production.env",
            "PRODUCTION.ENV",
            "id_rsa::$DATA",
            ".npmrc.",
            ".pypirc ",
            "vault.kdbx:backup:$DATA",
            "normal:secret.pem",
            ".Env.Local",
        ] {
            assert!(
                is_sensitive_file(Path::new(&format!("/srv/app/{name}"))),
                "{name} should be sensitive"
            );
        }
        assert!(!is_sensitive_file(Path::new("/srv/app/environment.py")));
        assert!(!is_sensitive_file(Path::new("/srv/app/id_rsa.pub")));
        assert!(!is_sensitive_file(Path::new("/srv/app/id_rsa.pub::$DATA")));
    }

    #[test]
    fn test_plaintext_password_files() {
        for name in [
            "pass.txt",
            "password.txt",
            "passwords.txt",
            "shadow",
            "gshadow",
            "credentials",
            ".git-credentials",
        ] {
            assert!(is_sensitive_file(Path::new(&format!("/srv/app/{name}"))));
        }
        assert!(!is_sensitive_file(Path::new("/home/user/notes.txt")));
    }

    #[test]
    fn test_sensitive_symlink_name_to_ordinary_target() {
        for sensitive_name in [".env", "credentials.json", "server.pem"] {
            for target_exists in [false, true] {
                let dir = tempfile::tempdir().unwrap();
                let target = dir.path().join("notes.txt");
                if target_exists {
                    std::fs::write(&target, "SENSITIVE-SENTINEL").unwrap();
                }
                let alias = dir.path().join(sensitive_name);
                if !symlink_file(Path::new("notes.txt"), &alias) {
                    return;
                }

                assert!(
                    is_sensitive_file(&alias),
                    "{sensitive_name}, exists={target_exists}"
                );
            }
        }
    }

    #[test]
    fn test_relative_symlink_chain() {
        for target_name in [".env", "notes.txt"] {
            for target_exists in [false, true] {
                let dir = tempfile::tempdir().unwrap();
                let target = dir.path().join(target_name);
                if target_exists {
                    std::fs::write(&target, "SENTINEL").unwrap();
                }
                let intermediate = dir.path().join("intermediate.txt");
                let alias = dir.path().join("alias.txt");
                if !symlink_file(Path::new(target_name), &intermediate)
                    || !symlink_file(Path::new("intermediate.txt"), &alias)
                {
                    return;
                }

                assert_eq!(is_sensitive_file(&alias), target_name == ".env");
            }
        }
    }

    #[test]
    fn test_sensitive_intermediate_symlink_to_ordinary_target() {
        for target_exists in [false, true] {
            let dir = tempfile::tempdir().unwrap();
            let target = dir.path().join("notes.txt");
            if target_exists {
                std::fs::write(&target, "SENTINEL").unwrap();
            }
            let intermediate = dir.path().join(".env");
            let alias = dir.path().join("alias.txt");
            if !symlink_file(Path::new("notes.txt"), &intermediate)
                || !symlink_file(Path::new(".env"), &alias)
            {
                return;
            }

            assert!(is_sensitive_file(&alias));
        }
    }

    #[test]
    fn test_sensitive_symlink_loop() {
        let dir = tempfile::tempdir().unwrap();
        let alias = dir.path().join(".env");
        if !symlink_file(Path::new(".env"), &alias) {
            return;
        }

        assert!(is_sensitive_file(&alias));
    }

    #[test]
    fn test_filter_sensitive_aliases() {
        let dir = tempfile::tempdir().unwrap();
        let target = dir.path().join("notes.txt");
        std::fs::write(&target, "SENTINEL").unwrap();
        let protected_alias = dir.path().join(".env");
        let ordinary_alias = dir.path().join("alias.txt");
        let secret = dir.path().join("server.pem");
        std::fs::write(&secret, "SENTINEL").unwrap();
        if !symlink_file(Path::new("notes.txt"), &protected_alias)
            || !symlink_file(Path::new("server.pem"), &ordinary_alias)
        {
            return;
        }

        let paths = [
            protected_alias.as_path(),
            ordinary_alias.as_path(),
            target.as_path(),
        ];
        assert_eq!(filter_sensitive_paths(&paths), vec![target.as_path()]);
    }

    #[test]
    fn test_alp_secret_names_are_sensitive_anywhere() {
        for name in [
            "operator-token",
            ".vault_key",
            "mcp-secrets.json",
            ".VAULT_KEY",
        ] {
            assert!(
                is_sensitive_file(Path::new(&format!("/srv/alp/{name}"))),
                "{name}"
            );
        }
    }

    #[test]
    fn test_credential_stores_known_by_location() {
        for path in [
            "/proc/self/environ",
            "/proc/1234/environ",
            "/proc/self/task/77/environ",
            "/home/u/.config/gh/hosts.yml",
            "/Users/u/.docker/config.json",
            "/home/u/.kube/config",
            "/home/u/.KUBE/Config",
            "/home/u/.config/gcloud/application_default_credentials.json",
            "/home/u/.config/gcloud/credentials.db",
            "/home/u/.azure/accessTokens.json",
            "C:/Users/u/.docker/config.json",
        ] {
            assert!(is_sensitive_file(Path::new(path)), "{path}");
        }
        for path in [
            "/proc/self/status",
            "/srv/app/environ",
            "/home/u/.kube/cache/discovery.json",
            "/srv/app/config.json",
            "/srv/app/hosts.yml",
            "/srv/app/config",
        ] {
            assert!(!is_sensitive_file(Path::new(path)), "{path}");
        }
    }

    #[test]
    fn test_alp_home_secrets() {
        let homes = [PathBuf::from("/data/alp-home")];
        for relative in [
            "config.toml",
            "credentials.toml",
            ".vault_key",
            "operator-token",
            "mcp-secrets.json",
            "connectors/gmail.json",
            "connectors/GitHub.JSON",
        ] {
            let path = Path::new("/data/alp-home").join(relative);
            assert!(matches_sensitive(&path, &homes), "{relative}");
        }
        for relative in [
            "MEMORY.md",
            "agents.db",
            "connectors/apple_health_export/export.xml",
            "skills/config.toml",
            "connectors/.json",
        ] {
            let path = Path::new("/data/alp-home").join(relative);
            assert!(!matches_sensitive(&path, &homes), "{relative}");
        }
        // Another project's config.toml is an ordinary file.
        assert!(!matches_sensitive(
            Path::new("/srv/app/config.toml"),
            &homes
        ));
    }

    #[test]
    fn test_names_that_apfs_treats_as_equal() {
        let homes = [PathBuf::from("/data/alp-home")];
        for path in [
            "/srv/app/id_r\u{17f}a",
            "/srv/app/pa\u{df}word.txt",
            "/srv/app/pa\u{1e9e}word.txt",
            "/home/u/.\u{212a}ube/con\u{fb01}g",
            "/data/alp-home/con\u{fb01}g.toml",
            "/data/alp-home/CON\u{fb01}G.TOML",
        ] {
            assert!(matches_sensitive(Path::new(path), &homes), "{path}");
        }
        // Full-width letters are different names on disk.
        let other = Path::new("/srv/app/\u{ff49}d_rsa");
        assert!(!matches_sensitive(other, &homes));
        for letter in ['\u{fb00}', '\u{fb02}', '\u{fb03}', '\u{fb04}', '\u{fb06}'] {
            assert!(fold_case(&letter.to_string()).is_ascii(), "{letter}");
        }
    }

    #[cfg(unix)]
    #[test]
    fn test_missing_secret_below_a_linked_home() {
        let real = tempfile::tempdir().unwrap();
        let other = tempfile::tempdir().unwrap();
        let link = other.path().join("link");
        assert!(symlink_file(real.path(), &link));
        let homes = [real.path().canonicalize().unwrap()];
        let resolved = path_for_policy(&link.join("config.toml"), &homes);
        assert!(matches_sensitive(&resolved, &homes), "{resolved:?}");
    }

    #[test]
    fn test_alp_home_resolution_matches_get_config_dir() {
        let user = Some(PathBuf::from("/home/u"));
        let homes = alp_homes_from(Some(PathBuf::from("~/custom")), None, user.clone());
        assert!(
            homes.contains(&PathBuf::from("/home/u/custom")),
            "{homes:?}"
        );
        assert!(homes.contains(&PathBuf::from("/home/u/.alp")), "{homes:?}");
        let homes = alp_homes_from(None, Some(PathBuf::from("/xdg")), user.clone());
        assert!(homes.contains(&PathBuf::from("/xdg/alp")), "{homes:?}");
        let homes = alp_homes_from(
            Some(PathBuf::from("/explicit")),
            Some(PathBuf::from("/xdg")),
            user.clone(),
        );
        assert!(homes.contains(&PathBuf::from("/explicit")), "{homes:?}");
        assert!(!homes.contains(&PathBuf::from("/xdg/alp")), "{homes:?}");
        let homes = alp_homes_from(None, None, user);
        assert_eq!(homes, vec![PathBuf::from("/home/u/.alp")]);
    }

    #[test]
    fn test_symlink_to_alp_secret_is_sensitive() {
        let home = tempfile::tempdir().unwrap();
        let secret = home.path().join("config.toml");
        std::fs::write(&secret, "openai_api_key = 'sk-test'").unwrap();
        let elsewhere = tempfile::tempdir().unwrap();
        let alias = elsewhere.path().join("notes.txt");
        if !symlink_file(&secret, &alias) {
            return;
        }
        let homes = [home.path().canonicalize().unwrap()];
        let resolved = path_for_policy(&alias, &homes);
        assert!(matches_sensitive(&resolved, &homes), "{resolved:?}");
    }

    #[test]
    fn test_sensitive_files() {
        assert!(is_sensitive_file(Path::new(".env")));
        assert!(is_sensitive_file(Path::new(".env.local")));
        assert!(is_sensitive_file(Path::new("server.key")));
        assert!(is_sensitive_file(Path::new("cert.pem")));
        assert!(is_sensitive_file(Path::new("id_rsa")));
        assert!(is_sensitive_file(Path::new("credentials.json")));
    }

    #[test]
    fn test_safe_files() {
        assert!(!is_sensitive_file(Path::new("main.py")));
        assert!(!is_sensitive_file(Path::new("README.md")));
        assert!(!is_sensitive_file(Path::new("config.toml")));
    }

    #[test]
    fn test_sensitive_symlink_alias() {
        let dir = tempfile::tempdir().unwrap();
        let sensitive = dir.path().join(".env");
        std::fs::write(&sensitive, "SENSITIVE-SENTINEL").unwrap();
        let alias = dir.path().join("notes.txt");

        #[cfg(unix)]
        let link_result = std::os::unix::fs::symlink(&sensitive, &alias);
        #[cfg(windows)]
        let link_result = std::os::windows::fs::symlink_file(&sensitive, &alias);
        if link_result.is_err() {
            return;
        }

        assert!(is_sensitive_file(&alias));
    }

    #[test]
    fn test_sensitive_symlink_alias_to_missing_target() {
        let dir = tempfile::tempdir().unwrap();
        let alias = dir.path().join("notes.txt");
        let sensitive = dir.path().join(".env");

        #[cfg(unix)]
        let link_result = std::os::unix::fs::symlink(&sensitive, &alias);
        #[cfg(windows)]
        let link_result = std::os::windows::fs::symlink_file(&sensitive, &alias);
        if link_result.is_err() {
            return;
        }

        assert!(is_sensitive_file(&alias));
    }
}
