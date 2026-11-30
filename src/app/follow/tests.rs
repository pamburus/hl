use super::*;

use std::sync::Arc;

use rstest::rstest;

use crate::{
    app::{SyncIndicator, TimestampIndexLine},
    scanning::SegmentBufFactory,
};

const INTERVAL: Duration = Duration::from_millis(100);
/// Just short of the sync interval, so that nothing is due yet.
const ALMOST_INTERVAL: Duration = INTERVAL
    .checked_sub(Duration::from_millis(1))
    .expect("the sync interval is longer than 1 ms");

fn ts(sec: i64) -> Timestamp {
    Timestamp { sec, nsec: 0 }
}

/// Returns block `n` with one record per item of `lines`, timestamped by its value.
fn block(n: usize, lines: &[i64]) -> (Vec<u8>, TimestampIndex) {
    let mut buf = Vec::new();
    let mut index = TimestampIndex::new(n);
    for &sec in lines {
        let start = buf.len();
        buf.extend(format!("  {sec}").as_bytes());
        index.lines.push(TimestampIndexLine {
            location: start..buf.len(),
            ts: ts(sec),
        });
        buf.push(b'\n');
    }
    (buf, index)
}

/// Returns block `n` with plain text and no records.
fn text(n: usize, text: &str) -> (Vec<u8>, TimestampIndex) {
    (text.as_bytes().to_vec(), TimestampIndex::new(n))
}

/// Returns block `n` with a part of a log entry too large to be read at once.
fn part(n: usize, text: &str, part: PartialPlacement) -> (Vec<u8>, TimestampIndex) {
    let index = TimestampIndex {
        part: Some(part),
        ..TimestampIndex::new(n)
    };
    (text.as_bytes().to_vec(), index)
}

/// Returns an entry with no timestamp, such as text that is not a record, or a part of a split entry.
fn entry(text: &str, part: Option<PartialPlacement>) -> Entry {
    let buf = Rc::new(text.as_bytes().to_vec().into());
    Entry::new(&buf, 0..text.len(), Instant::now(), part, None)
}

/// Returns a record with timestamp `sec`.
fn timed(sec: i64, text: &str) -> Entry {
    let buf = Rc::new(text.as_bytes().to_vec().into());
    Entry::new(&buf, 0..text.len(), Instant::now(), None, Some(ts(sec)))
}

fn window(mem_limit: usize) -> MergeWindow<'static> {
    MergeWindow::new(b"\n", mem_limit, INTERVAL)
}

fn insert(window: &mut MergeWindow, (buf, index): (Vec<u8>, TimestampIndex), now: Instant) -> usize {
    window.insert(0, buf.into(), index, now)
}

/// Takes the free credits of a reader, and returns how many of them were its own and how many were shared.
fn free(credits: &InputCredits) -> (usize, usize) {
    (credits.own.try_iter().count(), credits.shared.try_iter().count())
}

fn text_of(entry: &Entry) -> String {
    String::from_utf8(entry.data().to_vec()).unwrap()
}

/// Returns what is due, as it is given out.
fn drain_due(window: &mut MergeWindow, now: Instant, all: bool) -> Vec<Due> {
    std::iter::from_fn(|| window.pop_due(now, all)).collect()
}

/// Returns what is due, with the end of a split entry shown as `|`, and a part of a split entry
/// that starts a new line, as the entry was ended before the part came, marked by `+`.
fn drain(window: &mut MergeWindow, now: Instant, all: bool) -> Vec<String> {
    drain_due(window, now, all)
        .iter()
        .map(|due| match due {
            Due::Entry(entry) => text_of(entry),
            Due::Resumed(_, entry) => format!("+{}", text_of(entry)),
            Due::SplitEnd => "|".into(),
        })
        .collect()
}

fn badges(input: Option<Vec<String>>) -> FollowBadges {
    FollowBadges {
        si: SyncIndicator {
            width: 2,
            synced: "S ".into(),
            failed: "F ".into(),
            placeholder: "  ".into(),
        },
        input,
    }
}

// ---

