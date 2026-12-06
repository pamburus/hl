// std imports
use std::{
    cmp::min,
    convert::TryInto,
    fs::{self, File, Metadata},
    io::{self, BufRead, BufReader, Cursor, Read, Seek, SeekFrom, Write, stdin},
    mem::size_of_val,
    ops::{Deref, Range},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
};

// third-party imports
use deko::{Format, bufread::AnyDecoder};

// local imports
use crate::{
    Delimit,
    error::Result,
    index::{Index, Indexer, SourceBlock, SourceMetadata},
    iox::ReadFill,
    replay::{ReplayBufCreator, ReplayBufReader, ReplaySeekReader},
    scanning::{Delimiter, Lookahead, Search},
    tee::TeeReader,
    vfs::{FileSystem, LocalFileSystem},
    xerr::HighlightQuoted,
};

// ---

pub type SequentialStream = Box<dyn ReadMeta + Send + Sync>;
pub type RandomAccessStream = Box<dyn ReadSeekMeta + Send + Sync>;

// ---

/// Decodes input while preserving the bytes already buffered during format detection.
pub(crate) struct InputDecoder<R: Read>(AnyDecoder<BufReader<RetryInterrupted<R>>>);

impl<R: Read> InputDecoder<R> {
    pub(crate) fn new(source: R) -> Self {
        Self(AnyDecoder::new(BufReader::new(RetryInterrupted(source))))
    }

    fn kind(&mut self) -> io::Result<Format> {
        self.0.kind()
    }

    pub(crate) fn source_mut(&mut self) -> &mut impl Read {
        self.0.get_mut()
    }
}

impl<R: Read> Read for InputDecoder<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let n = self.0.read(buf)?;
        // Deko can return the detection prefix by itself. Include any buffered plain
        // bytes so a live scanner can see a continuation after a trailing newline.
        if n == buf.len() || self.0.get_ref().buffer().is_empty() || self.kind()? != Format::Verbatim {
            return Ok(n);
        }
        let source = self.0.get_mut();
        let extra = min(buf.len() - n, source.buffer().len());
        buf[n..n + extra].copy_from_slice(&source.buffer()[..extra]);
        source.consume(extra);
        Ok(n + extra)
    }
}

struct RetryInterrupted<R>(R);

impl<R: Read> Read for RetryInterrupted<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        // Retry at the source so an interruption cannot leave deko's detector without its reader.
        loop {
            match self.0.read(buf) {
                Err(err) if err.kind() == io::ErrorKind::Interrupted => continue,
                result => return result,
            }
        }
    }
}

// ---

/// The path to an input file.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct InputPath {
    pub original: PathBuf,
    pub canonical: PathBuf,
}

impl InputPath {
    /// Creates a new input path.
    pub fn new(original: PathBuf, canonical: PathBuf) -> Self {
        Self { original, canonical }
    }

    /// Resolves the canonical path for the given path.
    pub fn resolve(original: PathBuf) -> io::Result<Self> {
        Self::resolve_with_fs(original, LocalFileSystem)
    }

    /// Resolves the canonical path for the given path using the specified file system.
    pub fn resolve_with_fs<FS: FileSystem>(original: PathBuf, fs: FS) -> io::Result<Self> {
        let canonical = fs.canonicalize(&original).map_err(|e| {
            io::Error::new(
                e.kind(),
                format!("failed to resolve path for {}: {}", original.hlq(), e),
            )
        })?;

        Ok(Self { original, canonical })
    }

    /// Returns the name of the file as shown to the user.
    pub fn name(&self) -> String {
        self.original.to_string_lossy().into_owned()
    }

    /// Creates an ephemeral path.
    pub fn ephemeral(original: PathBuf) -> Self {
        Self {
            original: original.clone(),
            canonical: original,
        }
    }
}

impl TryFrom<PathBuf> for InputPath {
    type Error = io::Error;

    fn try_from(original: PathBuf) -> io::Result<Self> {
        Self::resolve(original)
    }
}

// ---

/// A reference to an input file or stdin.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum InputReference {
    Stdin,
    File(InputPath),
}

impl InputReference {
    /// Preliminarily opens the input file to ensure it exists and is readable
    /// and protect it from being suddenly deleted while we need it.
    pub fn hold(&self) -> io::Result<InputHolder> {
        self.hold_with(&fsio::OpenOptions::new())
    }

