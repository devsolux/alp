//! Saving a text file the web UI made, such as an exported team, through the system's Save
//! dialog.
//!
//! The desktop webview ignores download links, so the web UI cannot save a file the way a
//! browser does. Instead it calls [`save_text_file`] with a suggested file name and the text.
//! The webview never names a folder or a path:
//!
//! - The person picks the place in the native Save dialog, which also asks before it replaces
//!   an existing file. Cancelling writes nothing.
//! - The suggested name must be a plain file name with an allowed extension, and the text has
//!   a size cap, so a script in the webview cannot use the command to write anything else.

use tauri::WebviewWindow;
use tauri_plugin_dialog::DialogExt;

/// The extensions the web UI may suggest. Exported teams are TOML.
const ALLOWED_EXTENSIONS: &[&str] = &["toml"];

/// The longest suggested file name, in characters.
const MAX_FILE_NAME_CHARS: usize = 120;

/// The most text one call may write. A team export is a few KiB; the server's own import
/// limit is 256 KiB.
const MAX_CONTENTS_BYTES: usize = 1024 * 1024;

/// Characters that are not allowed in a file name on at least one supported system.
const FORBIDDEN_CHARS: &[char] = &['/', '\\', ':', '*', '?', '"', '<', '>', '|'];

/// Bidirectional controls, which can make a name read differently from what it is, such as
/// `team<U+202E>lmot.exe` showing as `teamexe.toml`.
fn is_bidi_control(c: char) -> bool {
    matches!(c, '\u{200E}' | '\u{200F}' | '\u{202A}'..='\u{202E}' | '\u{2066}'..='\u{2069}')
}

/// The suggested file name and its extension, or why the name is not allowed.
fn checked_file_name(name: &str) -> Result<(&str, &'static str), String> {
    let invalid = || "The file name isn’t valid.".to_owned();
    if name.is_empty()
        || name.trim() != name
        || name.chars().count() > MAX_FILE_NAME_CHARS
        || name.starts_with('.')
        || name.ends_with('.')
        || name
            .chars()
            .any(|c| c.is_control() || is_bidi_control(c) || FORBIDDEN_CHARS.contains(&c))
    {
        return Err(invalid());
    }
    let (stem, extension) = name.rsplit_once('.').ok_or_else(invalid)?;
    if stem.trim().is_empty() {
        return Err(invalid());
    }
    let allowed = ALLOWED_EXTENSIONS
        .iter()
        .find(|allowed| allowed.eq_ignore_ascii_case(extension))
        .ok_or_else(|| "ALP can’t save this kind of file.".to_owned())?;
    Ok((name, allowed))
}

fn checked_contents(contents: &str) -> Result<(), String> {
    if contents.len() > MAX_CONTENTS_BYTES {
        return Err("The file is too large to save.".to_owned());
    }
    Ok(())
}

/// Asks where to save `contents` with the system's Save dialog, suggesting `file_name`, and
/// writes it there. Returns `false` when the person cancelled the dialog.
#[tauri::command]
pub(crate) async fn save_text_file(
    window: WebviewWindow,
    file_name: String,
    contents: String,
) -> Result<bool, String> {
    let (file_name, extension) = checked_file_name(&file_name)?;
    checked_contents(&contents)?;

    let (sender, receiver) = tokio::sync::oneshot::channel();
    window
        .dialog()
        .file()
        .set_parent(&window)
        .set_file_name(file_name)
        .add_filter(extension.to_ascii_uppercase(), &[extension])
        .save_file(move |path| {
            // The command may have been dropped meanwhile; nothing waits for the answer then.
            let _ = sender.send(path);
        });
    let Some(path) = receiver
        .await
        .map_err(|_| "The Save dialog closed without an answer.".to_owned())?
    else {
        return Ok(false);
    };
    let path = path
        .into_path()
        .map_err(|_| "ALP can only save to a folder on this computer.".to_owned())?;
    tokio::fs::write(&path, contents.as_bytes())
        .await
        .map_err(|err| format!("Couldn’t save the file: {err}"))?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_a_plain_toml_file_name() {
        assert_eq!(
            checked_file_name("Research team.toml"),
            Ok(("Research team.toml", "toml"))
        );
        assert_eq!(
            checked_file_name("Équipe recherche.TOML"),
            Ok(("Équipe recherche.TOML", "toml"))
        );
    }

    #[test]
    fn rejects_paths_and_hidden_names() {
        for name in [
            "../team.toml",
            "/etc/team.toml",
            "notes/team.toml",
            "C:\\team.toml",
            "..\\team.toml",
            ".team.toml",
            ".toml",
            " .toml",
            "team.toml.",
            " team.toml",
            "team.toml ",
            "",
        ] {
            assert!(checked_file_name(name).is_err(), "{name:?} was accepted");
        }
    }

    #[test]
    fn rejects_control_and_reserved_characters() {
        for name in [
            "team\n.toml",
            "team\0.toml",
            "te:am.toml",
            "te*am.toml",
            "te?am.toml",
            "te\"am.toml",
            "te<am>.toml",
            "te|am.toml",
            "team\u{202E}lmot.toml",
            "team\u{2067}.toml",
        ] {
            assert!(checked_file_name(name).is_err(), "{name:?} was accepted");
        }
    }

    #[test]
    fn rejects_other_extensions() {
        for name in [
            "team",
            "team.sh",
            "team.command",
            "team.toml.app",
            "team.json",
        ] {
            assert!(checked_file_name(name).is_err(), "{name:?} was accepted");
        }
    }

    #[test]
    fn limits_the_name_length_in_characters() {
        let longest = format!("{}.toml", "é".repeat(MAX_FILE_NAME_CHARS - 5));
        assert!(checked_file_name(&longest).is_ok());
        let too_long = format!("{}.toml", "é".repeat(MAX_FILE_NAME_CHARS - 4));
        assert!(checked_file_name(&too_long).is_err());
    }

    #[test]
    fn limits_the_contents() {
        assert!(checked_contents(&"a".repeat(MAX_CONTENTS_BYTES)).is_ok());
        assert!(checked_contents(&"a".repeat(MAX_CONTENTS_BYTES + 1)).is_err());
    }
}
