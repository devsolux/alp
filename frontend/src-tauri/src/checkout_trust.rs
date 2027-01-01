//! Which ALP checkout the app may run `uv sync` and `alp serve` from.
//!
//! The app looks for the checkout beside its executable, in the executable's
//! parent directories and in common folders under the home directory. `uv
//! sync` and `import alp_rust` run code from the checkout it picks, with the
//! user's cloud keys in the environment, so a directory found that way counts
//! only when:
//!
//! - its `pyproject.toml` declares the ALP project;
//! - on Unix, the user running the app owns the directory and that file, and
//!   no other user can write to either (see [`unix::writable_only_by`]);
//! - and, for the walk up from the executable, no directory that other users
//!   can write to (world-writable or sticky, such as `/tmp` above an AppImage
//!   mount) lies on the way. The walk stops there.
//!
//! `ALP_ROOT` is the user's explicit choice and is not checked here.

use std::path::{Path, PathBuf};

/// Parent directories the walk from the executable may climb.
const MAX_PARENT_LEVELS: usize = 7;

/// A larger `pyproject.toml` is not ALP's.
const MAX_PYPROJECT_BYTES: u64 = 1024 * 1024;

/// Why a directory is not a checkout the app will use.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Refusal {
    /// No `pyproject.toml` file.
    NoProject,
    /// The `pyproject.toml` does not declare the ALP project.
    NotAlp,
    /// Another user owns the directory or its `pyproject.toml`.
    #[cfg(unix)]
    NotOwned,
    /// Another user can write to the directory or its `pyproject.toml`.
    #[cfg(unix)]
    WritableByOthers,
    /// The directory or file could not be read.
    Unreadable,
}

impl Refusal {
    /// A sentence for the setup error, naming no path.
    pub(crate) fn reason(self) -> &'static str {
        match self {
            Self::NoProject => "it has no pyproject.toml",
            Self::NotAlp => "its pyproject.toml does not declare the ALP project",
            #[cfg(unix)]
            Self::NotOwned => "it belongs to another user",
            #[cfg(unix)]
            Self::WritableByOthers => "other users can change it",
            Self::Unreadable => "it could not be read",
        }
    }
}

/// Check that `dir` is an ALP checkout only the current user can change.
pub(crate) fn check_checkout(dir: &Path) -> Result<(), Refusal> {
    let pyproject = dir.join("pyproject.toml");
    let file = std::fs::metadata(&pyproject).map_err(|_| Refusal::NoProject)?;
    if !file.is_file() {
        return Err(Refusal::NoProject);
    }
    #[cfg(unix)]
    {
        let user = unix::current_user().ok_or(Refusal::Unreadable)?;
        let folder = std::fs::metadata(dir).map_err(|_| Refusal::Unreadable)?;
        unix::check_metadata(&folder, user)?;
        unix::check_metadata(&file, user)?;
    }
    if file.len() > MAX_PYPROJECT_BYTES {
        return Err(Refusal::NotAlp);
    }
    let text = std::fs::read_to_string(&pyproject).map_err(|_| Refusal::Unreadable)?;
    if declares_alp(&text) {
        Ok(())
    } else {
        Err(Refusal::NotAlp)
    }
}

fn declares_alp(pyproject: &str) -> bool {
    let Ok(doc) = pyproject.parse::<toml_edit::DocumentMut>() else {
        return false;
    };
    doc.get("project")
        .and_then(|project| project.get("name"))
        .and_then(|name| name.as_str())
        // PEP 503 normalisation of "ALP" is "alp"; it has no separators.
        .is_some_and(|name| name.eq_ignore_ascii_case("alp"))
}

