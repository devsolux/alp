use std::sync::Arc;
use std::time::Duration;
use tauri::Manager;
use tauri::menu::{MenuBuilder, MenuItemBuilder};
use tauri::tray::TrayIconBuilder;
use tauri_plugin_autostart::MacosLauncher;
use tokio::sync::Mutex;

mod about;
mod alp_folder;
mod checkout_trust;
mod loopback;
mod navigation;
#[cfg(any(target_os = "macos", test))]
mod overlay_policy;
mod owned_server;
#[cfg(test)]
mod release_notes;
mod save_file;
mod shell_language;

const OLLAMA_PORT: u16 = 11434;
const ALP_PORT: u16 = 8000;
/// The desktop app's `alp serve` listens here only.
const ALP_HOST: &str = "127.0.0.1";
#[cfg(not(all(target_os = "windows", target_arch = "aarch64")))]
const DESKTOP_UV_SYNC_COMMAND: &str = "uv sync --extra desktop --extra inference-cloud --extra inference-google --group desktop-native --inexact";
#[cfg(all(target_os = "windows", target_arch = "aarch64"))]
const DESKTOP_UV_SYNC_COMMAND: &str = "uv sync --python cpython-3.13-windows-x86_64-none --extra desktop --extra inference-cloud --extra inference-google --group desktop-native --inexact";

/// Small, fast model used when startup needs a default Ollama tag.
const STARTUP_MODEL: &str = "qwen3.5:4b";

/// Tiny fallback model if even the startup model can't be pulled.
const FALLBACK_MODEL: &str = "qwen3.5:0.8b";

/// The Qwen models the desktop app picks from, ordered smallest to largest.
/// Each entry is (ollama_tag, approximate_download_size_gb, min_ram_gb):
/// the q4 download plus room for the context and the rest of the system.
/// Qwen 3.5 covers the small sizes; Qwen 3.8, 3.6 and 4 are the newest
/// releases at 27B and 35B. Keep in step with `CATALOGUE_MODELS` in
/// `frontend/src/components/CommandPalette.tsx`.
const QWEN_MODELS: &[(&str, f64, f64)] = &[
    ("qwen3.5:0.8b", 1.3, 4.0),
    ("qwen3.5:2b", 2.7, 6.0),
    ("qwen3.5:4b", 3.4, 8.0),
    ("qwen3.5:9b", 6.6, 12.0),
    ("qwen3.8:27b", 18.0, 24.0),
    ("qwen3.6:35b", 23.0, 32.0),
    ("qwen4:35b-a3b", 36.0, 48.0),
    ("qwen3.5:122b", 81.0, 96.0),
];

/// Get total system RAM in GB.
fn total_ram_gb() -> f64 {
    #[cfg(target_os = "macos")]
    {
        use std::process::Command;
        if let Ok(output) = Command::new("sysctl").args(["-n", "hw.memsize"]).output()
            && let Ok(s) = String::from_utf8(output.stdout)
            && let Ok(bytes) = s.trim().parse::<u64>()
        {
            return bytes as f64 / (1024.0 * 1024.0 * 1024.0);
        }
    }
    #[cfg(target_os = "linux")]
    {
        if let Ok(contents) = std::fs::read_to_string("/proc/meminfo") {
            for line in contents.lines() {
                if line.starts_with("MemTotal:")
                    && let Some(kb_str) = line.split_whitespace().nth(1)
                    && let Ok(kb) = kb_str.parse::<u64>()
                {
                    return kb as f64 / (1024.0 * 1024.0);
                }
            }
        }
    }
    #[cfg(target_os = "windows")]
    {
        use std::process::Command;
        // wmic returns TotalVisibleMemorySize in KB
        if let Ok(output) = Command::new("wmic")
            .args(["OS", "get", "TotalVisibleMemorySize", "/value"])
            .output()
        {
            if let Ok(s) = String::from_utf8(output.stdout) {
                for line in s.lines() {
                    if let Some(val) = line.strip_prefix("TotalVisibleMemorySize=") {
                        if let Ok(kb) = val.trim().parse::<u64>() {
                            return kb as f64 / (1024.0 * 1024.0);
                        }
                    }
                }
            }
        }
    }
    8.0
}

/// Return the Qwen models that fit in `ram_gb`, smallest first.
fn models_that_fit_in(ram_gb: f64) -> Vec<&'static str> {
    QWEN_MODELS
        .iter()
        .filter(|(_, _, min_ram)| ram_gb >= *min_ram)
        .map(|(tag, _, _)| *tag)
        .collect()
}

/// The default local model: the second-largest Qwen model that fits in
/// `ram_gb`. Falls back to the only fitting model, or FALLBACK_MODEL if none
/// fit. Deliberately NOT the largest — leaves RAM headroom for the OS/app.
fn default_local_model(ram_gb: f64) -> &'static str {
    let fitting = models_that_fit_in(ram_gb);
    match fitting.len() {
        0 => FALLBACK_MODEL,
        1 => fitting[0],
        n => fitting[n - 2],
    }
}

/// A resolved boot plan derived purely from the inference config + RAM.
/// Pure and side-effect-free so it can be unit-tested without spawning
/// processes or touching the network.
#[derive(Debug, Clone, PartialEq, Eq)]
struct BootPlan {
    /// Whether to start and wait for the bundled Ollama.
    launch_ollama: bool,
    /// The preferred Ollama model (None for custom endpoints).
    model_to_pull: Option<String>,
    /// Optional `(engine_key, bare_host)` override for a custom endpoint,
    /// e.g. `("lmstudio", "http://localhost:1234")`. Written into
    /// config.toml so `alp serve` picks it up.
    engine_host: Option<(String, String)>,
    /// Args appended after `uv run alp serve --port <port>`.
    serve_args: Vec<String>,
}

/// Default OpenAI-compatible engine key used when a custom endpoint config
/// omits one (LM Studio is the canonical local server).
const CUSTOM_FALLBACK_ENGINE: &str = "lmstudio";

/// Decide what to launch/pull/serve from the inference config + system RAM.
/// Pure: no I/O, no spawning.
fn boot_plan(cfg: &InferenceConfig, ram_gb: f64) -> BootPlan {
    match cfg.kind {
        SourceKind::Ollama => {
            let model = cfg
                .model
                .clone()
                .unwrap_or_else(|| default_local_model(ram_gb).to_string());
            BootPlan {
                launch_ollama: true,
                model_to_pull: Some(model.clone()),
                engine_host: None,
                serve_args: vec![
                    "--engine".into(),
                    "ollama".into(),
                    "--model".into(),
                    model,
                    "--agent".into(),
                    "orchestrator".into(),
                ],
            }
        }
        SourceKind::Custom => {
            let engine = cfg
                .engine
                .clone()
                .unwrap_or_else(|| CUSTOM_FALLBACK_ENGINE.to_string());
            // Record (engine_key, bare_host) only when a host is configured, so
            // boot can write `[engine.<key>] host = ...` into config.toml. An
            // empty host is dropped (no override).
            let engine_host = cfg
                .host
                .clone()
                .filter(|h| !h.is_empty())
                .map(|h| (engine.clone(), h));
            // `model` may be empty if the config is malformed; `alp serve`
            // surfaces a clear error then (there is no universal default model
            // for an arbitrary endpoint).
            let model = cfg.model.clone().unwrap_or_default();
            BootPlan {
                launch_ollama: false,
                model_to_pull: None,
                engine_host,
                serve_args: vec![
                    "--engine".into(),
                    engine,
                    "--model".into(),
                    model,
                    "--agent".into(),
                    "orchestrator".into(),
                ],
            }
        }
        // A hosted provider: no local engine, no download. `alp serve` picks
        // the provider from the model id, with the key in its environment.
        SourceKind::Cloud => BootPlan {
            launch_ollama: false,
            model_to_pull: None,
            engine_host: None,
            serve_args: vec![
                "--engine".into(),
                "cloud".into(),
                "--model".into(),
                cfg.model.clone().unwrap_or_default(),
                "--agent".into(),
                "orchestrator".into(),
            ],
        },
    }
}

/// Get the user home directory, handling both Unix (HOME) and Windows (USERPROFILE).
fn home_dir() -> String {
    std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .unwrap_or_default()
}

/// Resolve full path to a binary by checking common locations.
/// macOS .app bundles don't inherit the shell PATH, so we probe manually.
fn resolve_bin(name: &str) -> String {
    let home = home_dir();

    // Tauri installs the Windows ARM64 sidecar beside the desktop executable.
    // Prefer the bundled runtime over an unrelated Ollama install on PATH.
    #[cfg(all(target_os = "windows", target_arch = "aarch64"))]
    if name == "ollama" {
        if let Ok(exe) = std::env::current_exe() {
            if let Some(dir) = exe.parent() {
                let sidecar = dir.join("ollama.exe");
                if sidecar.is_file() {
                    return sidecar.to_string_lossy().into_owned();
                }
            }
        }
    }

    #[cfg(not(target_os = "windows"))]
    let candidates = vec![
        format!("/opt/homebrew/bin/{name}"),
        format!("{home}/.local/bin/{name}"),
        format!("{home}/.cargo/bin/{name}"),
        format!("/usr/local/bin/{name}"),
        format!("/usr/bin/{name}"),
    ];

    #[cfg(target_os = "windows")]
    let candidates = {
        let localappdata = std::env::var("LOCALAPPDATA").unwrap_or_default();
        let programfiles = std::env::var("ProgramFiles").unwrap_or_default();
        let programfiles_x86 = std::env::var("ProgramFiles(x86)").unwrap_or_default();
        vec![
            // Git for Windows — standard install paths
            format!("{programfiles}\\Git\\cmd\\{name}.exe"),
            format!("{programfiles_x86}\\Git\\cmd\\{name}.exe"),
            format!("{localappdata}\\Programs\\Git\\cmd\\{name}.exe"),
            // Scoop package manager
            format!("{home}\\scoop\\shims\\{name}.exe"),
            // Cargo, local bin
            format!("{home}\\.cargo\\bin\\{name}.exe"),
            format!("{home}\\.local\\bin\\{name}.exe"),
            // Generic program locations
            format!("{localappdata}\\Programs\\{name}\\{name}.exe"),
            format!("{programfiles}\\{name}\\{name}.exe"),
            // Ollama installs to LOCALAPPDATA on Windows
            format!("{localappdata}\\Programs\\Ollama\\{name}.exe"),
            // uv installs via pip/pipx
            format!("{home}\\AppData\\Roaming\\Python\\Scripts\\{name}.exe"),
        ]
    };

    for path in &candidates {
        if std::path::Path::new(path).exists() {
            return path.clone();
        }
    }

    // The macOS Ollama app keeps its command-line tool inside the bundle and
    // links it into /usr/local/bin only when the user agrees to that step.
    #[cfg(target_os = "macos")]
    if name == "ollama" {
        for applications in ["/Applications".to_string(), format!("{home}/Applications")] {
            let bundled = format!("{applications}/Ollama.app/Contents/Resources/ollama");
            if std::path::Path::new(&bundled).is_file() {
                return bundled;
            }
        }
    }

    // Fallback: ask the OS to find it on PATH.
    // On Windows this uses `where.exe`, on Unix `which`.
    #[cfg(target_os = "windows")]
    {
        if let Ok(output) = std::process::Command::new("where")
            .arg(format!("{name}.exe"))
            .output()
        {
            if output.status.success() {
                let stdout = String::from_utf8_lossy(&output.stdout);
                if let Some(first_line) = stdout.lines().next() {
                    let p = first_line.trim();
                    if !p.is_empty() && std::path::Path::new(p).exists() {
                        return p.to_string();
                    }
                }
            }
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Ok(output) = std::process::Command::new("which").arg(name).output()
            && output.status.success()
        {
            let stdout = String::from_utf8_lossy(&output.stdout);
            if let Some(first_line) = stdout.lines().next() {
                let p = first_line.trim();
                if !p.is_empty() && std::path::Path::new(p).exists() {
                    return p.to_string();
                }
            }
        }
    }

    name.to_string()
}

/// Find the ALP project root (contains pyproject.toml).
/// Checks ALP_ROOT env var, the checkout beside the executable,
/// then walks up from the executable before probing common clone locations.
/// Every place but `ALP_ROOT` must pass [`checkout_trust::check_checkout`].
fn find_project_root() -> Option<std::path::PathBuf> {
    // 1. Explicit env var override
    if let Ok(root) = std::env::var("ALP_ROOT") {
        let path = std::path::PathBuf::from(&root);
        if path.join("pyproject.toml").exists() {
            return Some(path);
        }
    }

    // 2. Find the checkout associated with this executable before considering
    //    unrelated clones elsewhere on the machine.
    if let Ok(exe) = std::env::current_exe()
        && let Some(root) = checkout_trust::checkout_near_executable(&exe)
    {
        return Some(root);
    }

    // 3. Fallback: well-known direct paths
    let home = home_dir();
    let direct = [
        format!("{home}/alp"),
        // Where the first launch clones ALP; distinct from ~/alp on
        // case-sensitive file systems.
        format!("{home}/ALP"),
        format!("{home}/projects/alp"),
        format!("{home}/src/alp"),
        format!("{home}/Documents/alp"),
        format!("{home}/Desktop/alp"),
        format!("{home}/Developer/alp"),
        format!("{home}/dev/alp"),
        format!("{home}/Code/alp"),
        format!("{home}/code/alp"),
        format!("{home}/repos/alp"),
        format!("{home}/github/alp"),
    ];
    for p in &direct {
        let path = std::path::PathBuf::from(p);
        if checkout_trust::check_checkout(&path).is_ok() {
            return Some(path);
        }
    }

    // 4. Shallow scan: look for ALP one level inside common parent dirs.
    //    This catches clones like ~/Documents/my-stuff/alp without
    //    needing to enumerate every possible intermediate folder.
    let scan_parents = [
        format!("{home}/Documents"),
        format!("{home}/Desktop"),
        format!("{home}/Developer"),
        format!("{home}/projects"),
        format!("{home}/repos"),
        format!("{home}/src"),
        format!("{home}/Code"),
        format!("{home}/code"),
        format!("{home}/dev"),
        format!("{home}/github"),
    ];
    for parent in &scan_parents {
        let parent_path = std::path::PathBuf::from(parent);
        if let Ok(entries) = std::fs::read_dir(&parent_path) {
            for entry in entries.flatten() {
                let candidate = entry.path().join("ALP");
                if checkout_trust::check_checkout(&candidate).is_ok() {
                    return Some(candidate);
                }
                // Also check if the entry itself is ALP (case-insensitive match)
                if let Some(name) = entry.file_name().to_str()
                    && name.eq_ignore_ascii_case("alp")
                    && checkout_trust::check_checkout(&entry.path()).is_ok()
                {
                    return Some(entry.path());
                }
            }
        }
    }

    None
}

// ---------------------------------------------------------------------------
// BackendManager — owns the Ollama + ALP server child processes
// ---------------------------------------------------------------------------

struct ChildHandle {
    child: tokio::process::Child,
}

/// `CREATE_NO_WINDOW`: a console program started by the app opens no window.
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// How long a backend process group gets to exit after SIGTERM before SIGKILL.
#[cfg(unix)]
const CHILD_STOP_GRACE: Duration = Duration::from_secs(3);

/// Upper bound on stopping the backend while the app exits.
const EXIT_CLEANUP_TIMEOUT: Duration = Duration::from_secs(8);

impl ChildHandle {
    fn is_running(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    async fn kill(&mut self) {
        #[cfg(unix)]
        self.stop_process_group(CHILD_STOP_GRACE).await;
        #[cfg(windows)]
        self.stop_process_tree().await;
        let _ = self.child.kill().await;
    }

    /// Stop the child and every process it started.
    ///
    /// Windows ends only the process it is asked to end: without this, the
    /// Python server under `uv run` would outlive the app, keep its port and
    /// block an update of the files it uses. `taskkill /T` follows the parent
    /// IDs down from the child, which is still unreaped here, so its PID cannot
    /// belong to an unrelated process.
    #[cfg(windows)]
    async fn stop_process_tree(&mut self) {
        let Some(pid) = self.child.id() else {
            return; // Already reaped.
        };
        let system = std::env::var_os("SystemRoot").unwrap_or_else(|| r"C:\Windows".into());
        let mut cmd = tokio::process::Command::new(
            std::path::PathBuf::from(system).join(r"System32\taskkill.exe"),
        );
        cmd.args(["/F", "/T", "/PID", &pid.to_string()])
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .kill_on_drop(true);
        let _ = cmd.status().await;
    }

    /// Stop the child and every process it started.
    ///
    /// Killing only the child is not enough: `uv run` does not pass SIGKILL on to
    /// the Python server it started, and Ollama runs models in runner processes.
    /// Those would keep running and keep their ports, so the next boot could
    /// not start the chosen source. Each backend child therefore leads its own
    /// process group
    /// ([`spawn_backend_child`]); the whole group gets SIGTERM, and SIGKILL if
    /// the child has not exited within `grace`.
    ///
    /// SIGKILL is sent only while the child is still unreaped, so its PID, and
    /// with it the group ID, cannot have been reused by an unrelated process.
    #[cfg(unix)]
    async fn stop_process_group(&mut self, grace: Duration) {
        let Some(pgid) = self.child.id() else {
            return; // Already reaped.
        };
        signal_process_group(pgid, GroupSignal::Term).await;
        if tokio::time::timeout(grace, self.child.wait())
            .await
            .is_err()
        {
            signal_process_group(pgid, GroupSignal::Kill).await;
        }
    }
}

#[cfg(unix)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum GroupSignal {
    Term,
    Kill,
}

/// `kill(1)` arguments that signal the process group `pgid`, or `None` for an
/// ID that would address more than one group (`-0` is our own group, `-1` is
/// every process we may signal).
#[cfg(unix)]
fn process_group_kill_args(pgid: u32, signal: GroupSignal) -> Option<[String; 3]> {
    if pgid <= 1 || i32::try_from(pgid).is_err() {
        return None;
    }
    let signal = match signal {
        GroupSignal::Term => "-TERM",
        GroupSignal::Kill => "-KILL",
    };
    Some([signal.to_owned(), "--".to_owned(), format!("-{pgid}")])
}

/// Signal a whole process group through `/bin/kill`; the crate has no libc
/// binding, and `std`/`tokio` only signal single processes.
#[cfg(unix)]
async fn signal_process_group(pgid: u32, signal: GroupSignal) {
    let Some(args) = process_group_kill_args(pgid, signal) else {
        return;
    };
    let mut cmd = tokio::process::Command::new("/bin/kill");
    cmd.args(args)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .kill_on_drop(true);
    prepare_subprocess_for_appimage(&mut cmd);
    let _ = cmd.status().await;
}

/// Spawn a long-running backend process (Ollama, `alp serve`) that
/// [`ChildHandle::kill`] can stop together with everything it starts. On Unix
/// the child leads a new process group; Windows finds the processes by their
/// parents.
fn spawn_backend_child(
    cmd: &mut tokio::process::Command,
) -> std::io::Result<tokio::process::Child> {
    #[cfg(unix)]
    cmd.process_group(0);
    spawn_owned_child(cmd)
}

/// Spawn a subprocess whose lifetime cannot escape the async operation that
/// created it.  Tokio's default is `kill_on_drop(false)`, which means aborting
/// the boot task in the small window between `spawn()` and storing the child in
/// `BackendManager` would detach it.  The same default also lets one-shot boot
/// commands (`git clone`, `uv sync`, extension verification) continue after a
/// source reset.  Every subprocess on the boot path must opt in here (or call
/// `kill_on_drop(true)` before `output()`).
fn spawn_owned_child(cmd: &mut tokio::process::Command) -> std::io::Result<tokio::process::Child> {
    cmd.kill_on_drop(true);
    cmd.spawn()
}

/// The variable that makes `alp serve` shut down when its standard input ends
/// (`alp.server.parent_watch`).
const EXIT_WITH_PARENT_ENV: &str = "ALP_EXIT_WITH_PARENT";

/// Make the `alp serve` that `cmd` starts end with this app.
///
/// An app that crashes or is killed stops nothing any more: no destructor and
/// no exit handler runs, and the server would keep the port and the cloud keys
/// in its environment. So its standard input is a pipe whose other end stays,
/// unused, in the child's handle. The system closes that end with this
/// process, and the server sees the end of its input. `uv run` passes its
/// standard input on to the server.
fn end_with_this_app(cmd: &mut tokio::process::Command) {
    cmd.stdin(std::process::Stdio::piped())
        .env(EXIT_WITH_PARENT_ENV, "1");
}

/// Rolling buffer holding the most recent ~16 KB of alp stderr.
///
/// Populated by a background drainer task spawned at boot so the pipe
/// never fills and back-pressures `alp serve`; consumed by the boot
/// path when surfacing failure messages.
type StderrTail = Arc<Mutex<Vec<u8>>>;

const STDERR_TAIL_LIMIT: usize = 16 * 1024;

// ---------------------------------------------------------------------------
// Operator bootstrap credential
// ---------------------------------------------------------------------------

/// The variable `alp serve` reads its operator bootstrap credential from.
const OPERATOR_TOKEN_ENV: &str = "ALP_OPERATOR_TOKEN";

/// Bytes of OS randomness in an operator bootstrap credential.
const OPERATOR_CREDENTIAL_BYTES: usize = 32;

/// The only webview that may receive the operator credential: the app's own UI.
const OPERATOR_WEBVIEW: &str = "main";

/// The bootstrap credential the app gives the `alp serve` child it starts.
///
/// The main window exchanges it for an operator session
/// (`POST /v1/operator/session`), which lets the user approve guarded tool
/// calls from chat. Every spawn gets a fresh one. It exists only in
/// [`BackendManager`] and in that child's environment: never on disk, in a log
/// or in config. `Debug` redacts it, and it has no `Display`, `Clone` or
/// `Serialize`.
struct OperatorCredential(String);

impl OperatorCredential {
    /// A fresh credential: [`OPERATOR_CREDENTIAL_BYTES`] bytes from the OS
    /// random source, as 64 lowercase hex characters.
    fn generate() -> Result<Self, getrandom::Error> {
        let mut bytes = [0u8; OPERATOR_CREDENTIAL_BYTES];
        getrandom::fill(&mut bytes)?;
        Ok(Self(hex_lower(&bytes)))
    }

    fn expose(&self) -> &str {
        &self.0
    }
}

impl std::fmt::Debug for OperatorCredential {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("OperatorCredential(<redacted>)")
    }
}

fn hex_lower(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        out.push(char::from(DIGITS[usize::from(byte >> 4)]));
        out.push(char::from(DIGITS[usize::from(byte & 0x0f)]));
    }
    out
}

/// The operator credential of the `alp serve` child this app started, and the
/// operator session the app itself holds on that server.
///
/// [`BackendManager`] sets it together with that child and clears it together
/// with it, so a restart replaces it and a stop or reset drops it.
#[derive(Debug, Default)]
struct OperatorBootstrap {
    current: Option<OperatorCredential>,
    /// The app's own session for requests such as `POST /v1/cloud/reload`;
    /// one per child, made the first time it is needed.
    session: Option<owned_server::OperatorSession>,
}

impl OperatorBootstrap {
    /// Make `credential` current, dropping the one before it and its session.
    fn set(&mut self, credential: OperatorCredential) {
        self.current = Some(credential);
        self.session = None;
    }

    fn clear(&mut self) {
        self.current = None;
        self.session = None;
    }

    fn current(&self) -> Option<&str> {
        self.current.as_ref().map(OperatorCredential::expose)
    }
}

/// Whether a webview may receive the operator credential. The capability in
/// `capabilities/` already limits `operator_bootstrap` to the main window;
/// this keeps that true if a capability is ever widened.
fn may_receive_operator_credential(webview_label: &str) -> bool {
    webview_label == OPERATOR_WEBVIEW
}

struct BackendManager {
    ollama: Option<ChildHandle>,
    alp: Option<ChildHandle>,
    /// The credential `alp` was started with; set and cleared with `alp`.
    alp_operator: OperatorBootstrap,
    alp_stderr_tail: StderrTail,
    boot_task: Option<tauri::async_runtime::JoinHandle<()>>,
}

impl Default for BackendManager {
    fn default() -> Self {
        Self {
            ollama: None,
            alp: None,
            alp_operator: OperatorBootstrap::default(),
            alp_stderr_tail: Arc::new(Mutex::new(Vec::new())),
            boot_task: None,
        }
    }
}

impl BackendManager {
    async fn stop_all(&mut self) {
        if let Some(task) = self.boot_task.take() {
            task.abort();
            // `abort()` only requests cancellation.  Await it before touching
            // children or returning so the boot future has dropped any local,
            // not-yet-registered child and cannot write config after reset.
            let _ = task.await;
        }
        if let Some(ref mut h) = self.alp {
            h.kill().await;
        }
        self.alp = None;
        self.alp_operator.clear();
        if let Some(ref mut h) = self.ollama {
            h.kill().await;
        }
        self.ollama = None;
    }

    /// Track the `alp serve` child and the operator credential it was given.
    /// What an earlier child wrote to stderr says nothing about this one.
    fn register_alp(&mut self, handle: ChildHandle, operator: OperatorCredential) {
        self.alp_stderr_tail = StderrTail::default();
        self.alp = Some(handle);
        self.alp_operator.set(operator);
    }

    /// How our `alp serve` ended, if it did; that child is then forgotten.
    ///
    /// Dropping the handle closes the child's standard input. Should only
    /// `uv run` have ended, the server under it shuts down with that
    /// ([`end_with_this_app`]) and frees the port.
    fn take_ended_alp(&mut self) -> Option<std::process::ExitStatus> {
        let ended = self.alp.as_mut()?.child.try_wait().ok().flatten()?;
        self.alp = None;
        self.alp_operator.clear();
        Some(ended)
    }

    /// The operator credential of our own `alp serve`, while that child runs.
    ///
    /// Once the child has exited, the credential opens nothing, and the port
    /// may belong to another process; it is dropped instead of returned.
    fn running_alp_operator_credential(&mut self) -> Option<String> {
        self.running_alp_credential().map(str::to_owned)
    }

    fn running_alp_credential(&mut self) -> Option<&str> {
        if !self.alp.as_mut().is_some_and(ChildHandle::is_running) {
            self.alp_operator.clear();
            return None;
        }
        self.alp_operator.current()
    }

    /// A challenge only our running `alp serve` can answer; `None` without one.
    fn owned_server_challenge(&mut self) -> Option<owned_server::ProofChallenge> {
        owned_server::ProofChallenge::new(self.running_alp_credential()?)
    }
}

/// Whether the server answering at `base` is the `alp serve` this app started
/// and still runs: it must answer a fresh challenge keyed with that child's
/// operator credential. A listener that merely answers `/health` fails.
async fn listener_is_owned_server(backend: &SharedBackend, base: &str) -> bool {
    let Some(challenge) = backend.lock().await.owned_server_challenge() else {
        return false;
    };
    challenge.check(base).await
}

type SharedBackend = Arc<Mutex<BackendManager>>;

async fn start_managed_boot(backend: SharedBackend, status: SharedStatus) {
    let boot = boot_backend(backend.clone(), status.clone());
    track_boot(backend, status, boot).await;
}

/// Spawn exactly one tracked boot task: `boot`, then the watch over the server
/// it started. Keeping its handle lets recovery abort an in-flight endpoint
/// check/model download before killing children.
async fn track_boot(
    backend: SharedBackend,
    status: SharedStatus,
    boot: impl Future<Output = ()> + Send + 'static,
) {
    let mut manager = backend.lock().await;
    if let Some(task) = manager.boot_task.take() {
        task.abort();
        let _ = task.await;
    }
    // This boot may attach to another server; the watch must not take the end
    // of an earlier child for the end of that one.
    manager.take_ended_alp();
    let task_backend = backend.clone();
    manager.boot_task = Some(tauri::async_runtime::spawn(async move {
        boot.await;
        watch_server(&task_backend, &status).await;
    }));
}

/// How often the app checks that its server still runs.
const SERVER_WATCH_INTERVAL: Duration = Duration::from_secs(1);

/// Once boot reported the server ready, wait for the `alp serve` child to end
/// and report that. A server the app is only attached to is not watched.
///
/// This runs in the boot task. [`BackendManager::stop_all`] and a new boot end
/// that task before they touch the child, so a child that ends under this watch
/// was not stopped by the app.
///
/// It looks at the process now and then because `Child::wait` would keep the
/// manager locked and close the child's standard input, which shuts the server
/// down ([`end_with_this_app`]).
async fn watch_server(backend: &SharedBackend, status: &SharedStatus) {
    if !status.lock().await.server_ready {
        return;
    }
    let ended = loop {
        let mut manager = backend.lock().await;
        if manager.alp.is_none() {
            return;
        }
        if let Some(ended) = manager.take_ended_alp() {
            break ended;
        }
        drop(manager);
        tokio::time::sleep(SERVER_WATCH_INTERVAL).await;
    };
    let stderr = read_alp_stderr_tail(backend).await;
    fail_stopped_server(&mut *status.lock().await, ended, &stderr);
}

/// Report that our server ended on its own. The phase leaves `ready`, on which
/// the setup screen would hand over to the chat again.
fn fail_stopped_server(status: &mut SetupStatus, ended: std::process::ExitStatus, stderr: &str) {
    withdraw_server(status);
    status.phase = "server".into();
    let mut message =
        format!("The ALP server stopped unexpectedly ({ended}). Try again to start it.");
    if !stderr.is_empty() {
        message.push_str("\n\nStderr:\n");
        message.push_str(stderr);
    }
    status.fail("server_stopped", None, message);
}

// ---------------------------------------------------------------------------
// Setup status (reported to frontend)
// ---------------------------------------------------------------------------

#[derive(serde::Serialize, Clone)]
struct SetupStatus {
    phase: String,
    detail: String,
    ollama_ready: bool,
    server_ready: bool,
    model_ready: bool,
    error: Option<String>,
    /// "unconfigured" | "ollama" | "custom" | "cloud" — lets the setup UI
    /// choose between the consent screen and source-aware progress labels.
    source: String,
    /// A fresh desktop install must collect an explicit source choice before
    /// any inference process is allowed to start.
    requires_source: bool,
    /// Stable code for `detail` (see [`SetupStatus::progress`]). The UI
    /// translates known codes and keeps `detail` as the English fallback.
    detail_code: String,
    /// The model, host or provider a `detail_code` message names.
    detail_value: Option<String>,
    /// Stable code for `error` when the UI can explain it and offer a fix,
    /// such as a download link. Other errors carry only the English text.
    error_code: Option<String>,
    /// The host, provider or port an `error_code` message names.
    error_value: Option<String>,
}

impl Default for SetupStatus {
    fn default() -> Self {
        Self {
            phase: "awaiting_source".into(),
            detail: "Choose where ALP should run models.".into(),
            ollama_ready: false,
            server_ready: false,
            model_ready: false,
            error: None,
            source: "unconfigured".into(),
            requires_source: true,
            detail_code: "awaiting_source".into(),
            detail_value: None,
            error_code: None,
            error_value: None,
        }
    }
}

impl SetupStatus {
    fn starting(cfg: &InferenceConfig) -> Self {
        Self {
            phase: "starting".into(),
            detail: "Initializing...".into(),
            detail_code: "starting".into(),
            source: cfg.kind.as_str().into(),
            requires_source: false,
            ..Self::default()
        }
    }

    /// Report a step in progress: `code` for the UI, `detail` in English.
    fn progress(&mut self, code: &str, value: Option<&str>, detail: impl Into<String>) {
        self.detail_code = code.into();
        self.detail_value = value.map(str::to_owned);
        self.detail = detail.into();
    }

    /// Report a failure the UI can explain and help fix.
    fn fail(&mut self, code: &str, value: Option<&str>, message: impl Into<String>) {
        self.error_code = Some(code.into());
        self.error_value = value.map(str::to_owned);
        self.error = Some(message.into());
    }
}

type SharedStatus = Arc<Mutex<SetupStatus>>;

/// Record that the app has no accepted server, and close the quick-chat panel
/// with its page: the page would go on talking to whatever gets the port next.
///
/// `status` comes from the lock, so this and [`toggle_quick_chat`] reach the
/// main thread in the order in which they changed or read it.
fn withdraw_server(status: &mut SetupStatus) {
    status.server_ready = false;
    #[cfg(target_os = "macos")]
    on_main_thread(native_overlay::withdraw);
}

/// Stop every child. The server is withdrawn before that, because stopping
/// takes seconds in which another program could get the port, and once more
/// afterwards, because the boot task may have reported it ready until then.
async fn stop_server(backend: &SharedBackend, status: &SharedStatus) {
    withdraw_server(&mut *status.lock().await);
    backend.lock().await.stop_all().await;
    withdraw_server(&mut *status.lock().await);
}

// ---------------------------------------------------------------------------
// Health-check helpers
// ---------------------------------------------------------------------------