#[test]
fn test_merge_window_gives_out_entries_by_time() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, block(0, &[3, 1]), now);
    insert(&mut window, block(1, &[2]), now);

    assert_eq!(drain(&mut window, now, true), ["  1", "  2", "  3"]);
}

#[rstest]
#[case::received(Duration::ZERO, &[])]
#[case::almost_due(ALMOST_INTERVAL, &[])]
#[case::due(INTERVAL, &["  1"])]
fn test_merge_window_pop_due_after_sync_interval(#[case] elapsed: Duration, #[case] expected: &[&str]) {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, block(0, &[1]), now);

    assert_eq!(drain(&mut window, now + elapsed, false), expected);
}

#[test]
fn test_merge_window_pop_due_when_memory_limit_is_reached() {
    // Each entry takes 3 bytes, so two entries fill the window and one is given out early.
    let mut window = window(6);
    let now = Instant::now();
    insert(&mut window, block(0, &[1, 2]), now);

    assert_eq!(drain(&mut window, now, false), ["  1"]);
    assert_eq!(drain(&mut window, now, true), ["  2"]);
}

#[test]
fn test_merge_window_wait() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    assert_eq!(window.wait(now), Duration::MAX);

    insert(&mut window, block(0, &[1]), now);
    assert_eq!(window.wait(now + Duration::from_millis(30)), Duration::from_millis(70));
    assert_eq!(window.wait(now + INTERVAL * 2), Duration::ZERO);
}

#[test]
fn test_merge_window_sorts_text_only_after_a_record() {
    // Text with no record before it has nothing to be sorted by, so it is due right away.
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, text(0, "before\n"), now);
    insert(&mut window, block(1, &[1]), now);
    insert(&mut window, text(2, "after\n"), now);

    assert_eq!(drain(&mut window, now, false), ["before"]);
    assert_eq!(drain(&mut window, now, true), ["  1", "after"]);
}

#[rstest]
#[case::after_first_record(&[], "  1\ntrace\n", &["  1", "trace"])]
#[case::between_records(&[5], "  9\ntrace\n  2\n", &["  2", "  5", "  9", "trace"])]
#[case::out_of_order(&[5], "  3\ntrace\n", &["  3", "trace", "  5"])]
fn test_merge_window_sorts_text_with_record_before_it(
    #[case] before: &[i64],
    #[case] last: &str,
    #[case] expected: &[&str],
) {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, block(0, before), now);

    // Records in `last` are the lines starting with spaces, timestamped by their value.
    let mut index = TimestampIndex::new(1);
    let mut start = 0;
    for line in last.split_inclusive('\n') {
        let text = line.trim_end_matches('\n');
        if let Some(sec) = text.strip_prefix("  ") {
            index.lines.push(TimestampIndexLine {
                location: start..start + text.len(),
                ts: ts(sec.parse().unwrap()),
            });
        }
        start += line.len();
    }
    insert(&mut window, (last.as_bytes().to_vec(), index), now);
    assert_eq!(drain(&mut window, now, true), expected);
}

/// FR-028: only records with a timestamp get the sync indicator, so only they are given out with a timestamp,
/// though text that is not a record and a split entry are sorted by the one of the record before them.
/// A record with no timestamp is not indexed, so it comes to the window as such text.
#[test]
fn test_merge_window_gives_out_timestamps_of_records_only() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    for b in [
        block(0, &[2]),
        text(1, "trace\n"),
        part(2, "  xx", PartialPlacement::First),
        part(3, "yy", PartialPlacement::Last),
    ] {
        insert(&mut window, b, now);
    }
    let (buf, index) = block(0, &[3]);
    window.insert(1, buf.into(), index, now);

    assert_eq!(
        drain_due(&mut window, now, true)
            .iter()
            .map(|due| match due {
                Due::Entry(entry) => (entry.ts.map(|ts| ts.sec), text_of(entry)),
                _ => panic!("expected only entries"),
            })
            .collect::<Vec<_>>(),
        [
            (Some(2), "  2".into()),
            (None, "trace".into()),
            (None, "  xx".into()),
            (None, "yy".into()),
            (Some(3), "  3".into()),
        ]
    );
}

