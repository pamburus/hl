// std imports
use std::path::Path;
use std::process::Command;

/// Git metadata collected for pre-release version strings.
pub struct GitInfo {
    /// Short commit hash of `HEAD`, if available.
    pub commit: Option<String>,
    /// Whether the working tree has uncommitted changes.
    pub is_dirty: bool,
}

/// Emits Cargo rerun directives for pre-release Git metadata and returns the current Git state.
pub fn collect_for_prerelease() -> GitInfo {
    println!("cargo:rerun-if-env-changed=HL_BUILD_SRC_STATE");
    emit_rerun_paths();

    let commit = git_stdout(["rev-parse", "--short", "HEAD"]);
    let is_dirty = git_stdout(["status", "--porcelain"]).is_some_and(|status| !status.is_empty());

    GitInfo { commit, is_dirty }
}

fn emit_rerun_paths() {
    for path in ["Cargo.toml", "src", "crates"] {
        emit_if_exists(path);
    }

    for git_path in ["HEAD", "index", "packed-refs"] {
        if let Some(resolved) = git_stdout(["rev-parse", "--git-path", git_path]) {
            emit_if_exists(&resolved);
        }
    }

    if let Some(sym_ref) = git_stdout(["symbolic-ref", "-q", "HEAD"])
        && let Some(resolved) = git_stdout(["rev-parse", "--git-path", &sym_ref])
    {
        if Path::new(&resolved).exists() {
            println!("cargo:rerun-if-changed={resolved}");
        } else if let Some(heads_dir) = git_stdout(["rev-parse", "--git-path", "refs/heads"]) {
            // Packed or unborn branch refs do not exist as loose files yet, so watch the directory where Git writes them.
            emit_if_exists(&heads_dir);
        }
    }
}

fn emit_if_exists(path: &str) {
    if Path::new(path).exists() {
        println!("cargo:rerun-if-changed={path}");
    }
}

fn git_stdout<const N: usize>(args: [&str; N]) -> Option<String> {
    Command::new("git")
        .arg("--no-optional-locks")
        .args(args)
        .output()
        .ok()
        .filter(|output| output.status.success())
        .and_then(|output| String::from_utf8(output.stdout).ok())
        .map(|stdout| stdout.trim().to_string())
}
