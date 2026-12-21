// std imports
use std::process::ExitStatus;

// ---

/// Windows has no signals, and a terminated process ends with an ordinary exit code.
pub fn is_killed(_: ExitStatus) -> bool {
    false
}
