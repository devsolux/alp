//! Where ALP keeps its files: the app and the `alp serve` it starts must use the same ones.
//!
//! This is the order of `alp.core.paths.get_config_dir` on the server side. The child gets
//! the app's environment, so both come to the same folder.

use std::ffi::OsString;
use std::path::{Path, PathBuf};

/// The ALP folder: `$ALP_HOME`, else `$XDG_DATA_HOME/alp`, else `~/.alp`.
pub(crate) fn path() -> PathBuf {
    folder_for(
        std::env::var_os("ALP_HOME"),
        std::env::var_os("XDG_DATA_HOME"),
        &home(),
    )
}

/// The `config.toml` the server reads: `$ALP_CONFIG`, else the one in the ALP folder.
pub(crate) fn config_toml() -> PathBuf {
    config_toml_for(std::env::var_os("ALP_CONFIG"), path(), &home())
}

fn home() -> PathBuf {
    PathBuf::from(crate::home_dir())
}

fn folder_for(alp_home: Option<OsString>, xdg_data_home: Option<OsString>, home: &Path) -> PathBuf {
    given(alp_home, home)
        .or_else(|| given(xdg_data_home, home).map(|data| data.join("alp")))
        .unwrap_or_else(|| home.join(".alp"))
}

fn config_toml_for(alp_config: Option<OsString>, alp_folder: PathBuf, home: &Path) -> PathBuf {
    given(alp_config, home).unwrap_or_else(|| alp_folder.join("config.toml"))
}

/// The path in a variable, read as the server does: an empty one counts as unset, and `~` is
/// the home directory.
fn given(value: Option<OsString>, home: &Path) -> Option<PathBuf> {
    let path = PathBuf::from(value.filter(|value| !value.is_empty())?);
    Some(match path.strip_prefix("~") {
        Ok(rest) => home.join(rest),
        Err(_) => path,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn folder(alp_home: Option<&str>, xdg_data_home: Option<&str>) -> PathBuf {
        folder_for(
            alp_home.map(OsString::from),
            xdg_data_home.map(OsString::from),
            Path::new("/home/u"),
        )
    }

    #[test]
    fn the_folder_follows_the_servers_order() {
        for (alp_home, xdg_data_home, expected) in [
            (None, None, "/home/u/.alp"),
            (Some(""), Some(""), "/home/u/.alp"),
            (None, Some("/data"), "/data/alp"),
            (Some(""), Some("/data"), "/data/alp"),
            (Some("/srv/alp"), Some("/data"), "/srv/alp"),
            (Some("~/work"), None, "/home/u/work"),
            (Some("~"), None, "/home/u"),
            (None, Some("~/.local/share"), "/home/u/.local/share/alp"),
        ] {
            assert_eq!(
                folder(alp_home, xdg_data_home),
                Path::new(expected),
                "{alp_home:?} {xdg_data_home:?}"
            );
        }
    }

    #[test]
    fn an_explicit_config_file_wins() {
        let config = |value: Option<&str>| {
            config_toml_for(
                value.map(OsString::from),
                folder(Some("/srv/alp"), None),
                Path::new("/home/u"),
            )
        };
        assert_eq!(config(None), Path::new("/srv/alp/config.toml"));
        assert_eq!(config(Some("")), Path::new("/srv/alp/config.toml"));
        assert_eq!(config(Some("/etc/alp.toml")), Path::new("/etc/alp.toml"));
        assert_eq!(config(Some("~/alp.toml")), Path::new("/home/u/alp.toml"));
    }

    /// Any other way to find the folder would part the app from its server again.
    #[test]
    fn no_other_module_builds_the_path_itself() {
        let in_home = concat!("join(\"", ".alp\")");
        for (name, source) in [
            ("lib.rs", include_str!("lib.rs")),
            ("owned_server.rs", include_str!("owned_server.rs")),
            ("overlay_policy.rs", include_str!("overlay_policy.rs")),
        ] {
            assert!(!source.contains(in_home), "{name}");
        }
    }
}