/// The checkout that belongs to the executable at `exe`, if any.
pub(crate) fn checkout_near_executable(exe: &Path) -> Option<PathBuf> {
    let exe_dir = exe.parent()?;

    // An installed app keeps its checkout beside the executable; the Windows
    // installer clones it into `src/` next to the executable.
    for candidate in [exe_dir.to_path_buf(), exe_dir.join("src")] {
        if check_checkout(&candidate).is_ok() {
            return Some(candidate);
        }
    }

    // Development builds and app bundles may sit inside the checkout. Stop at
    // the first directory other users can write to: above an AppImage mount
    // that is `/tmp`, where anyone can create `pyproject.toml`.
    let mut dir = exe_dir.parent();
    for _ in 0..MAX_PARENT_LEVELS {
        let current = dir?;
        if is_shared_directory(current) {
            return None;
        }
        if check_checkout(current).is_ok() {
            return Some(current.to_path_buf());
        }
        dir = current.parent();
    }
    None
}

/// A directory other users may create files in: world-writable or sticky.
fn is_shared_directory(dir: &Path) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        // Unreadable metadata: treat it as shared and stop.
        std::fs::metadata(dir).map_or(true, |meta| unix::is_shared_mode(meta.permissions().mode()))
    }
    #[cfg(not(unix))]
    {
        let _ = dir;
        false
    }
}

/// Whether the current user owns the file `meta` describes and no other user can read or
/// change it.
#[cfg(unix)]
pub(crate) fn is_private_file(meta: &std::fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    unix::current_user().is_some_and(|user| unix::private_to(meta.uid(), meta.mode(), user))
}

#[cfg(unix)]
mod unix {
    use super::Refusal;
    use std::os::unix::fs::MetadataExt;

    /// Group write access is accepted only for the user's own group, and only
    /// on Linux: distributions there give each user a private group and a
    /// umask of 002, so fresh clones are group-writable. On macOS every user
    /// shares the `staff` group.
    const PRIVATE_GROUPS: bool = cfg!(target_os = "linux");

    #[derive(Clone, Copy, Debug)]
    pub(super) struct User {
        pub(super) uid: u32,
        pub(super) gid: u32,
    }

    /// The user and group this process runs as. `std` has no getter and the
    /// crate has no libc binding: on Linux `/proc/self` belongs to the
    /// process's effective user and group; elsewhere the owner of the home
    /// directory stands in, and without a home directory nothing is trusted.
    pub(super) fn current_user() -> Option<User> {
        let probe = if cfg!(target_os = "linux") {
            std::path::PathBuf::from("/proc/self")
        } else {
            let home = crate::home_dir();
            if home.is_empty() {
                return None;
            }
            std::path::PathBuf::from(home)
        };
        let meta = std::fs::metadata(probe).ok()?;
        Some(User {
            uid: meta.uid(),
            gid: meta.gid(),
        })
    }

    pub(super) fn check_metadata(meta: &std::fs::Metadata, user: User) -> Result<(), Refusal> {
        writable_only_by(meta.uid(), meta.gid(), meta.mode(), user, PRIVATE_GROUPS)
    }

    /// Whether a file with this owner, group and mode can be changed by
    /// `user` alone.
    pub(super) fn writable_only_by(
        uid: u32,
        gid: u32,
        mode: u32,
        user: User,
        private_groups: bool,
    ) -> Result<(), Refusal> {
        if uid != user.uid {
            return Err(Refusal::NotOwned);
        }
        if mode & 0o002 != 0 {
            return Err(Refusal::WritableByOthers);
        }
        if mode & 0o020 != 0 && !(private_groups && gid == user.gid) {
            return Err(Refusal::WritableByOthers);
        }
        Ok(())
    }

    /// Whether a file with this owner and mode is open to `user` alone.
    pub(super) fn private_to(uid: u32, mode: u32, user: User) -> bool {
        uid == user.uid && mode & 0o077 == 0
    }

