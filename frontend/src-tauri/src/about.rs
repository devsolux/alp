//! About ALP: the menu item, and what the dialog of the web UI shows.
//!
//! The release notes come from `CHANGELOG.md` at build time (`build.rs`). The app reads no
//! file and asks no server for them.

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter};

/// The ID of the menu item: in the app menu on macOS, in the tray menu elsewhere.
pub(crate) const MENU_ID: &str = "about";

/// The event that opens the dialog. `onAboutRequest` in `src/lib/api.ts` listens to it.
const OPEN_EVENT: &str = "open-about";

const BUNDLED_NOTES: &str = include_str!(concat!(env!("OUT_DIR"), "/release-notes.json"));

/// `release-notes.json`, as `build.rs` writes it.
#[derive(Deserialize)]
struct BundledNotes {
    version: String,
    date: Option<String>,
    notes: Option<String>,
}

#[derive(Debug, PartialEq, Serialize)]
pub(crate) struct AboutInfo {
    name: String,
    version: String,
    /// `YYYY-MM-DD`
    date: Option<String>,
    /// Markdown. `None` when the changelog has nothing about this version.
    notes: Option<String>,
}

impl AboutInfo {
    /// Notes of another version are never shown, so a stale bundle counts as none.
    fn new(name: &str, version: &str, bundled: &str) -> Self {
        let release = serde_json::from_str::<BundledNotes>(bundled)
            .ok()
            .filter(|release| release.version == version)
            .and_then(|release| Some((release.date, release.notes?)))
            .filter(|(_, notes)| !notes.trim().is_empty());
        let (date, notes) = release.unzip();
        Self {
            name: name.to_owned(),
            version: version.to_owned(),
            date: date.flatten(),
            notes,
        }
    }
}

/// The name and version of the running app, with the release notes of that version.
#[tauri::command]
pub(crate) async fn about_info(app: AppHandle) -> AboutInfo {
    let package = app.package_info();
    AboutInfo::new(&package.name, &package.version.to_string(), BUNDLED_NOTES)
}

/// Shows the main window with the dialog. An open dialog stays as it is.
pub(crate) fn open(app: &AppHandle) {
    crate::show_main_window(app);
    if let Err(error) = app.emit_to("main", OPEN_EVENT, ()) {
        eprintln!("Warning: About could not be opened: {error}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const BUNDLE: &str = r#"{"version":"1.9.0","date":"2026-02-03","notes":"- Note"}"#;

    fn without_notes(version: &str) -> AboutInfo {
        AboutInfo {
            name: "ALP".into(),
            version: version.into(),
            date: None,
            notes: None,
        }
    }

    #[test]
    fn shows_the_notes_of_the_running_version() {
        assert_eq!(
            AboutInfo::new("ALP", "1.9.0", BUNDLE),
            AboutInfo {
                date: Some("2026-02-03".into()),
                notes: Some("- Note".into()),
                ..without_notes("1.9.0")
            }
        );
    }

    #[test]
    fn a_release_without_a_date_keeps_its_notes() {
        let about = AboutInfo::new("ALP", "1.9.0", r#"{"version":"1.9.0","notes":"- Note"}"#);
        assert_eq!((about.date, about.notes), (None, Some("- Note".into())));
    }

    #[test]
    fn name_and_version_stay_without_matching_notes() {
        for running in ["1.10.0", "1.9.0-beta.1", "1.9"] {
            assert_eq!(
                AboutInfo::new("ALP", running, BUNDLE),
                without_notes(running)
            );
        }
        for damaged in [
            "",
            "[]",
            r#"{"version":"1.9.0"}"#,
            r#"{"version":"1.9.0","date":"2026-02-03","notes":" \n"}"#,
            r#"{"date":"2026-02-03","notes":"- Note"}"#,
        ] {
            assert_eq!(
                AboutInfo::new("ALP", "1.9.0", damaged),
                without_notes("1.9.0"),
                "{damaged}"
            );
        }
    }

    #[test]
    fn this_build_holds_exactly_its_own_release() {
        let config: serde_json::Value =
            serde_json::from_str(include_str!("../tauri.conf.json")).expect("valid JSON");
        let version = config["version"].as_str().expect("the app has a version");
        let bundled: BundledNotes = serde_json::from_str(BUNDLED_NOTES).expect("valid JSON");
        assert_eq!(bundled.version, version);

        let changelog = include_str!("../../../CHANGELOG.md");
        let release = crate::release_notes::release(changelog, version).ok();
        let (date, notes) = release.map(|release| (release.date, release.notes)).unzip();
        assert_eq!((bundled.date, bundled.notes), (date.flatten(), notes));
    }
}