    /// Holds the input as [`InputReference::hold`] does, opening the file with `options`.
    pub fn hold_with(&self, options: &fsio::OpenOptions) -> io::Result<InputHolder> {
        match self {
            Self::Stdin => Ok(InputHolder { held: Held::Stdin }),
            Self::File(path) => {
                let file = options.open(&path.canonical).map_err(|e| match e.kind() {
                    io::ErrorKind::IsADirectory => {
                        io::Error::new(e.kind(), format!("{} is a directory", self.description()))
                    }
                    _ => self.open_error(&e),
                })?;

                Ok(InputHolder {
                    held: Held::File(path.clone(), file),
                })
            }
        }
    }

    /// Completely opens the input for reading.
    /// This includes decoding compressed files if needed.
    pub fn open(&self) -> io::Result<Input> {
        self.hold()?.open()
    }

    /// Returns a description of the input reference.
    pub fn description(&self) -> String {
        match self {
            Self::Stdin => "<stdin>".into(),
            Self::File(path) => format!("file {}", path.original.hlq()),
        }
    }

    /// Returns `e`, an error opening the input, with the input it is about, so that it is told apart from the others.
    fn open_error(&self, e: &io::Error) -> io::Error {
        io::Error::new(e.kind(), format!("failed to open {}: {}", self.description(), e))
    }

    /// Returns `e`, an error following the input, with the input it is about, so that it is told apart from the others.
    pub fn follow_error(&self, e: &io::Error) -> io::Error {
        io::Error::new(e.kind(), format!("failed to follow {}: {e}", self.description()))
    }

    /// Returns the name of the input as shown to the user.
    pub fn name(&self) -> String {
        match self {
            Self::Stdin => "<stdin>".to_owned(),
            Self::File(path) => path.name(),
        }
    }

    #[inline]
    fn path(&self) -> Option<&PathBuf> {
        match self {
            Self::Stdin => None,
            Self::File(path) => Some(&path.canonical),
        }
    }
}

// ---

/// Describes an input of a run, for the records that come from it.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct InputDescriptor {
    /// The position of the input in the list of inputs.
    pub index: usize,
    /// The name of the input as shown to the user.
    pub name: String,
}

impl InputDescriptor {
    /// Creates a new input descriptor.
    pub fn new(index: usize, name: impl Into<String>) -> Self {
        Self {
            index,
            name: name.into(),
        }
    }
}

impl From<(usize, String)> for InputDescriptor {
    /// Creates a descriptor from an index and a name, as produced by enumerating input names.
    fn from((index, name): (usize, String)) -> Self {
        Self::new(index, name)
    }
}

impl<'a> From<(usize, &'a InputReference)> for InputDescriptor {
    /// Creates a descriptor from an index and an input reference, as produced by enumerating inputs.
    fn from((index, input): (usize, &'a InputReference)) -> Self {
        (index, input.name()).into()
    }
}

impl<'a> From<(usize, &'a InputHolder)> for InputDescriptor {
    /// Creates a descriptor from an index and an input holder, as produced by enumerating inputs.
    fn from((index, input): (usize, &'a InputHolder)) -> Self {
        (index, input.held.name()).into()
    }
}

// ---

/// Meta information about the input.
pub trait Meta {
    fn metadata(&self) -> io::Result<Option<Metadata>>;
}

impl<T: Meta> Meta for &T {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        (*self).metadata()
    }
}

impl<T: Meta> Meta for &mut T {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        (**self).metadata()
    }
}

impl Meta for fs::File {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        self.metadata().map(Some)
    }
}

impl Meta for io::Stdin {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        Ok(None)
    }
}

impl<T> Meta for Cursor<T> {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        Ok(None)
    }
}

impl<T: Meta> Meta for Mutex<T> {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        self.lock()
            .map_err(|_| io::Error::other("metadata lock is poisoned"))?
            .metadata()
    }
}

// ---

/// What an [`InputHolder`] holds of its input, together with the input it is of.
enum Held {
    /// The standard input, which is opened only once it is read.
    Stdin,
    /// A file held open by [`InputReference::hold`] or [`InputReference::hold_with`].
    File(InputPath, File),
    /// A file that is opened only once the input is.
    Pending(InputPath),
    /// A stream given as is, which is read in place of the input it refers to.
    Stream(InputReference, RandomAccessStream),
}

impl Held {
    /// Builds a reference to the input this is of.
    fn reference(&self) -> InputReference {
        match self {
            Self::Stdin => InputReference::Stdin,
            Self::File(path, _) | Self::Pending(path) => InputReference::File(path.clone()),
            Self::Stream(reference, _) => reference.clone(),
        }
    }