    /// World-writable, or sticky like `/tmp`.
    pub(super) fn is_shared_mode(mode: u32) -> bool {
        mode & 0o002 != 0 || mode & 0o1000 != 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ALP_PYPROJECT: &str = "[project]\nname = \"ALP\"\n";

    fn unique_test_root(label: &str) -> PathBuf {
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        std::env::temp_dir().join(format!("alp-{label}-{}-{nonce}", std::process::id()))
    }

    /// Create `dir` (mode 0755 on Unix) with an ALP `pyproject.toml` (0644).
    fn make_checkout(dir: &Path, pyproject: &str) {
        std::fs::create_dir_all(dir).unwrap();
        std::fs::write(dir.join("pyproject.toml"), pyproject).unwrap();
        set_mode(dir, 0o755);
        set_mode(&dir.join("pyproject.toml"), 0o644);
    }

    #[cfg(unix)]
    fn set_mode(path: &Path, mode: u32) {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(mode)).unwrap();
    }

    #[cfg(not(unix))]
    fn set_mode(_: &Path, _: u32) {}

    #[test]
    fn only_the_alp_project_counts() {
        assert!(declares_alp(ALP_PYPROJECT));
        assert!(declares_alp("[project]\nname = \"alp\"\nversion = \"1\"\n"));
        for other in [
            "",
            "[project]\n",
            "[project]\nname = \"alp-plugin\"\n",
            "[project]\nname = \"evil\"\n",
            "[tool.alp]\nname = \"ALP\"\n",
            "name = \"ALP\"\n",
            "[project]\nname = 1\n",
            "not toml [",
        ] {
            assert!(!declares_alp(other), "{other:?}");
        }
    }

