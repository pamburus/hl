use rstest::rstest;

use super::*;

// FR-040 of spec 010.
#[rstest]
#[case::sigkill(libc::SIGKILL, true)]
#[case::sigsegv(libc::SIGSEGV, true)]
#[case::sigpipe(libc::SIGPIPE, false)]
#[case::success(0, false)]
#[case::exit_code_3(3 << 8, false)]
#[case::exit_code_137(137 << 8, false)]
fn is_killed_only_by_unexpected_signal(#[case] wait_status: i32, #[case] expected: bool) {
    assert_eq!(is_killed(ExitStatus::from_raw(wait_status)), expected);
}
