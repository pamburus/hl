use std::fs;
use std::io;
use std::path::Path;

use crate::Outcome;

pub fn read(path: &Path, _kept: &Path) -> io::Result<Vec<u8>> {
    fs::read(path)
}

pub fn replace(_path: &Path, _expected: &[u8], _new: &[u8], _kept: &Path) -> io::Result<Outcome> {
    Err(io::ErrorKind::Unsupported.into())
}
