use schema::{FLAG_LEVEL_ERROR, FLAG_LEVEL_INFO, FLAG_LEVEL_TRACE};

use super::*;

use std::{path::Component, time::Duration};

use crate::vfs::{self, MockFileSystem};
use assert_matches::assert_matches;
use rstest::rstest;

struct FailingReader;

impl Read for FailingReader {
    fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
        Err(io::Error::other("read error"))
    }
}

/// Serializes the index as a version of hl with the given index version would.
fn save_index_as_version(index: &Index, version: u64) -> Vec<u8> {
    let mut current = Vec::new();
    index.save(&mut current).unwrap();
    let mut current = io::Cursor::new(current);
    Header::load(&mut current).unwrap();

    let mut result = Vec::new();
    let header = Header {
        version,
        ..Header::new()
    };
    header.save(&mut result).unwrap();
    current.read_to_end(&mut result).unwrap();
    result
}

#[test]
fn test_process_file_success() {
    use io::Cursor;
    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(1024u32).into(),
            max_message_size: nonzero!(1024u32).into(),
            ..IndexerSettings::with_fs(MockFileSystem::<MockSourceMetadata>::new())
        },
    );
    let data = concat!(
        "ts=2023-12-04T10:01:07.091243+01:00 msg=msg1\n",
        "ts=2023-12-04T10:01:07.091252+01:00 msg=msg2\n",
        "ts=2023-12-04T10:01:07.091633+01:00 msg=msg3\n",
    );
    let mut input = Cursor::new(data);
    let mut output = Cursor::new(Vec::new());
    let index = indexer
        .process_file(
            &PathBuf::from("/tmp/test.log"),
            &Metadata {
                len: data.len() as u64,
                modified: (1714739340, 0),
            },
            &mut input,
            &mut output,
            None,
        )
        .unwrap();
    assert_ne!(output.into_inner().len(), 0);
    assert_eq!(index.source.size, data.len() as u64);
    assert_eq!(index.source.path, "/tmp/test.log");
    assert_eq!(index.source.modified, (1714739340, 0));
    assert_eq!(index.source.stat.entries_valid, 3);
    assert_eq!(index.source.stat.entries_invalid, 0);
    assert_eq!(index.source.stat.flags, schema::FLAG_HAS_TIMESTAMPS);
    assert_eq!(
        index.source.stat.ts_min_max,
        Some((
            Timestamp::from((1701680467, 91243000)),
            Timestamp::from((1701680467, 91633000))
        ))
    );
    assert_eq!(index.source.blocks.len(), 1);
    assert_eq!(index.source.blocks[0].stat.entries_valid, 3);
    assert_eq!(index.source.blocks[0].stat.entries_invalid, 0);
    assert_eq!(index.source.blocks[0].stat.flags, schema::FLAG_HAS_TIMESTAMPS);
    assert_eq!(
        index.source.blocks[0].stat.ts_min_max,
        Some((
            Timestamp::from((1701680467, 91243000)),
            Timestamp::from((1701680467, 91633000))
        ))
    );
}

#[test]
fn test_process_file_error() {
    use io::Cursor;
    let fs = MockFileSystem::<MockSourceMetadata>::new();
    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(1024u32).into(),
            max_message_size: nonzero!(1024u32).into(),
            ..IndexerSettings::with_fs(fs)
        },
    );
    let mut input = FailingReader;
    let mut output = Cursor::new(Vec::new());
    let result = indexer.process_file(
        &PathBuf::from("/tmp/test.log"),
        &Metadata {
            len: 135,
            modified: (1714739340, 0),
        },
        &mut input,
        &mut output,
        None,
    );
    assert!(result.is_err());
    assert_eq!(output.into_inner().len(), 0);
}

