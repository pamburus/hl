use super::*;

#[test]
fn test_shorter_content_is_padded() {
    assert_eq!(padded(b"new\n", 8), b"new\n\n\n\n\n");
}

#[test]
fn test_longer_content_stays() {
    assert_eq!(padded(b"longer", 3), b"longer");
}

#[test]
fn test_failure_after_copy_names_the_copy() {
    let error = io::Error::new(io::ErrorKind::StorageFull, "full");
    let error = after_copy(&error, Path::new("kept/file.0"), Path::new("dir/file"));
    assert_eq!(error.kind(), io::ErrorKind::StorageFull);
    assert_eq!(error.to_string(), "full, kept/file.0 has the content of dir/file");
}