    /// Returns the name of the input this is of, as shown to the user.
    fn name(&self) -> String {
        match self {
            Self::Stdin => InputReference::Stdin.name(),
            Self::File(path, _) | Self::Pending(path) => path.name(),
            Self::Stream(reference, _) => reference.name(),
        }
    }

    /// Opens the input for reading.
    /// This includes decoding compressed files if needed.
    fn open(self) -> io::Result<Input> {
        let (reference, stream) = match self {
            Self::Stdin => (InputReference::Stdin, Stream::Sequential(Box::new(stdin()))),
            Self::File(path, file) => {
                let reference = InputReference::File(path);
                let stream = Self::file_stream(&reference, file)?;
                (reference, stream)
            }
            Self::Pending(path) => return InputReference::File(path).open(),
            Self::Stream(reference, stream) => {
                let stream = match reference {
                    InputReference::Stdin => Stream::Sequential(Stream::RandomAccess(stream).into_sequential()),
                    InputReference::File(_) => Stream::RandomAccess(stream),
                };
                (reference, stream)
            }
        };
        Ok(Input::new(reference, stream))
    }

    /// Returns the stream of `file`, with random access only to a regular file.
    ///
    /// A pipe or a device on Windows can be sought with no effect, so what is read from it to detect its format would
    /// be lost once the stream is sought back.
    ///
    /// The stream of any other file has no metadata, so it is indexed in memory: its size and modification time do not
    /// change with what it gives, so they cannot tell whether an index saved earlier still describes it.
    fn file_stream(reference: &InputReference, file: fs::File) -> io::Result<Stream> {
        Ok(if fsio::is_regular_file(&file).map_err(|e| reference.open_error(&e))? {
            Stream::RandomAccess(Box::new(file))
        } else {
            Stream::Sequential(Box::new(file.with_metadata(None)))
        })
    }

    /// Prepares the held `file` to be followed from its last `entries` entries.
    ///
    /// A regular file is read from where its last entries start, unless it is compressed, which is decoded from its
    /// start. Any other file, such as a FIFO, a device or a Windows named pipe, is decoded from where it is.
    fn follow_file(path: InputPath, file: File, entries: u64, delimiter: Delimiter) -> io::Result<Following> {
        // A link is followed as given, so that it is resolved again once it points at another file, as with `tail -F`.
        // A named pipe tells it is a file on Windows, so the type of its handle tells it apart.
        if !fsio::is_regular_file(&file)? {
            return Ok(Following::File {
                path: path.original,
                file,
                start: 0,
                decode: true,
            });
        }
        let original = path.original.clone();
        // The clone shares the position of the file, so it is where the tail starts.
        let mut clone = file.try_clone()?;
        let mut input = Self::File(path, file).open()?.tail(entries, delimiter)?;
        let position = input.position()?;
        // A compressed file is decoded as a sequential stream, from its start.
        let decode = matches!(input.stream, Stream::Sequential(_));
        drop(input);
        let start = if decode {
            clone.seek(SeekFrom::Start(0))?
        } else {
            position
        };
        Ok(Following::File {
            path: original,
            file: clone,
            start,
            decode,
        })
    }
}

/// How an input is read when it is followed.
pub enum Following {
    /// A stream given as is, at its last entries, which is read once to its end.
    Once(Input),
    /// The standard input, which is decoded as it is read.
    Stdin,
    /// A file held open, read from `start`, and decoded if `decode` is set.
    File {
        path: PathBuf,
        file: File,
        start: u64,
        decode: bool,
    },
    /// A file that is waited for, and read from its start once it can be opened.
    Waiting(PathBuf),
}

/// A holder of an input file.
/// It can be used to ensure the input file is not suddenly deleting while it is needed.
pub struct InputHolder {
    held: Held,
}

impl InputHolder {
    /// Creates a new input holder, which holds `stream` if it is given, or nothing yet otherwise.
    pub fn new(reference: InputReference, stream: Option<RandomAccessStream>) -> Self {
        let held = match (reference, stream) {
            (reference, Some(stream)) => Held::Stream(reference, stream),
            (InputReference::Stdin, None) => Held::Stdin,
            (InputReference::File(path), None) => Held::Pending(path),
        };
        Self { held }
    }

    /// Prepares the input to be followed from its last `entries` entries, and returns it with a reference to it.
    ///
    /// An error preparing a held file tells it is about following it.
    pub fn into_follow(self, entries: u64, delimiter: Delimiter) -> io::Result<(InputReference, Following)> {
        let reference = self.held.reference();
        let following = match self.held {
            held @ Held::Stream(..) => Following::Once(held.open()?.tail(entries, delimiter)?),
            Held::Stdin => Following::Stdin,
            Held::File(path, file) => {
                Held::follow_file(path, file, entries, delimiter).map_err(|e| reference.follow_error(&e))?
            }
            Held::Pending(path) => Following::Waiting(path.original),
        };
        Ok((reference, following))
    }