#[test]
fn test_indexer() {
    let fs = vfs::mem::FileSystem::new();

    let data = br#"ts=2024-01-02T03:04:05Z msg="some test message""#;
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(1, PathBuf::from("/tmp/cache"), IndexerSettings::with_fs(fs));

    let index1 = indexer.index(&PathBuf::from("test.log")).unwrap();

    assert_eq!(index1.source.size, 47);
    assert_eq!(
        PathBuf::from(&index1.source.path).components().collect::<Vec<_>>(),
        vec![
            Component::RootDir,
            Component::Normal(std::ffi::OsStr::new("tmp")),
            Component::Normal(std::ffi::OsStr::new("test.log")),
        ],
    );
    assert_eq!(index1.source.stat.entries_valid, 1);
    assert_eq!(index1.source.stat.entries_invalid, 0);
    assert_eq!(index1.source.stat.flags, schema::FLAG_HAS_TIMESTAMPS);
    assert_eq!(index1.source.blocks.len(), 1);

    let index2 = indexer.index(&PathBuf::from("test.log")).unwrap();
    assert_eq!(index2.source.size, index1.source.size);
    assert_eq!(index2.source.modified, index1.source.modified);
}

// An index from a version of hl that selected other timestamps must be rebuilt, even if the file has not changed.
#[rstest]
#[case::released_version(8, false)]
#[case::develop_version(9, false)]
#[case::stable_version(10, false)]
#[case::current_version(CURRENT_VERSION, true)]
fn test_indexer_reuses_index_of_current_version_only(#[case] version: u64, #[case] reused: bool) {
    let source_path = Path::new("/tmp/test.log");
    let data = b"ts=2024-01-02T03:04:05Z msg=test\n";
    let fs = vfs::mem::FileSystem::new();
    fs.create(source_path).unwrap().write_all(data).unwrap();
    let meta = Metadata::from(&fs.metadata(source_path).unwrap()).unwrap();
    let indexer = Indexer::new(1, PathBuf::from("/tmp/cache"), IndexerSettings::with_fs(fs));

    let mut index = indexer.index_in_memory(&mut data.as_slice()).unwrap();
    index.source.size = meta.len;
    index.source.modified = meta.modified;
    let index_path = indexer.dir.join(hex::encode(sha256(b"/tmp/test.log")));
    let mut file = indexer.fs.create(&index_path).unwrap();
    file.write_all(&save_index_as_version(&index, version)).unwrap();

    let preparation = indexer.prepare(source_path, &meta).unwrap();
    assert_eq!(matches!(preparation, IndexPreparation::Current(_)), reused);
    assert_eq!(
        matches!(preparation, IndexPreparation::Rebuild { previous: None, .. }),
        !reused
    );
}

#[test]
fn test_indexer_reports_cache_open_error() {
    let source_path = Path::new("/tmp/test.log");
    let cache_dir = PathBuf::from("/tmp/cache");
    let cache_path = cache_dir.join(hex::encode(sha256(b"/tmp/test.log")));
    let mut fs = MockFileSystem::<MockSourceMetadata>::new();
    fs.expect_canonicalize().returning(|path| Ok(path.to_path_buf()));
    fs.expect_exists().with(eq(cache_path.clone())).returning(|_| Ok(true));
    fs.expect_open()
        .with(eq(cache_path.clone()))
        .returning(|_| Err(io::Error::new(io::ErrorKind::PermissionDenied, "cache is unreadable")));

    let indexer = Indexer::new(1, cache_dir, IndexerSettings::with_fs(fs));
    let metadata = Metadata {
        len: 0,
        modified: (0, 0),
    };
    let result = indexer.index_reader(&mut io::empty(), source_path, &metadata);
    assert_matches!(
        result,
        Err(Error::FailedToOpenFileForReading { path, source })
            if path == cache_path && source.kind() == io::ErrorKind::PermissionDenied
    );
}

#[test]
fn test_load_sha256_hash_checks_length() {
    let mut message = message::Builder::new_default();
    let mut hash = message.init_root::<schema::hash::Builder>();
    hash.set_algorithm(schema::HashAlgorithm::Sha256);

    let digest = [0xab; 32];
    hash.set_value(&digest);
    assert!(
        matches!(Index::load_hash(hash.reborrow().into_reader()), Ok(Some(Hash::Sha256(bytes))) if bytes == digest)
    );

    hash.set_value(&digest[..31]);
    assert!(matches!(Index::load_hash(hash.into_reader()), Ok(None)));
}

