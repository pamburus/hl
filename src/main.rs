// std imports
use std::{
    default::Default,
    io::{ErrorKind, IsTerminal, Write, stdin, stdout},
    path::PathBuf,
    process::ExitCode,
    sync::Arc,
    time::Duration,
};

// third-party imports
use chrono::Utc;
use clap::{CommandFactory, Parser};
use enumset::enum_set;
use enumset_ext::EnumSetExt;
use env_logger::{self as logger};
use pager::StartedPager;
use terminal_size::terminal_size_of;
use utf8_supported::{Utf8Support, utf8_supported};

// local imports
use hl::{
    Delimiter, IncludeExcludeKeyFilter, KeyMatchOptions, app, cli, config,
    datefmt::LinuxDateFormat,
    error::*,
    help,
    input::{InputHolder, InputPath, InputReference},
    output::{OutputDelimiter, OutputStream},
    pager::{PagerRole, PagerSelector, PagerWatcher},
    query::Query,
    settings::{AsciiModeOpt, InputInfo, Settings},
    signal::{SignalExitStatus, SignalHandler},
    stop::{Outcome, Stop},
    theme::Theme,
    timeparse::parse_time,
    timezone::Tz,
};
use lifecycle::AsyncDrop;

const HL_DEBUG_LOG: &str = "HL_DEBUG_LOG";
const HL_DEBUG_LOG_STYLE: &str = "HL_DEBUG_LOG_STYLE";

/// How close to each other interrupts have to come to be counted together.
const INTERRUPT_TIMEOUT: Duration = Duration::from_secs(1);

// ---

/// Returns the parsed options, or prints the help, the version or the usage error that parsing ended with and ends
/// the process with its exit code, as clap does, but through `stop`.
fn parsed<T>(result: std::result::Result<T, clap::Error>, stop: &Stop) -> T {
    match result {
        Ok(opt) => opt,
        Err(err) => {
            // A failed write, such as to a closed output, is ignored, as clap does.
            err.print().ok();
            stop.exit(u8::try_from(err.exit_code()).unwrap_or(2))
        }
    }
}

fn bootstrap(stop: &Stop) -> Result<Settings> {
    if std::env::var(HL_DEBUG_LOG).is_ok() {
        logger::Builder::from_env(logger::Env::new().filter(HL_DEBUG_LOG).write_style(HL_DEBUG_LOG_STYLE))
            .format_timestamp_micros()
            .init();
        log::debug!("logging initialized");
    } else {
        logger::Builder::new()
            .filter_level(log::LevelFilter::Error)
            .format_timestamp_millis()
            .init()
    }

    log::info!("hl {} started", env!("VERSION"));

    let opt = parsed(cli::BootstrapOpt::try_parse(), stop).args;

    let (offset, no_default_configs) = opt
        .config
        .iter()
        .rposition(|x| x.is_empty() || x == "-")
        .map(|x| (x + 1, true))
        .unwrap_or_default();
    let configs = &opt.config[offset..];

    let settings = config::at(configs).no_default(no_default_configs).load()?;
    config::global::initialize(settings.clone());

    Ok(settings)
}

