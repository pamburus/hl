//! Pre-release version metadata across incremental plain `cargo build` runs.

use std::{
    env, fs,
    path::{Path, PathBuf},
    process::Command,
};

use tempfile::TempDir;

use crate::support::repo::repo_file;

// ---

/// Creates a minimal Cargo package in `dir` whose `build.rs` delegates Git metadata collection to `build/git_info.rs`.
fn init_cargo_package(dir: &Path, with_workspace_crate: bool) {
    let git_info_path = repo_file("build/git_info.rs");
    let escaped_git_info_path: String = git_info_path.to_str().unwrap().escape_default().collect();

    let manifest = if with_workspace_crate {
        "[package]\n\
         name = \"probe\"\n\
         version = \"0.1.0-alpha.1\"\n\
         edition = \"2024\"\n\
         build = \"build.rs\"\n\
         \n\
         [dependencies]\n\
         helper = { path = \"crates/helper\" }\n"
    } else {
        "[package]\n\
         name = \"probe\"\n\
         version = \"0.1.0-alpha.1\"\n\
         edition = \"2024\"\n\
         build = \"build.rs\"\n"
    };
    fs::write(dir.join("Cargo.toml"), manifest).unwrap();

    let build_rs = format!(
        "#[path = \"{escaped_git_info_path}\"]\n\
         mod git_info;\n\
         \n\
         fn main() {{\n\
             let info = git_info::collect_for_prerelease();\n\
             let mut parts = Vec::new();\n\
             if let Some(commit) = info.commit {{\n\
                 parts.push(commit);\n\
             }}\n\
             if info.is_dirty {{\n\
                 parts.push(\"dirty\".to_string());\n\
             }}\n\
             let version = if parts.is_empty() {{\n\
                 env!(\"CARGO_PKG_VERSION\").to_string()\n\
             }} else {{\n\
                 format!(\"{{}}+{{}}\", env!(\"CARGO_PKG_VERSION\"), parts.join(\".\"))\n\
             }};\n\
             println!(\"cargo:rustc-env=VERSION={{version}}\");\n\
         }}\n"
    );
    fs::write(dir.join("build.rs"), build_rs).unwrap();

    fs::create_dir_all(dir.join("src")).unwrap();
    let main_rs = if with_workspace_crate {
        "fn main() {\n    let _ = helper::value();\n    println!(\"{}\", env!(\"VERSION\"));\n}\n"
    } else {
        "fn main() {\n    println!(\"{}\", env!(\"VERSION\"));\n}\n"
    };
    fs::write(dir.join("src/main.rs"), main_rs).unwrap();

    if with_workspace_crate {
        let crate_dir = dir.join("crates/helper");
        fs::create_dir_all(crate_dir.join("src")).unwrap();
        fs::write(
            crate_dir.join("Cargo.toml"),
            "[package]\nname = \"helper\"\nversion = \"0.1.0\"\nedition = \"2024\"\n",
        )
        .unwrap();
        fs::write(crate_dir.join("src/lib.rs"), "pub fn value() -> u32 {\n    1\n}\n").unwrap();
    }
}

const GIT_ENV_OVERRIDES: &[&str] = &[
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
];

/// Runs a `git` command in `dir` with inherited repo environment overrides stripped.
fn git(dir: &Path, args: &[&str]) -> String {
    let mut command = Command::new("git");
    for var in GIT_ENV_OVERRIDES {
        command.env_remove(var);
    }
    let output = command.current_dir(dir).args(args).output().unwrap();
    assert!(
        output.status.success(),
        "git {args:?} failed in {}: {}",
        dir.display(),
        String::from_utf8_lossy(&output.stderr)
    );
    String::from_utf8(output.stdout).unwrap().trim().to_string()
}

/// Initializes a Git repository in `dir`, ignores `target/` and `Cargo.lock`, and creates an initial commit.
fn init_git_repo(dir: &Path) -> String {
    git(dir, &["init"]);
    fs::write(dir.join(".gitignore"), "/target\n/Cargo.lock\n").unwrap();
    git(dir, &["add", "."]);
    git(
        dir,
        &[
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-m",
            "init",
        ],
    );
    git(dir, &["rev-parse", "--short", "HEAD"])
}

