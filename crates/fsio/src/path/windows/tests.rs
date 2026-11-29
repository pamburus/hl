use rstest::rstest;

use super::*;

#[rstest]
#[case::device(r"\\.\pipe\a", true)]
#[case::verbatim(r"\\?\pipe\a", true)]
#[case::unc(r"\\localhost\pipe\a", true)]
#[case::verbatim_unc(r"\\?\UNC\localhost\pipe\a", true)]
#[case::upper_case(r"\\.\PIPE\a", true)]
#[case::device_volume(r"\\.\C:\a.log", false)]
#[case::verbatim_disk(r"\\?\C:\a.log", false)]
#[case::verbatim_volume(r"\\?\Volume{00000000-0000-0000-0000-000000000000}\a.log", false)]
#[case::unc_share(r"\\localhost\logs\a.log", false)]
#[case::disk(r"C:\pipe\a", false)]
#[case::relative(r"pipe\a", false)]
#[case::device_nul(r"\\.\NUL", false)]
fn test_is_pipe_path(#[case] path: &str, #[case] expected: bool) {
    assert_eq!(is_pipe_path(Path::new(path)), expected);
}