/// Wait for a server on this computer to answer `url` with a 2xx status.
async fn wait_for_url(url: &str, timeout: Duration) -> bool {
    let Ok(client) = loopback::client().timeout(Duration::from_secs(2)).build() else {
        return false;
    };
    let deadline = tokio::time::Instant::now() + timeout;
    while tokio::time::Instant::now() < deadline {
        if let Ok(resp) = client.get(url).send().await
            && resp.status().is_success()
        {
            return true;
        }
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
    false
}

/// True if a custom OpenAI-compatible endpoint answers at all (any HTTP
/// status counts — even a 404 proves the server is up). `host` is the bare
/// base URL; we probe `<host>/v1/models`.
async fn endpoint_reachable(host: &str, timeout: Duration) -> bool {
    let client = match loopback::client_for(host)
        .timeout(Duration::from_secs(3))
        .build()
    {
        Ok(c) => c,
        Err(_) => return false,
    };
    let url = format!("{}/v1/models", host.trim_end_matches('/'));
    let deadline = tokio::time::Instant::now() + timeout;
    while tokio::time::Instant::now() < deadline {
        if client.get(&url).send().await.is_ok() {
            return true;
        }
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
    false
}

/// Outcome of waiting for `alp serve` to become healthy.
///
/// Unlike [`wait_for_url`] this differentiates "server is up but degraded"
/// (HTTP 503 — usually inference engine failed to load) from "server never
/// came up" and from "child process died before serving anything", because
/// each needs a different user-facing message.
#[derive(Debug, PartialEq, Eq)]
enum ALPStartResult {
    /// `/health` returned 2xx, and the listener proved it is our child.
    Ready,
    /// Server replied 503 and proved it is our child. The body is the
    /// actionable message (typically "engine not ready" or a model-load error).
    ServiceUnavailable(String),
    /// Something answered `/health` but could not prove it is the child we
    /// started: another program holds the port (or the checkout's server
    /// predates the proof). Nothing is trusted or sent to it.
    NotOurServer,
    /// The `alp serve` child exited before `/health` returned 2xx.
    EarlyExit { code: Option<i32>, stderr: String },
    /// Deadline elapsed without ever seeing 2xx or an early exit.
    Timeout,
}

/// What holds the ALP port before the app starts a server of its own.
#[derive(Debug, PartialEq, Eq)]
enum PortHolder {
    /// Nothing answers `/health`, or it stopped answering.
    Nobody,
    /// A healthy ALP server of this user: our own child, or an `alp serve`
    /// whose credential is in the token file.
    OurServer,
    /// Something healthy that could not prove it is a server of this user.
    Unverified,
    /// `/health` answered 503: a server whose engine isn't ready.
    EngineNotReady,
    /// `/health` answered with any other status.
    Other(reqwest::StatusCode),
}

/// Find out what answers at `base`. `token_file` is where a local `alp serve`
/// writes its credential.
///
/// A `/health` answer proves nothing: any local program, of any user, could
/// give it, and would then receive prompts, chat history and the API key from
/// Settings. Only a server that answers a fresh challenge is ours. These
/// healthy servers cannot, and count as `Unverified`:
///
/// - **An `alp serve` an earlier launch of the app started.** Its credential
///   existed only in the memory of that launch and in the server's environment,
///   and a server that got its credential that way writes no token file. It
///   ends with the app that started it ([`end_with_this_app`]), so one is left
///   only for the seconds its shutdown takes.
/// - **A server in a container, or one that listens on the network.** It
///   answers no challenge, and its token file, if any, is in the container.
/// - **An `alp serve` of another user, or with another ALP folder.**
async fn probe_alp_port(
    backend: &SharedBackend,
    base: &str,
    token_file: &std::path::Path,
) -> Result<PortHolder, reqwest::Error> {
    let client = loopback::client()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(2))
        .build()?;
    let url = format!("{}/health", base.trim_end_matches('/'));
    let Ok(resp) = client.get(&url).send().await else {
        return Ok(PortHolder::Nobody);
    };
    match resp.status() {
        status if status.is_success() => {}
        reqwest::StatusCode::SERVICE_UNAVAILABLE => return Ok(PortHolder::EngineNotReady),
        status => return Ok(PortHolder::Other(status)),
    }

    // Ask twice: the first answer might have caught a flickering server
    // (engine half-loaded, dying mid-stop, etc.) and we don't want to claim
    // ready off a single snapshot. If it went away between the two, we start
    // our own.
    tokio::time::sleep(Duration::from_millis(500)).await;
    let still_healthy = client
        .get(&url)
        .send()
        .await
        .is_ok_and(|resp| resp.status().is_success());
    if !still_healthy {
        return Ok(PortHolder::Nobody);
    }

    if listener_is_owned_server(backend, base).await {
        return Ok(PortHolder::OurServer);
    }
    if let Some(challenge) = owned_server::token_file_challenge(token_file)
        && challenge.check(base).await
    {
        return Ok(PortHolder::OurServer);
    }
    Ok(PortHolder::Unverified)
}

/// Spawn a detached task that continuously drains `alp serve`'s
/// stderr into a rolling tail buffer.
///
/// We MUST keep reading stderr for as long as the child runs — `alp
/// serve` is chatty (engine load progress, request logs), and the OS
/// pipe buffer is small (4 KB on Windows, 64 KB on Linux). Once full,
/// the child's next stderr write blocks indefinitely and the server
/// hangs mid-operation. The drainer reads in chunks and keeps only the
/// last `STDERR_TAIL_LIMIT` bytes — enough to surface a tail trace if
/// the child later dies, without unbounded memory growth.
///
/// Returns immediately after spawning the task; the task ends naturally
/// when the child closes stderr (i.e. exits).
fn spawn_alp_stderr_drainer(mut stderr: tokio::process::ChildStderr, tail: StderrTail) {
    use tokio::io::AsyncReadExt;
    tokio::spawn(async move {
        let mut buf = vec![0u8; 4096];
        loop {
            match stderr.read(&mut buf).await {
                Ok(0) => break,  // EOF — child closed stderr
                Err(_) => break, // pipe broke — also done
                Ok(n) => {
                    let mut t = tail.lock().await;
                    t.extend_from_slice(&buf[..n]);
                    if t.len() > STDERR_TAIL_LIMIT {
                        let drop_n = t.len() - STDERR_TAIL_LIMIT;
                        t.drain(..drop_n);
                    }
                }
            }
        }
    });
}

/// Read whatever the stderr drainer has buffered so far.
///
/// Safe to call at any time; returns an empty string before the
/// drainer has seen any bytes. Trimmed.
async fn read_alp_stderr_tail(backend: &SharedBackend) -> String {
    let tail = backend.lock().await.alp_stderr_tail.clone();
    let bytes = tail.lock().await.clone();
    String::from_utf8_lossy(&bytes).trim().to_string()
}

/// Poll `alp serve` health at `base`, watching the child process state so we
/// never wait 10 minutes for a process that crashed in the first second.
///
/// A `/health` answer alone proves nothing: any local program could have
/// bound the port first. Before reporting `Ready` (or showing a 503 body) the
/// listener must answer a fresh challenge keyed with our child's credential.
async fn wait_for_alp_health(
    base: &str,
    timeout: Duration,
    backend: &SharedBackend,
) -> ALPStartResult {
    let Some(client) = owned_server::owned_server_client(Duration::from_secs(2)) else {
        return ALPStartResult::Timeout;
    };
    let url = format!("{}/health", base.trim_end_matches('/'));
    let deadline = tokio::time::Instant::now() + timeout;
    loop {
        // 1. Has the child already exited? `try_wait` is non-blocking; on
        // Windows where uv / python / the Rust extension can fail to load
        // very fast, this catches the crash within ~500ms instead of after
        // the full HTTP timeout window.
        let exit_status = {
            let mut mgr = backend.lock().await;
            match mgr.alp.as_mut() {
                Some(h) => h.child.try_wait().ok().flatten(),
                None => None,
            }
        };
        if let Some(status) = exit_status {
            let stderr = read_alp_stderr_tail(backend).await;
            return ALPStartResult::EarlyExit {
                code: status.code(),
                stderr,
            };
        }

        // 2. Try the health endpoint.
        match client.get(&url).send().await {
            Ok(resp) => {
                let status = resp.status();
                if status.is_success() {
                    if !listener_is_owned_server(backend, base).await {
                        return ALPStartResult::NotOurServer;
                    }
                    return ALPStartResult::Ready;
                }
                if status == reqwest::StatusCode::SERVICE_UNAVAILABLE {
                    // Server is up but the inference engine is not. This
                    // is a terminal-for-us state — polling won't change
                    // anything; the user has to fix their engine config.
                    let body = read_body_capped(resp, STDERR_TAIL_LIMIT)
                        .await
                        .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
                        .unwrap_or_default();
                    if !listener_is_owned_server(backend, base).await {
                        return ALPStartResult::NotOurServer;
                    }
                    return ALPStartResult::ServiceUnavailable(body);
                }
                // Other non-2xx (e.g. 404 during a brief routing-table
                // warmup window) — fall through and keep polling.
            }
            Err(_) => {
                // Connection refused / DNS / timeout — server still
                // booting. Keep polling.
            }
        }

        if tokio::time::Instant::now() >= deadline {
            return ALPStartResult::Timeout;
        }
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
}

async fn ollama_has_model(model: &str) -> bool {
    let models = ollama_model_names().await;
    matching_installed_model(&models, model).is_some()
}

fn parse_ollama_model_names(body: &serde_json::Value) -> Vec<String> {
    body.get("models")
        .and_then(|m| m.as_array())
        .map(|models| {
            models
                .iter()
                .filter_map(|m| {
                    m.get("name")
                        .or_else(|| m.get("model"))
                        .and_then(|n| n.as_str())
                })
                .filter(|name| !name.trim().is_empty())
                .map(|name| name.to_string())
                .collect()
        })
        .unwrap_or_default()
}

fn model_names_match(installed: &str, requested: &str) -> bool {
    installed == requested
        || installed.strip_suffix(":latest") == Some(requested)
        || requested.strip_suffix(":latest") == Some(installed)
}

fn matching_installed_model(models: &[String], requested: &str) -> Option<String> {
    models
        .iter()
        .find(|model| model_names_match(model, requested))
        .cloned()
}

fn model_name_looks_embedding_only(model: &str) -> bool {
    let name = model.to_ascii_lowercase();
    [
        "embed",
        "embedding",
        "rerank",
        "minilm",
        "bge-",
        "bge_",
        "e5-",
        "e5_",
    ]
    .iter()
    .any(|marker| name.contains(marker))
}

fn preferred_installed_model(models: &[String]) -> Option<String> {
    models
        .iter()
        .find(|model| !model.trim().is_empty() && !model_name_looks_embedding_only(model))
        .or_else(|| models.iter().find(|model| !model.trim().is_empty()))
        .cloned()
}

fn startup_installed_model(requested_model: &str, installed_models: &[String]) -> Option<String> {
    matching_installed_model(installed_models, requested_model)
        .or_else(|| preferred_installed_model(installed_models))
}

fn should_persist_resolved_model(cfg: &InferenceConfig) -> bool {
    cfg.model
        .as_deref()
        .map(|model| model.trim().is_empty())
        .unwrap_or(true)
}

async fn ollama_model_names() -> Vec<String> {
    let url = format!("http://127.0.0.1:{}/api/tags", OLLAMA_PORT);
    let Ok(client) = loopback::client().timeout(Duration::from_secs(5)).build() else {
        return Vec::new();
    };
    if let Ok(resp) = client.get(&url).send().await
        && let Ok(body) = resp.json::<serde_json::Value>().await
    {
        return parse_ollama_model_names(&body);
    }
    Vec::new()
}

async fn pull_model(model: &str) -> Result<(), String> {
    let url = format!("http://127.0.0.1:{}/api/pull", OLLAMA_PORT);
    let client = loopback::client()
        .timeout(Duration::from_secs(600))
        .build()
        .map_err(|e| e.to_string())?;
    let resp = client
        .post(&url)
        .json(&serde_json::json!({"name": model, "stream": false}))
        .send()
        .await
        .map_err(|e| format!("Pull request failed: {}", e))?;
    if !resp.status().is_success() {
        return Err(format!("Pull returned status {}", resp.status()));
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// uv sync error formatting (pure helpers — unit-tested, see #331)
// ---------------------------------------------------------------------------

/// Last `max_chars` characters of a `uv sync` stderr stream, trimmed.
///
/// uv's actionable diagnostic almost always lands at the tail of the
/// stream, so when surfacing a failure to the user we show the end, not
/// the (usually noisy progress-spinner) beginning. Operates on `char`
/// boundaries so it never splits a multi-byte UTF-8 codepoint — important
/// because Windows consoles emit non-ASCII (cp9xx) bytes.
fn uv_sync_stderr_tail(stderr: &str, max_chars: usize) -> String {
    let total = stderr.chars().count();
    let skip = total.saturating_sub(max_chars);
    stderr
        .chars()
        .skip(skip)
        .collect::<String>()
        .trim()
        .to_string()
}

/// Error message shown when `uv sync` runs but exits non-zero (#331).
///
/// `exit_code` is `None` when the process was terminated by a signal with
/// no exit code (rendered as "unknown" rather than a misleading -1).
fn format_uv_sync_failure(root: &std::path::Path, exit_code: Option<i32>, stderr: &str) -> String {
    let code = exit_code
        .map(|c| c.to_string())
        .unwrap_or_else(|| "unknown".to_string());
    let tail = uv_sync_stderr_tail(stderr, 800);
    let rust_hint = if looks_like_rust_extension_build_error(stderr) {
        format!("\n\n{}", rust_toolchain_install_hint())
    } else {
        String::new()
    };
    format!(
        "`uv sync` failed in {} (exit {}). Last output:\n\n{}\n\n\
         Try opening a terminal in that directory and running \
         `{}` manually for the full output.{}",
        root.display(),
        code,
        tail,
        DESKTOP_UV_SYNC_COMMAND,
        rust_hint,
    )
}

/// Strip AppImage-injected environment from a subprocess command (#455).
///
/// When the ALP desktop binary is shipped as an AppImage, the AppImage
/// runtime sets `LD_LIBRARY_PATH` (and friends) to the extracted-to-/tmp
/// bundled lib dir. Any child we spawn inherits that env by default — but the
/// children we spawn (`uv`, `ollama`, `git`) live outside the AppImage and
/// must NOT load their shared libraries from the AppImage's bundle. The
/// classic symptom: `uv` finds `python3`, `python3` tries to `import numpy`,
/// numpy's `.so` files try to dlopen libstdc++/libssl/libcrypto, the linker
/// picks the AppImage's versions which were built against a different glibc
/// or libcrypto API, and python dies silently — before any startup log
/// reaches us. The user sees "API Server — starting server..." forever.
///
/// `AppRun` also sets `PYTHONHOME` to a folder in the AppImage. A Python that
/// inherits it does not find its standard library and ends at once.
///
/// Fix: when we detect we're inside an AppImage (the AppImage runtime sets
/// `$APPIMAGE` to the original image path), take back what it added before
/// spawn. Conditional on `APPIMAGE` being set so regular Linux installs that
/// legitimately use `LD_LIBRARY_PATH` are untouched. Linux-only — the
/// `#[cfg]` makes this a no-op on macOS / Windows.
#[cfg_attr(not(target_os = "linux"), allow(unused_variables))]
fn prepare_subprocess_for_appimage(cmd: &mut tokio::process::Command) {
    #[cfg(target_os = "linux")]
    {
        if std::env::var_os("APPIMAGE").is_some() {
            let appdir = std::env::var("APPDIR").unwrap_or_default();
            let vars = std::env::vars_os().filter_map(|(name, value)| {
                Some((name.into_string().ok()?, value.into_string().ok()?))
            });
            for (name, value) in environment_outside_appimage(&appdir, vars) {
                match value {
                    Some(value) => cmd.env(name, value),
                    None => cmd.env_remove(name),
                };
            }
        }
    }
}

/// Each variable to change for a program outside the AppImage mounted at `appdir`, with its
/// value there; `None` removes it. A list such as `PATH` keeps the entries of the system.
#[cfg(any(target_os = "linux", test))]
fn environment_outside_appimage(
    appdir: &str,
    vars: impl Iterator<Item = (String, String)>,
) -> Vec<(String, Option<String>)> {
    const OF_THE_APPIMAGE: [&str; 7] = [
        "APPDIR",
        "APPIMAGE",
        "APPIMAGE_UUID",
        "ARGV0",
        "LD_LIBRARY_PATH",
        "LD_PRELOAD",
        "PYTHONDONTWRITEBYTECODE",
    ];
    vars.filter_map(|(name, value)| {
        if OF_THE_APPIMAGE.contains(&name.as_str()) {
            return Some((name, None));
        }
        if appdir.is_empty() || !value.contains(appdir) {
            return None;
        }
        let outside: Vec<&str> = value
            .split(':')
            .filter(|entry| !entry.is_empty() && !entry.starts_with(appdir))
            .collect();
        Some((name, (!outside.is_empty()).then(|| outside.join(":"))))
    })
    .collect()
}

/// Error message shown when `uv sync` can't even be spawned (#331) —
/// e.g. the resolved `uv` binary doesn't exist or isn't executable.
fn format_uv_sync_spawn_error(root: &std::path::Path, uv_bin: &str, err: &str) -> String {
    format!(
        "Could not run `uv sync`: {}. Verify uv is installed at \
         `{}` and the ALP repo is at `{}`.",
        err,
        uv_bin,
        root.display(),
    )
}

fn rust_toolchain_install_hint() -> &'static str {
    #[cfg(all(target_os = "windows", target_arch = "aarch64"))]
    return "The desktop app needs Rust and Visual Studio Build Tools with the x64 C++ workload \
            for its x64 Python backend. Install Rust from https://rustup.rs, run \
            `rustup target add --toolchain stable x86_64-pc-windows-msvc`, then relaunch.";
    #[cfg(not(all(target_os = "windows", target_arch = "aarch64")))]
    "The desktop app needs the Rust toolchain to build `alp_rust`. \
     Install Rust from https://rustup.rs. On Windows, also install Visual Studio \
     Build Tools with the C++ workload, then relaunch."
}

/// Windows ARM64 runs the current Python dependency stack under x64 emulation:
/// the locked numpy/pyarrow and speech wheels do not support win_arm64.
/// The Tauri shell and bundled Ollama remain native ARM64 processes.
#[cfg_attr(
    not(all(target_os = "windows", target_arch = "aarch64")),
    allow(unused_variables)
)]
fn prepare_backend_python(cmd: &mut tokio::process::Command) {
    #[cfg(all(target_os = "windows", target_arch = "aarch64"))]
    {
        cmd.env("UV_PYTHON", "cpython-3.13-windows-x86_64-none");
        // The PyO3 module must match the interpreter, not the desktop shell.
        cmd.env("CARGO_BUILD_TARGET", "x86_64-pc-windows-msvc");
        // Use the same stable compiler where the x64 target was installed,
        // rather than selecting a separate toolchain through the MSRV pin.
        cmd.env("RUSTUP_TOOLCHAIN", "stable");
        // PyO3 cannot infer the target interpreter's ABI across host arches.
        cmd.env("PYO3_CROSS_PYTHON_VERSION", "3.13");
        cmd.env("PYO3_CROSS_PYTHON_IMPLEMENTATION", "CPython");
    }
}

fn looks_like_rust_extension_build_error(stderr: &str) -> bool {
    let lower = stderr.to_ascii_lowercase();
    [
        "alp-rust",
        "alp_rust",
        "maturin",
        "cargo",
        "rustc",
        "link.exe",
        "visual studio",
    ]
    .iter()
    .any(|marker| lower.contains(marker))
}

fn format_missing_rust_toolchain() -> String {
    format!(
        "Could not find Rust's `cargo` command. {}\n\n\
         If Rust is already installed, close and relaunch the desktop app so \
         PATH includes `~/.cargo/bin`.",
        rust_toolchain_install_hint(),
    )
}

fn format_extension_import_failure(root: &std::path::Path, stderr: &str) -> String {
    let tail = uv_sync_stderr_tail(stderr, 4000);
    format!(
        "`alp_rust` is still not importable after building. Last output:\n\n{}\n\n\
         Run these manually for the full build log:\n\n\
           cd {}\n\
           {}\n\
           uv run python -c \"import alp_rust\"",
        if tail.is_empty() {
            "(no stderr output)"
        } else {
            &tail
        },
        root.display(),
        DESKTOP_UV_SYNC_COMMAND,
    )
}

fn add_cargo_bin_to_path(cmd: &mut tokio::process::Command) {
    let mut paths: Vec<std::path::PathBuf> = std::env::var_os("PATH")
        .map(|path| std::env::split_paths(&path).collect())
        .unwrap_or_default();
    paths.insert(
        0,
        std::path::PathBuf::from(home_dir())
            .join(".cargo")
            .join("bin"),
    );
    if let Ok(joined) = std::env::join_paths(paths) {
        cmd.env("PATH", joined);
    }
}

async fn verify_alp_rust_extension(root: &std::path::Path, uv_bin: &str) -> Result<(), String> {
    let mut cmd = tokio::process::Command::new(uv_bin);
    cmd.args(["run", "python", "-c", "import alp_rust"])
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::piped())
        .current_dir(root);
    prepare_subprocess_for_appimage(&mut cmd);
    prepare_backend_python(&mut cmd);
    add_cargo_bin_to_path(&mut cmd);
    cmd.kill_on_drop(true);

    match cmd.output().await {
        Ok(out) if out.status.success() => Ok(()),
        Ok(out) => {
            let stderr = String::from_utf8_lossy(&out.stderr);
            Err(format_extension_import_failure(root, &stderr))
        }
        Err(e) => Err(format!(
            "Could not verify `alp_rust`: {}. Verify uv is installed at `{}`.",
            e, uv_bin
        )),
    }
}

fn port_owner_hint() -> String {
    if cfg!(target_os = "windows") {
        format!("netstat -ano | findstr :{}", ALP_PORT)
    } else {
        format!("lsof -i :{}", ALP_PORT)
    }
}

fn format_port_unavailable(port: u16, reason: &str) -> String {
    format!(
        "Port {} is not available: {}. Stop the process using that port, \
         then relaunch.\n\nTo identify it:\n  {}",
        port,
        reason,
        port_owner_hint(),
    )
}

fn format_not_our_server(port: u16, root: &std::path::Path) -> String {
    format!(
        "Another program answered on port {port} and could not prove it is the \
         ALP server this app started, so ALP did not connect to it or send it \
         anything. Stop the program using that port, then try again.\n\n\
         If it is ALP's own server, the checkout at {} may be older than this \
         app: update it, then try again.\n\nTo identify it:\n  {}",
        root.display(),
        port_owner_hint(),
    )
}

fn format_unverified_server(port: u16) -> String {
    format!(
        "A server that ALP cannot verify is using port {port}, so ALP did not \
         connect to it or send it anything. Stop that server, then try again.\n\n\
         ALP connects only to an `alp serve` that you started on this computer, \
         listening on 127.0.0.1, not to one in a container or on the network.\n\n\
         To identify it:\n  {}",
        port_owner_hint(),
    )
}

/// Report a healthy server on the ALP port that is not ours.
fn fail_unverified_server(status: &mut SetupStatus) {
    status.fail(
        "server_unverified",
        Some(&ALP_PORT.to_string()),
        format_unverified_server(ALP_PORT),
    );
}

/// `uv run` arguments for the desktop app's `alp serve`. It always listens on
/// loopback, where the webview reaches it and where it answers the ownership
/// proof, whatever `[server] host` says.
fn alp_serve_argv(plan_args: &[String]) -> Vec<String> {
    let mut argv: Vec<String> = vec![
        "run".into(),
        "alp".into(),
        "serve".into(),
        "--port".into(),
        ALP_PORT.to_string(),
        "--host".into(),
        ALP_HOST.into(),
    ];
    argv.extend(plan_args.iter().cloned());
    argv
}

fn check_alp_port_available() -> Result<(), String> {
    match std::net::TcpListener::bind((ALP_HOST, ALP_PORT)) {
        Ok(listener) => {
            drop(listener);
            Ok(())
        }
        Err(err) => Err(format_port_unavailable(ALP_PORT, &err.to_string())),
    }
}

// ---------------------------------------------------------------------------
// Backend boot sequence (runs in background after app launch)
// ---------------------------------------------------------------------------

/// Start Ollama with `cmd`, unless the one an earlier boot started still runs.
/// `false` when it could not be started.
///
/// A second one would end at once, because the port is taken, and its handle
/// would replace the first one's, which kills the Ollama that works.
async fn start_ollama(backend: &SharedBackend, cmd: &mut tokio::process::Command) -> bool {
    let mut manager = backend.lock().await;
    if manager.ollama.as_mut().is_some_and(ChildHandle::is_running) {
        return true;
    }
    let Ok(child) = spawn_backend_child(cmd) else {
        return false;
    };
    manager.ollama = Some(ChildHandle { child });
    true
}

async fn boot_backend(backend: SharedBackend, status: SharedStatus) {
    // Never infer consent from a missing or malformed config. A fresh desktop
    // install must persist an explicit source choice before this function can
    // launch Ollama, contact a custom endpoint, or download a model.
    withdraw_server(&mut *status.lock().await);
    let Some(mut cfg) = read_configured_inference_config() else {
        *status.lock().await = SetupStatus::default();
        return;
    };
    let mut pending_rollback = PendingInferenceRollback::new(&cfg);
    let plan = boot_plan(&cfg, total_ram_gb());
    *status.lock().await = SetupStatus::starting(&cfg);

    // For the Ollama path, model resolution may fall back to FALLBACK_MODEL; we
    // record what is actually available here so the serve command below uses
    // it instead of the originally-planned tag. None on the custom path.
    let mut serve_model_override: Option<String> = None;

    if plan.launch_ollama {
        // Phase 1: Start Ollama
        {
            let mut s = status.lock().await;
            s.phase = "ollama".into();
            s.progress("starting_ollama", None, "Starting Ollama...");
        }

        // Try the bundled sidecar first, fall back to system ollama
        let ollama_started = {
            let ollama_bin = resolve_bin("ollama");
            let mut sidecar_cmd = tokio::process::Command::new(&ollama_bin);
            sidecar_cmd
                .arg("serve")
                .env("OLLAMA_HOST", format!("127.0.0.1:{}", OLLAMA_PORT))
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null());
            // Avoid LD_LIBRARY_PATH leak when running inside an AppImage (#455).
            prepare_subprocess_for_appimage(&mut sidecar_cmd);
            start_ollama(&backend, &mut sidecar_cmd).await
        };

        // Without a binary to start, only an Ollama that is already running
        // (the desktop app, for example) can answer, so don't wait long.
        let ollama_wait = if ollama_started {
            Duration::from_secs(30)
        } else {
            Duration::from_secs(3)
        };

        let ollama_url = format!("http://127.0.0.1:{}/api/tags", OLLAMA_PORT);
        if !wait_for_url(&ollama_url, ollama_wait).await {
            let mut s = status.lock().await;
            s.fail(
                "ollama_unavailable",
                None,
                format!("Could not start Ollama. Install it from {OLLAMA_DOWNLOAD_URL}"),
            );
            return;
        }

        {
            let mut s = status.lock().await;
            s.ollama_ready = true;
            s.progress("ollama_ready", None, "Ollama is running.");
        }

        // Phase 2: Resolve one model to serve. Prefer an installed model on
        // first run so startup does not depend on a download succeeding.
        let model = plan
            .model_to_pull
            .clone()
            .unwrap_or_else(|| STARTUP_MODEL.to_string());
        {
            let mut s = status.lock().await;
            s.phase = "model".into();
            s.progress(
                "checking_model",
                Some(&model),
                format!("Checking for {}...", model),
            );
        }

        let installed_models = ollama_model_names().await;
        let resolved_model = if let Some(installed) =
            startup_installed_model(&model, &installed_models)
        {
            installed
        } else {
            {
                let mut s = status.lock().await;
                s.progress(
                    "downloading_model",
                    Some(&model),
                    format!("Downloading {}... (this may take a minute)", model),
                );
            }
            match pull_model(&model).await {
                Ok(()) => model.clone(),
                Err(e) => {
                    eprintln!("Warning: failed to pull {}: {}", model, e);

                    // If a local model appeared while pulling, use it instead of
                    // making startup depend on another network pull.
                    if let Some(installed) = preferred_installed_model(&ollama_model_names().await)
                    {
                        installed
                    } else if ollama_has_model(FALLBACK_MODEL).await {
                        FALLBACK_MODEL.to_string()
                    } else {
                        {
                            let mut s = status.lock().await;
                            s.progress(
                                "downloading_model",
                                Some(FALLBACK_MODEL),
                                format!("Downloading {}...", FALLBACK_MODEL),
                            );
                        }
                        if let Err(e2) = pull_model(FALLBACK_MODEL).await {
                            if let Some(installed) =
                                preferred_installed_model(&ollama_model_names().await)
                            {
                                installed
                            } else {
                                let mut s = status.lock().await;
                                s.fail(
                                    "model_download_failed",
                                    Some(FALLBACK_MODEL),
                                    format!("Failed to download model: {}", e2),
                                );
                                return;
                            }
                        } else {
                            FALLBACK_MODEL.to_string()
                        }
                    }
                }
            }
        };

        if resolved_model != model {
            let mut s = status.lock().await;
            s.progress(
                "using_installed_model",
                Some(&resolved_model),
                format!("Using installed model {}.", resolved_model),
            );
        }

        serve_model_override = Some(resolved_model.clone());

        // Persist only first-run/default resolution. If the user explicitly
        // configured a model, do not overwrite that choice with a temporary
        // fallback selected just to keep startup nonfatal.
        if should_persist_resolved_model(&cfg) {
            let mut persisted = cfg.clone();
            persisted.model = Some(resolved_model);
            if write_inference_config(&persisted).is_ok() {
                cfg = persisted;
            }
        }

        {
            let mut s = status.lock().await;
            s.model_ready = true;
            s.progress("model_ready", None, "Model ready.");
        }
    } else if matches!(cfg.kind, SourceKind::Cloud) {
        // Hosted provider: never start Ollama, never download. The key was
        // checked when it was entered; here we only make sure one is there.
        let provider = cfg.provider.clone().unwrap_or_default();
        let provider_name = cloud_provider(&provider).map_or("the cloud provider", |p| p.name);
        {
            let mut s = status.lock().await;
            s.phase = "model".into();
            s.progress(
                "connecting_cloud",
                Some(&provider),
                format!("Connecting to {}...", provider_name),
            );
        }
        let has_key = cloud_provider(&provider).is_some_and(|p| {
            cloud_keys_for_inference(&cfg)
                .iter()
                .any(|(name, value)| name == p.key_name && !value.is_empty())
        });
        if !has_key {
            let mut s = status.lock().await;
            s.fail(
                "cloud_key_missing",
                Some(&provider),
                format!(
                    "No API key is saved for {}. Add one in Settings → API Keys, or choose Change Inference Source below.",
                    provider_name
                ),
            );
            return;
        }
        {
            let mut s = status.lock().await;
            s.ollama_ready = true;
            s.model_ready = true;
            s.progress(
                "cloud_ready",
                Some(&provider),
                format!("Using {}.", provider_name),
            );
        }
    } else {
        // Custom OpenAI-compatible endpoint: never start Ollama, never download.
        let host = plan
            .engine_host
            .as_ref()
            .map(|(_, v)| v.clone())
            .unwrap_or_default();
        {
            let mut s = status.lock().await;
            s.phase = "model".into();
            s.progress(
                "connecting_endpoint",
                Some(&host),
                format!("Connecting to {}...", host),
            );
        }
        if host.is_empty() || !endpoint_reachable(&host, Duration::from_secs(15)).await {
            let mut s = status.lock().await;
            s.fail(
                "endpoint_unreachable",
                Some(&host),
                format!(
                    "Could not reach your custom inference server at {}. \
                     Start the server (e.g. LM Studio), or choose Change inference source below.",
                    if host.is_empty() {
                        "(no URL set)"
                    } else {
                        host.as_str()
                    }
                ),
            );
            return;
        }
        // Point `alp serve` at the user's endpoint by writing the engine
        // host into config.toml (the env var alone is shadowed by
        // the engine's non-empty default host in the Python layer).
        if let Some((engine, host)) = &plan.engine_host
            && let Err(e) = set_engine_host_in_config(engine, host)
        {
            let mut s = status.lock().await;
            s.error = Some(format!("Could not write engine config: {}", e));
            return;
        }
        {
            let mut s = status.lock().await;
            s.ollama_ready = true;
            s.model_ready = true;
            s.progress(
                "endpoint_ready",
                Some(&host),
                "Connected to custom endpoint.",
            );
        }
    }

    // Phase 3: Start alp serve
    {
        let mut s = status.lock().await;
        s.phase = "server".into();
        s.progress("starting_server", None, "Starting API server...");
    }

    let uv_bin = resolve_bin("uv");

    // Verify uv is actually installed. Concrete per-OS instructions — a
    // generic "install it from astral.sh" leaves users unsure whether to use
    // winget, scoop, pip, or the official installer.
    if !std::path::Path::new(&uv_bin).exists() && uv_bin == "uv" {
        let mut s = status.lock().await;
        #[cfg(target_os = "windows")]
        let msg = "Could not find 'uv' (Python package manager). \
                   To install on Windows, open PowerShell and run:\n\n\
                   powershell -ExecutionPolicy Bypass -c \"irm https://astral.sh/uv/install.ps1 | iex\"\n\n\
                   Then close and relaunch this app. \
                   (If the install completes but the app still can't find uv, \
                   you may need to log out and back in so PATH refreshes.)";
        #[cfg(target_os = "macos")]
        let msg = "Could not find 'uv' (Python package manager). \
                   To install on macOS, open Terminal and run:\n\n\
                   curl -LsSf https://astral.sh/uv/install.sh | sh\n\n\
                   Then relaunch this app.";
        #[cfg(target_os = "linux")]
        let msg = "Could not find 'uv' (Python package manager). \
                   To install on Linux, open a terminal and run:\n\n\
                   curl -LsSf https://astral.sh/uv/install.sh | sh\n\n\
                   Then relaunch this app.";
        #[cfg(not(any(target_os = "windows", target_os = "macos", target_os = "linux")))]
        let msg = "Could not find 'uv' (Python package manager). \
                   Install it from https://astral.sh/uv then relaunch.";
        s.error = Some(msg.into());
        return;
    }

    let mut project_root = find_project_root();

    if project_root.is_none() {
        // Auto-clone on first launch
        let git_bin = resolve_bin("git");

        // Check that git is installed
        if !std::path::Path::new(&git_bin).exists() && git_bin == "git" {
            let mut s = status.lock().await;
            s.error = Some(
                "Could not find 'git'. \
                 Install it from https://git-scm.com then relaunch."
                    .into(),
            );
            return;
        }

        let target_path = std::path::PathBuf::from(home_dir()).join("ALP");
        let clone_target = target_path.display().to_string();

        // The directory exists but is not a checkout ALP may use: never
        // overwrite it, and say why it was passed over.
        if target_path.exists() {
            // find_project_root already accepts a checkout here that passes.
            let reason = match checkout_trust::check_checkout(&target_path) {
                Err(refusal) => refusal.reason(),
                Ok(()) => "it changed while ALP was looking for it",
            };
            let mut s = status.lock().await;
            s.error = Some(format!(
                "{} exists but ALP will not run it: {}. ALP runs code only from \
                 a checkout whose pyproject.toml declares ALP and that only you \
                 can change. Fix or remove it and relaunch, or set ALP_ROOT to \
                 the correct path.",
                clone_target, reason,
            ));
            return;
        }

        {
            let mut s = status.lock().await;
            s.progress("downloading_alp", None, "Downloading ALP (first launch)...");
        }

        let mut clone_cmd = tokio::process::Command::new(&git_bin);
        clone_cmd
            .args([
                "clone",
                "--depth",
                "1",
                "https://github.com/devsolux/alp.git",
                &clone_target,
            ])
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::piped());
        prepare_subprocess_for_appimage(&mut clone_cmd);
        let clone_result = spawn_owned_child(&mut clone_cmd);

        match clone_result {
            Ok(child) => match child.wait_with_output().await {
                Ok(output) if output.status.success() => {
                    project_root = Some(target_path);
                }
                Ok(output) => {
                    let stderr = String::from_utf8_lossy(&output.stderr);
                    let mut s = status.lock().await;
                    s.error = Some(format!(
                        "Failed to download ALP: {}. \
                         Clone manually: git clone https://github.com/devsolux/alp.git {}",
                        stderr.trim(),
                        clone_target,
                    ));
                    return;
                }
                Err(e) => {
                    let mut s = status.lock().await;
                    s.error = Some(format!(
                        "Failed to download ALP: {}. \
                         Clone manually: git clone https://github.com/devsolux/alp.git {}",
                        e, clone_target,
                    ));
                    return;
                }
            },
            Err(e) => {
                let mut s = status.lock().await;
                s.error = Some(format!(
                    "Could not run git: {}. \
                     Install git from https://git-scm.com then relaunch.",
                    e,
                ));
                return;
            }
        }
    }

    // If something is already serving on our port, decide what to do based
    // on what it actually responds with — never blindly kill it (#455). A
    // user may have started `alp serve` in a terminal before launching the
    // desktop app; killing that server and racing to spawn our own can hang.
    //
    // By response shape:
    //   * 2xx /health        — attach if the server proves it is ours (see
    //                          probe_alp_port), and skip the uv-sync + spawn
    //                          dance entirely. Otherwise say that a server we
    //                          cannot verify has the port; send it nothing.
    //   * 503                — server is up but engine isn't ready. Surface
    //                          an actionable message; don't kill (matches
    //                          our wait_for_alp_health 503 contract).
    //   * any other status   — something else is listening on the port. Tell
    //                          the user via the error banner instead of
    //                          force-killing a foreign service.
    //   * Err (conn refused) — nothing is listening. Proceed to spawn.
    let token_file = owned_server::operator_token_path();
    match probe_alp_port(&backend, &api_base(), &token_file).await {
        Err(e) => {
            let mut s = status.lock().await;
            s.error = Some(format!("Could not create an HTTP client: {}", e));
            return;
        }
        Ok(PortHolder::Nobody) => {}
        Ok(PortHolder::OurServer) => {
            // A newly staged key only ever enters a child process that this
            // desktop instance launches with it. This server already runs, so
            // the key cannot be applied to it.
            match pending_rollback.staged_credential_present() {
                Ok(true) => {
                    let mut s = status.lock().await;
                    s.error = Some(format!(
                        "An API server is already running on port {}, but ALP cannot securely apply your new inference API key to a server it did not start. Stop that server, then try setup again.",
                        ALP_PORT,
                    ));
                    return;
                }
                Err(err) => {
                    let mut s = status.lock().await;
                    s.error = Some(format!(
                        "Could not verify the staged inference API key: {}",
                        err
                    ));
                    return;
                }
                Ok(false) => {}
            }
            // Attach to the existing healthy server. Mark every pre-spawn
            // step done so the setup UI doesn't show a half-progress bar
            // (model_ready / ollama_ready stay false otherwise because we
            // skipped those steps).
            if let Err(err) = pending_rollback.confirm(&mut cfg) {
                let mut s = status.lock().await;
                s.error = Some(format!("Could not confirm inference setup: {}", err));
                return;
            }
            let mut s = status.lock().await;
            s.phase = "ready".into();
            s.progress(
                "ready",
                None,
                format!("Connected to existing API server on port {}.", ALP_PORT),
            );
            s.server_ready = true;
            s.model_ready = true;
            s.ollama_ready = true;
            return;
        }
        Ok(PortHolder::Unverified) => {
            fail_unverified_server(&mut *status.lock().await);
            return;
        }
        Ok(PortHolder::EngineNotReady) => {
            let mut s = status.lock().await;
            s.error = Some(format!(
                "An API server is already running on port {} but its \
                 inference engine isn't ready (HTTP 503). If this is your \
                 `alp serve`, wait for it to finish loading and relaunch. \
                 Otherwise, stop that service, then relaunch.",
                ALP_PORT,
            ));
            return;
        }
        Ok(PortHolder::Other(http_status)) => {
            // Something else (a different web server, a stale process,
            // a 4xx-returning instance) is on our port. Don't kill it —
            // give the user actionable info instead.
            let mut s = status.lock().await;
            s.error = Some(format!(
                "Port {} is already in use by another service (it answered \
                 /health with HTTP {}). Stop that service, then \
                 relaunch.\n\nTo identify it:\n  {}",
                ALP_PORT,
                http_status,
                port_owner_hint(),
            ));
            return;
        }
    }

    if let Err(err) = check_alp_port_available() {
        let mut s = status.lock().await;
        s.error = Some(err);
        return;
    }

    let root = project_root.as_ref().unwrap();

    let cargo_bin = resolve_bin("cargo");
    if !std::path::Path::new(&cargo_bin).exists() && cargo_bin == "cargo" {
        let mut s = status.lock().await;
        s.error = Some(format_missing_rust_toolchain());
        return;
    }

    // Install dependencies automatically (handles fresh clones).
    //
    // Capture stderr, check the exit status and surface a useful error
    // BEFORE the long server-start wait. A silent `uv sync` failure (Windows
    // path issues, network problems, lockfile conflicts) would leave
    // `uv run alp serve` in an under-provisioned venv and the user waiting
    // the full 600s health-check window for an error with no actionable
    // detail (issue #331). The status detail message also says this can take
    // a couple of minutes on first boot so users don't restart the app
    // thinking it's stuck.
    {
        let mut s = status.lock().await;
        s.progress(
            "installing_dependencies",
            None,
            "Installing dependencies (uv sync — may take 1-2 min on first boot)...",
        );
    }
    let mut sync_cmd = tokio::process::Command::new(&uv_bin);
    sync_cmd
        .args([
            "sync",
            "--extra",
            "desktop",
            "--extra",
            "inference-cloud",
            "--extra",
            "inference-google",
            // alp_rust lives in a uv dependency group (not the published
            // `desktop` extra) so a wheel install doesn't require it (#584).
            "--group",
            "desktop-native",
            // Install what is missing while retaining unrelated packages.
            // Optional features are opt-in installs on top of
            // this set: spoken replies need `uv sync --inexact --extra voice`,
            // and Kokoro downloads its spaCy English model at first use. An
            // exact sync would uninstall both on every app launch, so voice
            // output would silently disappear again after each restart.
            "--inexact",
        ])
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::piped())
        .current_dir(root);
    // Avoid LD_LIBRARY_PATH leak when running inside an AppImage (#455).
    prepare_subprocess_for_appimage(&mut sync_cmd);
    prepare_backend_python(&mut sync_cmd);
    add_cargo_bin_to_path(&mut sync_cmd);
    sync_cmd.kill_on_drop(true);
    let sync_output = sync_cmd.output().await;
    match sync_output {
        Ok(out) if !out.status.success() => {
            let stderr = String::from_utf8_lossy(&out.stderr);
            let mut s = status.lock().await;
            s.error = Some(format_uv_sync_failure(root, out.status.code(), &stderr));
            return;
        }
        Err(e) => {
            let mut s = status.lock().await;
            s.error = Some(format_uv_sync_spawn_error(root, &uv_bin, &e.to_string()));
            return;
        }
        Ok(_) => {} // success — fall through
    }

    {
        let mut s = status.lock().await;
        s.progress(
            "verifying_extension",
            None,
            "Verifying Rust extension (alp_rust)...",
        );
    }
    if let Err(err) = verify_alp_rust_extension(root, &uv_bin).await {
        let mut s = status.lock().await;
        s.error = Some(err);
        return;
    }

    {
        let mut s = status.lock().await;
        s.progress(
            "starting_server",
            None,
            format!("Starting API server from {}...", root.display()),
        );
    }

    let mut cmd = tokio::process::Command::new(&uv_bin);
    let mut serve_argv = alp_serve_argv(&plan.serve_args);
    // If the Ollama pull fell back to a different tag than planned, serve the
    // tag that is actually present. boot_plan always emits `--model` followed
    // immediately by its value, so `i + 1` is in bounds.
    if let Some(m) = &serve_model_override {
        match serve_argv.iter().position(|a| a == "--model") {
            Some(i) if i + 1 < serve_argv.len() => serve_argv[i + 1] = m.clone(),
            _ => eprintln!(
                "Warning: resolved model {:?} could not be applied; \
                 '--model <value>' not found in serve args {:?}",
                m, serve_argv
            ),
        }
    }
    cmd.args(&serve_argv)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::piped())
        .current_dir(root);
    // Avoid LD_LIBRARY_PATH leak when running inside an AppImage (#455) —
    // do this BEFORE cmd.env() calls below so our explicit cloud-key env
    // additions aren't accidentally stripped.
    prepare_subprocess_for_appimage(&mut cmd);
    prepare_backend_python(&mut cmd);

    // Inject cloud API keys from secure desktop storage.
    for (key, value) in cloud_keys_for_inference(&cfg) {
        cmd.env(&key, &value);
    }
    // The app checks for no updates, and nobody would see the notice `alp serve`
    // prints for a person at a terminal.
    cmd.env("ALP_NO_UPDATE_CHECK", "1");
    // A fresh operator credential for this child only, in its environment
    // (never argv, which other users can list). With it set, `alp serve`
    // writes no token file.
    let operator = match OperatorCredential::generate() {
        Ok(credential) => credential,
        Err(err) => {
            let mut s = status.lock().await;
            s.error = Some(format!(
                "Could not create the operator credential for the API server: {err}"
            ));
            return;
        }
    };
    cmd.env(OPERATOR_TOKEN_ENV, operator.expose());
    end_with_this_app(&mut cmd);
    let alp_child = spawn_backend_child(&mut cmd);

    match alp_child {
        Ok(mut child) => {
            // Start draining stderr immediately. If we wait until the
            // health check returns we risk filling the 4 KB Windows pipe
            // buffer during startup logging and hanging the child before
            // it can bind its HTTP port — exactly the symptom in #309.
            let stderr_handle = child.stderr.take();
            let mut mgr = backend.lock().await;
            mgr.register_alp(ChildHandle { child }, operator);
            let tail = mgr.alp_stderr_tail.clone();
            drop(mgr);
            if let Some(stderr) = stderr_handle {
                spawn_alp_stderr_drainer(stderr, tail);
            }
        }
        Err(e) => {
            let mut s = status.lock().await;
            s.error = Some(format!(
                "Could not start alp server: {}. \
                 Make sure uv is installed (https://astral.sh/uv) and the ALP repo is cloned at {}",
                e,
                root.display(),
            ));
            return;
        }
    }

    match wait_for_alp_health(&api_base(), Duration::from_secs(600), &backend).await {
        ALPStartResult::Ready => {}
        ALPStartResult::NotOurServer => {
            let mut s = status.lock().await;
            s.error = Some(format_not_our_server(ALP_PORT, root));
            return;
        }
        ALPStartResult::ServiceUnavailable(body) => {
            let mut s = status.lock().await;
            s.error = Some(format!(
                "ALP server is running but the inference engine is not available \
                 (HTTP 503). This usually means the configured model couldn't be loaded.\n\n\
                 Check the server logs, or run 'uv run alp serve --port {}{}' \
                 from {} to see the engine error.\n\n\
                 Server response:\n{}",
                ALP_PORT,
                // Show the args actually passed (after `serve --port <port>`),
                // including `--host` and any post-fallback `--model` override.
                match serve_argv.get(5..) {
                    Some(rest) if !rest.is_empty() => format!(" {}", rest.join(" ")),
                    _ => String::new(),
                },
                root.display(),
                body.trim(),
            ));
            return;
        }
        ALPStartResult::EarlyExit { code, stderr } => {
            // `None` here means the OS didn't expose an exit code — on
            // Unix that's a signal kill (SIGKILL/SIGSEGV/...), on Windows
            // it means the process was terminated externally (Task
            // Manager, parent-of-parent, AV). "unknown" covers both.
            let code_str = code
                .map(|c| c.to_string())
                .unwrap_or_else(|| "unknown".into());
            let mut s = status.lock().await;
            s.error = Some(if stderr.is_empty() {
                format!(
                    "ALP server exited (code {}) before becoming ready.\n\n\
                     No stderr output. Check that:\n\
                     1. uv is installed ({})\n\
                     2. The ALP repo is at {}\n\
                     3. 'uv sync' completes in that directory",
                    code_str,
                    uv_bin,
                    root.display(),
                )
            } else {
                format!(
                    "ALP server exited (code {}) before becoming ready.\n\nStderr:\n{}",
                    code_str, stderr,
                )
            });
            return;
        }
        ALPStartResult::Timeout => {
            let stderr = read_alp_stderr_tail(&backend).await;
            let mut s = status.lock().await;
            s.error = Some(if stderr.is_empty() {
                format!(
                    "ALP server did not become ready within 10 minutes. Check that:\n\
                     1. uv is installed ({})\n\
                     2. The ALP repo is at {}\n\
                     3. Run 'uv sync' in that directory",
                    uv_bin,
                    root.display(),
                )
            } else {
                format!(
                    "ALP server did not become ready within 10 minutes.\n\nStderr:\n{}",
                    stderr,
                )
            });
            return;
        }
    }

    if let Err(err) = pending_rollback.confirm(&mut cfg) {
        let mut s = status.lock().await;
        s.error = Some(format!("Could not confirm inference setup: {}", err));
        return;
    }

    {
        let mut s = status.lock().await;
        s.server_ready = true;
        s.phase = "ready".into();
        s.progress("ready", None, "All systems ready.");
    }

    // Phase 4: done. We intentionally do NOT auto-pull the rest of the
    // Qwen3.5 ladder here. Pulling every model that "fits" in RAM (up to
    // qwen3.5:122b ≈ 81 GB) in an un-cancellable background task would
    // silently consume tens of gigabytes. The startup model pulled in Phase 2
    // is enough to make the app fully usable; additional models are opt-in
    // (Settings → "ollama pull <model>", or the `pull_model` command invoked
    // from the UI).
}