/// Runs a plain `cargo build` (without `HL_BUILD_SRC_STATE`) and returns the built binary's printed version.
fn plain_cargo_build_version(dir: &Path, target_dir: &Path) -> String {
    let mut build = Command::new("cargo");
    for var in [
        "HL_BUILD_SRC_STATE",
        "RUSTFLAGS",
        "CARGO_ENCODED_RUSTFLAGS",
        "CARGO_TARGET_DIR",
        "CARGO_BUILD_TARGET",
        "LLVM_PROFILE_FILE",
    ]
    .into_iter()
    .chain(GIT_ENV_OVERRIDES.iter().copied())
    {
        build.env_remove(var);
    }
    let status = build
        .current_dir(dir)
        .env("CARGO_TARGET_DIR", target_dir)
        .args(["build", "--quiet"])
        .status()
        .unwrap();
    assert!(status.success(), "cargo build failed with {status}");

    let bin = target_dir
        .join("debug")
        .join(format!("probe{}", env::consts::EXE_SUFFIX));
    let output = Command::new(&bin).output().unwrap();
    assert!(
        output.status.success(),
        "{} failed with {}",
        bin.display(),
        output.status
    );
    String::from_utf8(output.stdout).unwrap().trim().to_string()
}

/// Appends a harmless comment line to `file` so its modification time and Git status change.
fn dirty_rust_file(file: &Path) {
    let mut content = fs::read_to_string(file).unwrap();
    content.push_str("\n// dirty\n");
    fs::write(file, content).unwrap();
}

/// Commits all tracked changes in `dir` and returns the new short `HEAD` hash.
fn commit_all(dir: &Path, message: &str) -> String {
    git(dir, &["add", "-A"]);
    git(
        dir,
        &[
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-m",
            message,
        ],
    );
    git(dir, &["rev-parse", "--short", "HEAD"])
}

// ---

#[test]
fn test_plain_cargo_build_updates_dirty_marker_on_src_edit_and_commit() {
    let repo = TempDir::new().unwrap();
    let target_dir = repo.path().join("target");
    init_cargo_package(repo.path(), false);
    let sha1 = init_git_repo(repo.path());

    assert_eq!(
        plain_cargo_build_version(repo.path(), &target_dir),
        format!("0.1.0-alpha.1+{sha1}")
    );

    // Editing a source file must add `.dirty` on the next plain `cargo build`.
    dirty_rust_file(&repo.path().join("src/main.rs"));
    assert_eq!(
        plain_cargo_build_version(repo.path(), &target_dir),
        format!("0.1.0-alpha.1+{sha1}.dirty")
    );

    // Reverting the file must drop `.dirty`.
    git(repo.path(), &["checkout", "--", "src/main.rs"]);
    assert_eq!(
        plain_cargo_build_version(repo.path(), &target_dir),
        format!("0.1.0-alpha.1+{sha1}")
    );

    // Editing again and committing must update the commit hash and drop `.dirty`.
    dirty_rust_file(&repo.path().join("src/main.rs"));
    assert_eq!(
        plain_cargo_build_version(repo.path(), &target_dir),
        format!("0.1.0-alpha.1+{sha1}.dirty")
    );
    let sha2 = commit_all(repo.path(), "second");
    assert_ne!(sha1, sha2);
    assert_eq!(
        plain_cargo_build_version(repo.path(), &target_dir),
        format!("0.1.0-alpha.1+{sha2}")
    );
}

#[test]
fn test_plain_cargo_build_updates_dirty_marker_on_workspace_crate_edit() {
    let repo = TempDir::new().unwrap();
    let target_dir = repo.path().join("target");
    init_cargo_package(repo.path(), true);
    let sha = init_git_repo(repo.path());

    assert_eq!(
        plain_cargo_build_version(repo.path(), &target_dir),
        format!("0.1.0-alpha.1+{sha}")
    );

    dirty_rust_file(&repo.path().join("crates/helper/src/lib.rs"));
    assert_eq!(
        plain_cargo_build_version(repo.path(), &target_dir),
        format!("0.1.0-alpha.1+{sha}.dirty")
    );
}

#[test]
fn test_plain_cargo_build_updates_version_in_git_worktree() {
    let main_repo = TempDir::new().unwrap();
    init_cargo_package(main_repo.path(), false);
    let sha1 = init_git_repo(main_repo.path());

    let wt_parent = TempDir::new().unwrap();
    let wt_dir: PathBuf = wt_parent.path().join("wt");
    git(
        main_repo.path(),
        &["worktree", "add", "-b", "wt-branch", wt_dir.to_str().unwrap()],
    );
    let target_dir = wt_dir.join("target");

    assert_eq!(
        plain_cargo_build_version(&wt_dir, &target_dir),
        format!("0.1.0-alpha.1+{sha1}")
    );

    dirty_rust_file(&wt_dir.join("src/main.rs"));
    assert_eq!(
        plain_cargo_build_version(&wt_dir, &target_dir),
        format!("0.1.0-alpha.1+{sha1}.dirty")
    );

    let sha2 = commit_all(&wt_dir, "worktree commit");
    assert_ne!(sha1, sha2);
    assert_eq!(
        plain_cargo_build_version(&wt_dir, &target_dir),
        format!("0.1.0-alpha.1+{sha2}")
    );
}