#[test]
fn test_indexer_reuses_unchanged_blocks_when_rebuilding() {
    let source = Path::new("/tmp/test.log");
    let first = b"ts=2024-01-02T03:04:05Z msg=unchanged\n";
    let old = b"ts=2024-01-02T03:04:06Z msg=old\n";
    let changed = b"ts=2024-01-02T03:04:07Z msg=updated\n";
    let mut fs = MockFileSystem::<vfs::mem::Metadata>::new();
    fs.expect_canonicalize().returning(|path| Ok(path.to_path_buf()));
    fs.expect_exists().returning(|_| Ok(true));
    fs.expect_create()
        .returning(|path| vfs::mem::FileSystem::new().create(path));
    let mut indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: NonZeroU32::new(first.len().try_into().unwrap()).unwrap().into(),
            ..IndexerSettings::with_fs(fs)
        },
    );
    let old_data = [first.as_slice(), old].concat();
    let old_meta = Metadata {
        len: old_data.len() as u64,
        modified: (0, 0),
    };
    let mut cached = indexer
        .process_file(source, &old_meta, &mut io::Cursor::new(old_data), &mut io::sink(), None)
        .unwrap();
    assert_eq!(cached.source.blocks.len(), 2);

    // Mark both cached blocks so reparsing and cache reuse are distinguishable.
    cached.source.blocks[0].stat.entries_valid = 10;
    cached.source.blocks[1].stat.entries_valid = 20;
    let cache_path = indexer.dir.join(hex::encode(sha256(cached.source.path.as_bytes())));
    let cache = vfs::mem::FileSystem::new();
    cached.save(&mut cache.create(&cache_path).unwrap()).unwrap();
    indexer
        .fs
        .expect_open()
        .with(eq(cache_path))
        .returning(move |path| cache.open(path));

    let changed_data = [first.as_slice(), changed].concat();
    let changed_meta = Metadata {
        len: changed_data.len() as u64,
        ..old_meta
    };
    let rebuilt = indexer
        .index_reader(&mut io::Cursor::new(changed_data), source, &changed_meta)
        .unwrap();
    assert_eq!(rebuilt.source.blocks.len(), 2);
    assert_eq!(rebuilt.source.blocks[0].stat.entries_valid, 10);
    assert_eq!(rebuilt.source.blocks[1].stat.entries_valid, 1);
}

#[test]
fn test_timestamp() {
    let ts = Timestamp::from((1701680467, 91243000));
    assert_eq!(ts.sec, 1701680467);
    assert_eq!(ts.nsec, 91243000);

    let ts = ts + Duration::from_secs(1);
    assert_eq!(ts.sec, 1701680468);
    assert_eq!(ts.nsec, 91243000);

    let ts = ts + Duration::from_nanos(1_000);
    assert_eq!(ts.sec, 1701680468);
    assert_eq!(ts.nsec, 91244000);

    let ts = ts + Duration::from_nanos(1_000_000_000);
    assert_eq!(ts.sec, 1701680469);
    assert_eq!(ts.nsec, 91244000);

    let ts = ts - Duration::from_secs(1);
    assert_eq!(ts.sec, 1701680468);
    assert_eq!(ts.nsec, 91244000);

    let ts = ts - Duration::from_nanos(1_000);
    assert_eq!(ts.sec, 1701680468);
    assert_eq!(ts.nsec, 91243000);

    let ts = ts - Duration::from_nanos(900_000_000);
    assert_eq!(ts.sec, 1701680467);
    assert_eq!(ts.nsec, 191243000);

    let ts2 = Timestamp::from((1701680467, 91243000));
    let diff = ts - ts2;
    assert_eq!(diff.as_nanos(), 100_000_000);

    let ts2 = Timestamp::from((1701680466, 991243000));
    let diff = ts - ts2;
    assert_eq!(diff.as_nanos(), 200_000_000);

    let ts = chrono::DateTime::<chrono::Utc>::from_timestamp_nanos(1_701_680_466_991_243_000);
    let ts = Timestamp::from(ts);
    assert_eq!(ts.sec, 1701680466);
    assert_eq!(ts.nsec, 991243000);
}

#[test]
fn test_buffer_size() {
    let bs = BufferSize(nonzero!(1024u32));
    assert_eq!(bs.get(), 1024);
    assert_eq!(NonZeroU32::from(bs), nonzero!(1024u32));
}

#[test]
fn test_message_size() {
    let ms = MessageSize(nonzero!(1024u32));
    assert_eq!(ms.get(), 1024);
    assert_eq!(NonZeroU32::from(ms), nonzero!(1024u32));
}

