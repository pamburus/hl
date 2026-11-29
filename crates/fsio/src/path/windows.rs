use std::{
    fs, io,
    path::{Component, Path, PathBuf, Prefix},
};

pub fn is_pipe_path(path: &Path) -> bool {
    match path.components().next() {
        Some(Component::Prefix(prefix)) => match prefix.kind() {
            Prefix::DeviceNS(name) | Prefix::Verbatim(name) => name.eq_ignore_ascii_case("pipe"),
            Prefix::UNC(_, share) | Prefix::VerbatimUNC(_, share) => share.eq_ignore_ascii_case("pipe"),
            _ => false,
        },
        _ => false,
    }
}

pub fn canonicalize(path: &Path) -> io::Result<PathBuf> {
    if is_pipe_path(path) {
        return std::path::absolute(path);
    }
    fs::canonicalize(path)
}

// ---

#[cfg(test)]
mod tests;