#[test]
fn test_merge_window_skips_empty_text() {
    let mut window = window(usize::MAX);
    let now = Instant::now();

    insert(&mut window, text(0, "\n"), now);
    insert(&mut window, block(1, &[1]), now);
    insert(&mut window, text(2, "\n"), now);
    assert_eq!(drain(&mut window, now, true), ["  1"]);
}

#[test]
fn test_merge_window_takes_blocks_in_order() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, block(2, &[3]), now);
    insert(&mut window, text(1, "trace\n"), now);
    assert_eq!(drain(&mut window, now, true), Vec::<String>::new());

    insert(&mut window, block(0, &[1]), now);
    assert_eq!(drain(&mut window, now, true), ["  1", "trace", "  3"]);
}

#[test]
fn test_merge_window_holds_entries_while_split_entry_is_open() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, block(0, &[1]), now);
    insert(&mut window, part(1, "  xx", PartialPlacement::First), now);
    let (buf, index) = block(0, &[2]);
    window.insert(1, buf.into(), index, now);

    // Until the rest of the split entry comes, nothing else is given out, even if due.
    let later = now + INTERVAL;
    assert_eq!(drain(&mut window, later, false), ["  1", "  xx"]);
    let soon = later + Duration::from_millis(30);
    assert_eq!(window.wait(soon), Duration::from_millis(70));
    assert_eq!(drain(&mut window, soon, false), Vec::<String>::new());

    insert(&mut window, part(2, "yy", PartialPlacement::Next), now);
    insert(&mut window, part(3, "zz", PartialPlacement::Last), now);
    assert_eq!(drain(&mut window, soon, false), ["yy", "zz", "  2"]);
}

#[test]
fn test_merge_window_gives_out_split_entries_out_of_time_order() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    for b in [
        block(0, &[5]),
        part(1, "  aa", PartialPlacement::First),
        part(2, "bb", PartialPlacement::Last),
        block(3, &[3]),
        part(4, "  cc", PartialPlacement::First),
        part(5, "dd", PartialPlacement::Last),
        block(6, &[7]),
        part(7, "  ee", PartialPlacement::First),
        part(8, "ff", PartialPlacement::Last),
    ] {
        insert(&mut window, b, now);
    }

    // Each split entry is given out with its own rest, though they are given out in another order than they came.
    assert_eq!(
        drain(&mut window, now + INTERVAL, false),
        ["  3", "  cc", "dd", "  5", "  aa", "bb", "  7", "  ee", "ff"]
    );
    assert!(window.parts.is_empty());
    assert_eq!(window.mem_usage, 0);
}

#[test]
fn test_merge_window_gives_out_split_entries_of_inputs_with_same_blocks() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    for (i, sec, first, last) in [(0, 5, "  aa", "bb"), (1, 3, "  cc", "dd")] {
        for (buf, index) in [
            block(0, &[sec]),
            part(1, first, PartialPlacement::First),
            part(2, last, PartialPlacement::Last),
        ] {
            window.insert(i, buf.into(), index, now);
        }
    }

    assert_eq!(
        drain(&mut window, now + INTERVAL, false),
        ["  3", "  cc", "dd", "  5", "  aa", "bb"]
    );
    assert!(window.parts.is_empty());
    assert_eq!(window.mem_usage, 0);
}

#[test]
fn test_merge_window_ends_split_entry_out_of_time_order_while_rest_of_another_waits() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    for b in [
        block(0, &[5]),
        part(1, "  aa", PartialPlacement::First),
        part(2, "bb", PartialPlacement::Last),
        block(3, &[3]),
        part(4, "  cc", PartialPlacement::First),
    ] {
        insert(&mut window, b, now);
    }
    let later = now + INTERVAL;
    assert_eq!(drain(&mut window, later, false), ["  3", "  cc"]);

    // The rest of the later split entry is late, so it is ended, and the earlier one is given out with its rest.
    let late = later + INTERVAL;
    assert_eq!(drain(&mut window, late, false), ["|", "  5", "  aa", "bb"]);

    insert(&mut window, part(5, "dd", PartialPlacement::Last), late);
    assert_eq!(drain(&mut window, late, false), ["+dd"]);
    assert!(window.parts.is_empty());
    assert_eq!(window.mem_usage, 0);
    assert!(!window.ended.contains(&true));
}