fn run(stop: &Stop) -> Result<()> {
    // Signals are handled for the whole run, also while a pager shows the help or is waited for, so that a signal
    // always ends hl through `stop`. It is created first, so that it is dropped last. Until the options are parsed,
    // the first interrupt ends hl.
    let signals = SignalHandler::new(0, INTERRUPT_TIMEOUT, SignalExitStatus::Conventional, stop.clone())?;

    let settings = bootstrap(stop)?;

    let opt = parsed(cli::Opt::try_parse_from(wild::args()), stop);

    let color_supported = if stdout().is_terminal() {
        if let Err(err) = hl::enable_ansi_support() {
            eprintln!("failed to enable ansi support: {}", err);
            false
        } else {
            true
        }
    } else {
        false
    };

    // Configure color scheme.
    let color = if opt.color_always {
        cli::ColorOption::Always
    } else {
        opt.color
    };
    let use_colors = match color {
        cli::ColorOption::Auto => stdout().is_terminal() && color_supported,
        cli::ColorOption::Always => true,
        cli::ColorOption::Never => false,
    };

    let help_color = match use_colors {
        true => cli::ColorOption::Always,
        false => cli::ColorOption::Never,
    };

    let command = || cli::Opt::command().color(help_color);

    let paging = match opt.paging {
        cli::PagingOption::Auto => stdout().is_terminal(),
        cli::PagingOption::Always => true,
        cli::PagingOption::Never => false,
    };
    let paging = if opt.paging_never { false } else { paging };
    // Until the output is chosen, a pager may be started, such as for the help.
    signals.configure(interrupt_ignore_count(&opt, paging), signal_exit_status(&opt));
    let role = if opt.follow { PagerRole::Follow } else { PagerRole::View };
    let selector = PagerSelector::new(&settings.pager);
    let start_pager = |role: PagerRole| -> Result<Option<(StartedPager, Option<OutputDelimiter>)>> {
        if !paging {
            return Ok(None);
        }
        Ok(selector.select(role)?.start()?)
    };

    if let Some(verbosity) = opt.help {
        let color_when = match use_colors {
            true => anstream::ColorChoice::Always,
            false => anstream::ColorChoice::Never,
        };
        let pager = start_pager(PagerRole::View)?;
        let using_pager = pager.is_some();
        let output: OutputStream = match pager {
            Some((pager, _)) => Box::new(pager),
            None => Box::new(stdout()),
        };
        let mut out = anstream::AutoStream::new(output, color_when);
        let help = match verbosity {
            cli::HelpVerbosity::Short => command().render_help(),
            cli::HelpVerbosity::Long => command().render_long_help(),
        };
        return help_write_result(write!(&mut out, "{}", help.ansi()), using_pager);
    }

    if let Some(shell) = opt.shell_completions {
        let mut cmd = cli::Opt::command();
        let name = cmd.get_name().to_string();
        clap_complete::generate(shell, &mut cmd, name, &mut stdout());
        return Ok(());
    }

    if opt.man_page {
        let man = clap_mangen::Man::new(cli::Opt::command()).verbatim(true);
        man.render(&mut stdout())?;
        return Ok(());
    }

    let app_dirs = config::app_dirs().ok_or(Error::AppDirs)?;

    if let Some(tags) = opt.list_themes {
        return app::list_themes(&app_dirs, tags.map(|t| *t), help::Formatter::new(stdout()));
    }

    let theme = if use_colors {
        let theme = &opt.theme;
        Theme::load_with_overlays(&app_dirs, theme, &settings.theme_overlays)?
    } else {
        Theme::none()
    };

    // Configure concurrency.
    let concurrency = match opt.concurrency.or(settings.concurrency) {
        None | Some(0) => num_cpus::get(),
        Some(value) => value,
    };
    // Configure timezone.
    let tz = if opt.local { Tz::Local } else { Tz::IANA(opt.time_zone) };
    // Configure time format.
    let time_format = LinuxDateFormat::new(&opt.time_format).compile();
    // Configure filter.
    let filter = hl::Filter {
        fields: hl::FieldFilterSet::new(&opt.filter)?,
        level: opt.level.map(|x| x.into()),
        since: if let Some(v) = &opt.since {
            Some(parse_time(v, &tz, &time_format)?.with_timezone(&Utc))
        } else {
            None
        },
        until: if let Some(v) = &opt.until {
            Some(parse_time(v, &tz, &time_format)?.with_timezone(&Utc))
        } else {
            None
        },
    };
    // Configure hide_empty_fields
    let hide_empty_fields = !opt.show_empty_fields && opt.hide_empty_fields;

    // Configure field filter.
    let all = || IncludeExcludeKeyFilter::new(KeyMatchOptions::default());
    let none = || all().excluded();
    let mut fields = all();
    for (i, key) in settings.fields.hide.iter().chain(&opt.hide).enumerate() {
        if key == "*" {
            fields = none();
        } else if key == "!*" {
            fields = all();
        } else if let Some(stripped) = key.strip_prefix("!") {
            if i == 0 {
                fields = none();
            }
            fields.entry(stripped).include();
        } else if key.starts_with("\\!") || key.starts_with("\\\\") {
            fields.entry(&key[1..]).exclude();
        } else {
            fields.entry(key).exclude();
        }
    }

    let max_message_size = opt.max_message_size;
    let buffer_size = std::cmp::min(max_message_size, opt.buffer_size);

    let mut query: Option<Query> = None;
    for q in &opt.query {
        let right = Query::parse(q)?;
        if let Some(left) = query {
            query = Some(left.and(right));
        } else {
            query = Some(right);
        }
    }

    let delimiter = match opt.delimiter {
        cli::Delimiter::Nul => Delimiter::Byte(0),
        cli::Delimiter::Lf => Delimiter::Byte(b'\n'),
        cli::Delimiter::Cr => Delimiter::Byte(b'\r'),
        cli::Delimiter::Crlf => Delimiter::Str("\r\n".into()),
        cli::Delimiter::Newline => Delimiter::Newline,
        cli::Delimiter::Auto => match opt.input_format {
            cli::InputFormat::Auto => {
                if opt.allow_prefix {
                    Delimiter::Newline
                } else {
                    Delimiter::PrettyCompatible
                }
            }
            cli::InputFormat::Logfmt => Delimiter::Newline,
            cli::InputFormat::Json => {
                if opt.allow_prefix {
                    Delimiter::Newline
                } else {
                    Delimiter::Json
                }
            }
        },
    };

    let mut input_info = *opt.input_info;
    if input_info.contains(InputInfo::Auto) {
        log::debug!("configured input info layouts: {input_info}");
        input_info = InputInfo::resolve(input_info);
        log::debug!("* resolved input info layouts: {input_info}");
        match terminal_size_of(stdout()).map(|(w, _)| w.0) {
            None => {
                log::debug!("* no terminal detected");
            }
            Some(200..) => {
                log::debug!("* terminal is wide enough to show full input info");
            }
            Some(160..) => {
                log::debug!("* terminal is wide enough to show compact input info");
                if input_info.intersects(enum_set!(InputInfo::Minimal | InputInfo::Compact)) {
                    input_info.remove(InputInfo::Full);
                }
            }
            _ => {
                log::debug!("* terminal is too narrow to show any input info except minimal");
                if input_info.intersects(enum_set!(InputInfo::Minimal | InputInfo::Compact)) {
                    input_info.remove(InputInfo::Full);
                }
                if input_info.contains(InputInfo::Minimal) {
                    input_info.remove(InputInfo::Compact);
                }
            }
        }
    }

    // Convert cli::AsciiOption to AsciiModeOpt, then resolve to concrete AsciiMode
    let ascii_opt = AsciiModeOpt::from(opt.ascii);
    let utf8_is_supported = matches!(utf8_supported(), Utf8Support::UTF8);
    let ascii = ascii_opt.resolve(utf8_is_supported);

    // Configure the input.
    let mut inputs = opt
        .files
        .iter()
        .map(|x| {
            if x.to_str() == Some("-") {
                Ok::<_, std::io::Error>(InputReference::Stdin)
            } else {
                match InputPath::resolve(x.clone()) {
                    Ok(path) => Ok(InputReference::File(path)),
                    // As with `tail -F`, a path that cannot be resolved yet is waited for in follow mode.
                    Err(err) if opt.follow => {
                        log::debug!("waiting for {}: {err}", x.display());
                        Ok(InputReference::File(InputPath::ephemeral(x.clone())))
                    }
                    Err(err) => Err(err),
                }
            }
        })
        .collect::<std::result::Result<Vec<_>, _>>()?;
    if inputs.is_empty() {
        if stdin().is_terminal() {
            let mut cmd = cli::Opt::command();
            return help_write_result(cmd.print_help(), false);
        }
        inputs.push(InputReference::Stdin);
    }

    let n = inputs.len();
    log::debug!("holding {n} inputs");
    // In follow mode, a FIFO is opened without waiting for a writer, as following reads it across writers, and so that
    // the other inputs are followed meanwhile, as with `tail -F`.
    let mut options = fsio::OpenOptions::new();
    options.nonblocking(opt.follow);
    let inputs = inputs
        .into_iter()
        .map(|input| {
            let held = input.hold_with(&options);
            (input, held)
        })
        .map(|(input, held)| match held {
            Ok(holder) => Ok(holder),
            // As with `tail -F`, a file that cannot be opened yet is waited for in follow mode, and so is a directory,
            // until a file takes its place (FR-026).
            Err(err) if opt.follow => {
                log::debug!("waiting for {}: {err}", input.description());
                Ok(InputHolder::new(input, None))
            }
            Err(err) => Err(Error::Io(err)),
        })
        .collect::<Result<Vec<_>>>()?;

    let mut _pager_watcher = None;
    let mut pager_delimiter = None;
    let (output, target): (OutputStream, OutputTarget) = match &opt.output {
        Some(output) => (
            Box::new(std::fs::File::create(PathBuf::from(output))?),
            OutputTarget::File,
        ),
        None => match start_pager(role)? {
            Some((mut pager, delimiter)) => {
                pager_delimiter = delimiter;
                _pager_watcher = pager.detach_process().map(|p| {
                    log::debug!("monitoring pager process");
                    let stop = stop.clone();
                    AsyncDrop::new(PagerWatcher::new(p, move |result| match result {
                        Ok(()) => stop.exit(0),
                        Err(err) => {
                            let err: Error = err.into();
                            err.log(&AppInfo);
                            stop.exit(1);
                        }
                    }))
                });
                (Box::new(pager), OutputTarget::Pager)
            }
            None => {
                // Following may write nothing for a long time, so a closed output would otherwise be found only at
                // the next write. It exits the same way as on a failed write to the standard output.
                let stop = stop.clone();
                if opt.follow && hl::output::on_stdout_closed(move || stop.exit(0)) {
                    log::debug!("monitoring standard output");
                }
                (Box::new(stdout()), OutputTarget::Stdout)
            }
        },
    };

    let using_pager = matches!(target, OutputTarget::Pager);
    signals.configure(interrupt_ignore_count(&opt, using_pager), signal_exit_status(&opt));

    let mut output: OutputStream = Box::new(ExitOnWriteError::new(output, target, stop.clone()));

    // Create app.
    let app = hl::App::new(hl::Options {
        theme: Arc::new(theme),
        raw: opt.raw,
        raw_fields: opt.raw_fields,
        allow_prefix: opt.allow_prefix,
        time_format,
        buffer_size,
        max_message_size,
        concurrency,
        filter: app::AdvancedFilter::new(filter, query).into(),
        fields: hl::FieldOptions {
            settings: settings.fields.clone(),
            filter: Arc::new(fields),
        },
        formatting: settings.formatting.clone(),
        time_zone: tz,
        hide_empty_fields,
        sort: opt.sort,
        follow: opt.follow,
        sync_interval: Duration::from_millis(opt.sync_interval_ms),
        input_info,
        input_format: match opt.input_format {
            cli::InputFormat::Auto => None,
            cli::InputFormat::Json => Some(app::InputFormat::Json),
            cli::InputFormat::Logfmt => Some(app::InputFormat::Logfmt),
        },
        dump_index: opt.dump_index,
        app_dirs: Some(app_dirs),
        tail: opt.tail,
        delimiter,
        unix_ts_unit: match opt.unix_timestamp_unit {
            cli::UnixTimestampUnit::Auto => None,
            cli::UnixTimestampUnit::S => Some(app::UnixTimestampUnit::Seconds),
            cli::UnixTimestampUnit::Ms => Some(app::UnixTimestampUnit::Milliseconds),
            cli::UnixTimestampUnit::Us => Some(app::UnixTimestampUnit::Microseconds),
            cli::UnixTimestampUnit::Ns => Some(app::UnixTimestampUnit::Nanoseconds),
        },
        flatten: opt.flatten != cli::FlattenOption::Never,
        ascii,
        expand: opt.expansion.into(),
        output_delimiter: {
            let delim = if using_pager {
                pager_delimiter.unwrap_or(OutputDelimiter::Newline)
            } else {
                opt.output_delimiter
            };
            match delim {
                OutputDelimiter::Newline => "\n".into(),
                OutputDelimiter::Nul => "\0".into(),
            }
        },
    });

    log::debug!("run the app");

    // Run the app.
    match app.run(inputs, output.as_mut()) {
        Ok(()) => Ok(()),
        Err(Error::Io(ref e)) if e.kind() == std::io::ErrorKind::BrokenPipe => Ok(()),
        Err(err) => Err(err),
    }
}