    /// Opens the input file for reading.
    /// This includes decoding compressed files if needed.
    pub fn open(self) -> io::Result<Input> {
        self.held.open()
    }

    /// Indexes the input file and returns IndexedInput that can be used to access the data in random order.
    pub fn index<FS>(self, indexer: &Indexer<FS>, delimiter: Delimiter) -> Result<IndexedInput>
    where
        FS: FileSystem + Sync,
        FS::Metadata: SourceMetadata,
    {
        self.open()?.indexed(indexer, delimiter)
    }
}

/// Represents already opened and decoded input file or stdin.
pub struct Input {
    pub reference: InputReference,
    pub stream: Stream,
}

impl Input {
    /// The size of the blocks the end of a file is read in to find its last entries.
    const TAIL_BLOCK_SIZE: usize = 64 * 1024;

    fn new(reference: InputReference, stream: Stream) -> Self {
        Self {
            reference: reference.clone(),
            stream: stream.verified().decoded().tagged(reference),
        }
    }

    /// Indexes the input file and returns IndexedInput that can be used to access the data in random order.
    pub fn indexed<FS>(self, indexer: &Indexer<FS>, delimiter: Delimiter) -> Result<IndexedInput>
    where
        FS: FileSystem + Sync,
        FS::Metadata: SourceMetadata,
    {
        IndexedInput::from_stream(self.reference, self.stream, delimiter, indexer)
    }

    /// Opens the file for reading.
    /// This includes decoding compressed files if needed.
    pub fn open(path: &Path) -> io::Result<Self> {
        InputReference::File(path.to_path_buf().try_into()?).open()
    }

    /// Opens the stdin for reading.
    pub fn stdin() -> io::Result<Self> {
        InputReference::Stdin.open()
    }

    /// Returns the byte position reading starts from, so it must be called before reading.
    /// A sequential stream is never seeked, so it is taken to start from zero.
    pub fn position(&mut self) -> io::Result<u64> {
        match &mut self.stream {
            Stream::Sequential(_) => Ok(0),
            Stream::RandomAccess(stream) => stream.stream_position(),
        }
    }

    /// Seeks to the last `entries` entries of the input.
    pub fn tail(mut self, entries: u64, delimiter: Delimiter) -> io::Result<Self> {
        match &mut self.stream {
            Stream::Sequential(_) => (),
            Stream::RandomAccess(stream) => Self::seek_tail(stream, entries, delimiter)?,
        }
        Ok(self)
    }

    /// A file that cannot be seeked from its end, as in procfs, or that is shorter than its size, as in sysfs, is read
    /// from its start to find its last entries, as `tail` does for a file whose size it cannot rely on.
    fn seek_tail(stream: &mut RandomAccessStream, entries: u64, delimiter: Delimiter) -> io::Result<()> {
        let pos = match Self::tail_position(stream, entries, delimiter.clone()) {
            Ok(pos) => pos,
            Err(err) if matches!(err.kind(), io::ErrorKind::InvalidInput | io::ErrorKind::UnexpectedEof) => {
                stream.seek(SeekFrom::Start(0))?;
                let mut data = Vec::new();
                stream.read_to_end(&mut data)?;
                Self::tail_position(&mut Cursor::new(data), entries, delimiter)?
            }
            Err(err) => return Err(err),
        };
        stream.seek(SeekFrom::Start(pos))?;
        Ok(())
    }

    /// Returns the position of the last `entries` entries of `stream`, found by reading it backwards from its end.
    fn tail_position<S: Read + Seek>(stream: &mut S, entries: u64, delimiter: Delimiter) -> io::Result<u64> {
        Self::tail_position_in_blocks(stream, entries, delimiter, &mut [0; Self::TAIL_BLOCK_SIZE])
    }