#[test]
fn test_source_block() {
    let block = SourceBlock::new(
        0,
        4096,
        Stat {
            flags: FLAG_LEVEL_TRACE | FLAG_LEVEL_INFO,
            entries_valid: 128,
            entries_invalid: 5,
            ts_min_max: Some((
                Timestamp::from((1701680250, 91243000)),
                Timestamp::from((1701680467, 91633000)),
            )),
        },
        Chronology::default(),
        None,
    );
    assert_eq!(block.offset, 0);
    assert_eq!(block.size, 4096);
    assert_eq!(block.stat.flags, FLAG_LEVEL_TRACE | FLAG_LEVEL_INFO);
    assert!(block.match_level(Level::Trace));
    assert!(block.match_level(Level::Debug));
    assert!(block.match_level(Level::Info));
    assert!(!block.match_level(Level::Warning));
    assert!(!block.match_level(Level::Error));

    let mut other = SourceBlock::new(
        4096,
        4096,
        Stat {
            flags: FLAG_LEVEL_INFO | FLAG_LEVEL_ERROR,
            entries_valid: 64,
            entries_invalid: 2,
            ts_min_max: Some((
                Timestamp::from((1701680467, 91242000)),
                Timestamp::from((1701680467, 91633000)),
            )),
        },
        Chronology::default(),
        None,
    );
    assert!(block.overlaps_by_time(&other));

    other.stat.ts_min_max = Some((
        Timestamp::from((1701680467, 191633000)),
        Timestamp::from((1701680468, 491633000)),
    ));
    assert!(!block.overlaps_by_time(&other));

    other.stat.ts_min_max = None;
    assert!(!block.overlaps_by_time(&other));
}

#[test]
fn test_indexer_settings_default() {
    // Test that Default implementation works (calls with_fs with FS::default())
    let _settings = IndexerSettings::<MockFileSystem<MockSourceMetadata>>::default();

    // Just verify it doesn't panic and creates a valid settings instance
    // The Default implementation should call with_fs(FS::default())
}

#[test]
fn test_indexer_with_json_delimiter() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    let data = include_bytes!("testdata/pretty_json.log");
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(4096u32).into(),
            delimiter: Delimiter::Json,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    eprintln!("Number of blocks: {}", index.source.blocks.len());
    for (i, block) in index.source.blocks.iter().enumerate() {
        eprintln!(
            "Block {}: offset={}, size={}, lines_valid={}, lines_invalid={}",
            i, block.offset, block.size, block.stat.entries_valid, block.stat.entries_invalid
        );
        eprintln!(
            "  chronology: bitmap.len={}, offsets.len={}, jumps={:?}",
            block.chronology.bitmap.len(),
            block.chronology.offsets.len(),
            block.chronology.jumps
        );
    }

    // Verify we found all 3 valid lines across all blocks
    assert_eq!(index.source.stat.entries_valid, 3);
    assert_eq!(index.source.stat.entries_invalid, 0);
}

// ---

#[test]
fn test_stat_default() {
    let stat1 = Stat::default();
    let stat2 = Stat::new();

    // Both should have the same initial state
    assert_eq!(stat1.flags, stat2.flags);
    assert_eq!(stat1.entries_valid, stat2.entries_valid);
    assert_eq!(stat1.entries_invalid, stat2.entries_invalid);
    assert_eq!(stat1.ts_min_max, stat2.ts_min_max);
}

#[test]
fn test_build_index_from_stream_file_creation_error() {
    use io::Cursor;

    // Create a mock filesystem that fails on file creation
    let mut fs = MockFileSystem::<MockSourceMetadata>::new();
    fs.expect_create()
        .returning(|_| Err(io::Error::new(io::ErrorKind::PermissionDenied, "Permission denied")));

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(1024u32).into(),
            max_message_size: nonzero!(1024u32).into(),
            ..IndexerSettings::with_fs(fs)
        },
    );

    let data = "ts=2023-12-04T10:01:07.091243+01:00 msg=test\n";
    let mut input = Cursor::new(data);
    let source_path = Path::new("/test/source.log");
    let index_path = Path::new("/test/source.log.idx");

    let mut mock_meta = MockSourceMetadata::new();
    mock_meta.expect_len().returning(|| 42);
    mock_meta.expect_modified().returning(|| Ok(UNIX_EPOCH));

    // Convert MockSourceMetadata to Metadata
    let metadata = Metadata::from(&mock_meta).unwrap();

    // This should trigger the FailedToOpenFileForWriting error
    let result = indexer.build_index_from_stream(&mut input, source_path, &metadata, index_path, None);

    assert_matches!(
        result,
        Err(Error::FailedToOpenFileForWriting { path, .. }) if path == index_path
    );
}

