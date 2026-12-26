// std imports
use std::collections::HashMap;
use std::env;
use std::fs::{self, File};
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

// third-party imports
use anyhow::{Context, Result, anyhow};
use const_str::join;
use fswap::Outcome;
use semver::Version;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

const DEFAULTS_DIR: &str = "etc/defaults";
const THEME_DIR: &str = join!(&[DEFAULTS_DIR, "themes"], "/");
const SCHEMA_DIR: &str = "schema";
const JSON_SCHEMA_DIR: &str = join!(&[SCHEMA_DIR, "json"], "/");
const THEME_SCHEMA_PATH: &str = join!(&[JSON_SCHEMA_DIR, "theme.schema.v1.json"], "/");
const CAPNP_DIR: &str = SCHEMA_DIR;
const SRC_DIR: &str = "src";
const INDEX_GOLDEN_FILE: &str = "src/testing/assets/index/golden.txt";
const BUILD_DIR: &str = ".build";
const REPLACED_DIR: &str = join!(&[BUILD_DIR, "replaced"], "/");
const BUILD_CAPNP_DIR: &str = join!(&[BUILD_DIR, "capnp"], "/");
const SCHEMA_ORIGIN: &str = "https://raw.githubusercontent.com/";
const REGENERATE_CAPNP_VAR: &str = "HL_REGENERATE_CAPNP";
const DEFAULTS_MODE_VAR: &str = "HL_DEFAULTS";
const RELEASED_SCHEMAS_FILE: &str = join!(&[SCHEMA_DIR, "released.toml"], "/");
/// The directories with the TOML files whose `#:schema` lines the build keeps current: the defaults, and the test themes,
/// whose lines the preparation of a release pins as well.
const SCHEMA_USER_DIRS: [&str; 3] = [
    DEFAULTS_DIR,
    "src/testing/assets/themes",
    "src/testing/assets/fixtures/themes",
];