fn help_write_result(result: std::io::Result<()>, using_pager: bool) -> Result<()> {
    match result {
        Err(err) if !using_pager && err.kind() == ErrorKind::BrokenPipe => Ok(()),
        result => result.map_err(Error::Io),
    }
}

/// Returns the number of interrupts to ignore. None are ignored while following without a pager, where an interrupt
/// is the normal way to stop.
fn interrupt_ignore_count(opt: &cli::Opt, using_pager: bool) -> usize {
    if opt.follow && !using_pager {
        0
    } else {
        opt.interrupt_ignore_count
    }
}

/// Returns how hl reports its exit after a signal. In follow mode, a signal is the normal way to stop, so it is not
/// reported as a failure.
fn signal_exit_status(opt: &cli::Opt) -> SignalExitStatus {
    if opt.follow {
        SignalExitStatus::Success
    } else {
        SignalExitStatus::Conventional
    }
}

fn main() -> ExitCode {
    // On Windows, force console to UTF-8 for the duration of the program.
    // This works around PowerShell resetting the output code page.
    // It is held here, as the process always ends by returning from here, so the code page is restored on every exit.
    let _utf8_guard = hl::hold_console_utf8();

    match hl::stop::run(|stop| run(&stop)) {
        Outcome::Done(Ok(())) => {
            log::info!("shutdown complete");
            ExitCode::SUCCESS
        }
        Outcome::Done(Err(err)) => {
            err.log(&AppInfo);
            ExitCode::FAILURE
        }
        Outcome::Exit(code) => ExitCode::from(code),
    }
}

