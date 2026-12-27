//! The language of the native parts: the tray menu, the macOS menu bar and the quick
//! chat panel.
//!
//! The web UI alone decides the interface language (`src/lib/locale.ts`). It asks here
//! for the operating system's language list, then passes the ID of the language it uses.
//! Until then the native parts are in English.

use std::collections::BTreeMap;
use std::sync::LazyLock;

use serde::Deserialize;
use tauri::menu::MenuItem;
use tauri::{AppHandle, State, Wry};

/// The texts by language ID, as `LANGUAGES` in `src/lib/locale.ts` lists them.
static TEXTS: LazyLock<BTreeMap<String, ShellTexts>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../src/locales/shell.json"))
        .expect("the embedded shell texts parse; a test reads them")
});

#[derive(Deserialize)]
pub(crate) struct ShellTexts {
    /// The `lang` and `dir` of the quick chat panel.
    #[cfg(target_os = "macos")]
    pub(crate) lang: String,
    #[cfg(target_os = "macos")]
    pub(crate) dir: String,
    /// `{1}` is the name of the app.
    about: String,
    pub(crate) tray: TrayTexts,
    #[cfg(target_os = "macos")]
    menu: MenuTexts,
    /// Read by `setLanguage` in `overlay.html`.
    #[cfg(target_os = "macos")]
    pub(crate) overlay: BTreeMap<String, String>,
}

#[derive(Deserialize)]
pub(crate) struct TrayTexts {
    pub(crate) show: String,
    pub(crate) health: String,
    pub(crate) quit: String,
}

#[cfg(target_os = "macos")]
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct MenuTexts {
    services: String,
    hide: String,
    hide_others: String,
    quit: String,
    file: String,
    close_window: String,
    edit: String,
    undo: String,
    redo: String,
    cut: String,
    copy: String,
    paste: String,
    select_all: String,
    view: String,
    full_screen: String,
    window: String,
    minimize: String,
    zoom: String,
    help: String,
}

/// The English texts, for the native parts built before the web UI runs.
pub(crate) fn english() -> &'static ShellTexts {
    &TEXTS["en"]
}

impl ShellTexts {
    /// "About ALP", with the name the installed app has.
    pub(crate) fn about(&self, app: &AppHandle) -> String {
        self.about.replace("{1}", &app.package_info().name)
    }
}

/// The tray's menu items, kept so their texts can change.
pub(crate) struct TrayItems {
    pub(crate) show: MenuItem<Wry>,
    /// On macOS the app menu has it.
    #[cfg(not(target_os = "macos"))]
    pub(crate) about: MenuItem<Wry>,
    pub(crate) health: MenuItem<Wry>,
    pub(crate) quit: MenuItem<Wry>,
}

/// The operating system's languages in order of preference, as locale tags. WebKit shows
/// a page only the first one. Empty on Windows, where the web view's own list is used.
#[tauri::command]
pub(crate) async fn system_languages() -> Vec<String> {
    #[cfg(target_os = "macos")]
    {
        objc2_foundation::NSLocale::preferredLanguages()
            .iter()
            .map(|tag| tag.to_string())
            .collect()
    }
    #[cfg(target_os = "linux")]
    {
        languages_from_env(|name| std::env::var(name).ok())
    }
    #[cfg(not(any(target_os = "macos", target_os = "linux")))]
    Vec::new()
}

/// The languages gettext would try: `LANGUAGE`, then the message locale. Encodings and
/// modifiers (`de_AT.UTF-8@euro`) are cut off. `C` and `POSIX` name no language.
#[cfg(any(test, target_os = "linux"))]
fn languages_from_env(var: impl Fn(&str) -> Option<String>) -> Vec<String> {
    let locale = ["LC_ALL", "LC_MESSAGES", "LANG"]
        .into_iter()
        .filter_map(&var)
        .find(|value| !value.is_empty())
        .unwrap_or_default();
    let tag = |value: &str| {
        let tag = value.split(['.', '@']).next().unwrap_or_default();
        (!matches!(tag, "" | "C" | "POSIX")).then(|| tag.to_owned())
    };
    // gettext ignores LANGUAGE while the locale is C.
    let Some(locale) = tag(&locale) else {
        return Vec::new();
    };
    let list = var("LANGUAGE").unwrap_or_default();
    list.split(':').filter_map(tag).chain([locale]).collect()
}

/// Puts the native parts into the web UI's language. Only an ID ALP has texts for is
/// accepted, and only these embedded texts are ever shown.
#[tauri::command]
pub(crate) async fn set_interface_language(
    app: AppHandle,
    tray: State<'_, TrayItems>,
    language: String,
) -> Result<(), String> {
    let texts = TEXTS
        .get(&language)
        .ok_or("ALP has no interface in this language.")?;
    let failed = |error: tauri::Error| format!("The menus could not be changed: {error}");
    tray.show.set_text(&texts.tray.show).map_err(failed)?;
    tray.health.set_text(&texts.tray.health).map_err(failed)?;
    tray.quit.set_text(&texts.tray.quit).map_err(failed)?;
    #[cfg(target_os = "macos")]
    {
        app.set_menu(menu_bar(&app, texts, true).map_err(failed)?)
            .map_err(failed)?;
        crate::on_main_thread(move |mtm| crate::native_overlay::set_language(mtm, texts));
    }
    #[cfg(not(target_os = "macos"))]
    {
        tray.about.set_text(texts.about(&app)).map_err(failed)?;
        tray.about.set_enabled(true).map_err(failed)?;
    }
    Ok(())
}

