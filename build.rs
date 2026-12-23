// std imports
use std::collections::HashMap;
use std::env;
use std::fs::{self, File};
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};
use std::time::{Duration, Instant};

// third-party imports
use anyhow::{Context, Result, anyhow};
use const_str::join;
use semver::Version;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use ureq::{Proxy, ProxyProtocol, tls};

const DEFAULTS_DIR: &str = "etc/defaults";
const THEME_DIR: &str = join!(&[DEFAULTS_DIR, "themes"], "/");
const SCHEMA_DIR: &str = "schema";
const JSON_SCHEMA_DIR: &str = join!(&[SCHEMA_DIR, "json"], "/");
const THEME_SCHEMA_PATH: &str = join!(&[JSON_SCHEMA_DIR, "theme.schema.v1.json"], "/");
const CAPNP_DIR: &str = SCHEMA_DIR;
const SRC_DIR: &str = "src";
const INDEX_GOLDEN_FILE: &str = "src/testing/assets/index/golden.txt";
const BUILD_CAPNP_DIR: &str = ".build/capnp";
const MAX_FETCH_ATTEMPTS: u32 = 3;
const BASE_FETCH_TIMEOUT: Duration = Duration::from_secs(2);

fn main() -> ExitCode {
    if let Err(e) = run() {
        eprintln!("{:?}", e);
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}

fn run() -> Result<()> {
    build_capnp()?;
    set_git_build_info()?;
    let theme_version = set_theme_version()?;
    set_index_version()?;

    println!("cargo:rerun-if-env-changed=HL_REFRESH_DEFAULTS");
    if env::var("HL_REFRESH_DEFAULTS").as_deref() == Ok("1") {
        update_schema_directives()?;
        update_theme_versions(&theme_version)?;
    }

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
    println!("cargo:rerun-if-env-changed=HL_REGENERATE_CAPNP");
    let regenerate = env::var_os("HL_REGENERATE_CAPNP").is_some();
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

fn update_schema_directives() -> Result<()> {
    println!("cargo:rerun-if-env-changed=HL_PENDING_SCHEMA_BASE");
    println!("cargo:rerun-if-changed={DEFAULTS_DIR}");
    println!("cargo:rerun-if-changed={JSON_SCHEMA_DIR}");
    let pending_schema_base = env::var("HL_PENDING_SCHEMA_BASE").ok();

    // Build middleware chain: cache wraps retry wraps fetch
    let fetch_hash = with_cache(with_retry(fetch_and_hash_url, MAX_FETCH_ATTEMPTS));

    // Process all TOML files in etc/defaults recursively
    update_toml_schema_urls_in_dir(Path::new(DEFAULTS_DIR), pending_schema_base.as_deref(), &fetch_hash)?;
    Ok(())
}

fn update_toml_schema_urls_in_dir(
    dir: &Path,
    pending_schema_base: Option<&str>,
    fetch_hash: &impl Fn(&str) -> Result<Hash>,
) -> Result<()> {
    for entry in fs::read_dir(dir).map_err(|e| anyhow!("Failed to read directory {}: {}", dir.display(), e))? {
        let entry = entry.map_err(|e| anyhow!("Failed to read directory entry: {}", e))?;
        let path = entry.path();

        if path.is_dir() {
            update_toml_schema_urls_in_dir(&path, pending_schema_base, fetch_hash)?;
        } else if path.extension().and_then(|s| s.to_str()) == Some("toml") {
            update_toml_schema_url(&path, pending_schema_base, fetch_hash)?;
        }
    }
    Ok(())
}

fn update_toml_schema_url(
    toml_path: &Path,
    pending_schema_base: Option<&str>,
    fetch_hash: &impl Fn(&str) -> Result<Hash>,
) -> Result<()> {
    const SCHEMA_PREFIX: &str = "#:schema ";

    let content = fs::read_to_string(toml_path)
        .map_err(|e| anyhow!("Failed to read TOML file {}: {}", toml_path.display(), e))?;

    // Find the #:schema directive
    let schema_line = content.lines().find(|line| line.trim().starts_with(SCHEMA_PREFIX));

    let Some(schema_line) = schema_line else {
        return Ok(());
    };

    let schema_url = schema_line
        .trim()
        .strip_prefix(SCHEMA_PREFIX)
        .ok_or_else(|| anyhow!("Invalid schema directive in {}", toml_path.display()))?
        .trim();

    // If it's already a relative path, nothing to do
    if !schema_url.starts_with("http://") && !schema_url.starts_with("https://") {
        return Ok(());
    }

    // Extract the schema file name from the URL
    let schema_filename = schema_url
        .rsplit('/')
        .next()
        .ok_or_else(|| anyhow!("Invalid schema URL: {}", schema_url))?;

    // Find the local schema file
    let local_schema_path = find_local_schema_file(schema_filename)?;

    // Release preparation points these URLs at the tag that will publish this checkout's schemas.
    // Keep the directives for the packaged defaults without fetching the unpublished tag.
    if pending_schema_base.and_then(|base| schema_url.strip_prefix(base)) == Some(schema_filename) {
        return Ok(());
    }

    // Fetch remote hash with caching and retry
    let remote_hash = match fetch_hash(schema_url) {
        Ok(hash) => hash,
        Err(e) => {
            // Remote fetch failed after retries - log warning and skip update
            println!(
                "cargo:warning=failed to fetch schema for {}: {}, skipped update",
                toml_path.display(),
                e
            );
            return Ok(());
        }
    };

    // Compare sha256 hashes
    let local_hash = text_file_hash(&local_schema_path)?;

    // If hashes match, no need to update
    if remote_hash == local_hash {
        return Ok(());
    }

    // Hashes differ - replace with relative path
    let relative_path = calculate_relative_path(toml_path, &local_schema_path)?;
    let new_schema_line = format!("#:schema {}", relative_path);

    // Only update if different
    if schema_line.trim() == new_schema_line.trim() {
        return Ok(());
    }

    // Replace the schema directive
    rewrite_file_lines(toml_path, |line| {
        if line.trim().starts_with(SCHEMA_PREFIX) {
            new_schema_line.clone()
        } else {
            line.to_string()
        }
    })
}

fn find_local_schema_file(filename: &str) -> Result<PathBuf> {
    let schema_dir = Path::new(JSON_SCHEMA_DIR);
    let schema_path = schema_dir.join(filename);

    if schema_path.exists() {
        Ok(schema_path)
    } else {
        Err(anyhow!("Local schema file not found: {}", schema_path.display()))
    }
}

/// Middleware that adds retry logic with exponential backoff delay and timeout.
fn with_retry<F>(fetch: F, max_attempts: u32) -> impl Fn(&str) -> Result<Hash>
where
    F: Fn(&str, u32) -> Result<Hash>,
{
    move |url: &str| {
        let mut last_error = None;
        for attempt in 1..=max_attempts {
            match fetch(url, attempt) {
                Ok(hash) => return Ok(hash),
                Err(e) => {
                    if attempt < max_attempts {
                        let delay_ms = 125 * (1 << (attempt - 1));
                        println!(
                            "cargo:warning=retrying {}, attempt {}/{}, delay {}ms",
                            url, attempt, max_attempts, delay_ms
                        );
                        std::thread::sleep(Duration::from_millis(delay_ms));
                    }
                    last_error = Some(e);
                }
            }
        }
        Err(last_error.unwrap_or_else(|| anyhow!("no attempts configured for fetching {url}")))
    }
}

/// Middleware that caches results (both successful and failed) by URL.
fn with_cache<F>(fetch: F) -> impl Fn(&str) -> Result<Hash>
where
    F: Fn(&str) -> Result<Hash>,
{
    let cache = std::sync::Mutex::new(HashMap::<String, Result<Hash, String>>::new());
    move |url: &str| {
        let mut cache = cache
            .lock()
            .map_err(|_| anyhow!("schema download cache lock is poisoned"))?;
        if let Some(cached) = cache.get(url) {
            return cached.clone().map_err(|e| anyhow!("{}", e));
        }
        let result = fetch(url);
        cache.insert(url.to_string(), result.as_ref().copied().map_err(|e| e.to_string()));
        result
    }
}

fn fetch_and_hash_url(url: &str, attempt: u32) -> Result<Hash> {
    let timeout = BASE_FETCH_TIMEOUT * (1 << (attempt - 1));

    eprintln!("hl: fetching {} (timeout: {}s)", url, timeout.as_secs());

    let start = Instant::now();
    let agent = {
        let mut config = ureq::Agent::config_builder()
            .timeout_global(Some(timeout))
            .tls_config(tls_config());
        let proxy = url.starts_with("https://").then(https_proxy).flatten();
        if let Some(proxy) = proxy {
            config = config.proxy(Some(proxy));
        }
        config.build().new_agent()
    };

    let result = agent.get(url).call();
    let elapsed = start.elapsed();

    match result {
        Ok(mut response) => {
            eprintln!("hl: fetched {} in {:.2}s", url, elapsed.as_secs_f64());
            text_reader_hash(BufReader::new(response.body_mut().as_reader()))
        }
        Err(e) => {
            eprintln!("hl: failed to fetch {} in {:.2}s: {}", url, elapsed.as_secs_f64(), e);
            Err(anyhow!("{}", e))
        }
    }
}

fn https_proxy() -> Option<Proxy> {
    ["HTTPS_PROXY", "https_proxy"].into_iter().find_map(|name| {
        let proxy = Proxy::new(&env::var(name).ok()?).ok()?;
        // A manually configured SOCKS proxy panics without ureq's SOCKS feature.
        if !matches!(proxy.protocol(), ProxyProtocol::Http | ProxyProtocol::Https) {
            return None;
        }
        let mut builder = Proxy::builder(proxy.protocol()).host(proxy.host()).port(proxy.port());
        if let Some(username) = proxy.username() {
            builder = builder.username(username);
        }
        if let Some(password) = proxy.password() {
            builder = builder.password(password);
        }
        // Attach bypass rules to the proxy so ureq also checks redirected requests.
        if let Ok(bypass) = env::var("NO_PROXY").or_else(|_| env::var("no_proxy")) {
            for entry in bypass.split(',').map(str::trim) {
                builder = builder.no_proxy(entry);
            }
        }
        builder.build().ok()
    })
}

// On Windows ARM64, use native-tls to avoid ring/clang requirement
#[cfg(all(target_os = "windows", target_arch = "aarch64"))]
fn tls_config() -> tls::TlsConfig {
    tls::TlsConfig::builder()
        .provider(tls::TlsProvider::NativeTls)
        .root_certs(tls::RootCerts::PlatformVerifier)
        .build()
}

#[cfg(not(all(target_os = "windows", target_arch = "aarch64")))]
fn tls_config() -> tls::TlsConfig {
    tls::TlsConfig::builder().build()
}

fn text_file_hash(path: &Path) -> Result<Hash> {
    let file = File::open(path).map_err(|e| anyhow!("Failed to open {}: {}", path.display(), e))?;
    text_reader_hash(file)
}

fn text_reader_hash<R: std::io::Read>(reader: R) -> Result<Hash> {
    let mut hasher = Sha256::new();
    for line in BufReader::new(reader).lines() {
        let line = line.map_err(|e| anyhow!("Failed to read line for hashing: {}", e))?;
        hasher.update(line);
        hasher.update(b"\n");
    }
    Ok(hasher.finalize().into())
}

fn rewrite_file_lines<F>(path: &Path, transform: F) -> Result<()>
where
    F: Fn(&str) -> String,
{
    let content = fs::read_to_string(path).map_err(|e| anyhow!("Failed to read file {}: {}", path.display(), e))?;

    let new_content: String = content.lines().map(transform).collect::<Vec<_>>().join("\n");

    let new_content = if content.ends_with('\n') {
        format!("{}\n", new_content)
    } else {
        new_content
    };

    fs::write(path, new_content).map_err(|e| anyhow!("Failed to write file {}: {}", path.display(), e))?;

    Ok(())
}

fn calculate_relative_path(from: &Path, to: &Path) -> Result<String> {
    let from_dir = from
        .parent()
        .ok_or_else(|| anyhow!("Failed to get parent directory of {}", from.display()))?;

    let from_components: Vec<_> = from_dir.components().collect();
    let to_components: Vec<_> = to.components().collect();

    // Find common prefix length
    let common_len = from_components
        .iter()
        .zip(to_components.iter())
        .take_while(|(a, b)| a == b)
        .count();

    // Build relative path
    let up_levels = from_components.len() - common_len;
    let mut rel_path = String::new();

    for _ in 0..up_levels {
        rel_path.push_str("../");
    }

    for component in &to_components[common_len..] {
        if let std::path::Component::Normal(comp) = component {
            if !rel_path.is_empty() && !rel_path.ends_with('/') {
                rel_path.push('/');
            }
            rel_path.push_str(comp.to_str().ok_or_else(|| anyhow!("Invalid path component"))?);
        }
    }

    Ok(rel_path)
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

fn update_theme_versions(schema_version: &str) -> Result<()> {
    const VERSION_PREFIX: &str = "version = \"";

    let themes_dir = Path::new(THEME_DIR);
    let expected_version_line = format!("version = \"{}\"", schema_version);

    for entry in fs::read_dir(themes_dir)
        .map_err(|e| anyhow!("Failed to read themes directory {}: {}", themes_dir.display(), e))?
    {
        let entry = entry.map_err(|e| anyhow!("Failed to read directory entry: {}", e))?;
        let path = entry.path();

        if path.extension().and_then(|s| s.to_str()) != Some("toml") {
            continue;
        }

        let content =
            fs::read_to_string(&path).map_err(|e| anyhow!("Failed to read theme file {}: {}", path.display(), e))?;

        // Check if version needs updating
        let version_needs_update = content
            .lines()
            .any(|line| line.starts_with(VERSION_PREFIX) && line != expected_version_line);

        // Only update files if version differs
        if !version_needs_update {
            continue;
        }

        // Update version line
        rewrite_file_lines(&path, |line| {
            if line.starts_with(VERSION_PREFIX) {
                expected_version_line.clone()
            } else {
                line.to_string()
            }
        })?;
    }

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