    #[test]
    fn installed_desktop_finds_checkout_beside_executable() {
        let root = unique_test_root("installed-desktop-root");
        let install_dir = root.join("localappdata").join("ALP");
        let bundled_checkout = install_dir.join("src");
        let unrelated_clone = root.join("home").join("ALP");
        make_checkout(&bundled_checkout, ALP_PYPROJECT);
        make_checkout(&unrelated_clone, ALP_PYPROJECT);

        let exe = install_dir.join("alp-desktop.exe");
        assert_eq!(checkout_near_executable(&exe), Some(bundled_checkout));

        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn development_executable_still_finds_ancestor_checkout() {
        let root = unique_test_root("development-desktop-root");
        let exe_dir = root.join("frontend").join("src-tauri").join("target");
        std::fs::create_dir_all(&exe_dir).unwrap();
        make_checkout(&root, ALP_PYPROJECT);

        let exe = exe_dir.join("alp-desktop");
        assert_eq!(checkout_near_executable(&exe), Some(root.clone()));

        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn another_projects_pyproject_is_skipped() {
        let root = unique_test_root("other-project-root");
        let nested = root.join("tools").join("thing");
        let exe_dir = nested.join("target");
        std::fs::create_dir_all(&exe_dir).unwrap();
        make_checkout(&root, ALP_PYPROJECT);
        make_checkout(&nested, "[project]\nname = \"thing\"\n");

        assert_eq!(check_checkout(&nested), Err(Refusal::NotAlp));
        let exe = exe_dir.join("alp-desktop");
        assert_eq!(checkout_near_executable(&exe), Some(root.clone()));

        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn the_walk_stops_at_a_sticky_directory_like_tmp() {
        // An AppImage runs from /tmp/.mount_XXXX/usr/bin; anyone can create
        // /tmp/pyproject.toml.
        let root = unique_test_root("appimage-root");
        let tmp = root.join("tmp");
        let exe_dir = tmp.join(".mount_abc").join("usr").join("bin");
        std::fs::create_dir_all(&exe_dir).unwrap();
        make_checkout(&tmp, ALP_PYPROJECT);
        set_mode(&tmp, 0o1755);
        // Above the sticky directory, even a real checkout is out of reach.
        make_checkout(&root, ALP_PYPROJECT);

        let exe = exe_dir.join("alp-desktop");
        assert_eq!(checkout_near_executable(&exe), None);

        set_mode(&tmp, 0o755);
        assert_eq!(checkout_near_executable(&exe), Some(tmp.clone()));

        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn the_walk_stops_at_a_world_writable_directory() {
        let root = unique_test_root("world-writable-root");
        let shared = root.join("shared");
        let exe_dir = shared.join("app").join("bin");
        std::fs::create_dir_all(&exe_dir).unwrap();
        make_checkout(&root, ALP_PYPROJECT);
        set_mode(&shared, 0o777);

        let exe = exe_dir.join("alp-desktop");
        assert_eq!(checkout_near_executable(&exe), None);

        set_mode(&shared, 0o755);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_checkout_others_can_change_is_refused() {
        let root = unique_test_root("writable-checkout");
        make_checkout(&root, ALP_PYPROJECT);
        assert_eq!(check_checkout(&root), Ok(()));

        set_mode(&root, 0o757);
        assert_eq!(check_checkout(&root), Err(Refusal::WritableByOthers));
        set_mode(&root, 0o755);

        set_mode(&root.join("pyproject.toml"), 0o646);
        assert_eq!(check_checkout(&root), Err(Refusal::WritableByOthers));
        set_mode(&root.join("pyproject.toml"), 0o644);

        // The beside-the-executable candidates get the same check.
        set_mode(&root, 0o777);
        assert_eq!(checkout_near_executable(&root.join("alp-desktop")), None);
        set_mode(&root, 0o755);

        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn ownership_and_mode_rules() {
        use unix::{User, is_shared_mode, writable_only_by};
        let me = User { uid: 501, gid: 20 };

        assert_eq!(writable_only_by(501, 20, 0o40755, me, false), Ok(()));
        assert_eq!(writable_only_by(501, 99, 0o100644, me, false), Ok(()));
        // Another owner, whatever the mode.
        assert_eq!(
            writable_only_by(502, 20, 0o40700, me, true),
            Err(Refusal::NotOwned)
        );
        assert_eq!(
            writable_only_by(0, 0, 0o40755, me, true),
            Err(Refusal::NotOwned)
        );
        // World-writable never.
        assert_eq!(
            writable_only_by(501, 20, 0o40757, me, true),
            Err(Refusal::WritableByOthers)
        );
        // Group-writable: only the user's own group, and only where each user
        // has a private group.
        assert_eq!(writable_only_by(501, 20, 0o40775, me, true), Ok(()));
        assert_eq!(
            writable_only_by(501, 21, 0o40775, me, true),
            Err(Refusal::WritableByOthers)
        );
        assert_eq!(
            writable_only_by(501, 20, 0o40775, me, false),
            Err(Refusal::WritableByOthers)
        );

        assert!(is_shared_mode(0o41777));
        assert!(is_shared_mode(0o41755));
        assert!(is_shared_mode(0o40777));
        assert!(!is_shared_mode(0o40755));
        assert!(!is_shared_mode(0o40775));
    }

    #[cfg(unix)]
    #[test]
    fn a_private_file_is_open_to_its_owner_alone() {
        use unix::{User, private_to};
        let me = User { uid: 501, gid: 20 };
        assert!(private_to(501, 0o100600, me));
        assert!(private_to(501, 0o100400, me));
        for mode in [0o100640, 0o100620, 0o100604, 0o100602, 0o100610, 0o100601] {
            assert!(!private_to(501, mode, me), "{mode:o}");
        }
        // Another owner, root included, whatever the mode.
        assert!(!private_to(502, 0o100600, me));
        assert!(!private_to(0, 0o100600, me));
    }

    #[cfg(unix)]
    #[test]
    fn the_current_user_owns_what_this_process_creates() {
        use std::os::unix::fs::MetadataExt;
        let user = unix::current_user().unwrap();
        let root = unique_test_root("current-user");
        std::fs::create_dir_all(&root).unwrap();
        assert_eq!(std::fs::metadata(&root).unwrap().uid(), user.uid);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn refusals_explain_themselves_without_a_path() {
        let mut refusals = vec![Refusal::NoProject, Refusal::NotAlp, Refusal::Unreadable];
        #[cfg(unix)]
        refusals.extend([Refusal::NotOwned, Refusal::WritableByOthers]);
        for refusal in refusals {
            assert!(!refusal.reason().contains('/'));
        }
    }
}
