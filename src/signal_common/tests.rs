use super::*;

const SIGINT: i32 = 2;
const SIGTERM: i32 = 15;

const TIMEOUT: Duration = Duration::from_secs(1);
const SHORT: Duration = Duration::from_millis(100);
const LONG: Duration = Duration::from_secs(2);

#[test]
fn exit_code_follows_shell_convention() {
    assert_eq!(exit_code(SIGINT, SignalExitStatus::Conventional), 130);
    assert_eq!(exit_code(SIGTERM, SignalExitStatus::Conventional), 143);
}

#[test]
fn exit_code_wraps_as_exit_status() {
    assert_eq!(exit_code(200, SignalExitStatus::Conventional), 72);
}

#[test]
fn exit_code_is_zero_on_success() {
    assert_eq!(exit_code(SIGINT, SignalExitStatus::Success), 0);
    assert_eq!(exit_code(SIGTERM, SignalExitStatus::Success), 0);
}

#[test]
fn interrupt_counter_exits_on_first_hit_without_ignore() {
    let start = Instant::now();
    let mut counter = InterruptCounter::new(0, TIMEOUT, start);
    assert!(counter.hit(start + SHORT));
}

#[test]
fn interrupt_counter_exits_after_ignore_count_rapid_hits() {
    let start = Instant::now();
    let mut counter = InterruptCounter::new(3, TIMEOUT, start);
    assert!(!counter.hit(start + SHORT));
    assert!(!counter.hit(start + SHORT * 2));
    assert!(!counter.hit(start + SHORT * 3));
    assert!(counter.hit(start + SHORT * 4));
}

#[test]
fn interrupt_counter_ignores_first_hit_with_ignore_count_one() {
    let start = Instant::now();
    let mut counter = InterruptCounter::new(1, TIMEOUT, start);
    assert!(!counter.hit(start + SHORT));
    assert!(counter.hit(start + SHORT * 2));
}

#[test]
fn interrupt_counter_resets_after_timeout() {
    let start = Instant::now();
    let mut counter = InterruptCounter::new(2, TIMEOUT, start);
    assert!(!counter.hit(start + SHORT));
    assert!(!counter.hit(start + SHORT + LONG));
    assert!(!counter.hit(start + SHORT * 2 + LONG));
    assert!(counter.hit(start + SHORT * 3 + LONG));
}

#[test]
fn interrupt_counter_exits_on_next_hit_after_max_count_is_lowered() {
    let start = Instant::now();
    let mut counter = InterruptCounter::new(3, TIMEOUT, start);
    assert!(!counter.hit(start + SHORT));
    assert!(!counter.hit(start + SHORT * 2));
    counter.set_max_count(1);
    assert!(counter.hit(start + SHORT * 3));
}

#[test]
fn interrupt_counter_ignores_more_hits_after_max_count_is_raised() {
    let start = Instant::now();
    let mut counter = InterruptCounter::new(0, TIMEOUT, start);
    counter.set_max_count(2);
    assert!(!counter.hit(start + SHORT));
    assert!(!counter.hit(start + SHORT * 2));
    assert!(counter.hit(start + SHORT * 3));
}

#[test]
fn interrupt_counter_keeps_ignored_hits_when_max_count_changes() {
    let start = Instant::now();
    let mut counter = InterruptCounter::new(3, TIMEOUT, start);
    assert!(!counter.hit(start + SHORT));
    assert!(!counter.hit(start + SHORT * 2));
    counter.set_max_count(1);
    counter.set_max_count(2);
    assert!(counter.hit(start + SHORT * 3));
}