    /// Returns the position of the last `entries` entries of `stream`, found by reading it backwards from its end in
    /// blocks of the size of `scratch`.
    fn tail_position_in_blocks<S: Read + Seek>(
        stream: &mut S,
        entries: u64,
        delimiter: Delimiter,
        scratch: &mut [u8],
    ) -> io::Result<u64> {
        let searcher = delimiter.into_searcher();
        let mut count: u64 = 0;
        let mut pos = stream.seek(SeekFrom::End(0))?;
        let file_size = pos;
        // Describes the data after the block, which decides on a delimiter that the block ends with.
        let mut after = Lookahead::End;
        while pos != 0 {
            let n = min(scratch.len() as u64, pos);
            pos -= n;
            pos = stream.seek(SeekFrom::Start(pos))?;
            let bn = n as usize;
            let buf = scratch[..bn].as_mut();

            stream.read_exact(buf)?;

            let mut r = bn;
            // The slice is followed by the data that `after` describes until a delimiter is found, and then ends
            // right before it, even when the delimiter starts at the end of the block.
            let mut next = &after;
            while let Some(i) = searcher.search_r_within(&buf[..r], pos == 0, next) {
                next = &Lookahead::End;
                // Skip trailing delimiter at EOF
                if pos + i.end as u64 == file_size {
                    r = i.start;
                    continue;
                }
                count += 1;
                if count == entries {
                    return Ok(pos + i.end as u64);
                }
                r = i.start;
            }

            after = searcher.lookahead(&buf[..r], next);
        }
        Ok(pos)
    }
}

// ---

/// Stream of input data.
/// It can be either sequential or supporting random access.
pub enum Stream {
    Sequential(SequentialStream),
    RandomAccess(RandomAccessStream),
}

impl Stream {
    /// Verifies if the stream supports random access.
    /// If not, converts it to a sequential stream.
    pub fn verified(self) -> Self {
        match self {
            Self::Sequential(stream) => Self::Sequential(Box::new(PipeStream(stream))),
            Self::RandomAccess(stream) => {
                let mut stream = stream;
                if stream.stream_position().is_err() {
                    Self::Sequential(Box::new(PipeStream(stream)))
                } else {
                    Self::RandomAccess(stream)
                }
            }
        }
    }

    /// Decodes the stream if needed.
    pub fn decoded(self) -> Self {
        match self {
            Self::Sequential(stream) => {
                let meta = stream.metadata().ok().flatten();
                Self::Sequential(Box::new(InputDecoder::new(stream).with_metadata(meta)))
            }
            Self::RandomAccess(mut stream) => {
                if let Ok(size) = stream.stream_position() {
                    log::debug!("detecting format of random access stream");
                    let meta = stream.metadata().ok().flatten();
                    let kind = InputDecoder::new(&mut stream).kind().ok();
                    log::debug!("format detected: {:?}", &kind);
                    stream.seek(SeekFrom::Start(size)).ok();
                    match kind {
                        Some(Format::Verbatim) => {
                            return Self::RandomAccess(stream);
                        }
                        Some(_) => {
                            log::debug!("creating decoder");
                            let dec = InputDecoder::new(stream);
                            log::debug!("decoder created");
                            return Self::Sequential(Box::new(dec.with_metadata(meta)));
                        }
                        None => (),
                    }
                }
                Self::Sequential(Box::new(stream))
            }
        }
    }

    /// Converts the stream to a sequential stream.
    pub fn as_sequential(&mut self) -> StreamOver<&mut (dyn ReadMeta + Send + Sync)> {
        match self {
            Self::Sequential(stream) => StreamOver(stream),
            Self::RandomAccess(stream) => StreamOver(stream),
        }
    }

    /// Converts the stream to a sequential stream.
    pub fn into_sequential(self) -> SequentialStream {
        match self {
            Self::Sequential(stream) => stream,
            Self::RandomAccess(stream) => Box::new(StreamOver(stream)),
        }
    }

    /// Adds context to the returned errors.
    pub fn tagged(self, reference: InputReference) -> Self {
        match self {
            Self::Sequential(stream) => Self::Sequential(Box::new(TaggedStream { reference, stream })),
            Self::RandomAccess(stream) => Self::RandomAccess(Box::new(TaggedStream { reference, stream })),
        }
    }
}

impl Read for Stream {
    #[inline]
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        match self {
            Self::Sequential(stream) => stream.read(buf),
            Self::RandomAccess(stream) => stream.read(buf),
        }
    }
}

impl Meta for Stream {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        match self {
            Self::Sequential(stream) => stream.metadata(),
            Self::RandomAccess(stream) => stream.metadata(),
        }
    }
}

// ---

/// A sequential stream, such as a pipe, which also ends once the server of a named pipe disconnects it (see
/// [`fsio::end_of_pipe`]).
struct PipeStream<R>(R);

impl<R: Read> Read for PipeStream<R> {
    #[inline]
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        fsio::end_of_pipe(self.0.read(buf))
    }
}

impl<R: Meta> Meta for PipeStream<R> {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        self.0.metadata()
    }
}