#[test]
fn test_source_metadata_is_empty() {
    // Test the default implementation of is_empty by using a concrete implementation
    use std::time::SystemTime;

    struct TestMetadata {
        len: u64,
    }

    impl SourceMetadata for TestMetadata {
        fn len(&self) -> u64 {
            self.len
        }

        fn modified(&self) -> io::Result<SystemTime> {
            Ok(SystemTime::UNIX_EPOCH)
        }
    }

    // Test when len() returns 0
    let meta_empty = TestMetadata { len: 0 };
    assert!(meta_empty.is_empty());
    // Also call modified() to cover that method
    assert!(meta_empty.modified().is_ok());

    // Test when len() returns non-zero
    let meta_nonempty = TestMetadata { len: 42 };
    assert!(!meta_nonempty.is_empty());
    // Also call modified() to cover that method
    assert!(meta_nonempty.modified().is_ok());
}

#[test]
fn test_indexer_with_auto_delimiter() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    let data = include_bytes!("testdata/multiline_json.log");
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(4096u32).into(),
            delimiter: Delimiter::PrettyCompatible,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Should find 3 valid entries (multi-line entries treated as single entries)
    assert_eq!(index.source.stat.entries_valid, 3);
    assert_eq!(index.source.stat.entries_invalid, 0);
}

#[test]
fn test_indexer_with_byte_delimiter() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    let data = b"msg1|msg2|msg3";
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(4096u32).into(),
            delimiter: Delimiter::Byte(b'|'),
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Should find entries split by '|'
    assert!(index.source.stat.entries_valid > 0 || index.source.stat.entries_invalid > 0);
}

#[test]
fn test_indexer_chronology_with_unsorted_entries() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    let data = include_bytes!("testdata/unsorted_entries.jsonl");
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(4096u32).into(),
            delimiter: Delimiter::Newline,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Verify chronology was built because entries are unsorted
    assert_eq!(index.source.stat.flags & schema::FLAG_UNSORTED, schema::FLAG_UNSORTED);
    assert_eq!(index.source.stat.entries_valid, 3);

    // Check that at least one block has chronology data
    let has_chronology = index
        .source
        .blocks
        .iter()
        .any(|block| !block.chronology.bitmap.is_empty() || !block.chronology.jumps.is_empty());
    assert!(has_chronology);
}

#[test]
fn test_indexer_with_empty_entries() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    let data = b"\n\n\n";
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(4096u32).into(),
            delimiter: Delimiter::Newline,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Empty entries should be counted as invalid
    assert!(index.source.stat.entries_invalid > 0);
}

#[test]
fn test_indexer_json_delimiter_with_nested_objects() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    let data = include_bytes!("testdata/nested_json.jsonl");
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(4096u32).into(),
            delimiter: Delimiter::Json,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Should correctly identify 2 top-level objects
    assert_eq!(index.source.stat.entries_valid, 2);
}

#[test]
fn test_indexer_auto_delimiter_skips_continuation_lines() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    // Lines starting with } should be treated as continuation
    let data = b"line1\n}continuation\nline2";
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(4096u32).into(),
            delimiter: Delimiter::PrettyCompatible,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Should have 2 entries: first multi-line entry and line2
    assert_eq!(index.source.stat.entries_valid + index.source.stat.entries_invalid, 2);
}

#[test]
fn test_indexer_with_mixed_valid_invalid_entries() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    let data = include_bytes!("testdata/mixed_valid_invalid.log");
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(4096u32).into(),
            delimiter: Delimiter::Newline,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Should have 2 valid and 1 invalid entry
    assert_eq!(index.source.stat.entries_valid, 2);
    assert_eq!(index.source.stat.entries_invalid, 1);
}