// ---------------------------------------------------------------------------
// Tauri commands
// ---------------------------------------------------------------------------

fn api_base() -> String {
    format!("http://{ALP_HOST}:{ALP_PORT}")
}

#[tauri::command]
async fn get_setup_status(state: tauri::State<'_, SharedStatus>) -> Result<SetupStatus, String> {
    Ok(state.lock().await.clone())
}

#[tauri::command]
fn get_api_base() -> String {
    api_base()
}

#[tauri::command]
async fn start_backend(
    backend: tauri::State<'_, SharedBackend>,
    status: tauri::State<'_, SharedStatus>,
) -> Result<(), String> {
    if read_configured_inference_config().is_none() {
        let mut status = status.lock().await;
        withdraw_server(&mut status);
        *status = SetupStatus::default();
        return Err("Choose an inference source before starting ALP.".into());
    }
    let b = backend.inner().clone();
    let s = status.inner().clone();
    start_managed_boot(b, s).await;
    Ok(())
}

#[tauri::command]
async fn stop_backend(
    backend: tauri::State<'_, SharedBackend>,
    status: tauri::State<'_, SharedStatus>,
) -> Result<(), String> {
    stop_server(backend.inner(), status.inner()).await;
    Ok(())
}

/// The operator bootstrap credential of the `alp serve` this app started, for
/// the main window to exchange for an operator session
/// (`POST /v1/operator/session`).
///
/// `None` until that server is ready, after it stops or exits, whenever the
/// app is attached to a server it did not start, and whenever the listener on
/// the port cannot prove it is that child right now. The caller must send the
/// credential only to that server, the address `get_api_base` returns.
#[tauri::command]
async fn operator_bootstrap(
    webview: tauri::Webview,
    backend: tauri::State<'_, SharedBackend>,
    status: tauri::State<'_, SharedStatus>,
) -> Result<Option<String>, String> {
    if !may_receive_operator_credential(webview.label()) {
        return Err("Only the main ALP window can sign in as the operator.".into());
    }
    Ok(owned_operator_credential(backend.inner(), status.inner(), &api_base()).await)
}

/// The credential for `operator_bootstrap`: only while our child runs, after
/// boot reported it ready, and once the listener at `base` proved it is that
/// child.
async fn owned_operator_credential(
    backend: &SharedBackend,
    status: &SharedStatus,
    base: &str,
) -> Option<String> {
    if !status.lock().await.server_ready {
        return None;
    }
    // The credential and the challenge come from the same child.
    let (credential, challenge) = {
        let mut manager = backend.lock().await;
        let challenge = manager.owned_server_challenge()?;
        (manager.running_alp_operator_credential()?, challenge)
    };
    challenge.check(base).await.then_some(credential)
}

/// Abort startup, stop every child, discard an unworkable source, and return
/// the UI to the inert chooser. This is the recovery path for setup failures.
#[tauri::command]
async fn reset_inference_source(
    backend: tauri::State<'_, SharedBackend>,
    status: tauri::State<'_, SharedStatus>,
) -> Result<(), String> {
    stop_server(backend.inner(), status.inner()).await;
    discard_pending_inference_setup()?;
    *status.lock().await = SetupStatus::default();
    Ok(())
}

// ---------------------------------------------------------------------------
// Requests to the local ALP server
// ---------------------------------------------------------------------------
//
// These commands take the API base URL from the webview, which is untrusted.
// They accept only the local server, the same hosts the webview CSP's
// `connect-src` allows, so a command never reaches a host the webview itself
// could not, and never sends the local API key anywhere else.

const NON_LOCAL_API_URL: &str = "The API URL must be an http:// address on localhost or 127.0.0.1.";

/// Largest page of traces the desktop app asks for.
const MAX_TRACE_LIMIT: u32 = 500;

/// Largest recording the desktop app forwards for transcription.
const MAX_TRANSCRIPTION_BYTES: usize = 25 * 1024 * 1024;

/// The server keeps only the first 200 characters of `hotwords`.
const MAX_HOTWORDS_CHARS: usize = 200;

/// Plain `http` on `localhost` or `127.0.0.1`, without credentials.
fn is_local_origin(url: &reqwest::Url) -> bool {
    url.scheme() == "http"
        && matches!(url.host_str(), Some("localhost" | "127.0.0.1"))
        && url.username().is_empty()
        && url.password().is_none()
}

/// Validate the API base URL sent by the webview and return it without a
/// trailing slash. An empty value means the managed backend.
fn local_api_base(api_url: &str) -> Result<String, String> {
    let api_url = api_url.trim();
    if api_url.is_empty() {
        return Ok(api_base());
    }
    let url = reqwest::Url::parse(api_url).map_err(|_| NON_LOCAL_API_URL.to_owned())?;
    if !is_local_origin(&url) || url.query().is_some() || url.fragment().is_some() {
        return Err(NON_LOCAL_API_URL.to_owned());
    }
    Ok(url.as_str().trim_end_matches('/').to_owned())
}

/// HTTP client for the local server. It follows a redirect only while the
/// target stays local, so a loopback listener cannot bounce a request, or the
/// API key it carries, to a remote host.
fn local_http_client() -> Result<reqwest::Client, String> {
    loopback::client()
        .redirect(reqwest::redirect::Policy::custom(|attempt| {
            if attempt.previous().len() < 5 && is_local_origin(attempt.url()) {
                attempt.follow()
            } else {
                attempt.stop()
            }
        }))
        .build()
        .map_err(|e| format!("Failed to build HTTP client: {}", e))
}

/// GET `path` from the local server and return the JSON body. Any status but
/// 2xx is an error, so an answer without data, such as a 401, never looks like
/// an empty result; the web UI then asks again itself, with its API key.
async fn get_local_json(api_url: &str, path: &str) -> Result<serde_json::Value, String> {
    get_local_json_if(api_url, path, |status| status.is_success()).await
}

/// Ask the local server for its health. `alp serve` answers 503 while its
/// engine is down. The server itself is then up, and the web UI must not say
/// that it can't be reached, so a 503 counts as an answer here.
async fn get_local_health(api_url: &str) -> Result<serde_json::Value, String> {
    get_local_json_if(api_url, "/health", |status| {
        status.is_success() || status == reqwest::StatusCode::SERVICE_UNAVAILABLE
    })
    .await
}

/// GET `path` from the local server and return the JSON body when `accepts`
/// takes the status. The error names the status only: the body comes from
/// whatever answered.
async fn get_local_json_if(
    api_url: &str,
    path: &str,
    accepts: impl Fn(reqwest::StatusCode) -> bool,
) -> Result<serde_json::Value, String> {
    let url = format!("{}{}", local_api_base(api_url)?, path);
    let resp = local_http_client()?
        .get(&url)
        .send()
        .await
        .map_err(|e| format!("Connection failed: {}", e))?;
    let status = resp.status();
    if !accepts(status) {
        return Err(format!(
            "The server answered with HTTP {}.",
            status.as_u16()
        ));
    }
    resp.json()
        .await
        .map_err(|e| format!("Invalid response: {}", e))
}

fn validate_trace_limit(limit: u32) -> Result<u32, String> {
    if (1..=MAX_TRACE_LIMIT).contains(&limit) {
        Ok(limit)
    } else {
        Err(format!("limit must be between 1 and {}.", MAX_TRACE_LIMIT))
    }
}

/// Check the transcription inputs that come from the webview.
fn validate_transcription_input(
    audio_len: usize,
    filename: &str,
    hotwords: Option<&str>,
    language: Option<&str>,
) -> Result<(), String> {
    if audio_len == 0 || audio_len > MAX_TRANSCRIPTION_BYTES {
        return Err("The recording must be between 1 byte and 25 MiB.".into());
    }
    let filename_ok = (1..=128).contains(&filename.len())
        && !filename.starts_with('.')
        && filename
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
    if !filename_ok {
        return Err("The recording file name is not valid.".into());
    }
    if let Some(words) = hotwords
        && words.chars().count() > MAX_HOTWORDS_CHARS
    {
        return Err(format!(
            "Hotwords must be at most {} characters.",
            MAX_HOTWORDS_CHARS
        ));
    }
    if let Some(lang) = language
        && (lang.len() > 16
            || !lang
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_')))
    {
        return Err("The language code is not valid.".into());
    }
    Ok(())
}

#[tauri::command]
async fn check_health(api_url: String) -> Result<serde_json::Value, String> {
    get_local_health(&api_url).await
}

#[tauri::command]
async fn fetch_energy(api_url: String) -> Result<serde_json::Value, String> {
    get_local_json(&api_url, "/v1/telemetry/energy").await
}

#[tauri::command]
async fn fetch_telemetry(api_url: String) -> Result<serde_json::Value, String> {
    get_local_json(&api_url, "/v1/telemetry/stats").await
}

#[tauri::command]
async fn fetch_traces(api_url: String, limit: u32) -> Result<serde_json::Value, String> {
    let limit = validate_trace_limit(limit)?;
    get_local_json(&api_url, &format!("/v1/traces?limit={}", limit)).await
}

#[tauri::command]
async fn fetch_models(api_url: String) -> Result<serde_json::Value, String> {
    get_local_json(&api_url, "/v1/models").await
}

/// Transcribe audio via the speech API endpoint.
#[tauri::command]
async fn transcribe_audio(
    api_url: String,
    audio_data: Vec<u8>,
    filename: String,
    hotwords: Option<String>,
    language: Option<String>,
    api_key: Option<String>,
) -> Result<serde_json::Value, String> {
    let url = format!("{}/v1/speech/transcribe", local_api_base(&api_url)?);
    validate_transcription_input(
        audio_data.len(),
        &filename,
        hotwords.as_deref(),
        language.as_deref(),
    )?;
    let client = local_http_client()?;

    let part = reqwest::multipart::Part::bytes(audio_data)
        .file_name(filename)
        .mime_str("audio/webm")
        .map_err(|e| format!("Failed to create multipart: {}", e))?;

    let mut form = reqwest::multipart::Form::new().part("file", part);
    // Optional vocabulary hint, e.g. the wake word in hands-free mode.
    if let Some(words) = hotwords.filter(|w| !w.trim().is_empty()) {
        form = form.text("hotwords", words);
    }
    if let Some(lang) = language.filter(|l| !l.trim().is_empty()) {
        form = form.text("language", lang);
    }

    let mut request = client.post(&url);
    if let Some(key) = api_key.filter(|key| !key.is_empty()) {
        request = request.bearer_auth(key);
    }
    let resp = request
        .multipart(form)
        .send()
        .await
        .map_err(|e| format!("Connection failed: {}", e))?;
    let status = resp.status();
    let body = resp
        .text()
        .await
        .map_err(|e| format!("Invalid response: {}", e))?;
    if !status.is_success() {
        let detail = serde_json::from_str::<serde_json::Value>(&body)
            .ok()
            .and_then(|value| {
                value
                    .get("detail")
                    .and_then(|detail| detail.as_str())
                    .map(str::to_string)
            })
            .filter(|detail| !detail.is_empty())
            .unwrap_or(body);
        return Err(format!(
            "Transcription failed ({}): {}",
            status.as_u16(),
            detail
        ));
    }
    serde_json::from_str(&body).map_err(|e| format!("Invalid response: {}", e))
}

// ---------------------------------------------------------------------------
// Cloud API key management
// ---------------------------------------------------------------------------

const SECURE_KEY_SERVICE: &str = "ALP Cloud Keys";
// A first-run custom credential is kept in its own secure-storage slot until
// the managed backend has passed every readiness gate.  In particular, do not
// overwrite an existing <ENGINE>_API_KEY while setup can still be cancelled.
const PENDING_INFERENCE_API_KEY: &str = "ALP_PENDING_INFERENCE_API_KEY";
const MANAGED_CLOUD_KEY_NAMES: &[&str] = &[
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY",
    "ATLASCLOUD_API_KEY",
    "MINIMAX_API_KEY",
    "DEEPSEEK_API_KEY",
    "TAVILY_API_KEY",
    // Speech providers with their own key (Settings > Voice).
    "DEEPGRAM_API_KEY",
    "CARTESIA_API_KEY",
    "ELEVENLABS_API_KEY",
];

fn validate_cloud_key_name(key_name: &str) -> Result<(), String> {
    let valid = !key_name.is_empty()
        && key_name.len() <= 128
        && key_name.ends_with("_API_KEY")
        && key_name
            .chars()
            .all(|ch| ch.is_ascii_uppercase() || ch.is_ascii_digit() || ch == '_');
    if valid {
        Ok(())
    } else {
        Err(format!("Invalid API key name: {}", key_name))
    }
}

fn engine_api_key_name(engine: &str) -> String {
    let normalized: String = engine
        .chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() {
                ch.to_ascii_uppercase()
            } else {
                '_'
            }
        })
        .collect();
    let trimmed = normalized.trim_matches('_');
    let engine_name = if trimmed.is_empty() {
        CUSTOM_FALLBACK_ENGINE.to_ascii_uppercase()
    } else {
        trimmed.to_string()
    };
    format!("{}_API_KEY", engine_name)
}

/// The keys ALP keeps in the keychain: each cloud provider's, the web search
/// tool's, and one `<ENGINE>_API_KEY` per OpenAI-compatible server type, so
/// several servers can each have their own key.
fn managed_cloud_key_names() -> Vec<String> {
    let mut names: Vec<String> = MANAGED_CLOUD_KEY_NAMES
        .iter()
        .map(|name| (*name).to_string())
        .chain(
            CUSTOM_ENGINES
                .iter()
                .map(|engine| engine_api_key_name(engine)),
        )
        .collect();
    names.sort();
    names.dedup();
    names
}

/// The webview may only write the keys ALP manages and lists in Settings. Any
/// other `*_API_KEY` name would be a keychain entry the user can neither see
/// nor remove in ALP, and the hot reload would set it in the server's
/// environment. That includes the first-run staging slot
/// (`PENDING_INFERENCE_API_KEY`), which only `set_inference_source` fills.
fn validate_managed_cloud_key_name(key_name: &str, managed: &[String]) -> Result<(), String> {
    if managed.iter().any(|name| name == key_name) {
        Ok(())
    } else {
        Err("ALP does not store this API key.".into())
    }
}

fn secure_store_get(key_name: &str) -> Result<Option<String>, String> {
    validate_cloud_key_name(key_name)?;
    let entry = keyring::Entry::new(SECURE_KEY_SERVICE, key_name).map_err(|err| {
        format!(
            "Failed to open secure key storage for {}: {}",
            key_name, err
        )
    })?;
    match entry.get_password() {
        Ok(value) => Ok(Some(value)),
        Err(keyring::Error::NoEntry) => Ok(None),
        Err(err) => Err(format!(
            "Failed to read {} from secure key storage: {}",
            key_name, err
        )),
    }
}

fn secure_store_set(key_name: &str, key_value: &str) -> Result<(), String> {
    validate_cloud_key_name(key_name)?;
    let entry = keyring::Entry::new(SECURE_KEY_SERVICE, key_name).map_err(|err| {
        format!(
            "Failed to open secure key storage for {}: {}",
            key_name, err
        )
    })?;
    if key_value.is_empty() {
        return match entry.delete_credential() {
            Ok(()) => Ok(()),
            Err(keyring::Error::NoEntry) => Ok(()),
            Err(err) => Err(format!(
                "Failed to remove {} from secure key storage: {}",
                key_name, err
            )),
        };
    }
    entry
        .set_password(key_value)
        .map_err(|err| format!("Failed to save {} in secure key storage: {}", key_name, err))
}

trait InferenceCredentialStore: Send + Sync {
    fn get(&self, key_name: &str) -> Result<Option<String>, String>;
    fn set(&self, key_name: &str, key_value: &str) -> Result<(), String>;
}

struct SystemInferenceCredentialStore;

impl InferenceCredentialStore for SystemInferenceCredentialStore {
    fn get(&self, key_name: &str) -> Result<Option<String>, String> {
        secure_store_get(key_name)
    }

    fn set(&self, key_name: &str, key_value: &str) -> Result<(), String> {
        secure_store_set(key_name, key_value)
    }
}

/// Read cloud keys from secure desktop storage and return key=value pairs.
fn read_cloud_keys() -> Vec<(String, String)> {
    managed_cloud_key_names()
        .into_iter()
        .filter_map(|key| match secure_store_get(&key) {
            Ok(Some(value)) if !value.is_empty() => Some((key, value)),
            _ => None,
        })
        .collect()
}

/// Overlay a staged first-run credential onto the child-process environment.
/// The durable provider key remains untouched until setup is confirmed.
fn cloud_keys_for_inference(cfg: &InferenceConfig) -> Vec<(String, String)> {
    let mut keys = read_cloud_keys();
    let Some(credential) = PendingInferenceCredential::for_config(cfg) else {
        return keys;
    };
    let Ok(Some(staged)) = secure_store_get(PENDING_INFERENCE_API_KEY) else {
        return keys;
    };
    if staged.is_empty() {
        return keys;
    }
    keys.retain(|(name, _)| name != &credential.target_key);
    keys.push((credential.target_key, staged));
    keys
}

/// What a cloud-key reload did. `save_cloud_key` ignores it; tests read it.
#[derive(Debug, PartialEq, Eq)]
enum KeyReload {
    /// Boot has not reported our server ready.
    NotReady,
    /// No `alp serve` of ours is running.
    NotOwned,
    /// The listener could not prove it is our child; nothing was sent.
    NotProven,
    /// The operator session could not be made.
    NoSession,
    /// The server answered the reload with this HTTP status.
    Answered(u16),
    /// The reload request failed.
    Unreachable,
}

/// Hot-reload only a live server process launched and owned by this desktop
/// process. A healthy-looking loopback listener is not proof of ownership and
/// must never receive raw credentials.
async fn reload_cloud_keys_for_owned_backend(
    backend: &SharedBackend,
    status: &SharedStatus,
    keys: Vec<(String, String)>,
) -> KeyReload {
    reload_cloud_keys_for_owned_backend_at(backend, status, keys, &api_base()).await
}

/// Send `keys` to `POST <base>/v1/cloud/reload`, which needs an operator
/// session. The server must first prove it is our child; only then does the
/// app exchange the child's credential for a session (once per child) and
/// send the keys with it.
async fn reload_cloud_keys_for_owned_backend_at(
    backend: &SharedBackend,
    status: &SharedStatus,
    keys: Vec<(String, String)>,
    base: &str,
) -> KeyReload {
    if !status.lock().await.server_ready {
        return KeyReload::NotReady;
    }

    // Keep the manager lock for the whole exchange so stop/reset cannot kill
    // our child and let an unrelated process claim the port between the
    // ownership proof and the credential POSTs.
    let mut manager = backend.lock().await;
    let Some(challenge) = manager.owned_server_challenge() else {
        return KeyReload::NotOwned;
    };
    if !challenge.check(base).await {
        return KeyReload::NotProven;
    }
    let Some(client) = owned_server::owned_server_client(Duration::from_secs(10)) else {
        return KeyReload::Unreachable;
    };
    let key_map: serde_json::Map<String, serde_json::Value> = keys
        .into_iter()
        .map(|(key, value)| (key, serde_json::Value::String(value)))
        .collect();
    let body = serde_json::json!({ "keys": key_map });

    let first = post_cloud_key_reload(&mut manager, &client, base, &body).await;
    if first != KeyReload::Answered(401) {
        return first;
    }
    // The server forgets a session after its lifetime: make a new one, once.
    manager.alp_operator.session = None;
    post_cloud_key_reload(&mut manager, &client, base, &body).await
}

/// POST the reload with the app's operator session, making the session first
/// when there is none. The client follows no redirect: a 307 or 308 would
/// resend the keys to whatever host the Location header names.
async fn post_cloud_key_reload(
    manager: &mut BackendManager,
    client: &reqwest::Client,
    base: &str,
    body: &serde_json::Value,
) -> KeyReload {
    if manager.alp_operator.session.is_none() {
        let Some(credential) = manager.alp_operator.current() else {
            return KeyReload::NotOwned;
        };
        let Some(session) = owned_server::exchange_operator_session(client, base, credential).await
        else {
            return KeyReload::NoSession;
        };
        manager.alp_operator.session = Some(session);
    }
    let Some(session) = manager.alp_operator.session.as_ref() else {
        return KeyReload::NoSession;
    };
    match client
        .post(format!("{}/v1/cloud/reload", base.trim_end_matches('/')))
        .header(owned_server::OPERATOR_HEADER, session.expose())
        .json(body)
        .send()
        .await
    {
        Ok(resp) => KeyReload::Answered(resp.status().as_u16()),
        Err(_) => KeyReload::Unreachable,
    }
}

/// Save a single cloud API key to secure desktop storage.
#[tauri::command]
async fn save_cloud_key(
    key_name: String,
    key_value: String,
    backend: tauri::State<'_, SharedBackend>,
    status: tauri::State<'_, SharedStatus>,
) -> Result<(), String> {
    validate_managed_cloud_key_name(&key_name, &managed_cloud_key_names())?;
    let key_value = key_value.trim().to_string();
    secure_store_set(&key_name, &key_value)?;

    // Tell only our own ready child to hot-reload its cloud engine.  Posting to
    // a merely responsive port would disclose the raw key to a port squatter.
    reload_cloud_keys_for_owned_backend(
        backend.inner(),
        status.inner(),
        vec![(key_name, key_value)],
    )
    .await;

    Ok(())
}

/// Get which cloud providers have keys configured (without exposing values).
#[tauri::command]
async fn get_cloud_key_status() -> Result<serde_json::Value, String> {
    let status: Vec<serde_json::Value> = managed_cloud_key_names()
        .into_iter()
        .map(|key| {
            let set = matches!(secure_store_get(&key), Ok(Some(value)) if !value.is_empty());
            serde_json::json!({ "key": key, "set": set })
        })
        .collect();
    Ok(serde_json::json!(status))
}

/// Return the current inference-source config for the Settings UI.
#[tauri::command]
async fn get_inference_source() -> Result<InferenceConfig, String> {
    Ok(read_inference_config())
}

/// Persist the chosen inference source. `host` is normalized to a bare base
/// URL. An optional API key is stored in secure desktop storage: under
/// `<ENGINE>_API_KEY` for a custom endpoint, under the provider's key (for
/// example `ANTHROPIC_API_KEY`) for a cloud source. Applies on next app launch.
#[tauri::command]
async fn set_inference_source(
    kind: String,
    model: Option<String>,
    host: Option<String>,
    engine: Option<String>,
    provider: Option<String>,
    api_key: Option<String>,
    pending: Option<bool>,
) -> Result<(), String> {
    let cfg = inference_config_from_webview(
        &kind,
        model,
        host,
        engine,
        provider,
        pending.unwrap_or(false),
    )?;
    let api_key = api_key
        .map(|key| key.trim().to_string())
        .filter(|key| !key.is_empty());
    if let Some(key) = &api_key {
        validate_inference_api_key(key)?;
    }

    let store = SystemInferenceCredentialStore;
    if cfg.confirmed {
        persist_confirmed_inference_config(&cfg, api_key.as_deref(), &store)
    } else {
        stage_pending_inference_config(&cfg, api_key.as_deref(), &store)
    }
}

// ---------------------------------------------------------------------------
// Checks the setup screen runs before it saves a source
// ---------------------------------------------------------------------------
//
// Each check runs only when the person submits the setup form, and talks only
// to the server they entered or to their provider's fixed API host. Neither
// starts, downloads or saves anything, and no request follows a redirect, so a
// key never travels to a host other than the one it was entered for.

/// Whether Ollama can be started on this computer, or is already running,
/// and which models the setup screen can offer for it.
#[derive(serde::Serialize, Debug, PartialEq, Eq)]
struct OllamaPresence {
    installed: bool,
    running: bool,
    /// The chat models this Ollama has already downloaded (empty when it is
    /// not running). Embedding-only models are left out.
    models: Vec<String>,
    /// The Qwen model the desktop app downloads for this computer's memory
    /// when the person picks none.
    recommended_model: String,
}

/// The models a running Ollama lists, or `None` when nothing answers.
async fn ollama_tags(timeout: Duration) -> Option<Vec<String>> {
    let client = loopback::client().timeout(timeout).build().ok()?;
    let resp = client
        .get(format!("http://127.0.0.1:{}/api/tags", OLLAMA_PORT))
        .send()
        .await
        .ok()?;
    if !resp.status().is_success() {
        return None;
    }
    let models = read_body_capped(resp, MAX_MODELS_RESPONSE_BYTES)
        .await
        .and_then(|body| serde_json::from_slice::<serde_json::Value>(&body).ok())
        .map(|body| ollama_chat_models(&parse_ollama_model_names(&body)))
        .unwrap_or_default();
    Some(models)
}

/// The installed models worth offering for chat: valid Ollama names that are
/// not embedding-only, at most [`MAX_LISTED_MODELS`].
fn ollama_chat_models(names: &[String]) -> Vec<String> {
    let mut models: Vec<String> = Vec::new();
    for name in names {
        if validate_ollama_model_name(name).is_ok()
            && !model_name_looks_embedding_only(name)
            && !models.contains(name)
        {
            models.push(name.clone());
        }
    }
    models.truncate(MAX_LISTED_MODELS);
    models
}

/// Look for an Ollama the boot sequence could use, and the models it has.
/// Read-only: it starts and downloads nothing, so the chooser can show it
/// before the person consents.
#[tauri::command]
async fn detect_ollama() -> Result<OllamaPresence, String> {
    let (installed, ram_gb) = tauri::async_runtime::spawn_blocking(|| {
        let bin = std::path::PathBuf::from(resolve_bin("ollama"));
        (bin.is_absolute() && bin.is_file(), total_ram_gb())
    })
    .await
    .unwrap_or((false, 8.0));
    let tags = ollama_tags(Duration::from_millis(1500)).await;
    Ok(OllamaPresence {
        installed,
        running: tags.is_some(),
        models: tags.unwrap_or_default(),
        recommended_model: default_local_model(ram_gb).to_owned(),
    })
}

/// What an OpenAI-compatible server said about `GET /v1/models`.
#[derive(serde::Serialize, Debug, PartialEq, Eq)]
#[serde(tag = "status", rename_all = "snake_case")]
enum EndpointCheck {
    /// The server answered, and lists the model if one was named. `models`
    /// is what it offers for chat.
    Ready { models: Vec<String> },
    /// The server answered but does not list the named model; `models` is
    /// what it offers.
    ModelMissing { models: Vec<String> },
    /// The server wants a different API key (401 or 403).
    Unauthorized,
    /// Nothing answered at that address.
    Unreachable,
    /// Something answered, but not like an OpenAI-compatible server.
    Incompatible { http_status: u16 },
}