// ---

/// A wrapper around a stream that adds context to the returned errors.
pub struct TaggedStream<R> {
    reference: InputReference,
    stream: R,
}

impl<R> TaggedStream<R> {
    /// Returns `stream`, whose errors name the input of `reference`.
    pub fn new(reference: InputReference, stream: R) -> Self {
        Self { reference, stream }
    }
}

impl<R> Deref for TaggedStream<R> {
    type Target = R;

    #[inline]
    fn deref(&self) -> &Self::Target {
        &self.stream
    }
}

impl<R: Read> Read for TaggedStream<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.stream.read(buf).map_err(|e| {
            io::Error::new(
                e.kind(),
                format!("failed to read {}: {}", self.reference.description(), e),
            )
        })
    }
}

impl<R: Seek> Seek for TaggedStream<R> {
    fn seek(&mut self, pos: SeekFrom) -> io::Result<u64> {
        self.stream.seek(pos).map_err(|e| {
            io::Error::new(
                e.kind(),
                format!("failed to seek {}: {}", self.reference.description(), e),
            )
        })
    }
}

impl<R: Meta> Meta for TaggedStream<R> {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        self.stream.metadata()
    }
}

// ---

pub struct IndexedInput {
    pub reference: InputReference,
    pub stream: Mutex<RandomAccessStream>,
    pub delimiter: Delimiter,
    pub index: Index,
}

impl IndexedInput {
    #[inline]
    fn new(reference: InputReference, stream: RandomAccessStream, delimiter: Delimiter, index: Index) -> Self {
        Self {
            reference,
            stream: Mutex::new(stream),
            delimiter,
            index,
        }
    }

    /// Opens the input file and indexes it.
    pub fn open<FS>(path: &Path, indexer: &Indexer<FS>, delimiter: Delimiter) -> Result<Self>
    where
        FS: FileSystem + Sync,
        FS::Metadata: SourceMetadata,
    {
        InputReference::File(PathBuf::from(path).try_into()?)
            .hold()?
            .index(indexer, delimiter)
    }

    /// Converts the input to blocks.
    pub fn into_blocks(self) -> Blocks<IndexedInput, impl Iterator<Item = usize>> {
        let n = self.index.source().blocks.len();
        Blocks::new(Arc::new(self), 0..n)
    }

    fn from_stream<FS>(
        reference: InputReference,
        stream: Stream,
        delimiter: Delimiter,
        indexer: &Indexer<FS>,
    ) -> Result<Self>
    where
        FS: FileSystem + Sync,
        FS::Metadata: SourceMetadata,
    {
        let (stream, index) = Self::index_stream(&reference, stream, indexer)?;
        Ok(Self::new(reference, stream, delimiter, index))
    }

    fn index_stream<FS>(
        reference: &InputReference,
        stream: Stream,
        indexer: &Indexer<FS>,
    ) -> Result<(RandomAccessStream, Index)>
    where
        FS: FileSystem + Sync,
        FS::Metadata: SourceMetadata,
    {
        log::info!("indexing {}", reference.description());

        if let (Some(path), Some(meta)) = (reference.path(), stream.metadata()?) {
            match stream {
                Stream::Sequential(stream) => Self::index_sequential_stream(path, &meta, stream, indexer),
                Stream::RandomAccess(stream) => Self::index_random_access_stream(path, &meta, stream, indexer),
            }
        } else {
            let mut tee = TeeReader::new(stream, ReplayBufCreator::new());
            let index = indexer.index_in_memory(&mut tee)?;
            let buf = tee.into_writer().result()?;
            let stream = Box::new(ReplayBufReader::new(buf).with_metadata(None));

            Ok((stream, index))
        }
    }

    fn index_random_access_stream<FS>(
        path: &Path,
        meta: &Metadata,
        mut stream: RandomAccessStream,
        indexer: &Indexer<FS>,
    ) -> Result<(RandomAccessStream, Index)>
    where
        FS: FileSystem + Sync,
        FS::Metadata: SourceMetadata,
    {
        let position = stream.stream_position()?;
        let index = indexer.index_stream(&mut stream, path, meta)?;

        stream.seek(SeekFrom::Start(position))?;

        Ok((stream, index))
    }

