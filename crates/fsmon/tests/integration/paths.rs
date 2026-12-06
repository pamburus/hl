//! Paths of followed files on Windows.

use std::{fs::File, thread, time::Duration};

use fsmon::{FallbackPolicy, Follow, FollowOptions};
use rstest::rstest;
use windows_sys::Win32::Storage::FileSystem::PIPE_ACCESS_INBOUND;

use crate::support::{Event, PATIENCE, Reader, pipe};

// ---

/// FR-026: a named pipe that cannot be read yet is waited for by its path alone, also when its changes are watched with
/// native notifications, so its only instance is left for the client that writes to it.
#[test]
fn test_pipe_waited_for_is_not_opened() {
    let path = pipe::path("waited-for");
    let _server = pipe::server(&path, PIPE_ACCESS_INBOUND);
    let options = FollowOptions {
        poll_interval: Duration::from_millis(10),
        fallback_policy: FallbackPolicy::Optimistic,
        ..FollowOptions::default()
    };
    let follow = Follow::new(options).unwrap();
    let _reader = Reader::spawn(&follow, follow.add_path(&path).unwrap());

    // Long enough for the pipe to be looked for and watched many times.
    thread::sleep(Duration::from_millis(500));
    File::options()
        .write(true)
        .open(&path)
        .expect("the pipe was opened while it was waited for, which took its only instance");
}

/// FR-026: a named pipe that is there when its path is added is read through the handle opened then, to its end as the
/// only stream.
#[rstest]
#[case::at_end(false)]
#[case::from_start(true)]
fn test_pipe_there_when_added_is_read(#[case] from_start: bool) {
    let path = pipe::path(&format!("there-{from_start}"));
    let server = pipe::serve(&path, "from-pipe\n".to_owned(), false);
    let follow = Follow::new(FollowOptions::default()).unwrap();
    let input = if from_start {
        follow.add_path_from_start(&path)
    } else {
        follow.add_path(&path)
    };
    let mut reader = Reader::spawn(&follow, input.unwrap());

    reader.expect_data("from-pipe\n");
    reader.expect(Event::End, PATIENCE);
    reader.expect(Event::Done, PATIENCE);
    server.join().unwrap();
}

/// FR-026: a named pipe that appears at a path waited for is read once it can be, to its end as the only stream.
#[test]
fn test_pipe_that_appears_at_waited_path_is_read() {
    let path = pipe::path("appears");
    let options = FollowOptions {
        poll_interval: Duration::from_millis(10),
        ..FollowOptions::default()
    };
    let follow = Follow::new(options).unwrap();
    let mut reader = Reader::spawn(&follow, follow.add_path(&path).unwrap());
    // The pipe is waited for before it appears.
    reader.expect_quiet(Duration::from_millis(100));

    let server = pipe::serve(&path, "from-pipe\n".to_owned(), false);
    reader.expect_data("from-pipe\n");
    reader.expect(Event::End, PATIENCE);
    reader.expect(Event::Done, PATIENCE);
    server.join().unwrap();
}