#[rstest]
#[case::awaited(false, None, ALMOST_INTERVAL, &[])]
#[case::by_next_block(true, None, Duration::ZERO, &["|"])]
#[case::late_with_nothing_else_due(false, None, INTERVAL * 10, &[])]
#[case::late_before_other_input_is_due(false, Some(Duration::from_millis(50)), INTERVAL, &[])]
#[case::late_when_other_input_is_due(false, Some(Duration::ZERO), INTERVAL, &["|", "  2"])]
fn test_merge_window_ends_split_entry(
    #[case] next_block: bool,
    #[case] other_input: Option<Duration>,
    #[case] elapsed: Duration,
    #[case] expected: &[&str],
) {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, part(0, "  xx", PartialPlacement::First), now);
    assert_eq!(drain(&mut window, now, false), ["  xx"]);
    if next_block {
        insert(&mut window, block(1, &[2]), now);
    }
    if let Some(received) = other_input {
        let (buf, index) = block(0, &[2]);
        window.insert(1, buf.into(), index, now + received);
    }

    assert_eq!(drain(&mut window, now + elapsed, false), expected);
}

#[test]
fn test_merge_window_wait_while_split_entry_is_open() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, part(0, "  xx", PartialPlacement::First), now);
    assert_eq!(drain(&mut window, now, false), ["  xx"]);

    // With nothing else to be written, the rest is waited for until something comes.
    assert_eq!(window.wait(now + Duration::from_millis(30)), Duration::MAX);
    assert_eq!(window.wait(now + INTERVAL * 2), Duration::MAX);

    // Otherwise until the entry of another input is due.
    let (buf, index) = block(0, &[1]);
    window.insert(1, buf.into(), index, now + INTERVAL);
    assert_eq!(
        window.wait(now + INTERVAL + Duration::from_millis(30)),
        Duration::from_millis(70)
    );
}

#[test]
fn test_merge_window_takes_part_in_buffer_it_was_read_into() {
    // The part fills only some of the buffer it was read into, so only its data is given out and counted toward the
    // memory limit.
    let sf = Arc::new(SegmentBufFactory::new(8));
    let mut segment = sf.new_segment();
    segment.extend_from_slice(b"yy");
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, part(0, "  xx", PartialPlacement::First), now);
    assert_eq!(drain(&mut window, now, false), ["  xx"]);

    let (_, index) = part(1, "", PartialPlacement::Next);
    window.insert(0, Chunk::Segment(segment), index, now);
    assert_eq!(window.mem_usage, 2);
    assert_eq!(drain(&mut window, now, false), ["yy"]);
}

#[test]
fn test_merge_window_ends_split_entry_at_twice_memory_limit() {
    // Each record takes 3 bytes, so two records of the other input fill the window,
    // and four of them fill it twice.
    let mut window = window(6);
    let now = Instant::now();
    insert(&mut window, part(0, "  xx", PartialPlacement::First), now);
    assert_eq!(drain(&mut window, now, false), ["  xx"]);
    let (buf, index) = block(0, &[1, 2]);
    window.insert(1, buf.into(), index, now);
    assert_eq!(drain(&mut window, now, false), Vec::<String>::new());

    // Then the window is written down to below its memory limit.
    let (buf, index) = block(1, &[3, 4]);
    window.insert(1, buf.into(), index, now);
    assert_eq!(drain(&mut window, now, false), ["|", "  1", "  2", "  3"]);

    // The rest is given out as it comes.
    insert(&mut window, part(1, "yy", PartialPlacement::Last), now);
    assert_eq!(drain(&mut window, now, false), ["+yy"]);
    assert_eq!(drain(&mut window, now, true), ["  4"]);
    assert!(!window.ended.contains(&true));
}