    fn index_sequential_stream<FS>(
        path: &Path,
        meta: &Metadata,
        stream: SequentialStream,
        indexer: &Indexer<FS>,
    ) -> Result<(RandomAccessStream, Index)>
    where
        FS: FileSystem + Sync,
        FS::Metadata: SourceMetadata,
    {
        let mut tee = TeeReader::new(stream, ReplayBufCreator::new());
        let index = indexer.index_stream(&mut tee, path, meta)?;
        let meta = meta.clone();

        let stream: RandomAccessStream = if tee.processed() == 0 {
            Box::new(ReplaySeekReader::new(tee.into_reader()).with_metadata(Some(meta)))
        } else {
            let buf = tee.into_writer().result()?;
            Box::new(ReplayBufReader::new(buf).with_metadata(Some(meta)))
        };

        Ok((stream, index))
    }
}

// ---

pub struct Blocks<I, II> {
    input: Arc<I>,
    indexes: II,
}

impl<II: Iterator<Item = usize>> Blocks<IndexedInput, II> {
    #[inline]
    pub fn new(input: Arc<IndexedInput>, indexes: II) -> Self {
        Self { input, indexes }
    }

    pub fn sorted(self) -> Blocks<IndexedInput, impl Iterator<Item = usize>> {
        let (input, indexes) = (self.input, self.indexes);
        let mut indexes: Vec<_> = indexes.collect();
        indexes.sort_by_key(|&i| input.index.source().blocks[i].stat.ts_min_max);
        Blocks::new(input, indexes.into_iter())
    }
}

impl<II: Iterator<Item = usize>> Iterator for Blocks<IndexedInput, II> {
    type Item = Block<IndexedInput>;

    #[inline]
    fn next(&mut self) -> Option<Self::Item> {
        self.indexes.next().map(|i| Block::new(self.input.clone(), i))
    }

    #[inline]
    fn size_hint(&self) -> (usize, Option<usize>) {
        self.indexes.size_hint()
    }

    #[inline]
    fn count(self) -> usize {
        self.indexes.count()
    }

    #[inline]
    fn nth(&mut self, n: usize) -> Option<Self::Item> {
        self.indexes.nth(n).map(|i| Block::new(self.input.clone(), i))
    }
}

// ---

pub struct Block<I> {
    input: Arc<I>,
    index: usize,
}

impl Block<IndexedInput> {
    #[inline]
    pub fn new(input: Arc<IndexedInput>, index: usize) -> Self {
        Self { input, index }
    }

    #[inline]
    pub fn into_entries(self) -> Result<BlockEntries<IndexedInput>> {
        BlockEntries::new(self)
    }

    #[inline]
    pub fn offset(&self) -> u64 {
        self.source_block().offset
    }

    #[inline]
    pub fn size(&self) -> u32 {
        self.source_block().size
    }

    #[inline]
    pub fn source_block(&self) -> &SourceBlock {
        &self.input.index.source().blocks[self.index]
    }

    #[inline]
    pub fn entries_valid(&self) -> u64 {
        self.source_block().stat.entries_valid
    }
}

// ---

pub struct BlockEntries<I> {
    searcher: Arc<dyn Search>,
    block: Block<I>,
    buf: Arc<Vec<u8>>,
    total: usize,
    current: usize,
    byte: usize,
    jump: usize,
}

impl BlockEntries<IndexedInput> {
    pub fn new(mut block: Block<IndexedInput>) -> Result<Self> {
        let (buf, total) = {
            let block = &mut block;
            let mut buf = Vec::new();
            let source_block = block.source_block();
            buf.resize(source_block.size.try_into()?, 0);
            let mut stream = block
                .input
                .stream
                .lock()
                .map_err(|_| io::Error::other("input stream lock is poisoned"))?;
            stream.seek(SeekFrom::Start(source_block.offset))?;
            stream.read_fill(&mut buf)?;
            let total = (source_block.stat.entries_valid + source_block.stat.entries_invalid).try_into()?;
            (buf, total)
        };
        Ok(Self {
            searcher: block.input.delimiter.clone().into_searcher(),
            block,
            buf: Arc::new(buf),
            total,
            current: 0,
            byte: 0,
            jump: 0,
        })
    }
}

impl Iterator for BlockEntries<IndexedInput> {
    type Item = BlockEntry;

    fn next(&mut self) -> Option<Self::Item> {
        if self.current >= self.total {
            return None;
        }
        let block = self.block.source_block();
        let bitmap = &block.chronology.bitmap;

        if !bitmap.is_empty() {
            let k = 8 * size_of_val(&bitmap[0]);
            let n = self.current / k;
            let m = self.current % k;
            if m == 0 {
                let offsets = block.chronology.offsets[n];
                self.byte = offsets.bytes as usize;
                self.jump = offsets.jumps as usize;
            }
            if bitmap[n] & (1 << m) != 0 {
                self.byte = block.chronology.jumps[self.jump] as usize;
                self.jump += 1;
            }
        }
        let s = &self.buf[self.byte..];
        let l = self.searcher.search_l(s, true).map_or(s.len(), |i| i.end);
        let offset = self.byte;
        self.byte += l;
        self.current += 1;

        Some(BlockEntry::new(self.buf.clone(), offset..offset + l))
    }