struct AppInfo;

impl AppInfoProvider for AppInfo {
    fn usage_suggestion(&self, request: UsageRequest) -> Option<UsageResponse> {
        match request {
            UsageRequest::ListThemes => Some(("--list-themes".into(), "".into())),
            UsageRequest::ListThemeOverlays => Some(("--list-themes=overlay".into(), "".into())),
        }
    }
}

// ---

enum OutputTarget {
    File,
    Pager,
    Stdout,
}

struct ExitOnWriteError<W> {
    inner: W,
    target: OutputTarget,
    stop: Stop,
}

impl<W> ExitOnWriteError<W> {
    fn new(inner: W, target: OutputTarget, stop: Stop) -> Self {
        Self { inner, target, stop }
    }

    fn inspect<R>(&self, res: std::io::Result<R>) -> std::io::Result<R> {
        res.map_err(|err| {
            log::debug!("write error: {}", err);
            let exit_code = match self.target {
                OutputTarget::File => {
                    Error::Io(err).log(&AppInfo);
                    1
                }
                // Follow the SIGPIPE convention for a failed write to the pager.
                OutputTarget::Pager => 141,
                OutputTarget::Stdout => 0,
            };
            self.stop.exit(exit_code);
        })
    }
}

impl<W: Write> Write for ExitOnWriteError<W> {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        let res = self.inner.write(buf);
        self.inspect(res)
    }

    fn flush(&mut self) -> std::io::Result<()> {
        let res = self.inner.flush();
        self.inspect(res)
    }
}
