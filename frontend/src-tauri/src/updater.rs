//! Desktop auto-update: stable releases only.
//!
//! The app polls one endpoint, the `desktop-latest` channel in `tauri.conf.json`. The release
//! workflow points that channel at the newest stable `desktop-vX.Y.Z` release and never at an
//! edge build. On top of that, the app enforces its own rules, whatever a manifest says:
//!
//! - Only a stable version, with no pre-release or build part, counts as an update.
//! - Only a version above the running one: never a downgrade, never a reinstall.
//! - The webview cannot steer a check. It has no updater permission; it calls
//!   [`check_for_update`] and [`install_update`], which take no endpoint, proxy, target or
//!   header, and it can only install the update the last check found.
//!
//! Every downloaded bundle is still verified against the minisign key in `tauri.conf.json`.

use std::sync::Mutex;

use serde::Serialize;
use tauri::ipc::Channel;
use tauri::{AppHandle, State};
use tauri_plugin_updater::{Update, UpdaterExt};

/// Where to get the app when an update cannot be installed in place.
const RELEASES_URL: &str = "https://github.com/devsolux/alp/releases/latest";

/// Whether the app may install `candidate`.
///
/// `candidate` is the remote version in SemVer form and `is_newer` is the updater's own SemVer
/// comparison with the running version. Only a stable release newer than the running app
/// qualifies. A pre-release (`1.0.1-500`, what edge builds carry) or a build suffix never does,
/// so an edge or dev build is never installed as an update, and an edge build is replaced by
/// the next stable release.
pub(crate) fn is_stable_update(candidate: &str, is_newer: bool) -> bool {
    is_newer && !candidate.contains(['-', '+'])
}

/// The plugin with the stable-only rule as its default comparator, which applies to every
/// update check, including the ones started through the commands below.
pub(crate) fn plugin<R: tauri::Runtime>()
-> tauri::plugin::TauriPlugin<R, tauri_plugin_updater::Config> {
    tauri_plugin_updater::Builder::new()
        .default_version_comparator(|current, release| {
            is_stable_update(&release.version.to_string(), release.version > current)
        })
        .build()
}

/// The update the last check found. Kept in Rust so the webview can only install what
/// [`check_for_update`] returned.
#[derive(Default)]
pub(crate) struct PendingUpdate(Mutex<Option<Update>>);

impl PendingUpdate {
    fn replace(&self, update: Option<Update>) -> Result<(), String> {
        *self.0.lock().map_err(|_| poisoned())? = update;
        Ok(())
    }

    fn take(&self) -> Result<Option<Update>, String> {
        Ok(self.0.lock().map_err(|_| poisoned())?.take())
    }
}

fn poisoned() -> String {
    "The updater is in an inconsistent state; restart ALP and try again.".to_string()
}

/// What the webview learns about an available update.
#[derive(Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub(crate) struct AvailableUpdate {
    pub version: String,
    pub current_version: String,
    pub notes: Option<String>,
}

impl From<&Update> for AvailableUpdate {
    fn from(update: &Update) -> Self {
        Self {
            version: update.version.clone(),
            current_version: update.current_version.clone(),
            notes: update.body.clone(),
        }
    }
}

/// Download progress sent to the webview while an update installs.
#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[serde(tag = "event", content = "data", rename_all = "camelCase")]
pub(crate) enum UpdateProgress {
    #[serde(rename_all = "camelCase")]
    Started {
        content_length: Option<u64>,
    },
    #[serde(rename_all = "camelCase")]
    Progress {
        chunk_length: usize,
    },
    Finished,
}

/// Checks the stable channel. Returns the update the app would install, or `None` when the app
/// is up to date. The result replaces any update an earlier check found.
#[tauri::command]
pub(crate) async fn check_for_update(
    app: AppHandle,
    pending: State<'_, PendingUpdate>,
) -> Result<Option<AvailableUpdate>, String> {
    let updater = app.updater().map_err(|e| {
        eprintln!("Warning: the updater could not start: {e}");
        "The updater could not start.".to_string()
    })?;
    let update = updater.check().await.map_err(|e| {
        eprintln!("Warning: update check failed: {e}");
        "Could not check for updates. Check the network connection and try again.".to_string()
    })?;
    let available = update.as_ref().map(AvailableUpdate::from);
    pending.replace(update)?;
    Ok(available)
}

/// Downloads, verifies and installs the update the last check found. On Windows the installer
/// takes over and closes the app; elsewhere the webview offers a relaunch afterwards.
#[tauri::command]
pub(crate) async fn install_update(
    pending: State<'_, PendingUpdate>,
    on_event: Channel<UpdateProgress>,
) -> Result<(), String> {
    let update = pending
        .take()?
        .ok_or_else(|| "There is no update to install. Check for updates first.".to_string())?;
    let mut started = false;
    update
        .download_and_install(
            |chunk_length, content_length| {
                if !started {
                    started = true;
                    let _ = on_event.send(UpdateProgress::Started { content_length });
                }
                let _ = on_event.send(UpdateProgress::Progress { chunk_length });
            },
            || {
                let _ = on_event.send(UpdateProgress::Finished);
            },
        )
        .await
        .map_err(|e| {
            eprintln!("Warning: update install failed: {e}");
            format!("The update could not be installed. Download it from {RELEASES_URL}")
        })
}

#[cfg(test)]
mod tests {
    use super::{UpdateProgress, is_stable_update};

    #[test]
    fn a_newer_stable_release_is_an_update() {
        assert!(is_stable_update("1.0.1", true));
        assert!(is_stable_update("2.0.0", true));
    }

    #[test]
    fn the_same_or_an_older_version_is_never_installed() {
        // The updater's comparison says "not newer": a reinstall or a downgrade.
        assert!(!is_stable_update("1.0.0", false));
        assert!(!is_stable_update("0.9.9", false));
    }

    #[test]
    fn edge_and_dev_builds_are_never_installed() {
        // Edge builds carry `X.Y.Z-N` (see .github/workflows/desktop.yml).
        assert!(!is_stable_update("1.0.1-500", true));
        assert!(!is_stable_update("1.1.0-rc.1", true));
        assert!(!is_stable_update("1.0.1+build.7", true));
        assert!(!is_stable_update("1.0.1-beta+exp", true));
    }

    #[test]
    fn progress_matches_the_webview_types() {
        let started = serde_json::to_value(UpdateProgress::Started {
            content_length: Some(42),
        })
        .unwrap();
        assert_eq!(
            started,
            serde_json::json!({"event": "started", "data": {"contentLength": 42}})
        );
        let progress = serde_json::to_value(UpdateProgress::Progress { chunk_length: 7 }).unwrap();
        assert_eq!(
            progress,
            serde_json::json!({"event": "progress", "data": {"chunkLength": 7}})
        );
        let finished = serde_json::to_value(UpdateProgress::Finished).unwrap();
        assert_eq!(finished, serde_json::json!({"event": "finished"}));
    }
}
