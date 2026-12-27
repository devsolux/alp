use std::path::Path;

#[path = "src/release_notes.rs"]
mod release_notes;

/// Every command in `invoke_handler` (`src/lib.rs`).
///
/// Declaring them gives the app an ACL manifest: Tauri generates an
/// `allow-<command>` and a `deny-<command>` permission for each, and a webview
/// may call an app command only when one of its capabilities grants it. The
/// grants live in `capabilities/`. `ipc_boundary_tests` in `src/lib.rs` keeps
/// this list, the handler and the capabilities in step.
const APP_COMMANDS: &[&str] = &[
    "get_setup_status",
    "get_api_base",
    "start_backend",
    "stop_backend",
    "reset_inference_source",
    "operator_bootstrap",
    "check_health",
    "fetch_energy",
    "fetch_telemetry",
    "fetch_traces",
    "fetch_models",
    "transcribe_audio",
    "speech_health",
    "pull_ollama_model",
    "delete_ollama_model",
    "save_cloud_key",
    "get_cloud_key_status",
    "get_inference_source",
    "set_inference_source",
    "detect_ollama",
    "check_inference_endpoint",
    "check_cloud_key",
    "get_server_hosts",
    "set_server_host",
    "toggle_overlay",
    "hide_overlay",
    "get_overlay_conversation",
    "save_text_file",
    "system_languages",
    "set_interface_language",
    "about_info",
];

fn main() -> Result<(), Box<dyn std::error::Error>> {
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(APP_COMMANDS)),
    )?;
    bundle_release_notes()
}

/// Writes the notes of the version this build ships to `release-notes.json`, which
/// `src/about.rs` puts into the app. The only source is the changelog in this checkout.
fn bundle_release_notes() -> Result<(), Box<dyn std::error::Error>> {
    const CHANGELOG: &str = "../../CHANGELOG.md";
    // tauri-build does the same for the files and the variable the version comes from.
    println!("cargo:rerun-if-changed={CHANGELOG}");

    let version = shipped_version()?;
    let release = std::fs::read_to_string(CHANGELOG)
        .map_err(|error| error.to_string())
        .and_then(|text| release_notes::release(&text, &version).map_err(str::to_owned));
    let bundle = match release {
        Ok(release) => serde_json::json!({
            "version": version,
            "date": release.date,
            "notes": release.notes,
        }),
        Err(reason) => {
            println!("cargo:warning=About shows no release notes for {version}: {reason}");
            serde_json::json!({ "version": version })
        }
    };
    let folder = std::env::var("OUT_DIR")?;
    std::fs::write(
        Path::new(&folder).join("release-notes.json"),
        bundle.to_string(),
    )?;
    Ok(())
}

/// The version Tauri gives the app: the one in `tauri.conf.json`, unless `tauri --config`
/// names another one.
fn shipped_version() -> Result<String, Box<dyn std::error::Error>> {
    let version = |text: &str| -> serde_json::Result<Option<String>> {
        let config: serde_json::Value = serde_json::from_str(text)?;
        Ok(config["version"].as_str().map(str::to_owned))
    };
    if let Ok(changes) = std::env::var("TAURI_CONFIG")
        && let Some(version) = version(&changes)?
    {
        return Ok(version);
    }
    version(&std::fs::read_to_string("tauri.conf.json")?)?
        .ok_or_else(|| "tauri.conf.json has no version".into())
}