#[test]
fn test_merge_window_gives_out_rest_of_split_entry_ended_early() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, part(0, "  xx", PartialPlacement::First), now);
    assert_eq!(drain(&mut window, now, false), ["  xx"]);
    let (buf, index) = block(0, &[1]);
    window.insert(1, buf.into(), index, now);
    let later = now + INTERVAL;
    assert_eq!(drain(&mut window, later, false), ["|", "  1"]);

    // The rest is given out as it comes, and held together again until it ends.
    insert(&mut window, part(1, "yy", PartialPlacement::Next), later);
    assert_eq!(drain(&mut window, later, false), ["+yy"]);
    let (buf, index) = block(1, &[2]);
    window.insert(1, buf.into(), index, now);
    assert_eq!(drain(&mut window, later, false), Vec::<String>::new());

    insert(&mut window, part(2, "zz", PartialPlacement::Last), later);
    assert_eq!(drain(&mut window, later, false), ["zz", "  2"]);
    assert!(!window.ended.contains(&true));
}

#[test]
fn test_merge_window_ends_split_entry_when_rest_of_split_entry_ended_early_comes() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, part(0, "  xx", PartialPlacement::First), now);
    assert_eq!(drain(&mut window, now, false), ["  xx"]);
    let (buf, index) = part(0, "  aa", PartialPlacement::First);
    window.insert(1, buf.into(), index, now);
    let later = now + INTERVAL;
    assert_eq!(drain(&mut window, later, false), ["|", "  aa"]);

    // The rest of the entry ended early is due as it comes, so the open entry is ended when late.
    insert(&mut window, part(1, "yy", PartialPlacement::Next), later);
    assert_eq!(drain(&mut window, later, false), Vec::<String>::new());
    assert_eq!(window.wait(later), INTERVAL);
    assert_eq!(drain(&mut window, later + INTERVAL, false), ["|", "+yy"]);
}

#[test]
fn test_merge_window_forgets_split_entry_when_input_moves_on() {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    insert(&mut window, part(0, "  xx", PartialPlacement::First), now);
    assert_eq!(drain(&mut window, now, false), ["  xx"]);
    let (buf, index) = block(0, &[1]);
    window.insert(1, buf.into(), index, now);
    let later = now + INTERVAL;
    assert_eq!(drain(&mut window, later, false), ["|", "  1"]);

    insert(&mut window, block(1, &[2]), later);
    assert_eq!(drain(&mut window, later, true), ["  2"]);
    assert!(!window.ended.contains(&true));
}

#[test]
fn test_merge_writer_marks_entries_out_of_time_order() {
    let badges = badges(None);
    let mut writer = MergeWriter::new(&badges, b"\n");
    let mut output = Vec::new();
    for (sec, text) in [(2, "  a"), (1, "  b"), (1, "  c"), (3, "  d")] {
        writer.write(&mut output, &timed(sec, text)).unwrap();
    }

    assert_eq!(String::from_utf8(output).unwrap(), "S a\nF b\nS c\nS d\n");
}

/// FR-028: an entry with no timestamp keeps the blank placeholder, and the next record is compared
/// with the last record shown before it that has a timestamp.
#[test]
fn test_merge_writer_compares_with_last_record_with_timestamp() {
    let badges = badges(None);
    let mut writer = MergeWriter::new(&badges, b"\n");
    let mut output = Vec::new();
    writer.write(&mut output, &timed(3, "  a")).unwrap();
    writer.write(&mut output, &entry("  trace", None)).unwrap();
    writer.write(&mut output, &timed(2, "  b")).unwrap();

    assert_eq!(String::from_utf8(output).unwrap(), "S a\n  trace\nF b\n");
}

#[test]
fn test_merge_writer_writes_split_entries() {
    let badges = badges(None);
    let mut writer = MergeWriter::new(&badges, b"\n");
    let mut output = Vec::new();
    writer.write(&mut output, &timed(1, "  a")).unwrap();
    writer.write(&mut output, &entry("  text", None)).unwrap();
    writer
        .write(&mut output, &entry("  xx", Some(PartialPlacement::First)))
        .unwrap();
    writer
        .write(&mut output, &entry("yy", Some(PartialPlacement::Next)))
        .unwrap();
    writer
        .write(&mut output, &entry("zz", Some(PartialPlacement::Last)))
        .unwrap();
    writer
        .write(&mut output, &entry("  aa", Some(PartialPlacement::First)))
        .unwrap();
    writer.end_split(&mut output).unwrap();

    assert_eq!(String::from_utf8(output).unwrap(), "S a\n  text\n  xxyyzz\n  aa\n");
}

