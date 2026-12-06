use std::fs::{File, Metadata};

/// The metadata tells a regular file apart here.
pub fn is_regular(_file: &File, meta: &Metadata) -> bool {
    meta.is_file()
}