#[test]
fn test_indexer_large_entries_across_blocks() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    // Create data larger than buffer size to force multiple blocks
    let entry = br#"{"ts":"2024-01-01T00:00:00Z","msg":"data"}"#;
    let mut data = Vec::new();
    for _ in 0..100 {
        data.extend_from_slice(entry);
        data.push(b'\n');
    }
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(&data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(1024u32).into(),
            delimiter: Delimiter::Newline,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Should have multiple blocks
    assert!(index.source.blocks.len() > 1);

    // Total entries across all blocks should be 100
    let total_entries: u64 = index
        .source
        .blocks
        .iter()
        .map(|b| b.stat.entries_valid + b.stat.entries_invalid)
        .sum();
    assert_eq!(total_entries, 100);
}

#[test]
fn test_indexer_long_entry_ending_on_buffer_boundary() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    // An unterminated entry too large to be read at once, ending right after a whole buffer
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(&[b'x'; 2048]).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(1024u32).into(),
            max_message_size: nonzero!(1024u32).into(),
            delimiter: Delimiter::Newline,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Each part is a block, and the empty last part adds none
    let sizes: Vec<_> = index.source.blocks.iter().map(|b| b.size).collect();
    assert_eq!(sizes, vec![1024, 1024]);
    assert_eq!(index.source.stat.entries_invalid, 2);
}

// A whitespace-only line does not join the logfmt record before it, also when it ends the file without a trailing
// newline, so the records are indexed as valid (spec 006, Auto-Detection). Indexes cached before this rule miss the
// first record, so the index version changed.
#[rstest]
#[case::between(&b"ts=2024-01-01T00:00:00Z level=info msg=a\n   \nts=2024-01-01T00:00:01Z level=info msg=b\n"[..], 2)]
#[case::at_end(&b"ts=2024-01-01T00:00:00Z level=info msg=a\n   "[..], 1)]
fn test_indexer_whitespace_only_line_after_logfmt_record(#[case] data: &[u8], #[case] valid: u64) {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            delimiter: Delimiter::PrettyCompatible,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    assert_eq!(index.source.stat.entries_valid, valid);
}

#[test]
fn test_chronology_bitmap_structure() {
    use crate::scanning::Delimiter;

    let fs = vfs::mem::FileSystem::new();

    // Create enough unsorted entries to test bitmap structure (more than 64)
    let mut data = Vec::new();
    for i in (0..100).rev() {
        let entry = format!("{{\"ts\":\"2024-01-01T00:00:{:02}Z\",\"msg\":\"entry{}\"}}\n", i, i);
        data.extend_from_slice(entry.as_bytes());
    }
    let mut file = fs.create(&PathBuf::from("test.log")).unwrap();
    file.write_all(&data).unwrap();

    let indexer = Indexer::new(
        1,
        PathBuf::from("/tmp/cache"),
        IndexerSettings {
            buffer_size: nonzero!(16384u32).into(),
            delimiter: Delimiter::Newline,
            ..IndexerSettings::with_fs(fs)
        },
    );

    let index = indexer.index(&PathBuf::from("test.log")).unwrap();

    // Verify unsorted flag is set
    assert_eq!(index.source.stat.flags & schema::FLAG_UNSORTED, schema::FLAG_UNSORTED);

    // Check chronology structure
    for block in &index.source.blocks {
        if block.stat.entries_valid > 64 {
            // Should have multiple bitmap entries for >64 entries
            assert!(block.chronology.bitmap.len() >= 2);
        }
    }
}

#[test]
fn test_indexer_delimiter_in_settings() {
    use crate::scanning::Delimiter;

    // Test that delimiter from settings is properly used
    let settings_json = IndexerSettings {
        buffer_size: nonzero!(1024u32).into(),
        delimiter: Delimiter::Json,
        ..IndexerSettings::with_fs(vfs::mem::FileSystem::new())
    };

    let settings_auto = IndexerSettings {
        buffer_size: nonzero!(1024u32).into(),
        delimiter: Delimiter::PrettyCompatible,
        ..IndexerSettings::with_fs(vfs::mem::FileSystem::new())
    };

    // Verify delimiter is stored correctly
    assert_eq!(settings_json.delimiter, Delimiter::Json);
    assert_eq!(settings_auto.delimiter, Delimiter::PrettyCompatible);
}