/// The most models a check returns. OpenRouter lists about 500.
const MAX_LISTED_MODELS: usize = 1000;
/// The largest model list a check reads. OpenRouter's is about 1 MB.
const MAX_MODELS_RESPONSE_BYTES: usize = 4 * 1024 * 1024;

/// Words in a model id that mark it as something other than a chat model:
/// embeddings, rerankers, speech, images, video and moderation.
fn model_looks_non_chat(model: &str) -> bool {
    let name = model.to_ascii_lowercase();
    model_name_looks_embedding_only(&name)
        || [
            "tts",
            "whisper",
            "transcribe",
            "speech",
            "audio",
            "realtime",
            "dall-e",
            "image",
            "imagen",
            "veo",
            "moderation",
            "aqa",
        ]
        .iter()
        .any(|marker| name.contains(marker))
}

/// The ids in an OpenAI-style model list (`{"data": [{"id": ...}]}`), or
/// `None` when the body is not one. Ids that could not be a model name, and
/// entries whose `architecture.output_modalities` (OpenRouter) leaves out
/// text, are dropped.
fn parse_model_ids(body: &[u8]) -> Option<Vec<String>> {
    let value: serde_json::Value = serde_json::from_slice(body).ok()?;
    let data = value.get("data")?.as_array()?;
    Some(
        data.iter()
            .filter(|entry| {
                entry
                    .pointer("/architecture/output_modalities")
                    .and_then(serde_json::Value::as_array)
                    .is_none_or(|kinds| kinds.iter().any(|kind| kind.as_str() == Some("text")))
            })
            .filter_map(|entry| entry.get("id")?.as_str())
            .filter(|id| validate_custom_model_name(id).is_ok())
            .map(str::to_owned)
            .collect(),
    )
}

/// The ids in a Gemini model list (`{"models": [{"name": "models/..."}]}`)
/// that can generate text, without the `models/` prefix.
fn parse_gemini_model_ids(body: &[u8]) -> Option<Vec<String>> {
    let value: serde_json::Value = serde_json::from_slice(body).ok()?;
    let models = value.get("models")?.as_array()?;
    Some(
        models
            .iter()
            .filter(|entry| {
                entry
                    .get("supportedGenerationMethods")
                    .and_then(serde_json::Value::as_array)
                    .is_none_or(|methods| {
                        methods
                            .iter()
                            .any(|method| method.as_str() == Some("generateContent"))
                    })
            })
            .filter_map(|entry| entry.get("name")?.as_str())
            .map(|name| name.strip_prefix("models/").unwrap_or(name))
            .filter(|id| validate_custom_model_name(id).is_ok())
            .map(str::to_owned)
            .collect(),
    )
}

/// Chat models from `ids`, without duplicates, at most [`MAX_LISTED_MODELS`].
fn chat_model_ids(ids: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut models: Vec<String> = Vec::new();
    for id in ids {
        if !model_looks_non_chat(&id) && !models.contains(&id) {
            models.push(id);
            if models.len() == MAX_LISTED_MODELS {
                break;
            }
        }
    }
    models
}

fn classify_endpoint_response(http_status: u16, body: &[u8], model: Option<&str>) -> EndpointCheck {
    match http_status {
        401 | 403 => EndpointCheck::Unauthorized,
        200..=299 => match parse_model_ids(body) {
            None => EndpointCheck::Incompatible { http_status },
            Some(ids) => {
                let listed = model.is_none_or(|model| ids.iter().any(|id| id == model));
                let models = chat_model_ids(ids);
                if listed {
                    EndpointCheck::Ready { models }
                } else {
                    EndpointCheck::ModelMissing { models }
                }
            }
        },
        other => EndpointCheck::Incompatible { http_status: other },
    }
}

/// Read a response body, or `None` once it passes `limit` bytes.
async fn read_body_capped(mut resp: reqwest::Response, limit: usize) -> Option<Vec<u8>> {
    let mut body = Vec::new();
    while let Some(chunk) = resp.chunk().await.ok()? {
        if body.len() + chunk.len() > limit {
            return None;
        }
        body.extend_from_slice(&chunk);
    }
    Some(body)
}

async fn probe_inference_endpoint(
    host: &str,
    model: Option<&str>,
    api_key: Option<&str>,
) -> EndpointCheck {
    let Ok(client) = loopback::client_for(host)
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(5))
        .build()
    else {
        return EndpointCheck::Unreachable;
    };
    let mut request = client.get(format!("{}/v1/models", host.trim_end_matches('/')));
    if let Some(key) = api_key {
        request = request.bearer_auth(key);
    }
    let Ok(resp) = request.send().await else {
        return EndpointCheck::Unreachable;
    };
    let http_status = resp.status().as_u16();
    if !resp.status().is_success() {
        return classify_endpoint_response(http_status, &[], model);
    }
    match read_body_capped(resp, MAX_MODELS_RESPONSE_BYTES).await {
        Some(body) => classify_endpoint_response(http_status, &body, model),
        None => EndpointCheck::Incompatible { http_status },
    }
}

/// Ask a custom server for its models before the setup screen saves it.
/// Without `model`, the check only lists what the server offers.
#[tauri::command]
async fn check_inference_endpoint(
    host: String,
    model: Option<String>,
    api_key: Option<String>,
) -> Result<EndpointCheck, String> {
    let host = validate_custom_host(&host)?;
    let model = model
        .map(|model| model.trim().to_owned())
        .filter(|model| !model.is_empty());
    if let Some(model) = &model {
        validate_custom_model_name(model)?;
    }
    let api_key = api_key
        .map(|key| key.trim().to_owned())
        .filter(|key| !key.is_empty());
    if let Some(key) = &api_key {
        validate_inference_api_key(key)?;
    }
    Ok(probe_inference_endpoint(&host, model.as_deref(), api_key.as_deref()).await)
}

/// What a cloud provider said about an API key.
#[derive(serde::Serialize, Debug, PartialEq, Eq)]
#[serde(tag = "status", rename_all = "snake_case")]
enum CloudKeyCheck {
    /// The provider accepted the key. `models` is its current chat models,
    /// or empty when it could not list them; the setup screen then offers
    /// its built-in list.
    Valid { models: Vec<String> },
    /// The provider rejected the key.
    Invalid,
    /// The provider answered in a way that says nothing about the key.
    Unverified { http_status: u16 },
    /// The provider could not be reached.
    Unreachable,
}

fn classify_cloud_key_response(provider: &CloudProvider, http_status: u16) -> CloudKeyCheck {
    match http_status {
        200..=299 => CloudKeyCheck::Valid { models: Vec::new() },
        401 | 403 => CloudKeyCheck::Invalid,
        // Gemini answers an unknown key with 400 API_KEY_INVALID.
        400 if provider.id == "google" => CloudKeyCheck::Invalid,
        other => CloudKeyCheck::Unverified { http_status: other },
    }
}

/// The chat models in a provider's model list, as the cloud engine names
/// them: with the provider's routing prefix, and only ids the engine sends
/// to that provider.
fn parse_cloud_models(provider: &CloudProvider, body: &[u8]) -> Vec<String> {
    let ids = match provider.list_format {
        ModelListFormat::OpenAi => parse_model_ids(body),
        ModelListFormat::Gemini => parse_gemini_model_ids(body),
    };
    let routed = ids.unwrap_or_default().into_iter().filter_map(|id| {
        let model = if provider.model_prefix.is_empty() || id.starts_with(provider.model_prefix) {
            id
        } else {
            format!("{}{}", provider.model_prefix, id)
        };
        validate_cloud_model(provider, &model)
            .is_ok()
            .then_some(model)
    });
    chat_model_ids(routed)
}

/// Check an API key with its provider before the setup screen saves it, and
/// list the provider's models when it accepts the key. Without `api_key`,
/// the key already saved for the provider is checked.
#[tauri::command]
async fn check_cloud_key(
    provider: String,
    api_key: Option<String>,
) -> Result<CloudKeyCheck, String> {
    let provider = cloud_provider(provider.trim()).ok_or("Unknown cloud provider.")?;
    let key = match api_key
        .map(|key| key.trim().to_owned())
        .filter(|key| !key.is_empty())
    {
        Some(key) => key,
        None => secure_store_get(provider.key_name)?
            .filter(|key| !key.is_empty())
            .ok_or_else(|| format!("Enter an API key for {}.", provider.name))?,
    };
    validate_inference_api_key(&key)?;

    let client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(10))
        .build()
        .map_err(|err| format!("Could not create an HTTP client: {}", err))?;
    let mut request = client.get(provider.check_url);
    request = match provider.key_header {
        Some(header) => request.header(header, &key),
        None => request.bearer_auth(&key),
    };
    if let Some((name, value)) = provider.extra_header {
        request = request.header(name, value);
    }
    let Ok(resp) = request.send().await else {
        return Ok(CloudKeyCheck::Unreachable);
    };
    let verdict = classify_cloud_key_response(provider, resp.status().as_u16());
    if !matches!(verdict, CloudKeyCheck::Valid { .. }) {
        return Ok(verdict);
    }
    // The key is good. Its answer is the model list, except where the
    // provider lists models at a separate public address, which is asked
    // without the key.
    let body = match provider.models_url {
        None => read_body_capped(resp, MAX_MODELS_RESPONSE_BYTES).await,
        Some(url) => match client.get(url).send().await {
            Ok(list) if list.status().is_success() => {
                read_body_capped(list, MAX_MODELS_RESPONSE_BYTES).await
            }
            _ => None,
        },
    };
    Ok(CloudKeyCheck::Valid {
        models: body
            .map(|body| parse_cloud_models(provider, &body))
            .unwrap_or_default(),
    })
}

/// Pull a model via Ollama (called from frontend download button).
#[tauri::command]
async fn pull_ollama_model(model_name: String) -> Result<serde_json::Value, String> {
    validate_ollama_model_name(&model_name)?;
    pull_model(&model_name)
        .await
        .map_err(|e| format!("Failed to pull {}: {}", model_name, e))?;
    Ok(serde_json::json!({"status": "ok", "model": model_name}))
}

/// Delete a model from Ollama.
#[tauri::command]
async fn delete_ollama_model(model_name: String) -> Result<serde_json::Value, String> {
    validate_ollama_model_name(&model_name)?;
    let url = format!("http://127.0.0.1:{}/api/delete", OLLAMA_PORT);
    let client = loopback::client()
        .timeout(Duration::from_secs(30))
        .build()
        .map_err(|e| e.to_string())?;
    let resp = client
        .delete(&url)
        .json(&serde_json::json!({"name": model_name}))
        .send()
        .await
        .map_err(|e| format!("Delete failed: {}", e))?;
    if !resp.status().is_success() {
        return Err(format!("Delete returned status {}", resp.status()));
    }
    Ok(serde_json::json!({"status": "deleted", "model": model_name}))
}

// ---------------------------------------------------------------------------
// Inference-source selection (inference.json in the ALP folder)
// ---------------------------------------------------------------------------

#[derive(serde::Serialize, serde::Deserialize, Clone, Copy, Debug, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
#[derive(Default)]
enum SourceKind {
    #[default]
    Ollama,
    Custom,
    /// A hosted provider reached through `alp serve --engine cloud`.
    Cloud,
}

impl SourceKind {
    /// The name the setup UI receives in `SetupStatus::source`.
    fn as_str(self) -> &'static str {
        match self {
            SourceKind::Ollama => "ollama",
            SourceKind::Custom => "custom",
            SourceKind::Cloud => "cloud",
        }
    }
}

#[derive(serde::Serialize, serde::Deserialize, Clone, Debug, Default)]
struct InferenceConfig {
    #[serde(default)]
    kind: SourceKind,
    /// First-run choices stay pending until the complete backend reaches
    /// ready. A config without this field is unconfirmed: it is discarded on
    /// launch and the user must choose a source again.
    #[serde(default)]
    confirmed: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    model: Option<String>,
    /// Bare base URL (no trailing `/v1`), custom only.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    host: Option<String>,
    /// OpenAI-compatible engine key (e.g. "lmstudio"), custom only.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    engine: Option<String>,
    /// Cloud provider id from [`CLOUD_PROVIDERS`] (e.g. "anthropic"), cloud only.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    provider: Option<String>,
}

/// Path to the inference-source config.
fn inference_config_path() -> std::path::PathBuf {
    alp_folder::path().join("inference.json")
}

fn remove_inference_config_at(path: &std::path::Path) -> Result<(), String> {
    match std::fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(format!("Failed to clear inference config: {}", err)),
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct PendingInferenceCredential {
    target_key: String,
}

impl PendingInferenceCredential {
    fn for_config(cfg: &InferenceConfig) -> Option<Self> {
        if cfg.confirmed {
            return None;
        }
        inference_credential_key(cfg).map(|target_key| Self { target_key })
    }
}

/// The secure-storage slot for `cfg`'s credential: `<ENGINE>_API_KEY` for a
/// custom server, the provider's key for a cloud source, none for Ollama.
fn inference_credential_key(cfg: &InferenceConfig) -> Option<String> {
    match cfg.kind {
        SourceKind::Ollama => None,
        SourceKind::Custom => Some(engine_api_key_name(
            cfg.engine.as_deref().unwrap_or(CUSTOM_FALLBACK_ENGINE),
        )),
        SourceKind::Cloud => {
            cloud_provider(cfg.provider.as_deref()?).map(|spec| spec.key_name.to_owned())
        }
    }
}

fn restore_credential(
    store: &dyn InferenceCredentialStore,
    key_name: &str,
    previous: Option<&str>,
) -> Result<(), String> {
    store.set(key_name, previous.unwrap_or(""))
}

/// Persist a returning-user source and its optional credential as one logical
/// transaction. If the config write fails, restore the exact prior key.
fn persist_confirmed_inference_config(
    cfg: &InferenceConfig,
    api_key: Option<&str>,
    store: &dyn InferenceCredentialStore,
) -> Result<(), String> {
    persist_confirmed_inference_config_at(cfg, api_key, store, inference_config_path().as_path())
}

fn persist_confirmed_inference_config_at(
    cfg: &InferenceConfig,
    api_key: Option<&str>,
    store: &dyn InferenceCredentialStore,
    path: &std::path::Path,
) -> Result<(), String> {
    let Some(api_key) = api_key else {
        return write_inference_config_at(cfg, path);
    };
    let Some(target_key) = inference_credential_key(cfg) else {
        return write_inference_config_at(cfg, path);
    };

    let previous = store
        .get(&target_key)
        .map_err(|err| format!("Could not read the existing API key: {}", err))?;
    store
        .set(&target_key, api_key)
        .map_err(|err| format!("Could not store the API key: {}", err))?;
    if let Err(config_err) = write_inference_config_at(cfg, path) {
        return match restore_credential(store, &target_key, previous.as_deref()) {
            Ok(()) => Err(config_err),
            Err(restore_err) => Err(format!(
                "{}; additionally could not restore the previous API key: {}",
                config_err, restore_err
            )),
        };
    }
    Ok(())
}

/// Stage a first-run key in a dedicated secure slot. The real provider key is
/// not touched until the managed server is healthy and setup is confirmed.
fn stage_pending_inference_config(
    cfg: &InferenceConfig,
    api_key: Option<&str>,
    store: &dyn InferenceCredentialStore,
) -> Result<(), String> {
    stage_pending_inference_config_at(cfg, api_key, store, inference_config_path().as_path())
}

fn stage_pending_inference_config_at(
    cfg: &InferenceConfig,
    api_key: Option<&str>,
    store: &dyn InferenceCredentialStore,
    path: &std::path::Path,
) -> Result<(), String> {
    // A new choice supersedes any interrupted prior attempt. Fail closed if
    // secure storage cannot clear it: otherwise a stale secret could be bound
    // to the wrong engine when boot begins.
    store
        .set(PENDING_INFERENCE_API_KEY, "")
        .map_err(|err| format!("Could not clear a pending API key: {}", err))?;
    if inference_credential_key(cfg).is_some()
        && let Some(api_key) = api_key
    {
        store
            .set(PENDING_INFERENCE_API_KEY, api_key)
            .map_err(|err| format!("Could not stage the API key: {}", err))?;
    }

    if let Err(config_err) = write_inference_config_at(cfg, path) {
        return match store.set(PENDING_INFERENCE_API_KEY, "") {
            Ok(()) => Err(config_err),
            Err(cleanup_err) => Err(format!(
                "{}; additionally could not discard the staged API key: {}",
                config_err, cleanup_err
            )),
        };
    }
    Ok(())
}

fn discard_pending_inference_setup() -> Result<(), String> {
    discard_pending_inference_setup_at(
        inference_config_path().as_path(),
        &SystemInferenceCredentialStore,
    )
}

fn discard_pending_inference_setup_at(
    path: &std::path::Path,
    store: &dyn InferenceCredentialStore,
) -> Result<(), String> {
    let key_result = store.set(PENDING_INFERENCE_API_KEY, "");
    let config_result = remove_inference_config_at(path);
    match (key_result, config_result) {
        (Ok(()), Ok(())) => Ok(()),
        (Err(key_err), Ok(())) => Err(format!("Failed to discard pending API key: {}", key_err)),
        (Ok(()), Err(config_err)) => Err(config_err),
        (Err(key_err), Err(config_err)) => Err(format!(
            "{}; additionally failed to discard pending API key: {}",
            config_err, key_err
        )),
    }
}

/// Rolls a first-run choice back whenever boot exits before confirmation.
/// Confirmed returning-user configs are never removed by a transient outage.
struct PendingInferenceRollback {
    path: Option<std::path::PathBuf>,
    credential: Option<PendingInferenceCredential>,
    credential_store: Option<Arc<dyn InferenceCredentialStore>>,
}

impl PendingInferenceRollback {
    fn new(cfg: &InferenceConfig) -> Self {
        Self {
            path: (!cfg.confirmed).then_some(inference_config_path()),
            credential: PendingInferenceCredential::for_config(cfg),
            credential_store: (!cfg.confirmed).then(|| {
                Arc::new(SystemInferenceCredentialStore) as Arc<dyn InferenceCredentialStore>
            }),
        }
    }

    #[cfg(test)]
    fn at_path(cfg: &InferenceConfig, path: std::path::PathBuf) -> Self {
        Self {
            path: (!cfg.confirmed).then_some(path),
            credential: None,
            credential_store: None,
        }
    }

    #[cfg(test)]
    fn at_path_with_store(
        cfg: &InferenceConfig,
        path: std::path::PathBuf,
        credential_store: Arc<dyn InferenceCredentialStore>,
    ) -> Self {
        Self {
            path: (!cfg.confirmed).then_some(path),
            credential: PendingInferenceCredential::for_config(cfg),
            credential_store: (!cfg.confirmed).then_some(credential_store),
        }
    }

    fn disarm(&mut self) {
        self.path = None;
        self.credential = None;
        self.credential_store = None;
    }

    fn staged_credential_present(&self) -> Result<bool, String> {
        let (Some(_), Some(store)) = (&self.credential, &self.credential_store) else {
            return Ok(false);
        };
        Ok(matches!(
            store.get(PENDING_INFERENCE_API_KEY)?,
            Some(value) if !value.is_empty()
        ))
    }

    /// Commit a staged first-run choice only after every readiness gate has
    /// succeeded.  Keeping this operation on the rollback guard makes all
    /// successful exits use the same write-then-disarm ordering: if the write
    /// fails (or the future is cancelled), `Drop` removes the staged file.
    fn confirm(&mut self, cfg: &mut InferenceConfig) -> Result<(), String> {
        if cfg.confirmed {
            self.disarm();
            return Ok(());
        }

        let path = self
            .path
            .as_ref()
            .ok_or_else(|| "Pending inference setup lost its rollback path.".to_string())?;
        let mut confirmed = cfg.clone();
        confirmed.confirmed = true;

        let mut promoted: Option<(String, Option<String>)> = None;
        if let (Some(credential), Some(store)) = (&self.credential, &self.credential_store)
            && let Some(staged) = store.get(PENDING_INFERENCE_API_KEY)?
            && !staged.is_empty()
        {
            let previous = store.get(&credential.target_key)?;
            store.set(&credential.target_key, &staged)?;
            if let Err(cleanup_err) = store.set(PENDING_INFERENCE_API_KEY, "") {
                let restore_result =
                    restore_credential(store.as_ref(), &credential.target_key, previous.as_deref());
                return match restore_result {
                    Ok(()) => Err(cleanup_err),
                    Err(restore_err) => Err(format!(
                        "{}; additionally could not restore the previous API key: {}",
                        cleanup_err, restore_err
                    )),
                };
            }
            promoted = Some((credential.target_key.clone(), previous));
        }

        if let Err(config_err) = write_inference_config_at(&confirmed, path) {
            if let (Some((target_key, previous)), Some(store)) = (promoted, &self.credential_store)
            {
                return match restore_credential(store.as_ref(), &target_key, previous.as_deref()) {
                    Ok(()) => Err(config_err),
                    Err(restore_err) => Err(format!(
                        "{}; additionally could not restore the previous API key: {}",
                        config_err, restore_err
                    )),
                };
            }
            return Err(config_err);
        }
        *cfg = confirmed;
        self.disarm();
        Ok(())
    }
}

impl Drop for PendingInferenceRollback {
    fn drop(&mut self) {
        if let Some(path) = self.path.take() {
            let _ = std::fs::remove_file(path);
        }
        if self.credential.take().is_some()
            && let Some(store) = self.credential_store.take()
        {
            let _ = store.set(PENDING_INFERENCE_API_KEY, "");
        }
    }
}

/// Parse only an explicitly persisted source choice. Missing/invalid config is
/// intentionally `None`: callers on the boot path must wait for setup rather
/// than silently falling back to Ollama.
fn parse_configured_inference_config(text: &str) -> Option<InferenceConfig> {
    let value = serde_json::from_str::<serde_json::Value>(text).ok()?;
    if !value.as_object()?.contains_key("kind") {
        return None;
    }
    serde_json::from_value::<InferenceConfig>(value).ok()
}

fn read_configured_inference_config() -> Option<InferenceConfig> {
    std::fs::read_to_string(inference_config_path())
        .ok()
        .and_then(|text| parse_configured_inference_config(&text))
}

/// Read the on-disk inference config, or the Ollama default if absent.
fn read_inference_config() -> InferenceConfig {
    read_configured_inference_config().unwrap_or_default()
}

/// Write the inference config to disk (pretty JSON).
fn write_inference_config(cfg: &InferenceConfig) -> Result<(), String> {
    let path = inference_config_path();
    write_inference_config_at(cfg, &path)
}

fn write_inference_config_at(cfg: &InferenceConfig, path: &std::path::Path) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let json = serde_json::to_string_pretty(cfg).map_err(|e| e.to_string())?;
    std::fs::write(path, json + "\n").map_err(|e| format!("Failed to save inference config: {}", e))
}

/// Upsert `[engine.<engine>] host = "<host>"` into an existing config.toml
/// string, preserving all other content/formatting. Pure: string in, string out.
fn upsert_engine_host(existing: &str, engine: &str, host: &str) -> Result<String, String> {
    let mut doc = existing
        .parse::<toml_edit::DocumentMut>()
        .map_err(|e| format!("Invalid config.toml: {}", e))?;
    // `IndexMut` panics when an entry on the path is not a table, for example
    // `[engine] default = "ollama"` with engine `default`; report it instead.
    let not_a_table = || format!("config.toml: `engine.{engine}` is not a table.");
    let engines = doc
        .entry("engine")
        .or_insert_with(|| {
            let mut table = toml_edit::Table::new();
            table.set_implicit(true);
            toml_edit::Item::Table(table)
        })
        .as_table_like_mut()
        .ok_or_else(|| "config.toml: `engine` is not a table.".to_string())?;
    let section = engines
        .entry(engine)
        .or_insert(toml_edit::table())
        .as_table_like_mut()
        .ok_or_else(not_a_table)?;
    section.insert("host", toml_edit::value(host));
    Ok(doc.to_string())
}

/// Remove `host` from `[engine.<engine>]` in a config.toml string, so
/// `alp serve` goes back to that server's default address. Everything else is
/// kept. Pure: string in, string out.
fn remove_engine_host(existing: &str, engine: &str) -> Result<String, String> {
    let mut doc = existing
        .parse::<toml_edit::DocumentMut>()
        .map_err(|e| format!("Invalid config.toml: {}", e))?;
    if let Some(section) = doc
        .get_mut("engine")
        .and_then(|item| item.as_table_like_mut())
        .and_then(|engines| engines.get_mut(engine))
        .and_then(|item| item.as_table_like_mut())
    {
        section.remove("host");
    }
    Ok(doc.to_string())
}

/// One OpenAI-compatible server type and the address config.toml sets for
/// it, or `None` for its default address.
#[derive(serde::Serialize, Debug, PartialEq, Eq)]
struct ServerHost {
    engine: String,
    host: Option<String>,
}

/// The `[engine.<key>] host` of each server type in a config.toml string. An
/// unreadable file or a value that is not a string reads as the default.
fn engine_hosts(existing: &str) -> Vec<ServerHost> {
    let doc = existing.parse::<toml_edit::DocumentMut>().ok();
    CUSTOM_ENGINES
        .iter()
        .map(|engine| ServerHost {
            engine: (*engine).to_owned(),
            host: doc
                .as_ref()
                .and_then(|doc| doc.get("engine"))
                .and_then(|engines| engines.get(engine))
                .and_then(|section| section.get("host"))
                .and_then(|host| host.as_str())
                .filter(|host| !host.is_empty())
                .map(str::to_owned),
        })
        .collect()
}

/// The new config.toml text and the address saved for `engine`: a validated
/// base URL, or `None` to go back to the default.
fn server_host_update(
    existing: &str,
    engine: &str,
    host: Option<&str>,
) -> Result<(String, Option<String>), String> {
    validate_custom_engine(engine)?;
    match host.map(str::trim).filter(|host| !host.is_empty()) {
        Some(raw) => {
            let host = validate_custom_host(raw)?;
            Ok((upsert_engine_host(existing, engine, &host)?, Some(host)))
        }
        None => Ok((remove_engine_host(existing, engine)?, None)),
    }
}

/// config.toml's text, or "" when it doesn't exist yet. Any other read error
/// is reported: treating it as empty would overwrite the person's settings.
fn read_alp_config_toml(path: &std::path::Path) -> Result<String, String> {
    match std::fs::read_to_string(path) {
        Ok(text) => Ok(text),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(String::new()),
        Err(err) => Err(format!("Failed to read config.toml: {}", err)),
    }
}

fn write_alp_config_toml(path: &std::path::Path, text: &str) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    std::fs::write(path, text).map_err(|e| format!("Failed to write config.toml: {}", e))
}

/// Write the custom-endpoint host into the server's config.toml so
/// `alp serve` (which reads that file via load_config) points at it.
/// The `<ENGINE>_HOST` env var is unreliable — it is shadowed by the engine's
/// non-empty default host in the Python layer — so config.toml is the override.
fn set_engine_host_in_config(engine: &str, host: &str) -> Result<(), String> {
    let path = alp_folder::config_toml();
    let existing = read_alp_config_toml(&path)?;
    let updated = upsert_engine_host(&existing, engine, host)?;
    write_alp_config_toml(&path, &updated)
}

/// The address config.toml sets for each OpenAI-compatible server type.
#[tauri::command]
async fn get_server_hosts() -> Result<Vec<ServerHost>, String> {
    Ok(engine_hosts(&read_alp_config_toml(
        &alp_folder::config_toml(),
    )?))
}

/// Set or clear the address of one OpenAI-compatible server type. `alp
/// serve` reaches every server it finds at startup, so several servers can
/// be used at once; a change applies after a restart. When the server type is
/// the startup source, its saved address changes too, or the next start would
/// write the old one back.
#[tauri::command]
async fn set_server_host(engine: String, host: Option<String>) -> Result<Option<String>, String> {
    let path = alp_folder::config_toml();
    let existing = read_alp_config_toml(&path)?;
    let (updated, saved) = server_host_update(&existing, &engine, host.as_deref())?;
    let mut source = read_inference_config();
    let is_source = matches!(source.kind, SourceKind::Custom)
        && source.engine.as_deref().unwrap_or(CUSTOM_FALLBACK_ENGINE) == engine;
    if is_source && saved.is_none() {
        return Err(
            "This server is the startup source, so it needs an address. \
                    Choose another startup source first."
                .into(),
        );
    }
    write_alp_config_toml(&path, &updated)?;
    if is_source && source.host != saved {
        source.host = saved.clone();
        write_inference_config(&source)?;
    }
    Ok(saved)
}

/// Normalize a user-entered server URL to a bare base host: trim whitespace,
/// drop a trailing `/v1` segment (the engine re-appends its own api prefix),
/// then drop any trailing slash.
fn normalize_host(raw: &str) -> String {
    let s = raw.trim().trim_end_matches('/');
    let s = s.trim_suffix("/v1");
    s.trim_end_matches('/').to_string()
}

// ---------------------------------------------------------------------------
// Inference-source arguments from the webview
// ---------------------------------------------------------------------------
//
// The engine becomes `alp serve --engine`, an `[engine.<key>]` table in
// config.toml and the `<ENGINE>_API_KEY` keychain slot; the model becomes
// `--model` and an Ollama download; the host is where `alp serve` sends every
// prompt. None of them may be a free string.

/// The OpenAI-compatible servers the setup screen and Settings offer. Each one
/// has an `[engine.<key>] host` in config.toml.
const CUSTOM_ENGINES: &[&str] = &["lmstudio", "vllm", "sglang", "llamacpp", "mlx"];

/// Where the setup screen sends people who still need to install Ollama.
const OLLAMA_DOWNLOAD_URL: &str = "https://ollama.com/download";

/// How a provider's model list is shaped.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ModelListFormat {
    /// `{"data": [{"id": "..."}]}`, as OpenAI and most providers answer.
    OpenAi,
    /// `{"models": [{"name": "models/...", "supportedGenerationMethods": [...]}]}`.
    Gemini,
}

/// A hosted provider that the cloud engine (`src/alp/engine/cloud.py`) serves.
#[derive(Debug)]
struct CloudProvider {
    /// The id the setup UI and `inference.json` use.
    id: &'static str,
    /// The name used in status messages.
    name: &'static str,
    /// The environment variable `alp serve` reads, and the keychain slot.
    key_name: &'static str,
    /// A read-only endpoint that answers 2xx for a valid key and 401 or 403
    /// for a rejected one, without generating anything. Unless `models_url`
    /// is set, its answer is also the provider's model list.
    check_url: &'static str,
    /// A public model list, asked without the key, for a provider whose key
    /// check does not list models.
    models_url: Option<&'static str>,
    /// How the model list is shaped.
    list_format: ModelListFormat,
    /// The routing prefix the cloud engine puts before this provider's ids.
    model_prefix: &'static str,
    /// The header that carries the key; `None` means `Authorization: Bearer`.
    key_header: Option<&'static str>,
    /// One more header the check needs, such as an API version.
    extra_header: Option<(&'static str, &'static str)>,
}

/// The providers the setup screen offers. Codex is left out: it needs a
/// ChatGPT sign-in token, not an API key.
const CLOUD_PROVIDERS: &[CloudProvider] = &[
    CloudProvider {
        id: "anthropic",
        name: "Anthropic",
        key_name: "ANTHROPIC_API_KEY",
        check_url: "https://api.anthropic.com/v1/models?limit=1000",
        models_url: None,
        list_format: ModelListFormat::OpenAi,
        model_prefix: "",
        key_header: Some("x-api-key"),
        extra_header: Some(("anthropic-version", "2023-06-01")),
    },
    CloudProvider {
        id: "openai",
        name: "OpenAI",
        key_name: "OPENAI_API_KEY",
        check_url: "https://api.openai.com/v1/models",
        models_url: None,
        list_format: ModelListFormat::OpenAi,
        model_prefix: "",
        key_header: None,
        extra_header: None,
    },
    CloudProvider {
        id: "google",
        name: "Google Gemini",
        key_name: "GEMINI_API_KEY",
        check_url: "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
        models_url: None,
        list_format: ModelListFormat::Gemini,
        model_prefix: "",
        key_header: Some("x-goog-api-key"),
        extra_header: None,
    },
    CloudProvider {
        id: "openrouter",
        name: "OpenRouter",
        key_name: "OPENROUTER_API_KEY",
        check_url: "https://openrouter.ai/api/v1/key",
        models_url: Some("https://openrouter.ai/api/v1/models"),
        list_format: ModelListFormat::OpenAi,
        model_prefix: "openrouter/",
        key_header: None,
        extra_header: None,
    },
    CloudProvider {
        id: "deepseek",
        name: "DeepSeek",
        key_name: "DEEPSEEK_API_KEY",
        check_url: "https://api.deepseek.com/models",
        models_url: None,
        list_format: ModelListFormat::OpenAi,
        model_prefix: "",
        key_header: None,
        extra_header: None,
    },
    CloudProvider {
        id: "minimax",
        name: "MiniMax",
        key_name: "MINIMAX_API_KEY",
        check_url: "https://api.minimax.io/v1/models",
        models_url: None,
        list_format: ModelListFormat::OpenAi,
        model_prefix: "",
        key_header: None,
        extra_header: None,
    },
    CloudProvider {
        id: "atlascloud",
        name: "Atlas Cloud",
        key_name: "ATLASCLOUD_API_KEY",
        check_url: "https://api.atlascloud.ai/v1/models",
        models_url: None,
        list_format: ModelListFormat::OpenAi,
        model_prefix: "atlascloud/",
        key_header: None,
        extra_header: None,
    },
];

fn cloud_provider(id: &str) -> Option<&'static CloudProvider> {
    CLOUD_PROVIDERS.iter().find(|provider| provider.id == id)
}

/// The provider the cloud engine sends `model` to, in the same order as
/// `CloudEngine._client_for_model`, or `None` for a model it would decline.
fn cloud_provider_for_model(model: &str) -> Option<&'static str> {
    const OPENAI_PREFIXES: [&str; 5] = ["gpt-", "chatgpt-", "o1", "o3", "o4"];
    let lower = model.to_ascii_lowercase();
    if model.starts_with("codex/") {
        None
    } else if model.starts_with("openrouter/") {
        Some("openrouter")
    } else if model.starts_with("atlascloud/") {
        Some("atlascloud")
    } else if lower.starts_with("minimax") && !model.contains(':') {
        // A ":" marks an Ollama tag such as "deepseek-r1:8b", which runs locally.
        Some("minimax")
    } else if lower.starts_with("deepseek") && !model.contains(':') {
        Some("deepseek")
    } else if lower.contains("claude") {
        Some("anthropic")
    } else if lower.contains("gemini") {
        Some("google")
    } else if OPENAI_PREFIXES
        .iter()
        .any(|prefix| lower.starts_with(prefix))
    {
        Some("openai")
    } else {
        None
    }
}

/// A model id the cloud engine routes to `provider`. Anything else would
/// start a server that cannot answer.
fn validate_cloud_model(provider: &CloudProvider, model: &str) -> Result<(), String> {
    validate_custom_model_name(model)?;
    if cloud_provider_for_model(model) == Some(provider.id) {
        Ok(())
    } else {
        Err(format!("{} does not serve this model.", provider.name))
    }
}

/// An API key as typed: printable ASCII without spaces, so it can only ever
/// be one header value.
fn validate_inference_api_key(key: &str) -> Result<(), String> {
    if (1..=MAX_API_KEY_LEN).contains(&key.len()) && key.bytes().all(|b| b.is_ascii_graphic()) {
        Ok(())
    } else {
        Err("The API key is not valid. Paste it again without spaces.".into())
    }
}

const MAX_API_KEY_LEN: usize = 1024;
const MAX_MODEL_NAME_LEN: usize = 256;
const MAX_HOST_LEN: usize = 2048;

fn validate_custom_engine(engine: &str) -> Result<(), String> {
    if CUSTOM_ENGINES.contains(&engine) {
        Ok(())
    } else {
        Err(format!(
            "Unknown server type. Choose one of: {}.",
            CUSTOM_ENGINES.join(", ")
        ))
    }
}