/// The menu bar of `tauri::menu::Menu::default`, with our own texts and our own About. The
/// web UI shows About, so the item stays off until `ui_runs`.
#[cfg(target_os = "macos")]
pub(crate) fn menu_bar(
    app: &AppHandle,
    texts: &ShellTexts,
    ui_runs: bool,
) -> tauri::Result<tauri::menu::Menu<Wry>> {
    use tauri::menu::{
        HELP_SUBMENU_ID, Menu, PredefinedMenuItem as Item, Submenu, WINDOW_SUBMENU_ID,
    };

    let about = texts.about(app);
    let texts = &texts.menu;
    Menu::with_items(
        app,
        &[
            &Submenu::with_items(
                app,
                &app.package_info().name,
                true,
                &[
                    &MenuItem::with_id(app, crate::about::MENU_ID, about, ui_runs, None::<&str>)?,
                    &Item::separator(app)?,
                    &Item::services(app, Some(&texts.services))?,
                    &Item::separator(app)?,
                    &Item::hide(app, Some(&texts.hide))?,
                    &Item::hide_others(app, Some(&texts.hide_others))?,
                    &Item::separator(app)?,
                    &Item::quit(app, Some(&texts.quit))?,
                ],
            )?,
            &Submenu::with_items(
                app,
                &texts.file,
                true,
                &[&Item::close_window(app, Some(&texts.close_window))?],
            )?,
            &Submenu::with_items(
                app,
                &texts.edit,
                true,
                &[
                    &Item::undo(app, Some(&texts.undo))?,
                    &Item::redo(app, Some(&texts.redo))?,
                    &Item::separator(app)?,
                    &Item::cut(app, Some(&texts.cut))?,
                    &Item::copy(app, Some(&texts.copy))?,
                    &Item::paste(app, Some(&texts.paste))?,
                    &Item::select_all(app, Some(&texts.select_all))?,
                ],
            )?,
            &Submenu::with_items(
                app,
                &texts.view,
                true,
                &[&Item::fullscreen(app, Some(&texts.full_screen))?],
            )?,
            &Submenu::with_id_and_items(
                app,
                WINDOW_SUBMENU_ID,
                &texts.window,
                true,
                &[
                    &Item::minimize(app, Some(&texts.minimize))?,
                    &Item::maximize(app, Some(&texts.zoom))?,
                    &Item::separator(app)?,
                    &Item::close_window(app, Some(&texts.close_window))?,
                ],
            )?,
            &Submenu::with_id_and_items(app, HELP_SUBMENU_ID, &texts.help, true, &[])?,
        ],
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_interface_language_has_all_shell_texts() {
        // Reading TEXTS fails when a language misses one.
        let languages: Vec<&str> = TEXTS.keys().map(String::as_str).collect();
        assert_eq!(languages, ["ar", "de", "en", "es", "fr", "tr"]);
        assert_eq!(english().tray.quit, "Quit ALP");
        for texts in TEXTS.values() {
            for text in [&texts.tray.show, &texts.tray.health, &texts.tray.quit] {
                assert!(!text.trim().is_empty());
            }
            assert_eq!(texts.about.matches("{1}").count(), 1, "{}", texts.about);
        }
    }

    fn languages(vars: &[(&str, &str)]) -> Vec<String> {
        languages_from_env(|name| {
            vars.iter()
                .find(|(key, _)| *key == name)
                .map(|(_, value)| (*value).to_owned())
        })
    }

    #[test]
    fn linux_languages_come_from_the_environment_in_order() {
        assert_eq!(languages(&[("LANG", "de_AT.UTF-8")]), ["de_AT"]);
        assert_eq!(
            languages(&[("LANGUAGE", "it:tr_TR:"), ("LANG", "ar_EG.UTF-8")]),
            ["it", "tr_TR", "ar_EG"]
        );
        // LC_ALL beats LC_MESSAGES, which beats LANG; an empty one doesn't count.
        assert_eq!(
            languages(&[("LC_ALL", ""), ("LC_MESSAGES", "fr_FR"), ("LANG", "es_ES")]),
            ["fr_FR"]
        );
        assert_eq!(languages(&[("LC_ALL", "ca_ES@valencia")]), ["ca_ES"]);
    }

    #[test]
    fn linux_without_a_language_gives_none() {
        assert!(languages(&[]).is_empty());
        assert!(languages(&[("LANG", "C.UTF-8")]).is_empty());
        assert!(languages(&[("LANGUAGE", "de"), ("LC_ALL", "POSIX")]).is_empty());
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn macos_names_at_least_one_language() {
        assert!(!tauri::async_runtime::block_on(system_languages()).is_empty());
    }
}