    #[inline]
    fn size_hint(&self) -> (usize, Option<usize>) {
        let count = self.total - self.current;
        (count, Some(count))
    }

    #[inline]
    fn count(self) -> usize {
        self.size_hint().0
    }
}

// ---

pub struct BlockEntry {
    buf: Arc<Vec<u8>>,
    range: Range<usize>,
}

impl BlockEntry {
    #[inline]
    pub fn new(buf: Arc<Vec<u8>>, range: Range<usize>) -> Self {
        Self { buf, range }
    }

    #[inline]
    pub fn bytes(&self) -> &[u8] {
        &self.buf[self.range.clone()]
    }

    #[inline]
    pub fn offset(&self) -> usize {
        self.range.start
    }

    #[inline]
    pub fn len(&self) -> usize {
        self.range.end - self.range.start
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        self.range.start == self.range.end
    }
}

// ---

pub struct ConcatReader<I> {
    iter: I,
    item: Option<Input>,
}

impl<I> ConcatReader<I> {
    #[inline]
    pub fn new(iter: I) -> Self {
        Self { iter, item: None }
    }
}

impl<I> Read for ConcatReader<I>
where
    I: Iterator<Item = io::Result<Input>>,
{
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        loop {
            let input = match &mut self.item {
                Some(input) => input,
                None => match self.iter.next() {
                    Some(result) => self.item.insert(result?),
                    None => return Ok(0),
                },
            };
            let n = input.stream.read(buf).map_err(|e| {
                io::Error::new(
                    e.kind(),
                    format!("failed to read {}: {}", input.reference.description(), e),
                )
            })?;
            if n != 0 {
                return Ok(n);
            }
            self.item = None;
        }
    }
}

// ---

pub trait ReadSeek: Read + Seek {}
pub trait ReadSeekMeta: ReadSeek + Meta {}
pub trait ReadMeta: Read + Meta {}
pub trait BufReadSeek: BufRead + Seek {}

impl<T: Read + Seek> ReadSeek for T {}

impl<T: Read + Seek + Meta> ReadSeekMeta for T {}

impl<T: Read + Meta> ReadMeta for T {}

impl<T: Meta + ?Sized> Meta for Box<T> {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        self.as_ref().metadata()
    }
}

pub struct StreamOver<T>(T);

impl<T> Deref for StreamOver<T> {
    type Target = T;

    #[inline]
    fn deref(&self) -> &Self::Target {
        &self.0
    }
}

impl<T: Read> Read for StreamOver<T> {
    #[inline]
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.0.read(buf)
    }
}

impl<T: Seek> Seek for StreamOver<T> {
    #[inline]
    fn seek(&mut self, pos: SeekFrom) -> io::Result<u64> {
        self.0.seek(pos)
    }
}

impl<T: Meta> Meta for StreamOver<T> {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        self.0.metadata()
    }
}

// ---

trait WithMeta {
    fn with_metadata(self, meta: Option<Metadata>) -> WithMetadata<Self>
    where
        Self: Sized;
}

impl<T> WithMeta for T {
    #[inline]
    fn with_metadata(self, meta: Option<Metadata>) -> WithMetadata<Self> {
        WithMetadata::new(self, meta)
    }
}

// ---

struct WithMetadata<T> {
    inner: T,
    meta: Option<Metadata>,
}

impl<T> WithMetadata<T> {
    #[inline]
    fn new(inner: T, meta: Option<Metadata>) -> Self {
        Self { inner, meta }
    }
}

impl<T: Read> Read for WithMetadata<T> {
    #[inline]
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.inner.read(buf)
    }
}

impl<T: Write> Write for WithMetadata<T> {
    #[inline]
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        self.inner.write(buf)
    }

    #[inline]
    fn flush(&mut self) -> io::Result<()> {
        self.inner.flush()
    }
}

impl<T: Seek> Seek for WithMetadata<T> {
    #[inline]
    fn seek(&mut self, pos: SeekFrom) -> io::Result<u64> {
        self.inner.seek(pos)
    }
}

impl<T> Meta for WithMetadata<T> {
    #[inline]
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        Ok(self.meta.clone())
    }
}

// ---

#[cfg(test)]
mod tests;
