//! Test assets in `src/testing/assets/`.

use std::path::PathBuf;

use super::repo::repo_file;

/// The path of the test asset at `path`, relative to `src/testing/assets/`.
pub fn file(path: &str) -> PathBuf {
    repo_file("src/testing/assets").join(path)
}