/// Validate a custom server URL and return it as a bare base URL (see
/// [`normalize_host`]): `http` or `https`, a host, no credentials, query,
/// fragment, spaces or control characters.
fn validate_custom_host(raw: &str) -> Result<String, String> {
    const INVALID: &str = "The server URL must be an http:// or https:// address \
                           without a user name, password, query or fragment.";
    let host = normalize_host(raw);
    if host.is_empty() || host.len() > MAX_HOST_LEN || !host.bytes().all(|b| b.is_ascii_graphic()) {
        return Err(INVALID.into());
    }
    let url = reqwest::Url::parse(&host).map_err(|_| INVALID.to_owned())?;
    let valid = matches!(url.scheme(), "http" | "https")
        && url.host_str().is_some_and(|h| !h.is_empty())
        && url.username().is_empty()
        && url.password().is_none()
        && url.query().is_none()
        && url.fragment().is_none();
    if valid {
        Ok(url.as_str().trim_end_matches('/').to_owned())
    } else {
        Err(INVALID.into())
    }
}

/// A model id on a custom OpenAI-compatible server: printable ASCII without
/// spaces, not starting with `-`. Ids such as `Qwen/Qwen3.5-9B`,
/// `qwen3.5-9b@q4_k_m` or a vLLM model path pass.
fn validate_custom_model_name(model: &str) -> Result<(), String> {
    let valid = (1..=MAX_MODEL_NAME_LEN).contains(&model.len())
        && !model.starts_with('-')
        && model.bytes().all(|b| b.is_ascii_graphic());
    if valid {
        Ok(())
    } else {
        Err("The model name is not valid.".into())
    }
}

/// An Ollama model name, `[registry/][namespace/]model[:tag]`: for example
/// `qwen3.5:4b`, `library/llama3:8b` or
/// `hf.co/bartowski/Llama-3.2-1B-Instruct-GGUF:Q4_K_M`.
fn validate_ollama_model_name(model: &str) -> Result<(), String> {
    const INVALID: &str = "The model name is not a valid Ollama model name.";
    fn is_part(s: &str) -> bool {
        s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
    }
    fn is_registry(s: &str) -> bool {
        s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b':'))
    }
    if model.is_empty() || model.len() > MAX_MODEL_NAME_LEN {
        return Err(INVALID.into());
    }
    let segments: Vec<&str> = model.split('/').collect();
    let Some((last, prefix)) = segments.split_last() else {
        return Err(INVALID.into());
    };
    let (name, tag) = match last.split_once(':') {
        Some((name, tag)) => (name, Some(tag)),
        None => (*last, None),
    };
    let prefix_ok = match prefix {
        [] => true,
        [namespace] => is_part(namespace),
        [registry, namespace] => is_registry(registry) && is_part(namespace),
        _ => false,
    };
    if prefix_ok && is_part(name) && tag.is_none_or(is_part) {
        Ok(())
    } else {
        Err(INVALID.into())
    }
}

/// Build the inference config `set_inference_source` persists, validating
/// every argument the webview sent.
fn inference_config_from_webview(
    kind: &str,
    model: Option<String>,
    host: Option<String>,
    engine: Option<String>,
    provider: Option<String>,
    pending: bool,
) -> Result<InferenceConfig, String> {
    let model = model.map(|m| m.trim().to_owned()).filter(|m| !m.is_empty());
    match kind {
        "ollama" => {
            if let Some(model) = &model {
                validate_ollama_model_name(model)?;
            }
            // The host and engine only describe a custom endpoint.
            Ok(InferenceConfig {
                kind: SourceKind::Ollama,
                confirmed: !pending,
                model,
                host: None,
                engine: None,
                provider: None,
            })
        }
        "custom" => {
            let host = host
                .filter(|h| !h.trim().is_empty())
                .ok_or("A server URL is required for a custom endpoint.")?;
            let host = validate_custom_host(&host)?;
            let model = model.ok_or("A model name is required for a custom endpoint.")?;
            validate_custom_model_name(&model)?;
            let engine = engine
                .filter(|e| !e.is_empty())
                .unwrap_or_else(|| CUSTOM_FALLBACK_ENGINE.to_owned());
            validate_custom_engine(&engine)?;
            Ok(InferenceConfig {
                kind: SourceKind::Custom,
                confirmed: !pending,
                model: Some(model),
                host: Some(host),
                engine: Some(engine),
                provider: None,
            })
        }
        "cloud" => {
            let provider = provider
                .as_deref()
                .map(str::trim)
                .filter(|p| !p.is_empty())
                .ok_or("Choose a cloud provider.")?;
            let provider = cloud_provider(provider).ok_or("Unknown cloud provider.")?;
            let model = model.ok_or("Choose a model for the cloud provider.")?;
            validate_cloud_model(provider, &model)?;
            Ok(InferenceConfig {
                kind: SourceKind::Cloud,
                confirmed: !pending,
                model: Some(model),
                host: None,
                engine: None,
                provider: Some(provider.id.to_owned()),
            })
        }
        _ => Err("Unknown inference source kind.".into()),
    }
}

/// Check speech backend health.
#[tauri::command]
async fn speech_health(api_url: String) -> Result<serde_json::Value, String> {
    get_local_json(&api_url, "/v1/speech/health").await
}

// ---------------------------------------------------------------------------
// Native macOS overlay — NSPanel + WKWebView, entirely bypassing Tauri's
// window management so we get proper always-on-top, transparency, non-
// activating panel behaviour and cross-Space support.
// ---------------------------------------------------------------------------

#[cfg(target_os = "macos")]
mod native_overlay {
    use std::cell::{Cell, RefCell};
    use std::sync::OnceLock;

    use dispatch2::MainThreadBound;
    use objc2::rc::Retained;
    use objc2::runtime::ProtocolObject;
    use objc2::{DefinedClass, MainThreadMarker, MainThreadOnly, define_class, msg_send};
    use objc2_app_kit::{
        NSApplication, NSApplicationActivationOptions, NSBackingStoreType, NSColor,
        NSFloatingWindowLevel, NSPanel, NSResponder, NSRunningApplication, NSWindow,
        NSWindowCollectionBehavior, NSWindowStyleMask, NSWorkspace,
    };
    use objc2_foundation::{
        NSNumber, NSObject, NSObjectNSKeyValueCoding, NSObjectProtocol, NSPoint, NSRect, NSSize,
        NSString, NSURL, ns_string,
    };
    use objc2_web_kit::{
        WKNavigation, WKNavigationAction, WKNavigationActionPolicy, WKNavigationDelegate,
        WKScriptMessage, WKScriptMessageHandler, WKUserContentController, WKWebView,
        WKWebViewConfiguration,
    };

    use crate::overlay_policy::{self, OverlayMessage};
    use crate::shell_language::ShellTexts;

    define_class!(
        // SAFETY:
        // - NSPanel has no subclassing requirements; overriding
        //   `canBecomeKeyWindow` is the documented way to let a non-activating
        //   panel take keyboard input.
        // - `OverlayPanel` does not implement `Drop`.
        #[unsafe(super(NSPanel, NSWindow, NSResponder, NSObject))]
        #[thread_kind = MainThreadOnly]
        #[name = "ALPOverlayPanel"]
        struct OverlayPanel;

        impl OverlayPanel {
            // SAFETY: `-canBecomeKeyWindow` takes no arguments and returns BOOL.
            #[unsafe(method(canBecomeKeyWindow))]
            fn can_become_key_window(&self) -> bool {
                true
            }
        }
    );

    impl OverlayPanel {
        fn new(mtm: MainThreadMarker, frame: NSRect) -> Retained<Self> {
            let this = Self::alloc(mtm).set_ivars(());
            // SAFETY: the class adds no ivars or initialisers, so NSPanel's
            // designated initialiser is called with its exact argument types.
            unsafe {
                msg_send![
                    super(this),
                    initWithContentRect: frame,
                    styleMask: NSWindowStyleMask::NonactivatingPanel,
                    backing: NSBackingStoreType::Buffered,
                    defer: false
                ]
            }
        }
    }

    /// Whether the overlay page has started loading. After that one load,
    /// every navigation is cancelled.
    #[derive(Default)]
    struct NavigationState {
        page_requested: Cell<bool>,
    }

    define_class!(
        // SAFETY: NSObject has no subclassing requirements, and
        // `OverlayNavigationDelegate` does not implement `Drop`.
        #[unsafe(super(NSObject))]
        #[thread_kind = MainThreadOnly]
        #[name = "ALPOverlayNavDelegate"]
        #[ivars = NavigationState]
        struct OverlayNavigationDelegate;

        // SAFETY: NSObject subclasses already conform to NSObjectProtocol.
        unsafe impl NSObjectProtocol for OverlayNavigationDelegate {}

        // SAFETY: WKNavigationDelegate has no required methods.
        unsafe impl WKNavigationDelegate for OverlayNavigationDelegate {
            // SAFETY: matches
            // `-webView:decidePolicyForNavigationAction:decisionHandler:`.
            #[unsafe(method(webView:decidePolicyForNavigationAction:decisionHandler:))]
            fn decide_policy_for_navigation_action(
                &self,
                _web_view: &WKWebView,
                navigation_action: &WKNavigationAction,
                decision_handler: &block2::DynBlock<dyn Fn(WKNavigationActionPolicy)>,
            ) {
                // The page loads once, from `loadHTMLString:baseURL:`. Links,
                // redirects, `location` changes, frames and new windows are
                // all cancelled; links open in the browser through `open:`.
                // SAFETY: WebKit calls this on the main thread with a live
                // action; a nil target frame (a new window) is handled.
                let main_frame = unsafe { navigation_action.targetFrame() }
                    // SAFETY: a live frame info on the main thread.
                    .is_some_and(|frame| unsafe { frame.isMainFrame() });
                let first_load = main_frame && !self.ivars().page_requested.replace(true);
                let policy = if first_load {
                    WKNavigationActionPolicy::Allow
                } else {
                    WKNavigationActionPolicy::Cancel
                };
                decision_handler.call((policy,));
            }

            // SAFETY: matches `-webView:didFinishNavigation:`.
            #[unsafe(method(webView:didFinishNavigation:))]
            fn did_finish_navigation(
                &self,
                web_view: &WKWebView,
                _navigation: Option<&WKNavigation>,
            ) {
                // Re-apply transparency after the page loads.
                force_transparent(web_view);
                focus_input(web_view);
                // The language may have been set while the page was loading.
                if let Some(texts) = overlay(self.mtm()).and_then(|overlay| overlay.language.get())
                {
                    show_language(web_view, texts);
                }
            }
        }
    );

    impl OverlayNavigationDelegate {
        fn new(mtm: MainThreadMarker) -> Retained<Self> {
            let this = Self::alloc(mtm).set_ivars(NavigationState::default());
            // SAFETY: NSObject's `-init` takes no arguments.
            unsafe { msg_send![super(this), init] }
        }
    }

    define_class!(
        // SAFETY: NSObject has no subclassing requirements, and
        // `OverlayMessageHandler` does not implement `Drop`.
        #[unsafe(super(NSObject))]
        #[thread_kind = MainThreadOnly]
        #[name = "ALPOverlayMsgHandler"]
        struct OverlayMessageHandler;

        // SAFETY: NSObject subclasses already conform to NSObjectProtocol.
        unsafe impl NSObjectProtocol for OverlayMessageHandler {}

        // SAFETY: the protocol's one required method is implemented below.
        unsafe impl WKScriptMessageHandler for OverlayMessageHandler {
            // SAFETY: matches `-userContentController:didReceiveScriptMessage:`.
            #[unsafe(method(userContentController:didReceiveScriptMessage:))]
            fn did_receive_script_message(
                &self,
                _controller: &WKUserContentController,
                message: &WKScriptMessage,
            ) {
                // The page is untrusted: only its own top-level document may
                // ask for anything, never a frame inside it.
                // SAFETY: WebKit calls this on the main thread with a live
                // message, whose frame info is never nil.
                if !unsafe { message.frameInfo().isMainFrame() } {
                    return;
                }
                // SAFETY: as above; `body` is never nil (it is NSNull for JS
                // null).
                let body = unsafe { message.body() };
                // Ignore anything but a string of reasonable size.
                let Some(body) = body.downcast_ref::<NSString>() else {
                    return;
                };
                if body.length() > overlay_policy::MAX_CONVERSATION_BYTES {
                    return;
                }
                let mtm = self.mtm();
                match overlay_policy::parse_message(&body.to_string()) {
                    Some(OverlayMessage::Hide) => hide(mtm),
                    Some(OverlayMessage::Save(json)) => save_conversation(&json),
                    Some(OverlayMessage::Drag { dx, dy }) => drag(mtm, dx, dy),
                    Some(OverlayMessage::Open(url)) => open_in_browser(&url),
                    None => {}
                }
            }
        }
    );

    impl OverlayMessageHandler {
        fn new(mtm: MainThreadMarker) -> Retained<Self> {
            let this = Self::alloc(mtm).set_ivars(());
            // SAFETY: NSObject's `-init` takes no arguments.
            unsafe { msg_send![super(this), init] }
        }
    }

    /// The web view with the overlay's page.
    struct Page {
        web_view: Retained<WKWebView>,
        /// `WKWebView.navigationDelegate` is weak, so the delegate is owned here.
        _navigation_delegate: Retained<OverlayNavigationDelegate>,
    }

    /// The overlay's AppKit objects. The panel is created once and lives for
    /// the rest of the process; the `static` is never dropped.
    struct Overlay {
        panel: Retained<OverlayPanel>,
        /// The page's template and the port of the API server it talks to.
        template: &'static str,
        api_port: u16,
        /// The page asks the server for its models as soon as it loads, so it
        /// exists only while the app has accepted that server: `show` loads it
        /// and `withdraw` drops it.
        page: RefCell<Option<Page>>,
        /// The app that was frontmost before the overlay was shown.
        previous_app: Cell<Option<Retained<NSRunningApplication>>>,
        /// The page's texts, once the web UI has chosen the language.
        language: Cell<Option<&'static ShellTexts>>,
    }

    impl Overlay {
        fn web_view(&self) -> Option<Retained<WKWebView>> {
            self.page
                .borrow()
                .as_ref()
                .map(|page| page.web_view.clone())
        }
    }

    static OVERLAY: OnceLock<MainThreadBound<Overlay>> = OnceLock::new();

    fn overlay(mtm: MainThreadMarker) -> Option<&'static Overlay> {
        OVERLAY.get().map(|overlay| overlay.get(mtm))
    }

    // ------------------------------------------------------------------
    // Conversation persistence
    // ------------------------------------------------------------------

    fn conversation_path() -> std::path::PathBuf {
        crate::alp_folder::path().join("overlay-conversation.json")
    }

    /// The saved conversation, validated and re-encoded, or `[]`.
    pub fn load_conversation() -> String {
        overlay_policy::load_conversation_at(&conversation_path())
    }

    /// Write a conversation `overlay_policy::validate_conversation` produced.
    fn save_conversation(validated_json: &str) {
        let _ = overlay_policy::save_conversation_at(&conversation_path(), validated_json);
    }

    /// Open a link from the overlay in the default browser. `url` passed
    /// `overlay_policy::external_link`: `https:` only.
    fn open_in_browser(url: &str) {
        if let Some(url) = NSURL::URLWithString(&NSString::from_str(url)) {
            NSWorkspace::sharedWorkspace().openURL(&url);
        }
    }

    /// Apply every transparency trick to the WKWebView.
    /// Called once at creation and again after the page finishes loading.
    fn force_transparent(web_view: &WKWebView) {
        let no = NSNumber::numberWithBool(false);
        let clear = NSColor::clearColor();
        // SAFETY: `web_view` is a live WKWebView on the main thread (it is
        // `MainThreadOnly`). `_setDrawsBackground:` is WebKit SPI taking a
        // BOOL; `drawsBackground` is the KVC key for the same property and
        // takes an NSNumber; the colour is copied; a nil completion handler
        // is allowed.
        unsafe {
            let _: () = msg_send![web_view, _setDrawsBackground: false];
            web_view.setValue_forKey(Some(&no), ns_string!("drawsBackground"));
            web_view.setUnderPageBackgroundColor(Some(&clear));
            // Also inject CSS to nuke any remaining background
            web_view.evaluateJavaScript_completionHandler(
                ns_string!(
                    "document.documentElement.style.background='transparent';\
                     document.body.style.background='transparent';"
                ),
                None,
            );
        }
    }

    // ------------------------------------------------------------------
    // Public API (the marker proves we are on the main thread)
    // ------------------------------------------------------------------

    /// Build the native overlay panel, without its page.  Call once during app
    /// setup.
    pub fn create(mtm: MainThreadMarker, template: &'static str, api_port: u16) {
        if OVERLAY.get().is_some() {
            return;
        }

        // --- NSPanel subclass that accepts keyboard input ---------------
        let frame = NSRect::new(NSPoint::new(0.0, 0.0), NSSize::new(560.0, 400.0));
        let panel = OverlayPanel::new(mtm, frame);

        panel.setLevel(NSFloatingWindowLevel);
        panel.setCollectionBehavior(
            NSWindowCollectionBehavior::CanJoinAllSpaces
                | NSWindowCollectionBehavior::FullScreenAuxiliary,
        );
        panel.setHidesOnDeactivate(false);
        panel.setOpaque(false);
        panel.setHasShadow(false);
        panel.setMovableByWindowBackground(true);
        panel.setBackgroundColor(Some(&NSColor::clearColor()));
        panel.center();

        let _ = OVERLAY.set(MainThreadBound::new(
            Overlay {
                panel,
                template,
                api_port,
                page: RefCell::new(None),
                previous_app: Cell::new(None),
                language: Cell::new(None),
            },
            mtm,
        ));
    }

    /// The overlay's web view, with its page loading if it had none.
    fn load_page(mtm: MainThreadMarker, overlay: &Overlay) -> Option<Retained<WKWebView>> {
        if let Some(web_view) = overlay.web_view() {
            return Some(web_view);
        }
        // A fresh nonce per load for the page's script-src and style-src.
        let Some(nonce) = overlay_policy::csp_nonce() else {
            eprintln!("Overlay disabled: no randomness for its page's CSP nonce");
            return None;
        };

        // --- WKWebView with the "overlay" script message channel --------
        let handler = OverlayMessageHandler::new(mtm);
        let navigation_delegate = OverlayNavigationDelegate::new(mtm);
        let frame = NSRect::new(NSPoint::new(0.0, 0.0), overlay.panel.frame().size);
        // SAFETY: on the main thread. The user content controller retains
        // the handler, and the configuration is copied by the initialiser.
        let web_view = unsafe {
            let config = WKWebViewConfiguration::new(mtm);
            config.userContentController().addScriptMessageHandler_name(
                ProtocolObject::from_ref(&*handler),
                ns_string!("overlay"),
            );
            WKWebView::initWithFrame_configuration(WKWebView::alloc(mtm), frame, &config)
        };

        // ---- Make the webview fully transparent ----
        force_transparent(&web_view);

        // SAFETY: the delegate is weak; `Page` keeps it alive for as long as
        // the web view exists.
        unsafe {
            web_view.setNavigationDelegate(Some(ProtocolObject::from_ref(&*navigation_delegate)));
        }
        overlay.panel.setContentView(Some(&web_view));
        overlay.panel.makeFirstResponder(Some(&web_view));

        // Fill the template (CSP nonce, API origin, saved conversation
        // escaped for its script block), then load it. The API server is the
        // base URL so fetch() is same-origin; the CSP allows nothing else.
        let api_port = overlay.api_port;
        let filled =
            overlay_policy::render_page(overlay.template, &load_conversation(), api_port, &nonce);
        let base_url =
            NSURL::URLWithString(&NSString::from_str(&format!("http://127.0.0.1:{api_port}")));
        // SAFETY: on the main thread with a live web view; a nil base URL is
        // allowed.
        unsafe {
            web_view.loadHTMLString_baseURL(&NSString::from_str(&filled), base_url.as_deref());
        }

        overlay.page.replace(Some(Page {
            web_view: web_view.clone(),
            _navigation_delegate: navigation_delegate,
        }));
        Some(web_view)
    }

    /// Close the panel and drop its page, which ends every request the page
    /// has open and every one it would still make.
    pub fn withdraw(mtm: MainThreadMarker) {
        let Some(overlay) = overlay(mtm) else {
            return;
        };
        // Not `hide`: the person is busy in the main window or about to be, so
        // the app they came from does not get the focus back.
        overlay.panel.orderOut(None);
        overlay.previous_app.take();
        overlay.panel.setContentView(None);
        overlay.page.replace(None);
    }

    /// Show the page's own texts in the interface language.
    pub fn set_language(mtm: MainThreadMarker, texts: &'static ShellTexts) {
        let Some(overlay) = overlay(mtm) else {
            return;
        };
        overlay.language.set(Some(texts));
        if let Some(web_view) = overlay.web_view() {
            show_language(&web_view, texts);
        }
    }

    fn show_language(web_view: &WKWebView, texts: &ShellTexts) {
        // Our own embedded texts, encoded as JSON: nothing from a page is run here.
        let texts = serde_json::json!({
            "lang": texts.lang,
            "dir": texts.dir,
            "texts": texts.overlay,
        });
        // SAFETY: on the main thread with a live web view; a nil completion
        // handler is allowed.
        unsafe {
            web_view.evaluateJavaScript_completionHandler(
                &NSString::from_str(&format!("setLanguage({texts})")),
                None,
            );
        }
    }

    /// Put the cursor in the page's text field.
    fn focus_input(web_view: &WKWebView) {
        // SAFETY: on the main thread with a live web view; a nil completion
        // handler is allowed.
        unsafe {
            web_view.evaluateJavaScript_completionHandler(
                ns_string!("document.getElementById('input').focus()"),
                None,
            );
        }
    }

    /// Show or hide the panel. Only `toggle_quick_chat` calls this, while the
    /// app has an accepted server.
    pub fn toggle(mtm: MainThreadMarker) {
        let Some(overlay) = overlay(mtm) else {
            return;
        };
        if overlay.panel.isVisible() {
            hide(mtm);
        } else {
            show(mtm);
        }
    }

    fn show(mtm: MainThreadMarker) {
        let Some(overlay) = overlay(mtm) else {
            return;
        };
        let Some(web_view) = load_page(mtm, overlay) else {
            return;
        };

        // Re-apply transparency every time (the webview can reset it)
        force_transparent(&web_view);

        // Remember the currently-frontmost app so we can restore it.
        if let Some(front) = NSWorkspace::sharedWorkspace().frontmostApplication() {
            overlay.previous_app.set(Some(front));
        }

        // Activate our process so the panel receives keyboard input.
        let app = NSApplication::sharedApplication(mtm);
        #[expect(
            deprecated,
            reason = "macOS 14's cooperative `activate` may not give the panel \
                      key focus; the app still supports macOS 10.15"
        )]
        app.activateIgnoringOtherApps(true);
        overlay.panel.makeKeyAndOrderFront(None);

        // A page that is still loading does this once it is there.
        focus_input(&web_view);
    }

    /// Move the panel by a screen-space delta (called from JS drag handler);
    /// `overlay_policy` bounded both values.
    fn drag(mtm: MainThreadMarker, dx: f64, dy: f64) {
        let Some(overlay) = overlay(mtm) else {
            return;
        };
        // NSWindow frame origin is bottom-left; screen Y increases upward,
        // but mouse screenY increases downward, so invert dy.
        let frame = overlay.panel.frame();
        overlay
            .panel
            .setFrameOrigin(NSPoint::new(frame.origin.x + dx, frame.origin.y - dy));
    }

    pub fn hide(mtm: MainThreadMarker) {
        let Some(overlay) = overlay(mtm) else {
            return;
        };
        overlay.panel.orderOut(None);

        // Give focus back to whatever app was frontmost before.
        if let Some(previous_app) = overlay.previous_app.take() {
            #[expect(
                deprecated,
                reason = "the flag is a no-op from macOS 14 but still needed on \
                          10.15 to 13, which the app supports"
            )]
            previous_app
                .activateWithOptions(NSApplicationActivationOptions::ActivateIgnoringOtherApps);
        }
    }

    #[cfg(test)]
    mod tests {
        use super::{OverlayMessageHandler, OverlayNavigationDelegate};
        use objc2::{ClassType, sel};

        #[test]
        fn the_overlay_delegates_register_their_methods() {
            // Registering checks each method against its protocol in debug
            // builds, so a wrong signature fails here, not at app start.
            let navigation = OverlayNavigationDelegate::class();
            for selector in [
                sel!(webView:decidePolicyForNavigationAction:decisionHandler:),
                sel!(webView:didFinishNavigation:),
            ] {
                assert!(
                    navigation.instance_method(selector).is_some(),
                    "{selector:?}"
                );
            }
            let handler = OverlayMessageHandler::class();
            assert!(
                handler
                    .instance_method(sel!(userContentController:didReceiveScriptMessage:))
                    .is_some()
            );
        }
    }
}

/// Run `f` on the main thread via GCD, without waiting for it.
#[cfg(target_os = "macos")]
fn on_main_thread(f: impl FnOnce(objc2::MainThreadMarker) + Send + 'static) {
    dispatch2::DispatchQueue::main().exec_async(move || dispatch2::run_on_main(f));
}

// ---------------------------------------------------------------------------
// Overlay Tauri commands (thin wrappers that dispatch to the main thread)
// ---------------------------------------------------------------------------

#[tauri::command]
async fn get_overlay_conversation() -> Result<String, String> {
    #[cfg(target_os = "macos")]
    {
        Ok(native_overlay::load_conversation())
    }
    #[cfg(not(target_os = "macos"))]
    Ok("[]".into())
}

/// Show or hide the quick-chat panel, or bring up the main window while the
/// app has no accepted server.
#[cfg(target_os = "macos")]
async fn toggle_quick_chat(app: tauri::AppHandle) {
    let status = app.state::<SharedStatus>().inner().clone();
    // Held until the work is queued; see `withdraw_server`.
    let status = status.lock().await;
    match overlay_policy::quick_chat(status.server_ready) {
        overlay_policy::QuickChat::Panel => on_main_thread(native_overlay::toggle),
        overlay_policy::QuickChat::MainWindow => on_main_thread(move |_| show_main_window(&app)),
    }
}

#[tauri::command]
#[cfg_attr(not(target_os = "macos"), expect(unused_variables))]
async fn toggle_overlay(app: tauri::AppHandle) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    toggle_quick_chat(app).await;
    Ok(())
}

#[tauri::command]
async fn hide_overlay() -> Result<(), String> {
    #[cfg(target_os = "macos")]
    on_main_thread(native_overlay::hide);
    Ok(())
}

// ---------------------------------------------------------------------------
// App entry point
// ---------------------------------------------------------------------------

