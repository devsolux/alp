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
];

fn main() -> Result<(), Box<dyn std::error::Error>> {
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(APP_COMMANDS)),
    )?;
    Ok(())
}