fn main() -> ExitCode {
    if let Err(e) = run() {
        eprintln!("{:?}", e);
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}

fn run() -> Result<()> {
    build_capnp()?;
    let theme_version = set_theme_version()?;
    set_index_version()?;
    // A regeneration can run in a container as another user, which would then own the files that it replaces.
    if env::var_os(REGENERATE_CAPNP_VAR).is_none() {
        refresh_defaults(&theme_version)?;
    }
    // After the update, so that the version shows that the checkout has changed.
    set_git_build_info()?;

    Ok(())
}

/// Resolves the exact `capnpc` version in use from `Cargo.lock`.
///
/// The crate embeds its version in the code it generates but exposes no constant for it, and Cargo
/// publishes no environment variable carrying a build-dependency's version, so the lock file is the
/// only authoritative source reachable from here.
///
/// A name alone does not identify a package: a lock file may legitimately contain several versions
/// of the same crate. Resolution therefore goes through this package's own dependency edge, which
/// Cargo qualifies with a version precisely when the name is ambiguous.
///
/// Returns `None` when the version cannot be determined — the lock file is absent from packaged
/// sources, and an undetermined version must not fail the build or force a regeneration that needs
/// a Cap'n Proto compiler the builder may not have.
fn capnpc_version() -> Option<String> {
    const LOCK_FILE: &str = "Cargo.lock";
    const DEPENDENCY: &str = "capnpc";

    #[derive(Deserialize)]
    struct Lock {
        #[serde(default)]
        package: Vec<Package>,
    }

    #[derive(Deserialize)]
    struct Package {
        name: String,
        version: String,
        #[serde(default)]
        dependencies: Vec<String>,
    }

    println!("cargo:rerun-if-changed={LOCK_FILE}");

    let lock: Lock = toml::from_str(&fs::read_to_string(LOCK_FILE).ok()?).ok()?;

    let this = lock
        .package
        .iter()
        .find(|p| p.name == env!("CARGO_PKG_NAME") && p.version == env!("CARGO_PKG_VERSION"))?;

    // Cargo writes `"<name> <version>"` when several versions of the name are locked, and a bare
    // `"<name>"` when exactly one is, so an unqualified edge is itself proof of uniqueness.
    let edge = this
        .dependencies
        .iter()
        .find(|d| d.split(' ').next() == Some(DEPENDENCY))?;

    if let Some(version) = edge.strip_prefix(DEPENDENCY).map(str::trim).filter(|v| !v.is_empty()) {
        return Some(version.to_string());
    }

    let mut candidates = lock.package.iter().filter(|p| p.name == DEPENDENCY);
    let only = candidates.next()?;

    candidates.next().is_none().then(|| only.version.clone())
}

fn set_git_build_info() -> Result<()> {
    println!("cargo:rerun-if-env-changed=HL_BUILD_SRC_STATE");

    let base_version = env!("CARGO_PKG_VERSION");

    // Parse the base version
    let Ok(mut version) = Version::parse(base_version) else {
        // If version doesn't parse, just use it as-is
        println!("cargo:rustc-env=VERSION={}", base_version);
        return Ok(());
    };

    // Determine if we should add git info (only for pre-release builds)
    let final_version = if version.pre.is_empty() {
        // For stable releases, just use the base version
        base_version.into()
    } else {
        // Get commit hash
        let commit = Command::new("git")
            .args(["rev-parse", "--short", "HEAD"])
            .output()
            .ok()
            .filter(|o| o.status.success())
            .and_then(|o| String::from_utf8(o.stdout).ok())
            .map(|s| s.trim().to_string());

        // Check if working directory is dirty
        let is_dirty = Command::new("git")
            .args(["status", "--porcelain"])
            .output()
            .ok()
            .filter(|o| o.status.success())
            .and_then(|o| String::from_utf8(o.stdout).ok())
            .map(|s| !s.trim().is_empty())
            .unwrap_or(false);

        // Build the metadata string
        let mut metadata_parts = Vec::new();

        // Add existing build metadata if any
        if !version.build.is_empty() {
            metadata_parts.push(version.build.to_string());
        }

        // Add commit hash
        if let Some(commit) = commit {
            metadata_parts.push(commit);
        }

        // Add dirty flag
        if is_dirty {
            metadata_parts.push("dirty".to_string());
        }

        // Construct the final version string
        if metadata_parts.is_empty() {
            version.to_string()
        } else {
            version.build = metadata_parts.join(".").parse()?;
            version.to_string()
        }
    };

    // Set VERSION
    println!("cargo:rustc-env=VERSION={}", final_version);

    Ok(())
}

fn build_capnp() -> Result<()> {
    println!("cargo:rerun-if-env-changed={REGENERATE_CAPNP_VAR}");
    let regenerate = env::var_os(REGENERATE_CAPNP_VAR).is_some();
    let generator = capnpc_version();

    for filename in ["index.capnp"] {
        let source_file = Path::new(CAPNP_DIR).join(filename);
        let target_file = Path::new(SRC_DIR).join(filename.replace(".", "_") + ".rs");
        let source = hex::encode(text_file_hash(&source_file)?);
        let hash_file = Path::new(BUILD_CAPNP_DIR).join(format!("{}.json", filename));

        // Cargo watches only the paths a build script names, so without these a schema edit, a hand
        // edit of the generated sources, or a missing record would all go unnoticed until something
        // else happened to trigger a rerun.
        for path in [&source_file, &target_file, &hash_file] {
            println!("cargo:rerun-if-changed={}", path.display());
        }
        if !regenerate {
            let hint = || {
                format!(
                    "Run `just regenerate-capnp` and commit {} together with {}.",
                    target_file.display(),
                    hash_file.display(),
                )
            };
            if target_file.is_file() && hash_file.is_file() {
                let hashes = HashInfo {
                    source,
                    target: hex::encode(text_file_hash(&target_file).with_context(hint)?),
                    generator: generator.clone(),
                };
                let file = File::open(&hash_file)
                    .map_err(|e| anyhow!("Failed to open hash file {}: {}", hash_file.display(), e))?;
                if let Ok(stored_hashes) = json::from_reader::<_, HashInfo>(file)
                    && hashes.is_current_against(&stored_hashes)
                {
                    continue;
                }
            }
            return Err(anyhow!(
                "Cap'n Proto bindings or generation record for {} are stale or missing (expected capnpc {}). \
                 {}",
                filename,
                generator.as_deref().unwrap_or("unknown"),
                hint(),
            ));
        }

        capnpc::CompilerCommand::new()
            .src_prefix(CAPNP_DIR)
            .file(source_file)
            .output_path(SRC_DIR)
            .run()
            .map_err(|e| {
                anyhow!(
                    "Failed to regenerate {} from capnp schema {}: {}.",
                    target_file.display(),
                    filename,
                    e,
                )
            })?;

        let hashes = HashInfo {
            source,
            target: hex::encode(text_file_hash(&target_file)?),
            generator: generator.clone(),
        };

        fs::create_dir_all(BUILD_CAPNP_DIR)?;
        fs::write(&hash_file, json::to_string_pretty(&hashes)?)?;
    }
    Ok(())
}

/// Reports whether the build only checks the default TOML files instead of updating them.
fn only_check_defaults() -> Result<bool> {
    println!("cargo:rerun-if-env-changed={DEFAULTS_MODE_VAR}");
    match env::var_os(DEFAULTS_MODE_VAR) {
        None => Ok(false),
        Some(value) if value.is_empty() => Ok(false),
        Some(value) if value == "check" => Ok(true),
        Some(value) => Err(anyhow!(
            "Unexpected value {value:?} of {DEFAULTS_MODE_VAR}: set it to `check`, or unset it to update the files"
        )),
    }
}

/// Keeps the `#:schema` lines and the theme versions of the TOML files current, without using the network.
///
/// Files that are already right are not written, so a build of a release leaves the sources alone. A build of any commit
/// that passed the check also works when they are read-only.
fn refresh_defaults(theme_version: &str) -> Result<()> {
    let only_check = only_check_defaults()?;
    let schemas = ReleasedSchemas::load()?;

    let mut files = Vec::new();
    for dir in SCHEMA_USER_DIRS {
        println!("cargo:rerun-if-changed={dir}");
        collect_toml_files(Path::new(dir), &mut files)?;
    }
    files.sort();

    let mut outdated = Vec::new();
    for path in files {
        let content = fswap::read(&path, Path::new(REPLACED_DIR))
            .map_err(anyhow::Error::from)
            .and_then(|content| Ok(String::from_utf8(content)?))
            .with_context(|| format!("Failed to read TOML file {}", path.display()))?;
        let (updated, changes) = update_lines(&path, &content, &schemas, theme_version, only_check)?;
        if changes.is_empty() {
            continue;
        }
        if only_check {
            outdated.extend(changes);
            continue;
        }
        if let Err(error) = replace_file(&path, &content, &updated) {
            // Without a way to replace a file safely, it is up to the contributor. The check finds what is left to do.
            let unsupported = |error: &std::io::Error| error.kind() == std::io::ErrorKind::Unsupported;
            if error.downcast_ref().is_some_and(unsupported) {
                for change in &changes {
                    println!("cargo:warning=files cannot be updated safely on this file system, {change}");
                }
                continue;
            }
            // A commit that passed the check also builds where the sources cannot be written.
            let current = fswap::read(&path, Path::new(REPLACED_DIR));
            let untouched = current.is_ok_and(|current| current == content.as_bytes());
            if untouched
                && update_lines(&path, &content, &schemas, theme_version, true)?
                    .1
                    .is_empty()
            {
                println!(
                    "cargo:warning=could not update {}, which is still right: {error}",
                    path.display()
                );
                continue;
            }
            return Err(error.context(format!(
                "Failed to update a file for the schemas in {JSON_SCHEMA_DIR}. It is outdated:\n  {}",
                changes.join("\n  ")
            )));
        }
        println!(
            "cargo:warning=updated {} for the schemas in {JSON_SCHEMA_DIR}, the replaced file is in {REPLACED_DIR}",
            path.display()
        );
    }

    if !outdated.is_empty() {
        return Err(anyhow!(
            "Some TOML files are outdated for the schemas in {JSON_SCHEMA_DIR}:\n  {}\n\
             Run `just check` without {DEFAULTS_MODE_VAR} set, which updates them, and commit the result.",
            outdated.join("\n  "),
        ));
    }

    Ok(())
}

/// Returns the content that a TOML file has to have, and a description of each line that differs from it.
fn update_lines(
    path: &Path,
    content: &str,
    schemas: &ReleasedSchemas,
    theme_version: &str,
    only_check: bool,
) -> Result<(String, Vec<String>)> {
    let theme_version = (path.parent() == Some(Path::new(THEME_DIR))).then_some(theme_version);
    let mut updated = String::with_capacity(content.len());
    let mut changes = Vec::new();
    for (index, line) in content.split_inclusive('\n').enumerate() {
        let text = line.trim_end_matches(['\r', '\n']);
        match current_line(path, text, schemas, theme_version, only_check)? {
            Some(current) if current != text => {
                changes.push(format!("{}:{}: expected `{current}`", path.display(), index + 1));
                updated.push_str(&current);
                updated.push_str(&line[text.len()..]);
            }
            _ => updated.push_str(line),
        }
    }
    Ok((updated, changes))
}

/// Returns what a line has to be if it is a `#:schema` line for a schema of hl or a theme version, and `None` for others.
fn current_line(
    path: &Path,
    line: &str,
    schemas: &ReleasedSchemas,
    theme_version: Option<&str>,
    only_check: bool,
) -> Result<Option<String>> {
    if let Some(reference) = line.trim().strip_prefix("#:schema ") {
        let Some(name) = hl_schema_name(reference.trim()) else {
            return Ok(None);
        };
        let current = schemas.reference(name, path)?;
        // A file that a release did not contain, such as one merged while the release was running, still has the reference
        // that was right before it. The check accepts that, and the next build updates it.
        let reference = reference.trim();
        if only_check && (reference == relative_reference(name, path) || names_other_release(reference, &current)) {
            return Ok(None);
        }
        return Ok(Some(format!("#:schema {current}")));
    }
    Ok(theme_version
        .filter(|_| line.starts_with("version = \""))
        .map(|version| format!("version = \"{version}\"")))
}

/// Returns the path of a schema of the checkout from the directory of a file, which names the right schema at any time.
fn relative_reference(name: &str, from: &Path) -> String {
    let depth = from.parent().map_or(0, |dir| dir.components().count());
    format!("{}{JSON_SCHEMA_DIR}/{name}", "../".repeat(depth))
}

/// Reports whether two URLs differ only in the release whose tag they name.
fn names_other_release(reference: &str, current: &str) -> bool {
    let split = |url: &str| {
        let mut parts: Vec<_> = url
            .strip_prefix(SCHEMA_ORIGIN)?
            .split('/')
            .map(str::to_string)
            .collect();
        let tag = (parts.len() > 2).then(|| parts.remove(2))?;
        Version::parse(tag.strip_prefix('v')?).ok()?;
        Some(parts)
    };
    split(reference).is_some_and(|parts| Some(parts) == split(current))
}

/// Returns the file name of the schema that a `#:schema` line refers to, if it is one of `schema/json`.
///
/// The URL may name any repository, because a fork releases its schemas from its own.
fn hl_schema_name(reference: &str) -> Option<&str> {
    let (dir, name) = reference.rsplit_once('/')?;
    let dir = match dir.strip_prefix(SCHEMA_ORIGIN) {
        // The owner, the repository and the tag come before the directory.
        Some(rest) => rest.splitn(4, '/').nth(3)?,
        None => dir.trim_start_matches("../"),
    };
    (dir == JSON_SCHEMA_DIR).then_some(name)
}

/// The record of the schemas of the latest release, which only the preparation of a release changes.
#[derive(Deserialize)]
struct ReleasedSchemas {
    /// The URL of the directory with the schemas at the tag of the release, with a slash at the end.
    url: String,
    /// The hashes of the schemas by file name, as [`text_file_hash`] makes them.
    sha256: HashMap<String, String>,
}

impl ReleasedSchemas {
    fn load() -> Result<Self> {
        println!("cargo:rerun-if-changed={RELEASED_SCHEMAS_FILE}");
        println!("cargo:rerun-if-changed={JSON_SCHEMA_DIR}");
        let content = fs::read_to_string(RELEASED_SCHEMAS_FILE)
            .with_context(|| format!("Failed to read {RELEASED_SCHEMAS_FILE}"))?;
        toml::from_str(&content).with_context(|| format!("Failed to parse {RELEASED_SCHEMAS_FILE}"))
    }

    /// Returns how the file at `from` has to refer to a schema: by its URL while it is as released, else by its path.
    fn reference(&self, name: &str, from: &Path) -> Result<String> {
        let hash = text_file_hash(&Path::new(JSON_SCHEMA_DIR).join(name))
            .with_context(|| format!("Failed to read the schema that {} refers to", from.display()))?;
        if self.sha256.get(name) == Some(&hex::encode(hash)) {
            return Ok(format!("{}{name}", self.url));
        }
        Ok(relative_reference(name, from))
    }
}

fn collect_toml_files(dir: &Path, files: &mut Vec<PathBuf>) -> Result<()> {
    for entry in fs::read_dir(dir).with_context(|| format!("Failed to read directory {}", dir.display()))? {
        let entry = entry?;
        // Hidden files are not ours, such as the dangling symlink with which Emacs marks a file that has unsaved changes, and
        // the files that macOS keeps next to others for their attributes on some file systems.
        if entry.file_name().to_string_lossy().starts_with('.') {
            continue;
        }
        let path = entry.path();
        if path.is_dir() {
            collect_toml_files(&path, files)?;
        } else if path.extension().is_some_and(|ext| ext == "toml") {
            files.push(path);
        }
    }
    Ok(())
}

/// Replaces a file unless it was saved meanwhile, such as in an editor, and leaves it alone if another build running at the
/// same time has already written the same update.
///
/// The replaced file is kept, because an editor that has it open may still write to it.
fn replace_file(path: &Path, old: &str, new: &str) -> Result<()> {
    fs::create_dir_all(REPLACED_DIR)?;
    match fswap::replace(path, old.as_bytes(), new.as_bytes(), Path::new(REPLACED_DIR))? {
        Outcome::Replaced | Outcome::AlreadyNew => Ok(()),
        Outcome::Changed => Err(anyhow!(
            "The file changed while the build was updating it. Build again."
        )),
    }
}

/// Hashes the lines of a text file, so that the hash is the same with any line endings.
///
/// The preparation of a release computes the same hash in `scripts/record-released-schemas.py`.
fn text_file_hash(path: &Path) -> Result<Hash> {
    let file = File::open(path).map_err(|e| anyhow!("Failed to open {}: {}", path.display(), e))?;
    let mut hasher = Sha256::new();
    for line in BufReader::new(file).lines() {
        let line = line.map_err(|e| anyhow!("Failed to read line for hashing: {}", e))?;
        hasher.update(line);
        hasher.update(b"\n");
    }
    Ok(hasher.finalize().into())
}

fn set_theme_version() -> Result<String> {
    let schema_path = Path::new(THEME_SCHEMA_PATH);
    let file =
        File::open(schema_path).map_err(|e| anyhow!("Failed to open theme schema {}: {}", schema_path.display(), e))?;

    let schema: json::Value = json::from_reader(file)
        .map_err(|e| anyhow!("Failed to parse theme schema {}: {}", schema_path.display(), e))?;

    let version = schema
        .get("version")
        .and_then(|v| v.as_str())
        .ok_or_else(|| anyhow!("Missing 'version' field in theme schema"))?;

    println!("cargo:rustc-env=HL_BUILD_THEME_VERSION={}", version);
    println!("cargo:rerun-if-changed={}", schema_path.display());

    Ok(version.to_string())
}

/// Derives the version of the sort index from the golden file that shows what the index stores.
///
/// Updating the file for a change of the stored contents thereby invalidates the indexes made before the change.
fn set_index_version() -> Result<()> {
    println!("cargo:rerun-if-changed={INDEX_GOLDEN_FILE}");

    let hash = text_file_hash(Path::new(INDEX_GOLDEN_FILE))
        .context("Restore the golden file of the sort index from git, then run `just generate` to update it.")?;
    println!("cargo:rustc-env=HL_BUILD_INDEX_VERSION={}", hex::encode(&hash[..8]));

    Ok(())
}

type Hash = [u8; 32];

#[derive(Debug, Eq, PartialEq, Deserialize, Serialize)]
struct HashInfo {
    source: String,
    target: String,
    /// Version of the `capnpc` crate that produced the target file, when it could be determined.
    ///
    /// Without this, bumping `capnpc` leaves the committed generated sources untouched — the
    /// schema and its output are both unchanged, so the hashes still match — and the stale
    /// bindings only surface much later as compile errors against the new runtime.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    generator: Option<String>,
}

impl HashInfo {
    /// Reports whether `cached` state proves the target file is still up to date.
    ///
    /// An undeterminable current version degrades to comparing content hashes alone, matching the
    /// behaviour from before the version was tracked, rather than regenerating on no evidence.
    fn is_current_against(&self, cached: &Self) -> bool {
        self.source == cached.source
            && self.target == cached.target
            && (self.generator.is_none() || self.generator == cached.generator)
    }
}