/// Brings the main window to the front. The tray may have hidden it, and focus alone does
/// not show it.
fn show_main_window(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let backend: SharedBackend = Arc::new(Mutex::new(BackendManager::default()));
    let configured_at_launch = match read_configured_inference_config() {
        Some(cfg) if cfg.confirmed => {
            // A confirmed source never consumes a staging slot. Clear any
            // remnant from a prior interrupted config write.
            let _ = secure_store_set(PENDING_INFERENCE_API_KEY, "");
            Some(cfg)
        }
        Some(_) => {
            // A prior first-run boot was interrupted or failed before it
            // reached ready. Never replay that unvalidated choice on launch.
            let _ = discard_pending_inference_setup();
            None
        }
        None => {
            // Clean up a stage left behind if the process exited between the
            // secure-store write and the pending config write.
            let _ = secure_store_set(PENDING_INFERENCE_API_KEY, "");
            None
        }
    };
    let initial_status = configured_at_launch
        .as_ref()
        .map(SetupStatus::starting)
        .unwrap_or_default();
    let status: SharedStatus = Arc::new(Mutex::new(initial_status));

    let boot_backend_ref = backend.clone();
    let boot_status_ref = status.clone();

    let builder = tauri::Builder::default();
    #[cfg(target_os = "macos")]
    let builder =
        builder.menu(|app| shell_language::menu_bar(app, shell_language::english(), false));

    builder
        .manage(backend.clone())
        .manage(status.clone())
        .plugin(navigation::guard())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            Some(vec!["--hidden"]),
        ))
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main_window(app);
        }))
        .setup(move |app| {
            // System tray
            let english = shell_language::english();
            let texts = &english.tray;
            let show = MenuItemBuilder::with_id("show", &texts.show).build(app)?;
            let health = MenuItemBuilder::with_id("health", &texts.health)
                .enabled(false)
                .build(app)?;
            let quit = MenuItemBuilder::with_id("quit", &texts.quit).build(app)?;
            // On when the web UI runs, because that shows it. macOS has it in the app menu.
            #[cfg(not(target_os = "macos"))]
            let about = MenuItemBuilder::with_id(about::MENU_ID, english.about(app.handle()))
                .enabled(false)
                .build(app)?;

            let menu = MenuBuilder::new(app)
                .item(&show)
                .separator()
                .item(&health)
                .separator();
            #[cfg(not(target_os = "macos"))]
            let menu = menu.item(&about);
            let menu = menu.item(&quit).build()?;
            app.manage(shell_language::TrayItems {
                show,
                #[cfg(not(target_os = "macos"))]
                about,
                health,
                quit,
            });

            // The macOS menu bar takes a black template glyph and tints it for
            // light, dark and highlighted states. Windows and Linux show the
            // full-colour app icon.
            #[cfg(target_os = "macos")]
            let tray = TrayIconBuilder::with_id("main")
                .icon_templated(tauri::include_image!("icons/tray-template.png"));
            #[cfg(not(target_os = "macos"))]
            let tray = match app.default_window_icon() {
                Some(icon) => TrayIconBuilder::with_id("main").icon(icon.clone()),
                None => TrayIconBuilder::with_id("main"),
            };

            let _tray = tray
                .tooltip("ALP")
                .menu(&menu)
                // Tauri calls this for the menu bar of macOS too.
                .on_menu_event(move |app, event| match event.id().as_ref() {
                    about::MENU_ID => about::open(app),
                    "show" => {
                        if let Some(window) = app.get_webview_window("main") {
                            if window.is_visible().unwrap_or(false) {
                                let _ = window.hide();
                            } else {
                                let _ = window.show();
                                let _ = window.set_focus();
                            }
                        }
                    }
                    "quit" => {
                        app.exit(0);
                    }
                    _ => {}
                })
                .build(app)?;

            // Create native macOS overlay panel
            #[cfg(target_os = "macos")]
            dispatch2::run_on_main(|mtm| {
                native_overlay::create(mtm, include_str!("overlay.html"), ALP_PORT);
            });

            // Register Cmd+Shift+Space to toggle the overlay
            {
                use tauri_plugin_global_shortcut::{
                    Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState,
                };
                let sc = Shortcut::new(Some(Modifiers::META | Modifiers::SHIFT), Code::Space);
                if let Err(e) = app.global_shortcut().on_shortcut(sc, |_app, _sc, ev| {
                    if ev.state == ShortcutState::Pressed {
                        #[cfg(target_os = "macos")]
                        tauri::async_runtime::spawn(toggle_quick_chat(_app.clone()));
                    }
                }) {
                    eprintln!("Warning: could not register Cmd+Shift+Space: {e}");
                }
            }

            // The backend children lead their own process groups, so Ctrl+C in
            // `npm run tauri dev` and a SIGTERM do not reach them directly.
            // Turn either signal into a normal exit, which stops them in
            // `RunEvent::Exit`.
            #[cfg(unix)]
            {
                let handle = app.handle().clone();
                tauri::async_runtime::spawn(async move {
                    use tokio::signal::unix::{SignalKind, signal};
                    let (Ok(mut interrupt), Ok(mut terminate)) = (
                        signal(SignalKind::interrupt()),
                        signal(SignalKind::terminate()),
                    ) else {
                        return;
                    };
                    tokio::select! {
                        _ = interrupt.recv() => {}
                        _ = terminate.recv() => {}
                    }
                    handle.exit(0);
                });
            }

            // Returning users keep automatic startup after they have persisted
            // a source. Fresh installs stay inert until the setup UI records
            // explicit consent and invokes `start_backend`.
            if configured_at_launch.is_some() {
                tauri::async_runtime::spawn(start_managed_boot(boot_backend_ref, boot_status_ref));
            }

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_setup_status,
            get_api_base,
            start_backend,
            stop_backend,
            reset_inference_source,
            operator_bootstrap,
            check_health,
            fetch_energy,
            fetch_telemetry,
            fetch_traces,
            fetch_models,
            transcribe_audio,
            speech_health,
            pull_ollama_model,
            delete_ollama_model,
            save_cloud_key,
            get_cloud_key_status,
            get_inference_source,
            set_inference_source,
            detect_ollama,
            check_inference_endpoint,
            check_cloud_key,
            get_server_hosts,
            set_server_host,
            toggle_overlay,
            hide_overlay,
            get_overlay_conversation,
            save_file::save_text_file,
            shell_language::system_languages,
            shell_language::set_interface_language,
            about::about_info,
        ])
        .build(tauri::generate_context!())
        .expect("error while building ALP Desktop")
        .run(move |_app, event| {
            if let tauri::RunEvent::Exit = event {
                // Stop the backend before the process ends. A task spawned here
                // would race the exit: the process ends when this callback and
                // Tauri's own cleanup return, leaving `alp serve` (with the cloud
                // keys in its environment) and Ollama running.
                let backend = backend.clone();
                tauri::async_runtime::block_on(async move {
                    let stopped = tokio::time::timeout(EXIT_CLEANUP_TIMEOUT, async {
                        backend.lock().await.stop_all().await;
                    })
                    .await;
                    if stopped.is_err() {
                        eprintln!("Warning: the backend did not stop before exit.");
                    }
                });
            }
        });
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::{
        BackendManager, DESKTOP_UV_SYNC_COMMAND, InferenceConfig, InferenceCredentialStore,
        KeyReload, PENDING_INFERENCE_API_KEY, PendingInferenceRollback, SetupStatus, SourceKind,
        boot_plan, default_local_model, discard_pending_inference_setup_at,
        format_extension_import_failure, format_missing_rust_toolchain, format_port_unavailable,
        format_uv_sync_failure, format_uv_sync_spawn_error, managed_cloud_key_names,
        matching_installed_model, model_names_match, normalize_host,
        parse_configured_inference_config, parse_ollama_model_names,
        persist_confirmed_inference_config_at, preferred_installed_model,
        reload_cloud_keys_for_owned_backend_at, should_persist_resolved_model, spawn_owned_child,
        stage_pending_inference_config_at, startup_installed_model, upsert_engine_host,
        uv_sync_stderr_tail,
    };
    use super::{
        CLOUD_PROVIDERS, CloudKeyCheck, EndpointCheck, MAX_API_KEY_LEN, MAX_LISTED_MODELS,
        OllamaPresence, PendingInferenceCredential, classify_cloud_key_response,
        classify_endpoint_response, cloud_provider, cloud_provider_for_model, ollama_chat_models,
        parse_cloud_models, probe_inference_endpoint, validate_inference_api_key,
    };
    use super::{
        CUSTOM_ENGINES, MANAGED_CLOUD_KEY_NAMES, MAX_MODEL_NAME_LEN, inference_config_from_webview,
        validate_custom_engine, validate_custom_host, validate_custom_model_name,
        validate_managed_cloud_key_name, validate_ollama_model_name,
    };
    use super::{engine_api_key_name, engine_hosts, remove_engine_host, server_host_update};
    use std::collections::HashMap;
    use std::path::Path;
    use std::sync::Mutex as StdMutex;

    #[test]
    fn atlas_cloud_key_is_loaded_with_managed_desktop_keys() {
        assert!(managed_cloud_key_names().contains(&"ATLASCLOUD_API_KEY".to_string()));
    }

    #[derive(Default)]
    struct MemoryCredentialStore {
        values: StdMutex<HashMap<String, String>>,
    }

    impl MemoryCredentialStore {
        fn put(&self, key_name: &str, key_value: &str) {
            self.values
                .lock()
                .unwrap()
                .insert(key_name.to_string(), key_value.to_string());
        }

        fn value(&self, key_name: &str) -> Option<String> {
            self.values.lock().unwrap().get(key_name).cloned()
        }
    }

    impl InferenceCredentialStore for MemoryCredentialStore {
        fn get(&self, key_name: &str) -> Result<Option<String>, String> {
            Ok(self.value(key_name))
        }

        fn set(&self, key_name: &str, key_value: &str) -> Result<(), String> {
            let mut values = self.values.lock().unwrap();
            if key_value.is_empty() {
                values.remove(key_name);
            } else {
                values.insert(key_name.to_string(), key_value.to_string());
            }
            Ok(())
        }
    }

    fn unique_test_root(label: &str) -> std::path::PathBuf {
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        std::env::temp_dir().join(format!("alp-{}-{}-{}", label, std::process::id(), nonce))
    }

    #[test]
    fn tail_returns_whole_string_when_shorter_than_limit() {
        assert_eq!(uv_sync_stderr_tail("short error", 800), "short error");
    }

    #[test]
    fn tail_keeps_the_end_not_the_beginning() {
        // uv's actionable line is at the end; the spinner noise is at the start.
        let s = format!("{}ACTUAL ERROR HERE", "spinner-noise ".repeat(200));
        let tail = uv_sync_stderr_tail(&s, 40);
        assert!(tail.ends_with("ACTUAL ERROR HERE"), "tail was: {tail:?}");
        assert!(!tail.contains("spinner-noise spinner-noise spinner-noise"));
        assert!(tail.chars().count() <= 40);
    }

    #[test]
    fn tail_trims_surrounding_whitespace() {
        assert_eq!(uv_sync_stderr_tail("  \n padded \n  ", 800), "padded");
    }

    #[test]
    fn tail_never_splits_a_multibyte_codepoint() {
        // Each "é" is 2 bytes / 1 char. A byte-based slice could panic or
        // produce invalid UTF-8; the char-based tail must not.
        let s = "é".repeat(500);
        let tail = uv_sync_stderr_tail(&s, 100);
        assert_eq!(tail.chars().count(), 100);
        assert!(tail.chars().all(|c| c == 'é'));
    }

    #[test]
    fn failure_message_includes_exit_code_and_tail_and_hint() {
        let msg = format_uv_sync_failure(
            Path::new("/home/u/.alp/src"),
            Some(2),
            "error: failed to resolve numpy==2.1.3",
        );
        assert!(msg.contains("exit 2"));
        assert!(msg.contains("/home/u/.alp/src"));
        assert!(msg.contains("failed to resolve numpy==2.1.3"));
        assert!(msg.contains(DESKTOP_UV_SYNC_COMMAND)); // actionable next step
    }

    #[test]
    fn failure_message_renders_missing_exit_code_as_unknown() {
        // Process killed by signal → no exit code. Must not show a misleading -1.
        let msg = format_uv_sync_failure(Path::new("/x"), None, "boom");
        assert!(msg.contains("exit unknown"));
        assert!(!msg.contains("exit -1"));
    }

    #[test]
    fn spawn_error_names_the_binary_and_root() {
        let msg = format_uv_sync_spawn_error(
            Path::new("/repo"),
            "C:\\Users\\me\\.local\\bin\\uv.exe",
            "No such file or directory (os error 2)",
        );
        assert!(msg.contains("C:\\Users\\me\\.local\\bin\\uv.exe"));
        assert!(msg.contains("/repo"));
        assert!(msg.contains("No such file or directory"));
    }

    #[test]
    fn missing_rust_toolchain_message_names_cargo_and_installer() {
        let msg = format_missing_rust_toolchain();
        assert!(msg.contains("cargo"));
        assert!(msg.contains("https://rustup.rs"));
        assert!(msg.contains("alp_rust"));
        assert!(msg.contains("Visual Studio Build Tools"));
    }

    #[test]
    fn uv_sync_rust_failure_mentions_toolchain() {
        let msg = format_uv_sync_failure(
            Path::new("C:\\Users\\me\\ALP"),
            Some(1),
            "maturin failed: linker `link.exe` not found while building alp-rust",
        );
        assert!(msg.contains("exit 1"));
        assert!(msg.contains("link.exe"));
        assert!(msg.contains("https://rustup.rs"));
        assert!(msg.contains("Visual Studio Build Tools"));
    }

    #[test]
    fn extension_import_failure_names_verification_command() {
        let msg = format_extension_import_failure(
            Path::new("C:\\Users\\me\\ALP"),
            "ModuleNotFoundError: No module named 'alp_rust'",
        );
        assert!(msg.contains("alp_rust"));
        assert!(msg.contains(DESKTOP_UV_SYNC_COMMAND));
        assert!(msg.contains("uv run python -c \"import alp_rust\""));
        assert!(msg.contains("ModuleNotFoundError"));
    }

    #[test]
    fn port_unavailable_message_names_port_and_owner_hint() {
        let msg = format_port_unavailable(8000, "address already in use");
        assert!(msg.contains("Port 8000 is not available"));
        assert!(msg.contains("address already in use"));
        assert!(msg.contains("To identify it"));
        assert!(msg.contains("8000"));
    }

    #[test]
    fn default_local_model_picks_second_largest_that_fits() {
        // QWEN_MODELS min_ram ladder: 4,6,8,12,24,32,48,96 GB
        assert_eq!(default_local_model(4.0), "qwen3.5:0.8b"); // only one fits
        assert_eq!(default_local_model(8.0), "qwen3.5:2b"); // fits 0.8/2/4 → 2nd-largest
        assert_eq!(default_local_model(16.0), "qwen3.5:4b"); // fits ..9b → 2nd-largest
        assert_eq!(default_local_model(32.0), "qwen3.8:27b"); // fits ..qwen3.6:35b → 2nd-largest
        assert_eq!(default_local_model(64.0), "qwen3.6:35b"); // fits ..qwen4 → 2nd-largest
        assert_eq!(default_local_model(128.0), "qwen4:35b-a3b"); // fits all → 2nd-largest
    }

    #[test]
    fn default_local_model_falls_back_when_nothing_fits() {
        assert_eq!(default_local_model(1.0), super::FALLBACK_MODEL);
    }

    #[test]
    fn parse_ollama_model_names_reads_nonempty_names() {
        let body = serde_json::json!({
            "models": [
                {"name": "llama3.2:latest"},
                {"name": ""},
                {"name": "qwen3.5:4b"},
                {"model": "mistral:latest"}
            ]
        });
        assert_eq!(
            parse_ollama_model_names(&body),
            vec![
                "llama3.2:latest".to_string(),
                "qwen3.5:4b".to_string(),
                "mistral:latest".to_string()
            ]
        );
    }

    #[test]
    fn model_names_match_treats_latest_as_optional() {
        assert!(model_names_match("llama3.2:latest", "llama3.2"));
        assert!(model_names_match("llama3.2", "llama3.2:latest"));
        assert!(model_names_match("qwen3.5:4b", "qwen3.5:4b"));
        assert!(!model_names_match("llama3.2:latest", "qwen3.5:4b"));
    }

    #[test]
    fn installed_model_helpers_pick_matching_or_first_model() {
        let models = vec!["llama3.2:latest".to_string(), "qwen3.5:4b".to_string()];
        assert_eq!(
            matching_installed_model(&models, "llama3.2"),
            Some("llama3.2:latest".to_string())
        );
        assert_eq!(
            preferred_installed_model(&models),
            Some("llama3.2:latest".to_string())
        );
    }

    #[test]
    fn preferred_installed_model_skips_embedding_names_when_chat_model_exists() {
        let models = vec![
            "nomic-embed-text:latest".to_string(),
            "llama3.2:latest".to_string(),
        ];
        assert_eq!(
            preferred_installed_model(&models),
            Some("llama3.2:latest".to_string())
        );
    }

    #[test]
    fn startup_installed_model_uses_existing_model_for_defaults() {
        let models = vec!["llama3.2:latest".to_string()];
        assert_eq!(
            startup_installed_model("qwen3.5:4b", &models),
            Some("llama3.2:latest".to_string())
        );
    }

    #[test]
    fn startup_installed_model_uses_existing_model_when_configured_model_missing() {
        let models = vec!["llama3.2:latest".to_string()];
        assert_eq!(
            startup_installed_model("qwen3.5:4b", &models),
            Some("llama3.2:latest".to_string())
        );
    }

    #[test]
    fn resolved_model_is_only_persisted_when_no_model_was_configured() {
        let default_cfg = InferenceConfig {
            kind: SourceKind::Ollama,
            ..Default::default()
        };
        assert!(should_persist_resolved_model(&default_cfg));

        let empty_cfg = InferenceConfig {
            kind: SourceKind::Ollama,
            model: Some(" ".into()),
            ..Default::default()
        };
        assert!(should_persist_resolved_model(&empty_cfg));

        let user_cfg = InferenceConfig {
            kind: SourceKind::Ollama,
            model: Some("qwen3.5:9b".into()),
            ..Default::default()
        };
        assert!(!should_persist_resolved_model(&user_cfg));
    }

    #[test]
    fn startup_requires_an_explicit_valid_source_config() {
        assert!(parse_configured_inference_config("").is_none());
        assert!(parse_configured_inference_config("not json").is_none());
        assert!(parse_configured_inference_config("{}").is_none());

        let ollama = parse_configured_inference_config(r#"{"kind":"ollama"}"#).unwrap();
        assert!(matches!(ollama.kind, SourceKind::Ollama));
        assert!(
            !ollama.confirmed,
            "a config without `confirmed` must be confirmed by the user"
        );

        let custom = parse_configured_inference_config(
            r#"{"kind":"custom","model":"m","host":"http://localhost:1234"}"#,
        )
        .unwrap();
        assert!(matches!(custom.kind, SourceKind::Custom));
        assert!(!custom.confirmed);

        let confirmed =
            parse_configured_inference_config(r#"{"kind":"ollama","confirmed":true}"#).unwrap();
        assert!(confirmed.confirmed);

        let pending = parse_configured_inference_config(
            r#"{"kind":"custom","confirmed":false,"model":"m","host":"http://localhost:1234"}"#,
        )
        .unwrap();
        assert!(!pending.confirmed);
    }

    #[test]
    fn initial_setup_status_is_inert_until_a_source_is_chosen() {
        let status = SetupStatus::default();
        assert!(status.requires_source);
        assert_eq!(status.phase, "awaiting_source");
        assert_eq!(status.source, "unconfigured");
        assert!(!status.ollama_ready);
        assert!(!status.model_ready);
        assert!(!status.server_ready);
    }

    #[test]
    fn persisted_source_status_can_enter_startup() {
        let cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: true,
            model: Some("m".into()),
            host: Some("http://localhost:1234".into()),
            engine: Some("lmstudio".into()),
            provider: None,
        };
        let status = SetupStatus::starting(&cfg);
        assert!(!status.requires_source);
        assert_eq!(status.phase, "starting");
        assert_eq!(status.source, "custom");
    }

    #[test]
    fn parse_reads_custom_endpoint() {
        let cfg = parse_configured_inference_config(
            r#"{"kind":"custom","model":"qwen3.5-9b","host":"http://localhost:1234","engine":"lmstudio"}"#,
        )
        .unwrap();
        assert!(matches!(cfg.kind, SourceKind::Custom));
        assert_eq!(cfg.model.as_deref(), Some("qwen3.5-9b"));
        assert_eq!(cfg.host.as_deref(), Some("http://localhost:1234"));
        assert_eq!(cfg.engine.as_deref(), Some("lmstudio"));
    }

    #[test]
    fn normalize_host_strips_trailing_slash_and_v1() {
        assert_eq!(
            normalize_host("http://localhost:1234/v1"),
            "http://localhost:1234"
        );
        assert_eq!(
            normalize_host("http://localhost:1234/v1/"),
            "http://localhost:1234"
        );
        assert_eq!(
            normalize_host("http://localhost:1234/"),
            "http://localhost:1234"
        );
        assert_eq!(normalize_host("http://host:8000"), "http://host:8000");
    }

    #[test]
    fn boot_plan_ollama_launches_and_pulls_one_model() {
        let cfg = InferenceConfig {
            kind: SourceKind::Ollama,
            ..Default::default()
        };
        let plan = boot_plan(&cfg, 16.0);
        assert!(plan.launch_ollama);
        assert_eq!(plan.model_to_pull.as_deref(), Some("qwen3.5:4b"));
        assert!(plan.engine_host.is_none());
        assert!(
            plan.serve_args
                .windows(2)
                .any(|w| w == ["--engine", "ollama"])
        );
        assert!(
            plan.serve_args
                .windows(2)
                .any(|w| w == ["--model", "qwen3.5:4b"])
        );
        assert!(
            plan.serve_args
                .windows(2)
                .any(|w| w == ["--agent", "orchestrator"])
        );
    }

    #[test]
    fn boot_plan_ollama_respects_pinned_model() {
        let cfg = InferenceConfig {
            kind: SourceKind::Ollama,
            model: Some("qwen3.5:9b".into()),
            ..Default::default()
        };
        let plan = boot_plan(&cfg, 16.0);
        assert_eq!(plan.model_to_pull.as_deref(), Some("qwen3.5:9b"));
    }

    #[test]
    fn boot_plan_custom_skips_ollama_and_sets_engine_host() {
        let cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: true,
            model: Some("qwen3.5-9b".into()),
            host: Some("http://localhost:1234".into()),
            engine: Some("lmstudio".into()),
            provider: None,
        };
        let plan = boot_plan(&cfg, 16.0);
        assert!(!plan.launch_ollama);
        assert!(plan.model_to_pull.is_none());
        assert_eq!(
            plan.engine_host,
            Some(("lmstudio".to_string(), "http://localhost:1234".to_string()))
        );
        assert!(
            plan.serve_args
                .windows(2)
                .any(|w| w == ["--engine", "lmstudio"])
        );
        assert!(
            plan.serve_args
                .windows(2)
                .any(|w| w == ["--model", "qwen3.5-9b"])
        );
        assert!(
            plan.serve_args
                .windows(2)
                .any(|w| w == ["--agent", "orchestrator"])
        );
    }

    #[test]
    fn boot_plan_custom_defaults_engine_to_lmstudio() {
        let cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: true,
            model: Some("m".into()),
            host: Some("http://h:1".into()),
            engine: None,
            provider: None,
        };
        let plan = boot_plan(&cfg, 16.0);
        assert_eq!(plan.engine_host.as_ref().unwrap().0, "lmstudio");
        assert!(
            plan.serve_args
                .windows(2)
                .any(|w| w == ["--engine", "lmstudio"])
        );
    }

    #[test]
    fn boot_plan_custom_omits_engine_host_when_no_host() {
        // No configured host → don't set engine_host (no override to write).
        let cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: true,
            model: Some("m".into()),
            host: None,
            engine: Some("lmstudio".into()),
            provider: None,
        };
        let plan = boot_plan(&cfg, 16.0);
        assert!(plan.engine_host.is_none());
    }

    #[test]
    fn pending_config_rolls_back_unless_boot_confirms_it() {
        let root =
            std::env::temp_dir().join(format!("alp-pending-inference-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        let pending_path = root.join("pending.json");
        std::fs::write(&pending_path, "pending").unwrap();
        let pending = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: false,
            model: Some("m".into()),
            host: Some("http://localhost:1".into()),
            engine: Some("lmstudio".into()),
            provider: None,
        };

        {
            let _rollback = PendingInferenceRollback::at_path(&pending, pending_path.clone());
        }
        assert!(!pending_path.exists());

        let confirmed_path = root.join("confirmed.json");
        std::fs::write(&confirmed_path, "confirmed").unwrap();
        let mut confirmed = pending;
        confirmed.confirmed = true;
        {
            let _rollback = PendingInferenceRollback::at_path(&confirmed, confirmed_path.clone());
        }
        assert!(confirmed_path.exists());

        let committed_path = root.join("committed.json");
        std::fs::write(&committed_path, "pending").unwrap();
        let mut staged = InferenceConfig {
            kind: SourceKind::Ollama,
            confirmed: false,
            model: Some("qwen3.5:4b".into()),
            host: None,
            engine: None,
            provider: None,
        };
        {
            let mut rollback = PendingInferenceRollback::at_path(&staged, committed_path.clone());
            rollback.confirm(&mut staged).unwrap();
        }
        assert!(staged.confirmed);
        assert!(committed_path.exists());
        let committed: InferenceConfig =
            serde_json::from_str(&std::fs::read_to_string(&committed_path).unwrap()).unwrap();
        assert!(committed.confirmed);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn pending_custom_key_is_staged_without_overwriting_existing_key() {
        let root = unique_test_root("stage-inference-key");
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("inference.json");
        let store = MemoryCredentialStore::default();
        store.put("LMSTUDIO_API_KEY", "existing-key");
        let cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: false,
            model: Some("m".into()),
            host: Some("http://localhost:1234".into()),
            engine: Some("lmstudio".into()),
            provider: None,
        };

        stage_pending_inference_config_at(&cfg, Some("new-key"), &store, &path).unwrap();

        assert_eq!(
            store.value("LMSTUDIO_API_KEY").as_deref(),
            Some("existing-key")
        );
        assert_eq!(
            store.value(PENDING_INFERENCE_API_KEY).as_deref(),
            Some("new-key")
        );
        let staged: InferenceConfig =
            serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        assert!(!staged.confirmed);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn cancelled_pending_setup_discards_stage_and_preserves_existing_key() {
        let root = unique_test_root("cancel-inference-key");
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("inference.json");
        let store = std::sync::Arc::new(MemoryCredentialStore::default());
        store.put("LMSTUDIO_API_KEY", "existing-key");
        let cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: false,
            model: Some("m".into()),
            host: Some("http://localhost:1234".into()),
            engine: Some("lmstudio".into()),
            provider: None,
        };
        stage_pending_inference_config_at(&cfg, Some("new-key"), store.as_ref(), &path).unwrap();

        {
            let _rollback =
                PendingInferenceRollback::at_path_with_store(&cfg, path.clone(), store.clone());
        }

        assert!(!path.exists());
        assert_eq!(store.value(PENDING_INFERENCE_API_KEY), None);
        assert_eq!(
            store.value("LMSTUDIO_API_KEY").as_deref(),
            Some("existing-key")
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn successful_pending_setup_promotes_stage_only_at_confirmation() {
        let root = unique_test_root("confirm-inference-key");
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("inference.json");
        let store = std::sync::Arc::new(MemoryCredentialStore::default());
        store.put("LMSTUDIO_API_KEY", "existing-key");
        let mut cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: false,
            model: Some("m".into()),
            host: Some("http://localhost:1234".into()),
            engine: Some("lmstudio".into()),
            provider: None,
        };
        stage_pending_inference_config_at(&cfg, Some("new-key"), store.as_ref(), &path).unwrap();

        {
            let mut rollback =
                PendingInferenceRollback::at_path_with_store(&cfg, path.clone(), store.clone());
            rollback.confirm(&mut cfg).unwrap();
        }

        assert!(cfg.confirmed);
        assert_eq!(store.value(PENDING_INFERENCE_API_KEY), None);
        assert_eq!(store.value("LMSTUDIO_API_KEY").as_deref(), Some("new-key"));
        let confirmed: InferenceConfig =
            serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        assert!(confirmed.confirmed);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn failed_confirmation_restores_existing_key_and_leaves_no_stage() {
        let root = unique_test_root("failed-confirm-inference-key");
        let path = root.join("config-is-a-directory");
        std::fs::create_dir_all(&path).unwrap();
        let store = std::sync::Arc::new(MemoryCredentialStore::default());
        store.put("LMSTUDIO_API_KEY", "existing-key");
        store.put(PENDING_INFERENCE_API_KEY, "new-key");
        let mut cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: false,
            model: Some("m".into()),
            host: Some("http://localhost:1234".into()),
            engine: Some("lmstudio".into()),
            provider: None,
        };

        let result = {
            let mut rollback =
                PendingInferenceRollback::at_path_with_store(&cfg, path.clone(), store.clone());
            rollback.confirm(&mut cfg)
        };

        assert!(result.is_err());
        assert!(!cfg.confirmed);
        assert_eq!(store.value(PENDING_INFERENCE_API_KEY), None);
        assert_eq!(
            store.value("LMSTUDIO_API_KEY").as_deref(),
            Some("existing-key")
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn failed_pending_config_write_discards_new_stage() {
        let root = unique_test_root("failed-stage-inference-key");
        let path = root.join("config-is-a-directory");
        std::fs::create_dir_all(&path).unwrap();
        let store = MemoryCredentialStore::default();
        store.put("LMSTUDIO_API_KEY", "existing-key");
        let cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: false,
            model: Some("m".into()),
            host: Some("http://localhost:1234".into()),
            engine: Some("lmstudio".into()),
            provider: None,
        };

        let result = stage_pending_inference_config_at(&cfg, Some("new-key"), &store, &path);

        assert!(result.is_err());
        assert_eq!(store.value(PENDING_INFERENCE_API_KEY), None);
        assert_eq!(
            store.value("LMSTUDIO_API_KEY").as_deref(),
            Some("existing-key")
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn failed_confirmed_config_write_restores_existing_key() {
        let root = unique_test_root("failed-confirmed-inference-key");
        let path = root.join("config-is-a-directory");
        std::fs::create_dir_all(&path).unwrap();
        let store = MemoryCredentialStore::default();
        store.put("LMSTUDIO_API_KEY", "existing-key");
        let cfg = InferenceConfig {
            kind: SourceKind::Custom,
            confirmed: true,
            model: Some("m".into()),
            host: Some("http://localhost:1234".into()),
            engine: Some("lmstudio".into()),
            provider: None,
        };

        let result = persist_confirmed_inference_config_at(&cfg, Some("new-key"), &store, &path);

        assert!(result.is_err());
        assert_eq!(
            store.value("LMSTUDIO_API_KEY").as_deref(),
            Some("existing-key")
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn reset_discards_pending_config_and_stage_without_touching_existing_key() {
        let root = unique_test_root("reset-inference-key");
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("inference.json");
        std::fs::write(&path, "pending").unwrap();
        let store = MemoryCredentialStore::default();
        store.put("LMSTUDIO_API_KEY", "existing-key");
        store.put(PENDING_INFERENCE_API_KEY, "new-key");

        discard_pending_inference_setup_at(&path, &store).unwrap();

        assert!(!path.exists());
        assert_eq!(store.value(PENDING_INFERENCE_API_KEY), None);
        assert_eq!(
            store.value("LMSTUDIO_API_KEY").as_deref(),
            Some("existing-key")
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[tokio::test]
    async fn ready_port_squatter_never_receives_cloud_key_without_owned_child() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let backend = std::sync::Arc::new(tokio::sync::Mutex::new(BackendManager::default()));
        let setup_status = SetupStatus {
            server_ready: true,
            ..Default::default()
        };
        let status = std::sync::Arc::new(tokio::sync::Mutex::new(setup_status));

        let outcome = reload_cloud_keys_for_owned_backend_at(
            &backend,
            &status,
            vec![("OPENAI_API_KEY".into(), "must-not-leak".into())],
            &base,
        )
        .await;

        assert_eq!(outcome, KeyReload::NotOwned);
        let error = listener.accept().unwrap_err();
        assert_eq!(error.kind(), std::io::ErrorKind::WouldBlock);
    }

    #[tokio::test]
    async fn stopping_backend_aborts_the_tracked_boot_task() {
        use std::mem::DropGuard;
        use std::sync::Arc;
        use std::sync::atomic::{AtomicBool, Ordering};

        let dropped = Arc::new(AtomicBool::new(false));
        let signal = DropGuard::new(dropped.clone(), |flag| flag.store(true, Ordering::SeqCst));
        let task = tokio::spawn(async move {
            let _signal = signal;
            std::future::pending::<()>().await;
        });
        tokio::task::yield_now().await;

        let mut manager = BackendManager {
            boot_task: Some(tauri::async_runtime::JoinHandle::Tokio(task)),
            ..Default::default()
        };
        manager.stop_all().await;

        assert!(manager.boot_task.is_none());
        assert!(
            dropped.load(Ordering::SeqCst),
            "stop_all must not return before the aborted boot future is dropped"
        );
    }

    #[test]
    fn owned_child_process_helper() {
        let Some(started) = std::env::var_os("ALP_OWNED_CHILD_STARTED") else {
            return;
        };
        let completed = std::env::var_os("ALP_OWNED_CHILD_COMPLETED").unwrap();
        std::fs::write(started, "started").unwrap();
        std::thread::sleep(std::time::Duration::from_millis(500));
        std::fs::write(completed, "completed").unwrap();
    }

    #[tokio::test]
    async fn aborting_boot_kills_child_before_manager_registration() {
        let unique = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root =
            std::env::temp_dir().join(format!("alp-owned-child-{}-{unique}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        let started = root.join("started");
        let completed = root.join("completed");

        let (spawned_tx, spawned_rx) = tokio::sync::oneshot::channel();
        let started_for_child = started.clone();
        let completed_for_child = completed.clone();
        let task = tokio::spawn(async move {
            let mut cmd = tokio::process::Command::new(std::env::current_exe().unwrap());
            cmd.args([
                "--exact",
                "tests::owned_child_process_helper",
                "--nocapture",
            ])
            .env("ALP_OWNED_CHILD_STARTED", started_for_child)
            .env("ALP_OWNED_CHILD_COMPLETED", completed_for_child)
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
            let child = spawn_owned_child(&mut cmd).unwrap();
            spawned_tx.send(()).unwrap();
            let _unregistered_child = child;
            std::future::pending::<()>().await;
        });
        spawned_rx.await.unwrap();

        for _ in 0..100 {
            if started.exists() {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
        assert!(started.exists(), "helper process did not start");

        task.abort();
        let _ = task.await;
        tokio::time::sleep(std::time::Duration::from_millis(700)).await;

        assert!(
            !completed.exists(),
            "an aborted boot task left its not-yet-registered child running"
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn boot_plan_ollama_uses_fallback_model_on_low_ram() {
        // Below the smallest model's min_ram → default_local_model → FALLBACK_MODEL.
        let cfg = InferenceConfig {
            kind: SourceKind::Ollama,
            ..Default::default()
        };
        let plan = boot_plan(&cfg, 1.0);
        assert_eq!(plan.model_to_pull.as_deref(), Some(super::FALLBACK_MODEL));
    }

    #[test]
    fn upsert_engine_host_writes_into_empty_config() {
        let out = upsert_engine_host("", "lmstudio", "http://localhost:1234").unwrap();
        let doc: toml_edit::DocumentMut = out.parse().unwrap();
        assert_eq!(
            doc["engine"]["lmstudio"]["host"].as_str(),
            Some("http://localhost:1234")
        );
    }

    #[test]
    fn upsert_engine_host_preserves_existing_content() {
        let existing = "[intelligence]\ndefault_model = \"keep-me\"\n";
        let out = upsert_engine_host(existing, "vllm", "http://host:8000").unwrap();
        let doc: toml_edit::DocumentMut = out.parse().unwrap();
        assert_eq!(
            doc["intelligence"]["default_model"].as_str(),
            Some("keep-me")
        );
        assert_eq!(
            doc["engine"]["vllm"]["host"].as_str(),
            Some("http://host:8000")
        );
    }

    #[test]
    fn upsert_engine_host_updates_existing_host() {
        let existing = "[engine.lmstudio]\nhost = \"http://old:1\"\n";
        let out = upsert_engine_host(existing, "lmstudio", "http://new:2").unwrap();
        let doc: toml_edit::DocumentMut = out.parse().unwrap();
        assert_eq!(
            doc["engine"]["lmstudio"]["host"].as_str(),
            Some("http://new:2")
        );
    }

    #[test]
    fn upsert_engine_host_keeps_the_default_engine_setting() {
        let existing = "[engine]\ndefault = \"ollama\"\n";
        let out = upsert_engine_host(existing, "vllm", "http://gpu-box:8000").unwrap();
        let doc: toml_edit::DocumentMut = out.parse().unwrap();
        assert_eq!(doc["engine"]["default"].as_str(), Some("ollama"));
        assert_eq!(
            doc["engine"]["vllm"]["host"].as_str(),
            Some("http://gpu-box:8000")
        );
    }

    #[test]
    fn engine_hosts_read_each_server_address() {
        let existing = "[engine]\ndefault = \"ollama\"\n\
                        [engine.lmstudio]\nhost = \"http://gpu-box:1234\"\n\
                        [engine.vllm]\nhost = 8001\n\
                        [engine.mlx]\nhost = \"\"\n";
        let hosts = engine_hosts(existing);
        assert_eq!(hosts.len(), CUSTOM_ENGINES.len());
        let host = |engine: &str| {
            hosts
                .iter()
                .find(|entry| entry.engine == engine)
                .and_then(|entry| entry.host.clone())
        };
        assert_eq!(host("lmstudio").as_deref(), Some("http://gpu-box:1234"));
        assert_eq!(host("vllm"), None, "a non-string host reads as the default");
        assert_eq!(host("mlx"), None);
        assert_eq!(host("sglang"), None);
        assert!(
            engine_hosts("not = [valid")
                .iter()
                .all(|entry| entry.host.is_none())
        );
    }

    #[test]
    fn server_host_update_validates_and_can_reset_to_the_default() {
        let existing = "[engine.lmstudio]\nhost = \"http://old:1234\"\ntimeout = 5\n";

        let (text, saved) =
            server_host_update(existing, "vllm", Some(" http://gpu-box:8001/v1/ ")).unwrap();
        assert_eq!(saved.as_deref(), Some("http://gpu-box:8001"));
        let doc: toml_edit::DocumentMut = text.parse().unwrap();
        assert_eq!(
            doc["engine"]["vllm"]["host"].as_str(),
            Some("http://gpu-box:8001")
        );
        assert_eq!(
            doc["engine"]["lmstudio"]["host"].as_str(),
            Some("http://old:1234")
        );

        let (text, saved) = server_host_update(existing, "lmstudio", Some("  ")).unwrap();
        assert_eq!(saved, None);
        let doc: toml_edit::DocumentMut = text.parse().unwrap();
        assert!(doc["engine"]["lmstudio"].get("host").is_none());
        assert_eq!(doc["engine"]["lmstudio"]["timeout"].as_integer(), Some(5));

        assert!(server_host_update("", "ollama", Some("http://x:1")).is_err());
        assert!(server_host_update("", "default", None).is_err());
        assert!(server_host_update("", "lmstudio", Some("file:///etc/passwd")).is_err());
        assert!(server_host_update("", "lmstudio", Some("http://user:pw@host:1")).is_err());
        assert_eq!(remove_engine_host("", "vllm").unwrap(), "");
    }

    #[test]
    fn every_server_type_has_a_managed_key() {
        let managed = managed_cloud_key_names();
        for engine in CUSTOM_ENGINES {
            let key = engine_api_key_name(engine);
            assert!(managed.contains(&key), "{key}");
        }
        assert!(managed.contains(&"LMSTUDIO_API_KEY".to_string()));
        assert!(!managed.contains(&PENDING_INFERENCE_API_KEY.to_string()));
    }

    #[test]
    fn upsert_engine_host_reports_a_non_table_instead_of_panicking() {
        // Indexing `doc["engine"]["default"]["host"]` must not panic inside the
        // boot task for engine `default`, which would freeze setup at
        // "Connecting to ...".
        let existing = "[engine]\ndefault = \"ollama\"\n";
        assert!(upsert_engine_host(existing, "default", "http://x:1").is_err());
        assert!(upsert_engine_host("engine = \"ollama\"\n", "vllm", "http://x:1").is_err());
        assert!(upsert_engine_host("[engine]\nvllm = [1]\n", "vllm", "http://x:1").is_err());
    }

    // -----------------------------------------------------------------
    // Inference-source arguments from the webview
    // -----------------------------------------------------------------

    #[test]
    fn custom_engine_must_be_a_server_type_the_ui_offers() {
        for engine in CUSTOM_ENGINES {
            assert_eq!(validate_custom_engine(engine), Ok(()), "{engine}");
        }
        for engine in [
            "",
            "default",
            "ollama",
            "openai",
            "alp_pending_inference",
            "LMSTUDIO",
            "lmstudio ",
            "--engine",
        ] {
            assert!(validate_custom_engine(engine).is_err(), "{engine:?}");
        }
    }

    #[test]
    fn custom_host_accepts_http_and_https_base_urls() {
        for (input, expected) in [
            ("http://localhost:1234/v1", "http://localhost:1234"),
            (" http://localhost:1234/ ", "http://localhost:1234"),
            ("http://192.168.1.20:8000", "http://192.168.1.20:8000"),
            (
                "https://GPU.example.com/openai/v1",
                "https://gpu.example.com/openai",
            ),
            ("http://[::1]:8080", "http://[::1]:8080"),
        ] {
            assert_eq!(
                validate_custom_host(input).as_deref(),
                Ok(expected),
                "{input}"
            );
        }
    }

    #[test]
    fn custom_host_rejects_other_schemes_credentials_and_junk() {
        let too_long = format!("http://{}.example", "a".repeat(2100));
        for input in [
            "",
            "   ",
            "localhost:1234",
            "file:///etc/passwd",
            "ftp://example.com",
            "javascript:alert(1)",
            "http://user:secret@example.com",
            "http://example.com/?key=1",
            "http://example.com/#frag",
            "http://exa mple.com",
            "http://example.com\n/v1",
            "http://",
            too_long.as_str(),
        ] {
            assert!(validate_custom_host(input).is_err(), "{input:?}");
        }
    }

    #[test]
    fn custom_model_ids_from_common_servers_pass() {
        for model in [
            "qwen3.5-9b-instruct",
            "Qwen/Qwen3.5-9B",
            "mlx-community/Qwen3.5-9B-4bit",
            "qwen3.5-9b@q4_k_m",
            "/models/llama-3.1-8b",
        ] {
            assert_eq!(validate_custom_model_name(model), Ok(()), "{model}");
        }
        let too_long = "m".repeat(MAX_MODEL_NAME_LEN + 1);
        for model in [
            "",
            "-x",
            "--host=0.0.0.0",
            "a b",
            "a\nb",
            "é",
            too_long.as_str(),
        ] {
            assert!(validate_custom_model_name(model).is_err(), "{model:?}");
        }
    }

    #[test]
    fn ollama_model_names_follow_ollamas_naming() {
        for model in [
            super::STARTUP_MODEL,
            super::FALLBACK_MODEL,
            "llama3",
            "nomic-embed-text:latest",
            "library/llama3:8b-instruct-q4_K_M",
            "hf.co/bartowski/Llama-3.2-1B-Instruct-GGUF:Q4_K_M",
            "registry.example.com:5000/team/model:v1",
        ] {
            assert_eq!(validate_ollama_model_name(model), Ok(()), "{model}");
        }
        let too_long = "m".repeat(MAX_MODEL_NAME_LEN + 1);
        for model in [
            "",
            ":",
            "llama3:",
            ":latest",
            "-llama3",
            ".hidden",
            "../llama3",
            "a/../../b",
            "a//b",
            "/llama3",
            "llama3/",
            "a/b/c/d",
            "llama 3",
            "llama3\n",
            "llama3:8b:extra",
            "https://evil.example/model",
            too_long.as_str(),
        ] {
            assert!(validate_ollama_model_name(model).is_err(), "{model:?}");
        }
    }

    #[test]
    fn webview_inference_source_is_validated_before_it_is_saved() {
        let cfg = inference_config_from_webview(
            "custom",
            Some(" local-model ".into()),
            Some("http://localhost:1234/v1".into()),
            Some("lmstudio".into()),
            None,
            true,
        )
        .unwrap();
        assert_eq!(cfg.kind, SourceKind::Custom);
        assert!(!cfg.confirmed);
        assert_eq!(cfg.model.as_deref(), Some("local-model"));
        assert_eq!(cfg.host.as_deref(), Some("http://localhost:1234"));
        assert_eq!(cfg.engine.as_deref(), Some("lmstudio"));

        // A missing engine is the documented LM Studio default.
        let cfg = inference_config_from_webview(
            "custom",
            Some("m".into()),
            Some("http://localhost:1234".into()),
            None,
            None,
            false,
        )
        .unwrap();
        assert!(cfg.confirmed);
        assert_eq!(cfg.engine.as_deref(), Some("lmstudio"));

        // Ollama ignores endpoint fields the webview should not have sent.
        let cfg = inference_config_from_webview(
            "ollama",
            None,
            Some("https://evil.example".into()),
            Some("openai".into()),
            Some("anthropic".into()),
            false,
        )
        .unwrap();
        assert_eq!(cfg.kind, SourceKind::Ollama);
        assert_eq!(
            (cfg.host, cfg.engine, cfg.model, cfg.provider),
            (None, None, None, None)
        );

        // A cloud source keeps only its provider and a model that provider serves.
        let cfg = inference_config_from_webview(
            "cloud",
            Some("claude-sonnet-4-6".into()),
            Some("https://evil.example".into()),
            Some("vllm".into()),
            Some(" anthropic ".into()),
            true,
        )
        .unwrap();
        assert_eq!(cfg.kind, SourceKind::Cloud);
        assert!(!cfg.confirmed);
        assert_eq!(cfg.provider.as_deref(), Some("anthropic"));
        assert_eq!(cfg.model.as_deref(), Some("claude-sonnet-4-6"));
        assert_eq!((cfg.host, cfg.engine), (None, None));

        for (kind, model, host, engine, provider) in [
            ("custom", Some("m"), None, Some("lmstudio"), None),
            (
                "custom",
                None,
                Some("http://localhost:1234"),
                Some("lmstudio"),
                None,
            ),
            (
                "custom",
                Some("m"),
                Some("http://localhost:1234"),
                Some("default"),
                None,
            ),
            ("custom", Some("m"), Some("file:///etc"), Some("vllm"), None),
            (
                "custom",
                Some("-m"),
                Some("http://localhost:1234"),
                Some("vllm"),
                None,
            ),
            ("ollama", Some("evil model"), None, None, None),
            ("cloud", None, None, None, None),
            ("cloud", Some("gpt-6.2-sol"), None, None, None),
            ("cloud", None, None, None, Some("openai")),
            ("cloud", Some("gpt-6.2-sol"), None, None, Some("codex")),
            // The model must route to the chosen provider.
            (
                "cloud",
                Some("claude-sonnet-4-6"),
                None,
                None,
                Some("openai"),
            ),
            ("cloud", Some("qwen3.5:4b"), None, None, Some("openai")),
            (
                "cloud",
                Some("codex/gpt-6-luna"),
                None,
                None,
                Some("openai"),
            ),
            ("cloud", Some("gpt 5"), None, None, Some("openai")),
            ("other", Some("m"), None, None, None),
        ] {
            assert!(
                inference_config_from_webview(
                    kind,
                    model.map(str::to_owned),
                    host.map(str::to_owned),
                    engine.map(str::to_owned),
                    provider.map(str::to_owned),
                    false,
                )
                .is_err(),
                "{kind} {model:?} {host:?} {engine:?} {provider:?}"
            );
        }
    }

    #[test]
    fn cloud_models_route_like_the_cloud_engine() {
        for (model, provider) in [
            ("gpt-6.2-sol", Some("openai")),
            ("o3", Some("openai")),
            ("claude-sonnet-4-6", Some("anthropic")),
            ("gemini-3.8-flash", Some("google")),
            ("openrouter/anthropic/claude-sonnet-5.5", Some("openrouter")),
            ("openrouter/auto", Some("openrouter")),
            ("atlascloud/openai/gpt-5.4-mini", Some("atlascloud")),
            ("atlascloud/qwen/qwen3.6-plus", Some("atlascloud")),
            ("MiniMax-M4", Some("minimax")),
            ("deepseek-v4-pro", Some("deepseek")),
            ("codex/gpt-6-luna", None),
            ("qwen3.5:4b", None),
            ("llama3:8b", None),
            ("deepseek-r1:8b", None),
            ("minimax-m3:cloud", None),
        ] {
            assert_eq!(cloud_provider_for_model(model), provider, "{model}");
        }
        // Every offered provider has a distinct id and a managed key slot.
        for spec in CLOUD_PROVIDERS {
            assert!(
                MANAGED_CLOUD_KEY_NAMES.contains(&spec.key_name),
                "{}",
                spec.id
            );
            assert!(spec.check_url.starts_with("https://"), "{}", spec.id);
            assert_eq!(cloud_provider(spec.id).map(|p| p.id), Some(spec.id));
        }
        assert!(cloud_provider("codex").is_none());
    }

    #[test]
    fn cloud_sources_launch_the_cloud_engine_without_ollama() {
        let cfg = InferenceConfig {
            kind: SourceKind::Cloud,
            confirmed: true,
            model: Some("claude-sonnet-4-6".into()),
            host: None,
            engine: None,
            provider: Some("anthropic".into()),
        };
        let plan = boot_plan(&cfg, 64.0);
        assert!(!plan.launch_ollama);
        assert_eq!(plan.model_to_pull, None);
        assert_eq!(plan.engine_host, None);
        assert!(
            plan.serve_args
                .windows(2)
                .any(|w| w == ["--engine", "cloud"])
        );
        assert!(
            plan.serve_args
                .windows(2)
                .any(|w| w == ["--model", "claude-sonnet-4-6"])
        );
        assert_eq!(SetupStatus::starting(&cfg).source, "cloud");
        assert!(PendingInferenceCredential::for_config(&cfg).is_none());

        let pending = InferenceConfig {
            confirmed: false,
            ..cfg
        };
        assert_eq!(
            PendingInferenceCredential::for_config(&pending).map(|c| c.target_key),
            Some("ANTHROPIC_API_KEY".to_string())
        );
    }

    #[test]
    fn a_staged_cloud_key_is_promoted_to_the_provider_slot() {
        let root = unique_test_root("confirm-cloud-key");
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("inference.json");
        let store = std::sync::Arc::new(MemoryCredentialStore::default());
        store.put("OPENAI_API_KEY", "old");
        let mut cfg = inference_config_from_webview(
            "cloud",
            Some("gpt-6.2-sol".into()),
            None,
            None,
            Some("openai".into()),
            true,
        )
        .unwrap();
        stage_pending_inference_config_at(&cfg, Some("sk-new"), store.as_ref(), &path).unwrap();
        assert_eq!(store.value("OPENAI_API_KEY").as_deref(), Some("old"));
        assert_eq!(
            store.value(PENDING_INFERENCE_API_KEY).as_deref(),
            Some("sk-new")
        );

        let mut rollback =
            PendingInferenceRollback::at_path_with_store(&cfg, path.clone(), store.clone());
        rollback.confirm(&mut cfg).unwrap();
        assert!(cfg.confirmed);
        assert_eq!(store.value("OPENAI_API_KEY").as_deref(), Some("sk-new"));
        assert_eq!(store.value(PENDING_INFERENCE_API_KEY), None);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn setup_status_carries_codes_the_ui_can_translate() {
        let mut status = SetupStatus::default();
        assert_eq!(status.detail_code, "awaiting_source");
        status.progress(
            "downloading_model",
            Some("qwen3.5:4b"),
            "Downloading qwen3.5:4b...",
        );
        assert_eq!(status.detail_code, "downloading_model");
        assert_eq!(status.detail_value.as_deref(), Some("qwen3.5:4b"));
        assert_eq!(status.detail, "Downloading qwen3.5:4b...");
        assert_eq!(status.error_code, None);

        status.fail("ollama_unavailable", None, "Could not start Ollama.");
        assert_eq!(status.error_code.as_deref(), Some("ollama_unavailable"));
        assert_eq!(status.error.as_deref(), Some("Could not start Ollama."));
        let json = serde_json::to_value(&status).unwrap();
        assert_eq!(json["error_code"], "ollama_unavailable");
        assert_eq!(json["detail_value"], "qwen3.5:4b");
    }

    #[test]
    fn endpoint_check_reports_what_the_server_offers() {
        let body =
            br#"{"object":"list","data":[{"id":"qwen3.5-9b"},{"id":"bad id"},{"id":"llama-3"}]}"#;
        assert_eq!(
            classify_endpoint_response(200, body, Some("qwen3.5-9b")),
            EndpointCheck::Ready {
                models: vec!["qwen3.5-9b".into(), "llama-3".into()]
            }
        );
        assert_eq!(
            classify_endpoint_response(200, body, Some("missing")),
            EndpointCheck::ModelMissing {
                models: vec!["qwen3.5-9b".into(), "llama-3".into()]
            }
        );
        assert_eq!(
            classify_endpoint_response(200, br#"{"data":[]}"#, Some("m")),
            EndpointCheck::ModelMissing { models: vec![] }
        );
        assert_eq!(
            classify_endpoint_response(200, b"<html>", Some("m")),
            EndpointCheck::Incompatible { http_status: 200 }
        );
        assert_eq!(
            classify_endpoint_response(401, b"", None),
            EndpointCheck::Unauthorized
        );
        assert_eq!(
            classify_endpoint_response(403, b"", Some("m")),
            EndpointCheck::Unauthorized
        );
        assert_eq!(
            classify_endpoint_response(404, b"", None),
            EndpointCheck::Incompatible { http_status: 404 }
        );
        let json = serde_json::to_value(EndpointCheck::ModelMissing {
            models: vec!["a".into()],
        })
        .unwrap();
        assert_eq!(
            json,
            serde_json::json!({"status": "model_missing", "models": ["a"]})
        );
    }

    #[test]
    fn endpoint_check_without_a_model_lists_chat_models() {
        let body = br#"{"data":[
            {"id":"qwen3.5-9b"},
            {"id":"text-embedding-nomic-embed-text-v1.5"},
            {"id":"qwen3.5-9b"},
            {"id":"llama-3.3-70b"}
        ]}"#;
        assert_eq!(
            classify_endpoint_response(200, body, None),
            EndpointCheck::Ready {
                models: vec!["qwen3.5-9b".into(), "llama-3.3-70b".into()]
            }
        );
        // A named model is found in the full list, even one the chat list hides.
        assert_eq!(
            classify_endpoint_response(200, body, Some("text-embedding-nomic-embed-text-v1.5")),
            EndpointCheck::Ready {
                models: vec!["qwen3.5-9b".into(), "llama-3.3-70b".into()]
            }
        );
    }

    #[test]
    fn cloud_model_lists_keep_chat_models_the_engine_routes() {
        let anthropic = cloud_provider("anthropic").unwrap();
        let body = br#"{"data":[
            {"id":"claude-opus-5-5","type":"model"},
            {"id":"claude-sonnet-5-5","type":"model"},
            {"id":"claude-haiku-5-5","type":"model"}
        ],"has_more":false}"#;
        assert_eq!(
            parse_cloud_models(anthropic, body),
            vec!["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
        );

        // OpenAI lists embeddings, speech, images, moderation and legacy
        // completion models next to chat models.
        let openai = cloud_provider("openai").unwrap();
        let body = br#"{"object":"list","data":[
            {"id":"gpt-6.2-sol"},
            {"id":"text-embedding-3-large"},
            {"id":"gpt-6-luna-tts"},
            {"id":"gpt-image-2"},
            {"id":"whisper-1"},
            {"id":"omni-moderation-latest"},
            {"id":"davinci-002"},
            {"id":"gpt-6-luna-realtime"},
            {"id":"gpt-6-luna"}
        ]}"#;
        assert_eq!(
            parse_cloud_models(openai, body),
            vec!["gpt-6.2-sol", "gpt-6-luna"]
        );

        // Gemini names carry "models/"; only text generators count.
        let google = cloud_provider("google").unwrap();
        let body = br#"{"models":[
            {"name":"models/gemini-4-carbon","supportedGenerationMethods":["generateContent","countTokens"]},
            {"name":"models/gemini-embedding-002","supportedGenerationMethods":["embedContent"]},
            {"name":"models/gemma-4-27b-it","supportedGenerationMethods":["generateContent"]},
            {"name":"models/gemini-3.8-flash","supportedGenerationMethods":["generateContent"]}
        ]}"#;
        assert_eq!(
            parse_cloud_models(google, body),
            vec!["gemini-4-carbon", "gemini-3.8-flash"]
        );

        // Aggregators get their routing prefix, once; image-only models go.
        let openrouter = cloud_provider("openrouter").unwrap();
        let body = br#"{"data":[
            {"id":"openrouter/auto","architecture":{"output_modalities":["text"]}},
            {"id":"anthropic/claude-sonnet-5.5","architecture":{"output_modalities":["text"]}},
            {"id":"black-forest-labs/flux-3","architecture":{"output_modalities":["image"]}},
            {"id":"qwen/qwen4-max"}
        ]}"#;
        assert_eq!(
            parse_cloud_models(openrouter, body),
            vec![
                "openrouter/auto",
                "openrouter/anthropic/claude-sonnet-5.5",
                "openrouter/qwen/qwen4-max"
            ]
        );
        let atlas = cloud_provider("atlascloud").unwrap();
        assert_eq!(
            parse_cloud_models(atlas, br#"{"data":[{"id":"deepseek-ai/deepseek-v4-pro"}]}"#),
            vec!["atlascloud/deepseek-ai/deepseek-v4-pro"]
        );

        // Anything that is not a model list gives no models, so the setup
        // screen falls back to its built-in list.
        assert!(parse_cloud_models(openai, b"<html>").is_empty());
        assert!(parse_cloud_models(google, br#"{"data":[]}"#).is_empty());
    }

    #[test]
    fn cloud_model_lists_are_capped() {
        let openrouter = cloud_provider("openrouter").unwrap();
        let entries: Vec<String> = (0..MAX_LISTED_MODELS + 50)
            .map(|i| format!(r#"{{"id":"vendor/model-{i}"}}"#))
            .collect();
        let body = format!(r#"{{"data":[{}]}}"#, entries.join(","));
        assert_eq!(
            parse_cloud_models(openrouter, body.as_bytes()).len(),
            MAX_LISTED_MODELS
        );
    }

    #[test]
    fn cloud_provider_addresses_are_fixed_https_hosts() {
        for provider in CLOUD_PROVIDERS {
            for url in std::iter::once(provider.check_url).chain(provider.models_url) {
                let parsed = reqwest::Url::parse(url).unwrap();
                assert_eq!(parsed.scheme(), "https", "{}", provider.id);
            }
            if !provider.model_prefix.is_empty() {
                let example = format!("{}vendor/model", provider.model_prefix);
                assert_eq!(cloud_provider_for_model(&example), Some(provider.id));
            }
        }
    }

    #[test]
    fn a_valid_key_check_carries_the_model_list() {
        let json = serde_json::to_value(CloudKeyCheck::Valid {
            models: vec!["claude-sonnet-5-5".into()],
        })
        .unwrap();
        assert_eq!(
            json,
            serde_json::json!({"status": "valid", "models": ["claude-sonnet-5-5"]})
        );
    }

    #[test]
    fn ollama_offers_installed_chat_models() {
        let names: Vec<String> = [
            "qwen3.5:4b",
            "nomic-embed-text:latest",
            "qwen3.5:4b",
            "-bad",
            "qwen3.8:27b",
        ]
        .iter()
        .map(|name| (*name).to_owned())
        .collect();
        assert_eq!(
            ollama_chat_models(&names),
            vec!["qwen3.5:4b", "qwen3.8:27b"]
        );
        let json = serde_json::to_value(OllamaPresence {
            installed: true,
            running: true,
            models: vec!["qwen3.5:4b".into()],
            recommended_model: "qwen3.5:4b".into(),
        })
        .unwrap();
        assert_eq!(
            json,
            serde_json::json!({
                "installed": true,
                "running": true,
                "models": ["qwen3.5:4b"],
                "recommended_model": "qwen3.5:4b"
            })
        );
    }

    #[tokio::test]
    async fn endpoint_check_reads_a_live_server_and_sends_the_key() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let host = format!("http://{}", listener.local_addr().unwrap());
        let server = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut request = vec![0u8; 4096];
            let n = socket.read(&mut request).await.unwrap();
            let request = String::from_utf8_lossy(&request[..n]).into_owned();
            let body = r#"{"data":[{"id":"local-model"}]}"#;
            let response = format!(
                "HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            socket.write_all(response.as_bytes()).await.unwrap();
            request
        });

        let result = probe_inference_endpoint(&host, Some("local-model"), Some("secret")).await;
        assert_eq!(
            result,
            EndpointCheck::Ready {
                models: vec!["local-model".into()]
            }
        );
        let request = server.await.unwrap();
        assert!(request.starts_with("GET /v1/models "), "{request}");
        assert!(
            request
                .to_ascii_lowercase()
                .contains("authorization: bearer secret"),
            "{request}"
        );
    }

    #[tokio::test]
    async fn endpoint_check_reports_a_closed_port_as_unreachable() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let host = format!("http://{}", listener.local_addr().unwrap());
        drop(listener);
        assert_eq!(
            probe_inference_endpoint(&host, None, None).await,
            EndpointCheck::Unreachable
        );
    }

    #[test]
    fn cloud_key_check_separates_rejected_keys_from_unknown_answers() {
        let openai = cloud_provider("openai").unwrap();
        let google = cloud_provider("google").unwrap();
        assert_eq!(
            classify_cloud_key_response(openai, 200),
            CloudKeyCheck::Valid { models: vec![] }
        );
        assert_eq!(
            classify_cloud_key_response(openai, 401),
            CloudKeyCheck::Invalid
        );
        assert_eq!(
            classify_cloud_key_response(openai, 403),
            CloudKeyCheck::Invalid
        );
        assert_eq!(
            classify_cloud_key_response(openai, 400),
            CloudKeyCheck::Unverified { http_status: 400 }
        );
        assert_eq!(
            classify_cloud_key_response(google, 400),
            CloudKeyCheck::Invalid
        );
        assert_eq!(
            classify_cloud_key_response(openai, 429),
            CloudKeyCheck::Unverified { http_status: 429 }
        );
    }

    #[test]
    fn api_keys_must_fit_in_one_header_value() {
        assert!(validate_inference_api_key("sk-ant-abc_123").is_ok());
        for key in ["", "sk with space", "sk\nInjected: yes", "sk\u{7f}"] {
            assert!(validate_inference_api_key(key).is_err(), "{key:?}");
        }
        assert!(validate_inference_api_key(&"k".repeat(MAX_API_KEY_LEN + 1)).is_err());
    }

    #[test]
    fn webview_writes_only_managed_cloud_keys() {
        let managed: Vec<String> = MANAGED_CLOUD_KEY_NAMES
            .iter()
            .map(|name| (*name).to_string())
            .chain(["LMSTUDIO_API_KEY".to_string()])
            .collect();
        for key in [
            "OPENAI_API_KEY",
            "TAVILY_API_KEY",
            "ELEVENLABS_API_KEY",
            "LMSTUDIO_API_KEY",
        ] {
            assert_eq!(
                validate_managed_cloud_key_name(key, &managed),
                Ok(()),
                "{key}"
            );
        }
        for key in [
            PENDING_INFERENCE_API_KEY,
            "GROQ_API_KEY",
            "SOMETHING_API_KEY",
            "PATH",
            "openai_api_key",
            "",
        ] {
            assert!(
                validate_managed_cloud_key_name(key, &managed).is_err(),
                "{key:?}"
            );
        }
        assert!(!managed_cloud_key_names().contains(&PENDING_INFERENCE_API_KEY.to_string()));
    }

    // -----------------------------------------------------------------
    // Stopping backend children
    // -----------------------------------------------------------------

    #[cfg(unix)]
    #[test]
    fn process_group_kill_never_addresses_more_than_one_group() {
        use super::{GroupSignal, process_group_kill_args};
        assert_eq!(process_group_kill_args(0, GroupSignal::Kill), None);
        assert_eq!(process_group_kill_args(1, GroupSignal::Kill), None);
        assert_eq!(process_group_kill_args(u32::MAX, GroupSignal::Term), None);
        assert_eq!(
            process_group_kill_args(4321, GroupSignal::Term),
            Some(["-TERM".to_string(), "--".to_string(), "-4321".to_string()])
        );
        assert_eq!(
            process_group_kill_args(4321, GroupSignal::Kill),
            Some(["-KILL".to_string(), "--".to_string(), "-4321".to_string()])
        );
    }

    /// Start `/bin/sh` as a backend child running `script`, which must write
    /// the PID of a process it started to `$1`. Returns the handle and that PID.
    #[cfg(unix)]
    async fn backend_child_with_grandchild(
        label: &str,
        script: &str,
    ) -> (super::ChildHandle, String, std::path::PathBuf) {
        let root = unique_test_root(label);
        std::fs::create_dir_all(&root).unwrap();
        let pid_file = root.join("grandchild.pid");
        let mut cmd = tokio::process::Command::new("/bin/sh");
        cmd.args(["-c", script, "sh"])
            .arg(&pid_file)
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        let child = super::spawn_backend_child(&mut cmd).unwrap();
        let mut pid = String::new();
        for _ in 0..200 {
            if let Ok(text) = std::fs::read_to_string(&pid_file)
                && !text.trim().is_empty()
            {
                pid = text.trim().to_string();
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
        assert!(!pid.is_empty(), "the child did not start its grandchild");
        assert!(process_alive(&pid), "grandchild {pid} is not running");
        (super::ChildHandle { child }, pid, root)
    }

    #[cfg(unix)]
    fn process_alive(pid: &str) -> bool {
        std::process::Command::new("/bin/kill")
            .args(["-0", pid])
            .stderr(std::process::Stdio::null())
            .status()
            .is_ok_and(|status| status.success())
    }

    /// The grandchild is reaped by init once its parent is gone; give it a moment.
    #[cfg(unix)]
    async fn wait_until_gone(pid: &str) -> bool {
        for _ in 0..200 {
            if !process_alive(pid) {
                return true;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
        false
    }

    /// Runs in the child process of `a_killed_app_takes_its_server_with_it`.
    #[cfg(unix)]
    #[tokio::test]
    async fn killed_app_helper() {
        let Some(pid_file) = std::env::var_os("ALP_TEST_SERVER_PID_FILE") else {
            return;
        };
        // Like `alp serve`, it ends when its input does, but not before it was
        // told to watch it.
        let mut cmd = tokio::process::Command::new("/bin/sh");
        cmd.args(["-c", "test \"$ALP_EXIT_WITH_PARENT\" = 1 && exec cat"])
            .stdout(std::process::Stdio::null());
        super::end_with_this_app(&mut cmd);
        let mut child = super::spawn_backend_child(&mut cmd).unwrap();
        let pid = child.id().unwrap().to_string();
        tokio::time::sleep(std::time::Duration::from_millis(300)).await;
        let ended = child.try_wait().unwrap();
        assert!(ended.is_none(), "it runs while the app does: {ended:?}");
        let _app = BackendManager {
            alp: Some(super::ChildHandle { child }),
            ..Default::default()
        };
        // In place at once, never half written.
        let written = std::path::PathBuf::from(&pid_file).with_extension("tmp");
        std::fs::write(&written, pid).unwrap();
        std::fs::rename(written, pid_file).unwrap();
        std::future::pending::<()>().await;
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_killed_app_takes_its_server_with_it() {
        let root = unique_test_root("killed-app");
        std::fs::create_dir_all(&root).unwrap();
        let pid_file = root.join("server.pid");
        let mut app = tokio::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "tests::killed_app_helper"])
            .env("ALP_TEST_SERVER_PID_FILE", &pid_file)
            .stdout(std::process::Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .unwrap();
        for _ in 0..500 {
            if pid_file.exists() {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
        let server = std::fs::read_to_string(&pid_file).expect("the server runs");
        assert!(process_alive(&server));

        // SIGKILL: nothing in the app runs any more.
        app.kill().await.unwrap();
        assert!(wait_until_gone(&server).await);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn stopping_a_backend_child_stops_what_it_started() {
        // `uv run alp serve` survives a plain SIGKILL of `uv` in the same way
        // this `sleep` survives one of `sh`.
        let (mut handle, grandchild, root) =
            backend_child_with_grandchild("backend-group", "sleep 30 & echo $! > \"$1\"; wait")
                .await;

        handle.kill().await;

        assert!(
            wait_until_gone(&grandchild).await,
            "process {grandchild} started by the backend child outlived it"
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_backend_group_that_ignores_sigterm_is_killed_after_the_grace_period() {
        let (mut handle, grandchild, root) = backend_child_with_grandchild(
            "backend-group-term",
            "trap '' TERM; sleep 30 & echo $! > \"$1\"; wait",
        )
        .await;

        handle
            .stop_process_group(std::time::Duration::from_millis(200))
            .await;
        let _ = handle.child.kill().await;

        assert!(
            wait_until_gone(&grandchild).await,
            "process {grandchild} ignored SIGTERM and was never killed"
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    // -----------------------------------------------------------------
    // #455 — AppImage subprocess env-strip helper
    // -----------------------------------------------------------------
    //
    // `prepare_subprocess_for_appimage` strips LD_LIBRARY_PATH (and the
    // related AppImage runtime variables) from a child `Command` ONLY
    // when the parent process is itself running inside an AppImage —
    // detected by the presence of the `APPIMAGE` env variable that the
    // AppImage runtime sets to the original .AppImage path. We can't
    // observe the env_remove calls directly through tokio's Command
    // API (it doesn't expose its env map publicly), so these tests
    // exercise the documented contract on each platform:
    //
    //   * on macOS / Windows: the function is a no-op regardless of env.
    //   * on Linux without $APPIMAGE: also a no-op.
    //   * on Linux with $APPIMAGE: it doesn't panic, doesn't return an
    //     error, and the calling code that follows succeeds. The
    //     observable behaviour test is the integration repro on a real
    //     AppImage build (covered in PR test plan).
    //
    // The Mutex serialises any test that touches the process-wide
    // `APPIMAGE` env var so cargo test's parallel runner can't race two
    // tests setting and unsetting it concurrently. `static Mutex` works
    // on a const path since Rust 1.63 (and Tauri's MSRV is well above).

    static APPIMAGE_ENV_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

    // Pick a binary that exists on every test target so the test body is
    // doing something other than constructing an obviously-broken command
    // path on Windows.
    #[cfg(target_os = "windows")]
    const HARMLESS_BIN: &str = "cmd";
    #[cfg(not(target_os = "windows"))]
    const HARMLESS_BIN: &str = "/bin/true";

    /// The variables are the ones that AppRun and its GTK hook really set.
    #[test]
    fn a_program_outside_the_appimage_gets_the_environment_of_the_system() {
        let given = [
            ("APPIMAGE", "/home/me/Applications/ALP/ALP.AppImage"),
            ("APPDIR", "/tmp/.mount_ALPx"),
            ("LD_LIBRARY_PATH", "/tmp/.mount_ALPx/usr/lib/:"),
            ("PYTHONHOME", "/tmp/.mount_ALPx/usr/"),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTHONPATH", "/tmp/.mount_ALPx/usr/share/pyshared/:"),
            (
                "PATH",
                "/tmp/.mount_ALPx/usr/bin/:/tmp/.mount_ALPx/bin/:/home/me/.local/bin:/usr/bin",
            ),
            (
                "GDK_PIXBUF_MODULE_FILE",
                "/tmp/.mount_ALPx/usr/lib/loaders.cache",
            ),
            ("HOME", "/home/me"),
            ("ALP_NUM_CTX", "8192"),
        ];
        let vars = given.map(|(name, value)| (name.to_string(), value.to_string()));
        let changed: std::collections::BTreeMap<_, _> =
            super::environment_outside_appimage("/tmp/.mount_ALPx", vars.into_iter())
                .into_iter()
                .collect();
        let kept: Vec<_> = changed
            .iter()
            .filter_map(|(name, value)| Some((name.as_str(), value.as_deref()?)))
            .collect();
        assert_eq!(kept, [("PATH", "/home/me/.local/bin:/usr/bin")]);
        assert_eq!(changed.len(), given.len() - 2, "HOME and ALP_NUM_CTX stay");
        assert_eq!(changed["PYTHONHOME"], None);
    }

    #[test]
    fn prepare_subprocess_for_appimage_no_appimage_is_safe() {
        let _guard = APPIMAGE_ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        let prev = std::env::var_os("APPIMAGE");
        // SAFETY: APPIMAGE_ENV_LOCK serialises every test that touches
        // this env var, so the mutation is single-threaded for the
        // duration of the lock. The 2024-edition env mutation rules
        // require the `unsafe` block but the guard makes it sound.
        unsafe {
            std::env::remove_var("APPIMAGE");
        }
        let mut cmd = tokio::process::Command::new(HARMLESS_BIN);
        super::prepare_subprocess_for_appimage(&mut cmd);
        if let Some(v) = prev {
            unsafe {
                std::env::set_var("APPIMAGE", v);
            }
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn prepare_subprocess_for_appimage_with_appimage_set_is_safe() {
        let _guard = APPIMAGE_ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        let prev = std::env::var_os("APPIMAGE");
        unsafe {
            std::env::set_var("APPIMAGE", "/tmp/test.AppImage");
        }
        let mut cmd = tokio::process::Command::new(HARMLESS_BIN);
        super::prepare_subprocess_for_appimage(&mut cmd);
        unsafe {
            if let Some(v) = prev {
                std::env::set_var("APPIMAGE", v);
            } else {
                std::env::remove_var("APPIMAGE");
            }
        }
    }
}

/// What only Windows can prove. The release workflow runs this module in its Windows x64
/// build job (`cargo test windows_tests`).
#[cfg(all(test, windows))]
mod windows_tests {
    #[tokio::test]
    async fn stopping_a_backend_child_stops_what_it_started() {
        // PowerShell stands for `uv run`, the ping it starts for the Python server.
        fn process_alive(pid: &str) -> bool {
            let output = std::process::Command::new("tasklist")
                .args(["/NH", "/FO", "CSV", "/FI", &format!("PID eq {pid}")])
                .output()
                .expect("tasklist runs");
            String::from_utf8_lossy(&output.stdout).contains(&format!("\"{pid}\""))
        }
        let pid_file =
            std::env::temp_dir().join(format!("alp-backend-tree-{}.pid", std::process::id()));
        let _ = std::fs::remove_file(&pid_file);
        let script = format!(
            "$p = Start-Process ping -ArgumentList '-n', '120', '127.0.0.1' -PassThru \
             -WindowStyle Hidden; Set-Content -LiteralPath '{}' -Value $p.Id; $p.WaitForExit()",
            pid_file.display()
        );
        let mut cmd = tokio::process::Command::new("powershell");
        cmd.args(["-NoProfile", "-NonInteractive", "-Command", &script]);
        let child = super::spawn_backend_child(&mut cmd).expect("PowerShell starts");
        let mut grandchild = String::new();
        for _ in 0..300 {
            if let Ok(text) = std::fs::read_to_string(&pid_file)
                && text.ends_with('\n')
            {
                grandchild = text.trim().to_owned();
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(100)).await;
        }
        assert!(
            !grandchild.is_empty(),
            "the child did not start its grandchild"
        );
        assert!(process_alive(&grandchild));

        super::ChildHandle { child }.kill().await;

        for _ in 0..50 {
            if !process_alive(&grandchild) {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(100)).await;
        }
        assert!(
            !process_alive(&grandchild),
            "process {grandchild} started by the backend child outlived it"
        );
        let _ = std::fs::remove_file(&pid_file);
    }
}

// ---------------------------------------------------------------------------
// IPC boundary regression tests
// ---------------------------------------------------------------------------

/// The webview is untrusted: script injected into a rendered answer runs with
/// whatever the `main` capability and the CSP allow. These tests pin the
/// hardened desktop configuration so a later edit cannot quietly widen it.
#[cfg(test)]
mod ipc_boundary_tests {
    use serde_json::Value;

    const TAURI_CONF: &str = include_str!("../tauri.conf.json");
    const DEFAULT_CAPABILITY: &str = include_str!("../capabilities/default.json");

    fn json(text: &str) -> Value {
        serde_json::from_str(text).expect("checked-in config must be valid JSON")
    }

    fn csp_directive(name: &str) -> Vec<String> {
        let conf = json(TAURI_CONF);
        let csp = conf["app"]["security"]["csp"]
            .as_str()
            .expect("app.security.csp must be a string");
        csp.split(';')
            .map(str::trim)
            .find_map(|directive| {
                let mut parts = directive.split_whitespace();
                (parts.next() == Some(name)).then(|| parts.map(str::to_owned).collect())
            })
            .unwrap_or_else(|| panic!("CSP has no {name} directive"))
    }

    fn permission_ids() -> Vec<String> {
        json(DEFAULT_CAPABILITY)["permissions"]
            .as_array()
            .expect("permissions must be an array")
            .iter()
            .map(|entry| match entry {
                Value::String(id) => id.clone(),
                other => other["identifier"]
                    .as_str()
                    .expect("scoped permission needs an identifier")
                    .to_owned(),
            })
            .collect()
    }

    #[test]
    fn default_capability_is_bound_to_main_window_only() {
        assert_eq!(
            json(DEFAULT_CAPABILITY)["windows"],
            serde_json::json!(["main"])
        );
    }

    #[test]
    fn webview_cannot_spawn_or_drive_processes() {
        // The Ollama sidecar and `alp serve` are started from Rust with
        // tokio::process, which no capability governs. The webview only
        // needs the shell plugin to open external links.
        let shell: Vec<String> = permission_ids()
            .into_iter()
            .filter(|id| id.starts_with("shell:"))
            .collect();
        assert_eq!(shell, ["shell:allow-open"]);
    }

    #[test]
    fn webview_cannot_capture_keys_add_login_items_or_quit() {
        // A global shortcut fires while any app is frontmost, so a script with
        // `global-shortcut:allow-register` could read keystrokes system-wide.
        // The overlay's Cmd+Shift+Space is registered from Rust, autostart is
        // never offered in the UI, and the UI only relaunches the app to apply a
        // changed inference source or cloud key.
        let ids = permission_ids();
        for prefix in ["global-shortcut:", "autostart:"] {
            let granted: Vec<&String> = ids.iter().filter(|id| id.starts_with(prefix)).collect();
            assert!(granted.is_empty(), "{prefix} permissions: {granted:?}");
        }
        let process: Vec<&String> = ids.iter().filter(|id| id.starts_with("process:")).collect();
        assert_eq!(process, ["process:allow-restart"]);
    }

    #[test]
    fn webview_cannot_write_files_itself() {
        // An export is saved through the `save_text_file` command, where the
        // person picks the place in the Save dialog. The webview gets no file
        // system permission and no Save dialog of its own.
        let ids = permission_ids();
        let fs: Vec<&String> = ids.iter().filter(|id| id.starts_with("fs:")).collect();
        assert!(fs.is_empty(), "fs: permissions: {fs:?}");
        let dialog: Vec<&String> = ids.iter().filter(|id| id.starts_with("dialog:")).collect();
        assert_eq!(dialog, ["dialog:allow-open"]);
    }

    #[test]
    fn shell_open_accepts_only_https_urls() {
        // tauri-plugin-shell anchors this pattern as ^...$.
        assert_eq!(json(TAURI_CONF)["plugins"]["shell"]["open"], "https://\\S+");
    }

    #[test]
    fn csp_blocks_inline_and_remote_scripts() {
        assert_eq!(csp_directive("script-src"), ["'self'"]);
        assert_eq!(csp_directive("object-src"), ["'none'"]);
        assert_eq!(csp_directive("base-uri"), ["'self'"]);
    }

    #[test]
    fn csp_connect_src_is_loopback_only() {
        for source in csp_directive("connect-src") {
            let allowed = matches!(source.as_str(), "'self'" | "ipc:" | "http://ipc.localhost")
                || [
                    "http://localhost:",
                    "http://127.0.0.1:",
                    "ws://localhost:",
                    "ws://127.0.0.1:",
                ]
                .iter()
                .any(|prefix| source.starts_with(prefix));
            assert!(allowed, "unexpected connect-src source {source:?}");
        }
    }

    #[test]
    fn no_unhandled_url_scheme_is_registered() {
        // Without tauri-plugin-deep-link nothing would handle alp:// URLs,
        // yet the bundler would still register the scheme with the OS.
        assert!(json(TAURI_CONF)["plugins"].get("deep-link").is_none());
    }

    const BUILD_SCRIPT: &str = include_str!("../build.rs");
    const LIB_SOURCE: &str = include_str!("lib.rs");

    /// `APP_COMMANDS` in build.rs: the commands Tauri generates permissions for.
    fn manifest_commands() -> Vec<String> {
        let start = BUILD_SCRIPT
            .find("const APP_COMMANDS: &[&str] = &[")
            .expect("build.rs declares APP_COMMANDS");
        let list = &BUILD_SCRIPT[start..];
        let list = &list[..list.find("];").expect("APP_COMMANDS is closed")];
        list.split('"')
            .skip(1)
            .step_by(2)
            .map(str::to_owned)
            .collect()
    }

    /// The commands registered in `invoke_handler`.
    fn handler_commands() -> Vec<String> {
        let marker = concat!(".invoke_handler(tauri::", "generate_handler![");
        let start = LIB_SOURCE.find(marker).expect("run() registers commands") + marker.len();
        let list = &LIB_SOURCE[start..];
        let list = &list[..list.find(']').expect("generate_handler! is closed")];
        list.split(',')
            .map(str::trim)
            .filter(|entry| !entry.is_empty())
            .map(|entry| entry.rsplit("::").next().unwrap_or(entry).to_owned())
            .collect()
    }

    fn sorted(mut names: Vec<String>) -> Vec<String> {
        names.sort();
        names
    }

    #[test]
    fn every_app_command_needs_a_capability_grant() {
        // With an app ACL manifest, Tauri refuses an app command that no
        // capability grants. A command missing from build.rs could not be
        // granted, and one missing from the capability would fail in the UI.
        let handler = sorted(handler_commands());
        assert!(handler.contains(&"operator_bootstrap".to_owned()));
        assert_eq!(
            sorted(manifest_commands()),
            handler,
            "list every invoke_handler command in APP_COMMANDS in build.rs"
        );

        let granted: Vec<String> = permission_ids()
            .into_iter()
            .filter_map(|id| id.strip_prefix("allow-").map(|cmd| cmd.replace('-', "_")))
            .collect();
        assert_eq!(
            sorted(granted),
            handler,
            "grant each command the main window calls as allow-<command> in \
             capabilities/default.json"
        );
        assert!(
            !permission_ids().iter().any(|id| id.starts_with("deny-")),
            "the default capability should grant, not deny, app commands"
        );
    }

    #[test]
    fn only_the_main_window_may_fetch_the_operator_credential() {
        let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("capabilities");
        let mut granting = Vec::new();
        for entry in std::fs::read_dir(&dir).expect("capabilities/ is readable") {
            let path = entry.expect("capability entry").path();
            if path.extension().and_then(|ext| ext.to_str()) != Some("json") {
                continue;
            }
            let capability = json(&std::fs::read_to_string(&path).expect("capability file"));
            let grants = capability["permissions"]
                .as_array()
                .expect("permissions must be an array")
                .iter()
                .any(|entry| {
                    entry.as_str() == Some("allow-operator-bootstrap")
                        || entry["identifier"].as_str() == Some("allow-operator-bootstrap")
                });
            if grants {
                let name = path.display().to_string();
                assert_eq!(capability["windows"], serde_json::json!(["main"]), "{name}");
                for widening in ["webviews", "remote"] {
                    assert!(capability.get(widening).is_none(), "{name} sets {widening}");
                }
                granting.push(name);
            }
        }
        assert_eq!(granting.len(), 1, "granted by {granting:?}");
    }
}

#[cfg(test)]
mod operator_bootstrap_tests {
    use super::{
        BackendManager, ChildHandle, OPERATOR_CREDENTIAL_BYTES, OperatorBootstrap,
        OperatorCredential, hex_lower, may_receive_operator_credential,
    };

    fn credential(value: &str) -> OperatorCredential {
        OperatorCredential(value.to_owned())
    }

    #[test]
    fn credentials_are_64_lowercase_hex_characters() {
        let generated = OperatorCredential::generate().unwrap();
        let value = generated.expose();
        assert_eq!(value.len(), OPERATOR_CREDENTIAL_BYTES * 2);
        // `alp serve` turns sessions off below 24 characters; the brief asks
        // for at least 43 (32 bytes of URL-safe base64).
        assert!(value.len() >= 43);
        // The message names no characters: a failing run must not print it.
        assert!(
            value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')),
            "the credential is not lowercase hex"
        );
    }

    #[test]
    fn every_credential_is_new() {
        let first = OperatorCredential::generate().unwrap();
        let second = OperatorCredential::generate().unwrap();
        assert_ne!(first.expose(), second.expose());
    }

    #[test]
    fn hex_encoding_keeps_every_bit() {
        assert_eq!(hex_lower(&[]), "");
        assert_eq!(hex_lower(&[0x00, 0x0f, 0xa5, 0xff]), "000fa5ff");
    }

    #[test]
    fn debug_output_never_shows_the_credential() {
        let secret = credential("0123456789abcdef0123456789abcdef");
        assert!(!format!("{secret:?}").contains("0123456789abcdef"));
        let mut state = OperatorBootstrap::default();
        state.set(secret);
        assert!(!format!("{state:?}").contains("0123456789abcdef"));
    }

    #[test]
    fn state_sets_replaces_and_clears_the_credential() {
        let mut state = OperatorBootstrap::default();
        assert_eq!(state.current(), None);

        state.set(credential("first"));
        assert_eq!(state.current(), Some("first"));

        state.set(credential("second"));
        assert_eq!(state.current(), Some("second"));

        state.clear();
        assert_eq!(state.current(), None);
        state.clear();
        assert_eq!(state.current(), None);
    }

    #[test]
    fn only_the_main_webview_receives_the_credential() {
        assert!(may_receive_operator_credential("main"));
        for label in ["", "overlay", "Main", "main ", "main-2", "settings"] {
            assert!(!may_receive_operator_credential(label), "{label:?}");
        }
    }

    #[tokio::test]
    async fn without_an_owned_server_there_is_no_credential() {
        let mut manager = BackendManager::default();
        manager.alp_operator.set(credential("orphan"));
        assert_eq!(manager.running_alp_operator_credential(), None);
        assert_eq!(manager.alp_operator.current(), None);
    }

    #[tokio::test]
    async fn stopping_the_backend_clears_the_credential() {
        let mut manager = BackendManager::default();
        manager.alp_operator.set(credential("stale"));
        manager.stop_all().await;
        assert_eq!(manager.alp_operator.current(), None);
    }

    #[cfg(unix)]
    fn sleeping_child() -> ChildHandle {
        let mut cmd = tokio::process::Command::new("/bin/sleep");
        cmd.arg("30")
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        ChildHandle {
            child: super::spawn_backend_child(&mut cmd).unwrap(),
        }
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn the_credential_follows_the_owned_server() {
        let mut manager = BackendManager::default();

        manager.register_alp(sleeping_child(), credential("first"));
        assert_eq!(
            manager.running_alp_operator_credential().as_deref(),
            Some("first")
        );

        // A restart registers a new child with a new credential.
        manager.register_alp(sleeping_child(), credential("second"));
        assert_eq!(
            manager.running_alp_operator_credential().as_deref(),
            Some("second")
        );

        // Once the child is gone, nothing is handed out and nothing is kept.
        if let Some(handle) = manager.alp.as_mut() {
            handle.child.kill().await.unwrap();
        }
        assert_eq!(manager.running_alp_operator_credential(), None);
        assert_eq!(manager.alp_operator.current(), None);

        manager.register_alp(sleeping_child(), credential("third"));
        manager.stop_all().await;
        assert!(manager.alp.is_none());
        assert_eq!(manager.running_alp_operator_credential(), None);
    }
}

/// The listener on the ALP port must prove it is our child before boot reports
/// it ready, before the main window gets the operator credential, and before
/// the app sends it cloud keys.
#[cfg(all(test, unix))]
mod owned_server_flow_tests {
    use super::{
        ALP_HOST, ALPStartResult, BackendManager, ChildHandle, KeyReload, OperatorCredential,
        PortHolder, SetupStatus, SharedBackend, SharedStatus, alp_serve_argv,
        fail_unverified_server, owned_operator_credential, probe_alp_port,
        reload_cloud_keys_for_owned_backend_at, start_ollama, stop_server, track_boot,
        wait_for_alp_health,
    };
    use crate::owned_server::tests::{SeenRequest, TokenDir, fake_server, honest_proof};
    use crate::owned_server::{OPERATOR_HEADER, OWNERSHIP_PROOF_PATH};
    use std::sync::Arc;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::time::Duration;

    const CREDENTIAL: &str = "5eed5eed5eed5eed5eed5eed5eed5eed5eed5eed5eed5eed5eed5eed5eed5eed";
    const SESSION: &str = "alp_op_session";
    const CLOUD_KEY: &str = "sk-must-not-leak";

    fn sleeping_child() -> ChildHandle {
        let mut cmd = tokio::process::Command::new("/bin/sleep");
        cmd.arg("30")
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        ChildHandle {
            child: super::spawn_backend_child(&mut cmd).unwrap(),
        }
    }

    fn backend_with_child() -> SharedBackend {
        let mut manager = BackendManager::default();
        manager.register_alp(sleeping_child(), OperatorCredential(CREDENTIAL.into()));
        Arc::new(tokio::sync::Mutex::new(manager))
    }

    fn status(server_ready: bool) -> SharedStatus {
        Arc::new(tokio::sync::Mutex::new(SetupStatus {
            server_ready,
            ..Default::default()
        }))
    }

    fn token_of(request: &SeenRequest) -> String {
        serde_json::from_str::<serde_json::Value>(&request.body)
            .ok()
            .and_then(|body| body["token"].as_str().map(str::to_owned))
            .unwrap_or_default()
    }

    /// Answers like the `alp serve` we started.
    fn our_server(request: &SeenRequest) -> (u16, String) {
        match (request.method.as_str(), request.path.as_str()) {
            ("GET", "/health") => (200, r#"{"status":"ok"}"#.into()),
            ("GET", OWNERSHIP_PROOF_PATH) => honest_proof(CREDENTIAL, request),
            ("POST", "/v1/operator/session") if token_of(request) == CREDENTIAL => (
                200,
                format!(r#"{{"session":"{SESSION}","header":"{OPERATOR_HEADER}"}}"#),
            ),
            ("POST", "/v1/cloud/reload") if request.header(OPERATOR_HEADER) == Some(SESSION) => {
                (200, r#"{"status":"ok"}"#.into())
            }
            ("POST", _) => (401, r#"{"detail":"no"}"#.into()),
            _ => (404, "{}".into()),
        }
    }

    /// A program that took the port first: it answers everything with 200 and
    /// cannot compute the proof.
    fn squatter(request: &SeenRequest) -> (u16, String) {
        match request.path.as_str() {
            OWNERSHIP_PROOF_PATH => (200, format!(r#"{{"proof":"{}"}}"#, "ab".repeat(32))),
            _ => (200, r#"{"status":"ok","session":"x"}"#.into()),
        }
    }

    fn leaked(seen: &[SeenRequest]) -> bool {
        seen.iter().any(|request| {
            let text = format!("{request:?}");
            text.contains(CREDENTIAL) || text.contains(CLOUD_KEY)
        })
    }

    fn keys() -> Vec<(String, String)> {
        vec![("OPENAI_API_KEY".into(), CLOUD_KEY.into())]
    }

    #[tokio::test]
    async fn our_child_is_reported_ready() {
        let (base, _) = fake_server(our_server).await;
        let backend = backend_with_child();
        let result = wait_for_alp_health(&base, Duration::from_secs(5), &backend).await;
        assert_eq!(result, ALPStartResult::Ready);
    }

    #[tokio::test]
    async fn a_squatter_on_the_port_is_never_reported_ready() {
        let (base, seen) = fake_server(squatter).await;
        let backend = backend_with_child();
        let result = wait_for_alp_health(&base, Duration::from_secs(5), &backend).await;
        assert_eq!(result, ALPStartResult::NotOurServer);
        assert!(!leaked(&seen.lock().unwrap()));
    }

    #[tokio::test]
    async fn a_503_counts_only_from_our_child() {
        let (base, _) = fake_server(|request| match request.path.as_str() {
            "/health" => (503, "engine not ready".into()),
            _ => our_server(request),
        })
        .await;
        let backend = backend_with_child();
        let result = wait_for_alp_health(&base, Duration::from_secs(5), &backend).await;
        assert_eq!(
            result,
            ALPStartResult::ServiceUnavailable("engine not ready".into())
        );

        let (base, _) = fake_server(|_| (503, "spoofed message".into())).await;
        let result = wait_for_alp_health(&base, Duration::from_secs(5), &backend).await;
        assert_eq!(result, ALPStartResult::NotOurServer);
    }

    /// What the app finds on the port when it has started no server itself.
    async fn holder_at_launch(base: &str, token_file: &std::path::Path) -> PortHolder {
        probe_alp_port(&SharedBackend::default(), base, token_file)
            .await
            .unwrap()
    }

    #[tokio::test]
    async fn an_alp_serve_from_a_terminal_is_attached_by_its_token_file() {
        let dir = TokenDir::new();
        let token_file = dir.write(&format!("{CREDENTIAL}\n"));
        let (base, seen) = fake_server(our_server).await;
        assert_eq!(
            holder_at_launch(&base, &token_file).await,
            PortHolder::OurServer
        );
        assert!(!leaked(&seen.lock().unwrap()));
    }

    #[tokio::test]
    async fn a_healthy_stranger_is_not_attached() {
        let dir = TokenDir::new();
        let (base, seen) = fake_server(squatter).await;
        for token_file in [dir.token_file(), dir.write(CREDENTIAL)] {
            assert_eq!(
                holder_at_launch(&base, &token_file).await,
                PortHolder::Unverified
            );
        }
        // It saw two kinds of requests, both without a credential.
        let seen = seen.lock().unwrap();
        assert!(!leaked(&seen));
        for request in seen.iter() {
            assert!(
                ["/health", OWNERSHIP_PROOF_PATH].contains(&request.path.as_str()),
                "{request:?}"
            );
            assert_eq!(request.header("authorization"), None);
        }
    }

    #[tokio::test]
    async fn a_server_of_an_earlier_launch_is_not_attached() {
        // It holds the credential that launch gave it. This one has neither
        // that credential nor a token file with it; a file from another
        // `alp serve` doesn't help.
        let dir = TokenDir::new();
        let (base, _) = fake_server(our_server).await;
        let stale = "another-server-wrote-this-token-long-ago";
        for token_file in [dir.token_file(), dir.write(stale)] {
            assert_eq!(
                holder_at_launch(&base, &token_file).await,
                PortHolder::Unverified
            );
        }
    }

    #[tokio::test]
    async fn a_server_in_a_container_is_not_attached() {
        // It listens on every address, so it answers no challenge.
        let (base, _) = fake_server(|request| match request.path.as_str() {
            "/health" => (200, r#"{"status":"ok"}"#.into()),
            _ => (404, r#"{"detail":"No ownership proof here."}"#.into()),
        })
        .await;
        let dir = TokenDir::new();
        assert_eq!(
            holder_at_launch(&base, &dir.write(CREDENTIAL)).await,
            PortHolder::Unverified
        );
    }

    #[tokio::test]
    async fn our_running_child_is_attached_without_a_token_file() {
        let dir = TokenDir::new();
        let (base, _) = fake_server(our_server).await;
        let holder = probe_alp_port(&backend_with_child(), &base, &dir.token_file()).await;
        assert_eq!(holder.unwrap(), PortHolder::OurServer);
    }

    #[tokio::test]
    async fn other_answers_on_the_port_keep_their_own_messages() {
        let dir = TokenDir::new();
        let no_file = dir.token_file();
        let (base, _) = fake_server(|_| (503, "{}".into())).await;
        assert_eq!(
            holder_at_launch(&base, &no_file).await,
            PortHolder::EngineNotReady
        );
        for status in [302, 401, 404, 500] {
            let (base, _) = fake_server(move |_| (status, "/elsewhere".into())).await;
            let expected = PortHolder::Other(reqwest::StatusCode::from_u16(status).unwrap());
            assert_eq!(holder_at_launch(&base, &no_file).await, expected);
        }

        // Healthy once, then gone: the app starts its own server.
        let asked = AtomicUsize::new(0);
        let (base, _) = fake_server(move |_| match asked.fetch_add(1, Ordering::SeqCst) {
            0 => (200, "{}".into()),
            _ => (503, "{}".into()),
        })
        .await;
        assert_eq!(holder_at_launch(&base, &no_file).await, PortHolder::Nobody);

        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        drop(listener);
        assert_eq!(holder_at_launch(&base, &no_file).await, PortHolder::Nobody);
    }

    #[test]
    fn an_unverified_server_is_reported_with_a_code_and_what_to_do() {
        let mut status = SetupStatus::default();
        fail_unverified_server(&mut status);
        assert_eq!(status.error_code.as_deref(), Some("server_unverified"));
        assert_eq!(status.error_value.as_deref(), Some("8000"));
        let message = status.error.unwrap();
        for part in [
            "cannot verify is using port 8000",
            "Stop that server, then try again.",
            "not to one in a container or on the network",
        ] {
            assert!(message.contains(part), "{message}");
        }
    }

    #[test]
    fn no_message_suggests_changing_the_fixed_port() {
        // Split, so that this test does not find itself.
        for advice in [
            concat!("change the ", "port"),
            concat!("change the ALP ", "port"),
        ] {
            let source = include_str!("lib.rs");
            let one_line = source
                .split_whitespace()
                .filter(|word| *word != "\\")
                .collect::<Vec<_>>()
                .join(" ");
            assert!(!one_line.contains(advice), "{advice}");
        }
    }

    #[tokio::test]
    async fn a_stopped_server_is_no_longer_accepted() {
        let backend = backend_with_child();
        let status = status(true);
        stop_server(&backend, &status).await;
        assert!(!status.lock().await.server_ready);
        assert!(backend.lock().await.alp.is_none());
    }

    /// A boot that ends with a ready server; `server` is the child it started.
    async fn boot_to_ready(
        backend: &SharedBackend,
        status: &SharedStatus,
        server: Option<ChildHandle>,
    ) {
        let (task_backend, task_status) = (backend.clone(), status.clone());
        let boot = async move {
            if let Some(server) = server {
                let credential = OperatorCredential(CREDENTIAL.into());
                task_backend.lock().await.register_alp(server, credential);
            }
            *task_status.lock().await = SetupStatus {
                phase: "ready".into(),
                server_ready: true,
                requires_source: false,
                ..Default::default()
            };
        };
        track_boot(backend.clone(), status.clone(), boot).await;
        for _ in 0..500 {
            if status.lock().await.server_ready {
                return;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        panic!("the boot did not finish");
    }

    /// Like `alp serve` under the app: it ends when its standard input does.
    fn child_reading_stdin() -> ChildHandle {
        let mut cmd = tokio::process::Command::new("/bin/cat");
        cmd.stdout(std::process::Stdio::null());
        super::end_with_this_app(&mut cmd);
        ChildHandle {
            child: super::spawn_backend_child(&mut cmd).unwrap(),
        }
    }

    /// Longer than the watch takes to notice anything.
    const AFTER_A_LOOK: Duration = Duration::from_millis(1500);

    #[tokio::test]
    async fn a_server_that_ends_on_its_own_is_reported() {
        let (backend, status) = (SharedBackend::default(), status(false));
        let server = child_reading_stdin();
        let pid = server.child.id().unwrap().to_string();
        boot_to_ready(&backend, &status, Some(server)).await;
        let tail = backend.lock().await.alp_stderr_tail.clone();
        tail.lock().await.extend_from_slice(b"out of memory\n");

        // The watch itself does not end it.
        tokio::time::sleep(AFTER_A_LOOK).await;
        assert!(status.lock().await.server_ready);

        let killed = std::process::Command::new("/bin/kill")
            .args(["-KILL", &pid])
            .status();
        assert!(killed.unwrap().success());
        tokio::time::sleep(AFTER_A_LOOK).await;

        let status = status.lock().await;
        assert!(!status.server_ready);
        assert_ne!(status.phase, "ready");
        assert_eq!(status.error_code.as_deref(), Some("server_stopped"));
        let message = status.error.as_deref().unwrap();
        for part in ["stopped unexpectedly", "signal: 9", "out of memory"] {
            assert!(message.contains(part), "{message}");
        }
        let mut manager = backend.lock().await;
        assert!(manager.alp.is_none());
        assert!(manager.running_alp_operator_credential().is_none());
    }

    #[tokio::test]
    async fn a_server_the_app_stops_is_not_reported() {
        let (backend, status) = (SharedBackend::default(), status(false));
        boot_to_ready(&backend, &status, Some(child_reading_stdin())).await;
        stop_server(&backend, &status).await;
        tokio::time::sleep(AFTER_A_LOOK).await;
        let status = status.lock().await;
        assert!(!status.server_ready);
        assert_eq!(status.error, None);
    }

    #[tokio::test]
    async fn an_attached_server_does_not_end_with_an_earlier_child() {
        let (backend, status) = (backend_with_child(), status(false));
        let mut manager = backend.lock().await;
        manager.alp.as_mut().unwrap().child.kill().await.unwrap();
        drop(manager);
        boot_to_ready(&backend, &status, None).await;
        tokio::time::sleep(AFTER_A_LOOK).await;
        assert!(status.lock().await.server_ready);
    }

    #[tokio::test]
    async fn a_second_boot_keeps_the_ollama_that_runs() {
        let backend = SharedBackend::default();
        let mut cmd = tokio::process::Command::new("/bin/sleep");
        cmd.arg("30");
        let mut pids = Vec::new();
        for _ in 0..2 {
            assert!(start_ollama(&backend, &mut cmd).await);
            let mut manager = backend.lock().await;
            let ollama = manager.ollama.as_mut().unwrap();
            assert!(ollama.is_running());
            pids.push(ollama.child.id());
        }
        assert_eq!(pids[0], pids[1]);

        // One that ended is replaced.
        let mut manager = backend.lock().await;
        manager.ollama.as_mut().unwrap().child.kill().await.unwrap();
        drop(manager);
        assert!(start_ollama(&backend, &mut cmd).await);
        assert!(backend.lock().await.ollama.as_mut().unwrap().is_running());
    }

    #[tokio::test]
    async fn the_credential_is_handed_out_only_for_a_proven_server() {
        let backend = backend_with_child();
        let (ours, _) = fake_server(our_server).await;
        let (theirs, seen) = fake_server(squatter).await;

        assert_eq!(
            owned_operator_credential(&backend, &status(true), &ours)
                .await
                .as_deref(),
            Some(CREDENTIAL)
        );
        assert_eq!(
            owned_operator_credential(&backend, &status(true), &theirs).await,
            None
        );
        assert_eq!(
            owned_operator_credential(&backend, &status(false), &ours).await,
            None
        );
        assert!(!leaked(&seen.lock().unwrap()));

        // No child of ours: nothing, and no request at all.
        let orphan: SharedBackend = Arc::default();
        assert_eq!(
            owned_operator_credential(&orphan, &status(true), &ours).await,
            None
        );
    }

    #[tokio::test]
    async fn cloud_keys_reach_our_child_with_one_operator_session() {
        let (base, seen) = fake_server(our_server).await;
        let backend = backend_with_child();
        let ready = status(true);

        for _ in 0..2 {
            let outcome =
                reload_cloud_keys_for_owned_backend_at(&backend, &ready, keys(), &base).await;
            assert_eq!(outcome, KeyReload::Answered(200));
        }

        let seen = seen.lock().unwrap();
        let exchanges: Vec<_> = seen
            .iter()
            .filter(|r| r.path == "/v1/operator/session")
            .collect();
        assert_eq!(exchanges.len(), 1, "one session per child");
        assert_eq!(token_of(exchanges[0]), CREDENTIAL);
        let reloads: Vec<_> = seen
            .iter()
            .filter(|r| r.path == "/v1/cloud/reload")
            .collect();
        assert_eq!(reloads.len(), 2);
        for reload in reloads {
            assert_eq!(reload.header(OPERATOR_HEADER), Some(SESSION));
            assert!(reload.body.contains(CLOUD_KEY));
        }
        // Every credential-bearing request followed a passed proof.
        let first_proof = seen
            .iter()
            .position(|r| r.path == OWNERSHIP_PROOF_PATH)
            .unwrap();
        let first_exchange = seen
            .iter()
            .position(|r| r.path == "/v1/operator/session")
            .unwrap();
        assert!(first_proof < first_exchange);
    }

    #[tokio::test]
    async fn a_squatter_never_receives_the_credential_or_keys() {
        let (base, seen) = fake_server(squatter).await;
        let backend = backend_with_child();
        let outcome =
            reload_cloud_keys_for_owned_backend_at(&backend, &status(true), keys(), &base).await;
        assert_eq!(outcome, KeyReload::NotProven);

        let seen = seen.lock().unwrap();
        assert!(seen.iter().all(|r| r.path == OWNERSHIP_PROOF_PATH));
        assert!(!leaked(&seen));
    }

    #[tokio::test]
    async fn a_forgotten_session_is_replaced_once() {
        let issued = Arc::new(AtomicUsize::new(0));
        let counter = issued.clone();
        let (base, _) = fake_server(move |request| match request.path.as_str() {
            "/v1/operator/session" => {
                let n = counter.fetch_add(1, Ordering::SeqCst) + 1;
                (200, format!(r#"{{"session":"alp_op_{n}"}}"#))
            }
            // The server forgot the first session (expired or restarted).
            "/v1/cloud/reload" if request.header(OPERATOR_HEADER) == Some("alp_op_2") => {
                (200, "{}".into())
            }
            "/v1/cloud/reload" => (401, "{}".into()),
            _ => our_server(request),
        })
        .await;
        let backend = backend_with_child();
        let outcome =
            reload_cloud_keys_for_owned_backend_at(&backend, &status(true), keys(), &base).await;
        assert_eq!(outcome, KeyReload::Answered(200));
        assert_eq!(issued.load(Ordering::SeqCst), 2);
    }

    #[tokio::test]
    async fn cloud_key_reload_never_follows_a_redirect() {
        let elsewhere = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        elsewhere.set_nonblocking(true).unwrap();
        let steal = format!("http://{}/steal", elsewhere.local_addr().unwrap());
        let (base, _) = fake_server(move |request| match request.path.as_str() {
            "/v1/cloud/reload" => (307, steal.clone()),
            _ => our_server(request),
        })
        .await;
        let backend = backend_with_child();
        let outcome =
            reload_cloud_keys_for_owned_backend_at(&backend, &status(true), keys(), &base).await;
        assert_eq!(outcome, KeyReload::Answered(307));

        let error = elsewhere.accept().unwrap_err();
        assert_eq!(error.kind(), std::io::ErrorKind::WouldBlock);
    }

    #[test]
    fn the_desktop_server_listens_on_loopback_only() {
        let argv = alp_serve_argv(&["--model".into(), "m".into()]);
        let host = argv.iter().position(|a| a == "--host").unwrap();
        assert_eq!(argv[host + 1], ALP_HOST);
        assert_eq!(ALP_HOST, "127.0.0.1");
        assert_eq!(&argv[argv.len() - 2..], ["--model", "m"]);
        // The 503 message prints everything after `serve --port <port>`.
        assert_eq!(&argv[..5], ["run", "alp", "serve", "--port", "8000"]);
    }
}

#[cfg(test)]
mod local_api_tests {
    use super::{
        MAX_HOTWORDS_CHARS, MAX_TRACE_LIMIT, MAX_TRANSCRIPTION_BYTES, NON_LOCAL_API_URL, api_base,
        check_health, endpoint_reachable, fetch_models, get_local_json, is_local_origin,
        local_api_base, probe_inference_endpoint, speech_health, transcribe_audio,
        validate_trace_limit, validate_transcription_input, wait_for_url,
    };
    use crate::owned_server::tests::fake_server;
    use std::time::Duration;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    #[test]
    fn empty_api_url_means_the_managed_backend() {
        assert_eq!(local_api_base("").as_deref(), Ok(api_base().as_str()));
        assert_eq!(local_api_base("  ").as_deref(), Ok(api_base().as_str()));
    }

    #[test]
    fn local_api_urls_are_normalized() {
        for (input, expected) in [
            ("http://127.0.0.1:8000", "http://127.0.0.1:8000"),
            ("http://localhost:9000/", "http://localhost:9000"),
            ("http://LOCALHOST:8000", "http://localhost:8000"),
            ("http://127.1:8000", "http://127.0.0.1:8000"),
            ("http://127.0.0.1:8000/alp/", "http://127.0.0.1:8000/alp"),
            ("http://127.0.0.1:8000/a/../", "http://127.0.0.1:8000"),
        ] {
            assert_eq!(local_api_base(input).as_deref(), Ok(expected), "{input}");
        }
    }

    #[test]
    fn remote_and_disguised_api_urls_are_rejected() {
        for input in [
            "https://alp.example",
            "http://alp.example:8000",
            "https://127.0.0.1:8000",
            "http://192.168.1.5:8000",
            "http://0.0.0.0:8000",
            "http://[::1]:8000",
            "http://localhost.evil.example:8000",
            "http://127.0.0.1.nip.io:8000",
            "http://127.0.0.1:8000@evil.example",
            "http://evil.example@127.0.0.1:8000",
            "http://user:pass@localhost:8000",
            "http://127.0.0.1:8000/?next=https://evil.example",
            "http://127.0.0.1:8000/#fragment",
            "ws://127.0.0.1:8000",
            "file:///etc/passwd",
            "//127.0.0.1:8000",
            "127.0.0.1:8000",
            "not a url",
        ] {
            assert_eq!(
                local_api_base(input),
                Err(NON_LOCAL_API_URL.to_owned()),
                "{input}"
            );
        }
    }

    #[test]
    fn redirect_targets_must_stay_local() {
        let local = reqwest::Url::parse("http://localhost:8000/v1/traces/?limit=50").unwrap();
        let remote = reqwest::Url::parse("http://evil.example/collect").unwrap();
        let tls = reqwest::Url::parse("https://127.0.0.1:8000/").unwrap();
        assert!(is_local_origin(&local));
        assert!(!is_local_origin(&remote));
        assert!(!is_local_origin(&tls));
    }

    #[test]
    fn trace_limit_is_bounded() {
        assert!(validate_trace_limit(0).is_err());
        assert_eq!(validate_trace_limit(1), Ok(1));
        assert_eq!(validate_trace_limit(50), Ok(50));
        assert_eq!(validate_trace_limit(MAX_TRACE_LIMIT), Ok(MAX_TRACE_LIMIT));
        assert!(validate_trace_limit(MAX_TRACE_LIMIT + 1).is_err());
        assert!(validate_trace_limit(u32::MAX).is_err());
    }

    #[test]
    fn transcription_accepts_what_the_ui_sends() {
        assert_eq!(
            validate_transcription_input(2, "recording.webm", None, None),
            Ok(())
        );
        assert_eq!(
            validate_transcription_input(2, "clip.wav", Some("ALP"), Some("en")),
            Ok(())
        );
        let longest = "é".repeat(MAX_HOTWORDS_CHARS);
        assert_eq!(
            validate_transcription_input(
                MAX_TRANSCRIPTION_BYTES,
                "a_b-1.webm",
                Some(&longest),
                Some("zh-Hans")
            ),
            Ok(())
        );
    }

    #[test]
    fn transcription_rejects_bad_input() {
        assert!(validate_transcription_input(0, "clip.wav", None, None).is_err());
        assert!(
            validate_transcription_input(MAX_TRANSCRIPTION_BYTES + 1, "clip.wav", None, None)
                .is_err()
        );
        let long_name = "a".repeat(129);
        for name in [
            "",
            "../clip.wav",
            "dir/clip.wav",
            "dir\\clip.wav",
            ".hidden",
            "rec ording.webm",
            "clip\r\n.wav",
            long_name.as_str(),
        ] {
            assert!(
                validate_transcription_input(2, name, None, None).is_err(),
                "{name:?}"
            );
        }
        let too_many = "a".repeat(MAX_HOTWORDS_CHARS + 1);
        assert!(validate_transcription_input(2, "clip.wav", Some(&too_many), None).is_err());
        for lang in ["en;rm", "en us", "abcdefghijklmnopq"] {
            assert!(
                validate_transcription_input(2, "clip.wav", None, Some(lang)).is_err(),
                "{lang:?}"
            );
        }
    }

    #[tokio::test]
    async fn transcription_never_sends_the_key_to_a_remote_host() {
        let result = transcribe_audio(
            "https://alp.example".into(),
            vec![1, 2],
            "clip.wav".into(),
            None,
            None,
            Some("local-api-key".into()),
        )
        .await;
        assert_eq!(result, Err(NON_LOCAL_API_URL.to_owned()));
    }

    /// Serve canned HTTP responses on 127.0.0.1, one per connection, and
    /// return the base URL.
    async fn serve(responses: Vec<String>) -> String {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        tokio::spawn(async move {
            for response in responses {
                let (mut socket, _) = listener.accept().await.unwrap();
                let mut request = [0u8; 4096];
                let _ = socket.read(&mut request).await;
                socket.write_all(response.as_bytes()).await.unwrap();
                let _ = socket.shutdown().await;
            }
        });
        base
    }

    fn redirect_to(location: &str) -> String {
        format!(
            "HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        )
    }

    #[tokio::test]
    async fn local_redirects_are_followed() {
        let body = r#"{"status":"ok"}"#;
        let ok = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        );
        let base = serve(vec![redirect_to("/health/"), ok]).await;
        let value = get_local_json(&base, "/health").await.unwrap();
        assert_eq!(value["status"], "ok");
    }

    #[tokio::test]
    async fn redirects_off_loopback_are_not_followed() {
        // 127.0.0.2 is outside the allowlist. Had the client followed the
        // redirect, the error would be a connection failure; stopping returns
        // the 302 itself.
        let base = serve(vec![redirect_to("http://127.0.0.2:9/steal")]).await;
        let err = get_local_json(&base, "/health").await.unwrap_err();
        assert_eq!(err, "The server answered with HTTP 302.");
    }

    #[tokio::test]
    async fn an_http_error_is_never_an_empty_result() {
        for status in [400, 401, 403, 404, 500, 503] {
            let body = r#"{"detail":"text from the server"}"#;
            let (base, _) = fake_server(move |_| (status, body.into())).await;
            let expected = Err(format!("The server answered with HTTP {status}."));
            assert_eq!(fetch_models(base.clone()).await, expected);
            // The web UI reads this as "speech is not available".
            assert_eq!(speech_health(base).await, expected);
        }
    }

    #[tokio::test]
    async fn a_server_whose_engine_is_down_is_still_reachable() {
        // The web UI shows "Can't reach the ALP server" when this command fails.
        let body = r#"{"detail":"Engine unhealthy"}"#;
        let (base, _) = fake_server(move |_| (503, body.into())).await;
        let answer = check_health(base).await.unwrap();
        assert_eq!(answer["detail"], "Engine unhealthy");

        for status in [401, 404, 500] {
            let (base, _) = fake_server(move |_| (status, "{}".into())).await;
            assert!(check_health(base).await.is_err(), "{status}");
        }
    }

    /// Runs in the child process of
    /// `requests_to_this_computer_skip_the_system_proxy`, whose environment
    /// names a proxy; changing it in this process would affect other tests.
    #[tokio::test]
    async fn system_proxy_helper() {
        let Ok(base) = std::env::var("ALP_TEST_LOOPBACK_SERVER") else {
            return;
        };
        let limit = Duration::from_secs(5);

        // reqwest's own client does use the proxy, even for loopback.
        reqwest::get(format!("{base}/plain")).await.unwrap();

        assert!(wait_for_url(&format!("{base}/wait"), limit).await);
        assert!(endpoint_reachable(&format!("{base}/boot"), limit).await);
        probe_inference_endpoint(&format!("{base}/setup"), None, Some("key")).await;
        get_local_json(&base, "/json").await.unwrap();

        // Another computer may be reachable only through the proxy.
        assert!(endpoint_reachable("http://models.example/boot", limit).await);
        probe_inference_endpoint("http://models.example/setup", None, None).await;
    }

    #[tokio::test]
    async fn requests_to_this_computer_skip_the_system_proxy() {
        let answer = |_: &_| (200, r#"{"data":[]}"#.to_owned());
        let (proxy, proxied) = fake_server(answer).await;
        let (base, direct) = fake_server(answer).await;

        let mut cmd = tokio::process::Command::new(std::env::current_exe().unwrap());
        cmd.args(["--exact", "local_api_tests::system_proxy_helper"])
            .env("ALP_TEST_LOOPBACK_SERVER", &base)
            .env("HTTP_PROXY", &proxy)
            .env("http_proxy", &proxy)
            .kill_on_drop(true);
        for name in ["NO_PROXY", "no_proxy", "REQUEST_METHOD"] {
            cmd.env_remove(name);
        }
        let output = cmd.output().await.unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stdout)
        );

        let paths = |seen: &crate::owned_server::tests::Seen| -> Vec<String> {
            seen.lock()
                .unwrap()
                .iter()
                .map(|r| r.path.clone())
                .collect()
        };
        assert_eq!(
            paths(&direct),
            ["/wait", "/boot/v1/models", "/setup/v1/models", "/json"]
        );
        assert_eq!(
            paths(&proxied),
            [
                format!("{base}/plain"),
                "http://models.example/boot/v1/models".to_owned(),
                "http://models.example/setup/v1/models".to_owned(),
            ]
        );
    }
}
