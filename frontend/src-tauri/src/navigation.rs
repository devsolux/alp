//! Keeps the main window on the app's own pages.
//!
//! The main window holds the IPC permissions and shows no address bar. A page from outside in
//! it could pass itself off as ALP, and nothing would lead back. The web UI opens links in the
//! system browser, but it renders model output, so the shell does not rely on that: whatever
//! starts a navigation, only the app's own pages load.
//!
//! The overlay's web view has a stricter rule of its own (`native_overlay`): its page loads
//! once and never navigates. The main window cannot use that one, because the web UI reloads
//! itself after an error and, in a dev build, after a change.

use tauri::plugin::{Builder, TauriPlugin};
use tauri::{Manager, Url, Wry};

/// Where Tauri serves the bundled web UI.
const APP_URL: &str = if cfg!(windows) {
    "http://tauri.localhost"
} else {
    "tauri://localhost"
};

/// The guard, as a plugin: that way it covers windows made from `tauri.conf.json`. Every
/// webview gets the rule.
pub(crate) fn guard() -> TauriPlugin<Wry> {
    Builder::new("navigation-guard")
        .on_navigation(|webview, url| {
            let dev_url = webview.config().build.dev_url.as_ref();
            may_load(url, dev_url.filter(|_| tauri::is_dev()))
        })
        .build()
}

/// Whether the main window may load `url`: a page of the app itself or, in a dev build, of the
/// dev server at `dev_url`.
fn may_load(url: &Url, dev_url: Option<&Url>) -> bool {
    Url::parse(APP_URL).is_ok_and(|app| same_origin(url, &app))
        || dev_url.is_some_and(|dev| same_origin(url, dev))
}

/// `Url::origin` is opaque for `tauri:`, so the parts are compared. A URL with credentials is
/// none of ours.
fn same_origin(url: &Url, allowed: &Url) -> bool {
    url.scheme() == allowed.scheme()
        && url.host_str() == allowed.host_str()
        && url.port_or_known_default() == allowed.port_or_known_default()
        && url.username().is_empty()
        && url.password().is_none()
}

#[cfg(test)]
mod tests {
    use super::*;

    const DEV_URL: &str = "http://localhost:5173";

    fn may_load_in(url: &str, dev_url: Option<&str>) -> bool {
        let dev_url = dev_url.map(|dev_url| Url::parse(dev_url).unwrap());
        may_load(&Url::parse(url).unwrap(), dev_url.as_ref())
    }

    #[test]
    fn the_apps_own_pages_load() {
        for page in [
            "",
            "/",
            "/index.html",
            "/agents?id=1",
            "/settings#voice",
            "/#",
        ] {
            let url = format!("{APP_URL}{page}");
            assert!(may_load_in(&url, None), "{url}");
            assert!(may_load_in(&url, Some(DEV_URL)), "{url}");
        }
    }

    #[test]
    fn the_dev_server_loads_in_a_dev_build_only() {
        for url in [
            "http://localhost:5173/",
            "http://localhost:5173/agents?id=1",
        ] {
            assert!(may_load_in(url, Some(DEV_URL)), "{url}");
            assert!(!may_load_in(url, None), "{url}");
        }
    }

    #[test]
    fn nothing_else_loads() {
        for url in [
            "https://example.com/",
            "http://example.com/",
            // Other servers on this computer, the API server among them: a page it
            // serves would be as foreign to the app's permissions as any other.
            "http://127.0.0.1:8000/",
            "http://localhost:8000/docs",
            "http://localhost/",
            "https://localhost:5173/",
            "http://127.0.0.1:5173/",
            // Look-alikes of the app's own addresses.
            "tauri://localhost.example.com/",
            "tauri://example.com/",
            "tauri://localhost:8000/",
            "tauri://user@localhost/",
            "http://tauri.localhost.example.com/",
            "http://tauri.localhost:8000/",
            "https://tauri.localhost@example.com/",
            "http://localhost:5173@example.com/",
            "http://user:password@localhost:5173/",
            "http://localhost.example.com:5173/",
            // Pages without a server.
            "about:blank",
            "about:srcdoc",
            "data:text/html,<h1>ALP</h1>",
            "blob:tauri://localhost/0a1b",
            "javascript:alert(1)",
            "file:///etc/passwd",
        ] {
            assert!(!may_load_in(url, None), "{url}");
            assert!(!may_load_in(url, Some(DEV_URL)), "{url}");
        }
    }

    /// `APP_URL` is right only while the window doesn't ask for another scheme, and the dev
    /// rule only while the config names the dev server.
    #[test]
    fn the_config_serves_the_app_where_the_rule_expects_it() {
        let config: serde_json::Value =
            serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        for window in config["app"]["windows"].as_array().unwrap() {
            for other in ["url", "useHttpsScheme"] {
                assert!(window.get(other).is_none(), "{other}");
            }
        }
        assert_eq!(config["build"]["devUrl"], DEV_URL);
    }
}