#[test]
fn test_merge_writer_resumes_split_entry_with_input_badge() {
    let badges = badges(Some(vec!["  #0 ".into(), "  #1 ".into()]));
    let mut writer = MergeWriter::new(&badges, b"\n");
    let mut output = Vec::new();
    writer
        .write(&mut output, &entry("  #1 xx", Some(PartialPlacement::First)))
        .unwrap();
    writer.end_split(&mut output).unwrap();
    writer
        .resume(&mut output, 1, &entry("yy", Some(PartialPlacement::Next)))
        .unwrap();
    writer
        .write(&mut output, &entry("zz", Some(PartialPlacement::Last)))
        .unwrap();

    assert_eq!(String::from_utf8(output).unwrap(), "  #1 xx\n  #1 yyzz\n");
}

/// FR-015a: the window tells how many blocks it took in order, so that as many more can be sent to it,
/// and a block that comes before its turn counts only once the blocks before it come.
#[rstest]
#[case::in_order(&[0, 1, 2], &[1, 1, 1])]
#[case::early(&[1, 2, 0], &[0, 0, 3])]
#[case::gap_filled_in_steps(&[2, 0, 1, 3], &[0, 1, 2, 1])]
fn test_merge_window_insert_returns_blocks_taken(#[case] blocks: &[usize], #[case] expected: &[usize]) {
    let mut window = window(usize::MAX);
    let now = Instant::now();
    let taken = blocks
        .iter()
        .map(|&n| insert(&mut window, text(n, &format!("b{n}")), now))
        .collect::<Vec<_>>();

    assert_eq!(taken, expected);
    assert_eq!(drain(&mut window, now, true), ["b0", "b1", "b2", "b3"][..blocks.len()]);
}

/// FR-015a: an input can take the shared credits and its own one, but not the own credit of another input.
#[test]
fn test_block_credits_bound_blocks_of_all_inputs() {
    let (_credits, readers) = BlockCredits::new(2, 2);

    let taken = readers.iter().map(free).collect::<Vec<_>>();

    assert_eq!(taken, [(1, 2), (1, 0)]);
}

/// FR-015a: a credit given back goes to the own credit of its input first, and to the shared ones once that is free.
#[rstest]
#[case::own(1, (1, 0))]
#[case::shared(3, (1, 2))]
fn test_block_credits_give_back_own_credit_first(#[case] given: usize, #[case] expected: (usize, usize)) {
    let (credits, readers) = BlockCredits::new(2, 1);
    free(&readers[0]);

    credits.give(0, given);

    assert_eq!(free(&readers[0]), expected);
}

/// FR-015a: a reader waiting for a credit takes the one given back, its own one or a shared one given back for
/// another input.
#[rstest]
#[case::own(0, 1)]
#[case::shared(1, 2)]
fn test_input_credits_take_waits_for_credit_given_back(#[case] input: usize, #[case] given: usize) {
    let (credits, readers) = BlockCredits::new(1, 2);
    readers.iter().for_each(|reader| _ = free(reader));

    let reader = readers.into_iter().next().expect("a reader");
    let (tx, rx) = channel::bounded(1);
    // The thread is not joined, so that the test fails instead of hanging if no credit is taken.
    std::thread::spawn(move || tx.send(reader.take()));
    credits.give(input, given);
    let taken = rx.recv_timeout(Duration::from_secs(10));

    assert_eq!(taken, Ok(true));
}

/// FR-015a: once the merger is gone, a reader takes the credits that are left, and then stops waiting for more.
#[rstest]
#[case::own_free(0, 2)]
#[case::own_taken(1, 1)]
fn test_input_credits_take_until_disconnected(#[case] own_taken: usize, #[case] expected: usize) {
    let (credits, readers) = BlockCredits::new(1, 1);
    readers[0].own.try_iter().take(own_taken).for_each(drop);
    drop(credits);

    let taken = std::iter::from_fn(|| readers[0].take().then_some(())).count();

    assert_eq!(taken, expected);
}
