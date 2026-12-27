use rstest::rstest;

use super::*;

/// A place in memory, where another program saves a new file before the first exchanges.
struct Place<'a> {
    file: Taken,
    held: Taken,
    saves: std::iter::Enumerate<std::slice::Iter<'a, &'static str>>,
}

impl Exchange for Place<'_> {
    fn exchange(&mut self) -> io::Result<Taken> {
        if let Some((index, content)) = self.saves.next() {
            self.file = file(10 + index as u64, content);
        }
        std::mem::swap(&mut self.file, &mut self.held);
        Ok(self.held.clone())
    }
}

fn file(id: u64, content: &str) -> Taken {
    Taken {
        id,
        content: content.into(),
    }
}

fn check(saves: &[&'static str], outcome: Outcome, content: &str) {
    let new = file(2, "new");
    let mut place = Place {
        file: file(1, "old"),
        held: new.clone(),
        saves: saves.iter().enumerate(),
    };
    assert_eq!(settle(&mut place, b"old", new).unwrap(), outcome);
    assert_eq!(place.file.content, content.as_bytes());
}

#[test]
fn test_no_save() {
    check(&[], Outcome::Replaced, "new");
}

#[test]
fn test_save_before_exchange_is_restored() {
    check(&["edit"], Outcome::Changed, "edit");
}

#[test]
fn test_same_update_before_exchange() {
    check(&["new"], Outcome::AlreadyNew, "new");
}

#[test]
fn test_save_before_restoring_wins() {
    check(&["first", "second"], Outcome::Changed, "second");
}

#[test]
fn test_save_of_new_content_before_restoring_wins() {
    check(&["first", "new"], Outcome::Changed, "new");
}

#[test]
fn test_save_before_each_exchange() {
    check(&["first", "second", "third", "fourth"], Outcome::Changed, "fourth");
}

#[rstest]
fn test_missing_exchange_or_lock_is_unsupported(
    #[values(
        Errno::INVAL,
        Errno::XDEV,
        Errno::NOLCK,
        Errno::NOSYS,
        Errno::NOTSUP,
        Errno::OPNOTSUPP
    )]
    error: Errno,
) {
    assert_eq!(convert(error).kind(), io::ErrorKind::Unsupported);
}

#[test]
fn test_other_errors_keep_their_kind() {
    assert_eq!(convert(Errno::ACCESS).kind(), io::ErrorKind::PermissionDenied);
}

#[test]
fn test_failure_after_exchange_is_not_unsupported() {
    let error = after_exchange(&convert(Errno::NOSYS), Path::new("kept/file.0"), Path::new("dir/file"));
    assert_eq!(error.kind(), io::ErrorKind::Other);
    assert!(
        error
            .to_string()
            .ends_with("kept/file.0 has content that was at dir/file")
    );
}
