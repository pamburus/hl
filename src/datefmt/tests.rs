use super::*;

use chrono_tz::UTC;
use rstest::rstest;

use crate::timestamp::Timestamp;

const FRACTION_FORMAT: &str = "%F %T.%1N/%2N/%3N/%4N/%5N/%6N/%7N/%8N/%9N | %j | %G-W%V-%u | %z/%:z | %p";
const CALENDAR_FORMAT: &str = "%A %B %e | %D | %x | %X | %h | %% | %C | %r";

fn format(s: &str) -> DateTimeFormat {
    LinuxDateFormat::new(s).compile()
}

fn utc(year: i32, month: u32, day: u32, hour: u32, min: u32, sec: u32) -> DateTime<Tz> {
    Tz::IANA(UTC)
        .with_ymd_and_hms(year, month, day, hour, min, sec)
        .unwrap()
}

fn f(fmt: &str, dt: DateTime<Tz>) -> String {
    let mut buf = Vec::new();
    format_date(&mut buf, dt, format(fmt));
    String::from_utf8(buf).unwrap()
}

#[test]
fn test_default_formatter() {
    // Test the Default implementation for DateTimeFormatter
    let formatter = DateTimeFormatter::default();

    // Verify the formatter can format dates correctly
    let dt = utc(2023, 5, 15, 14, 30, 45).fixed_offset();
    let mut buf = Vec::new();
    formatter.format(&mut buf, dt);
    let formatted = String::from_utf8(buf).unwrap();

    // The default format is "%Y-%m-%d %H:%M:%S"
    assert_eq!(formatted, "2023-05-15 14:30:45");
}

#[test]
fn test_formatter_max_length_counts_utf8_bytes() {
    let formatter = DateTimeFormatter::new(format("é %Y-%m-%d"), Tz::IANA(UTC));
    assert_eq!(formatter.max_length(), "é 2022-06-01".len());
    assert_eq!(formatter.max_width().chars, "é 2022-06-01".chars().count());
}

#[test]
fn test_max_width_of_format_with_unix_seconds() {
    let template =
        "é %s %C %-Y %-G %y %g %m %d %V %H %I %M %S %p %b %a %j %B %A %9N %3N %z %:z %::z %:::z %Z %3Z %u %q %-s";
    let formatter = DateTimeFormatter::new(format(template), Tz::IANA(UTC));
    let width = formatter.max_width();
    assert_eq!(formatter.max_length(), width.bytes);
    assert_eq!(width.bytes, width.chars + 1);

    for instant in [DateTime::<chrono::Utc>::MIN_UTC, DateTime::<chrono::Utc>::MAX_UTC] {
        let rendered = f(template, instant.with_timezone(&Tz::IANA(UTC)));
        assert!(rendered.len() <= width.bytes);
        assert_eq!(rendered.matches(&instant.timestamp().to_string()).count(), 2);
    }
}

#[test]
fn test_max_width_of_unix_seconds_with_explicit_fraction_precision() {
    let formatter = DateTimeFormatter::new(
        vec![
            Item::Nanosecond((Flags::empty(), 32)),
            Item::Char(b' '),
            Item::UnixTimestamp(mask!(SpacePadding)),
        ],
        Tz::IANA(UTC),
    );
    let timestamp = Timestamp::new("2024-02-29T00:15:06Z");
    let mut output = Vec::new();
    formatter
        .reformat_rfc3339(&mut output, timestamp.as_rfc3339().unwrap())
        .unwrap();
    assert!(output.ends_with(b" 1709165706"));
    assert!(output.len() <= formatter.max_width().bytes);
}

#[test]
fn test_compile_offset() {
    assert_eq!(format("%:z"), vec![Item::TimeZoneOffset((Flags::empty(), 2))]);
}

#[test]
fn test_linux_date_format() {
    assert_eq!(
        f("%Y-%m-%d %H:%M:%S %z", utc(2020, 1, 1, 12, 0, 0)),
        "2020-01-01 12:00:00 +0000"
    );
    assert_eq!(
        f("%Y-%m-%d %H:%M:%S %::z", utc(2020, 1, 1, 12, 0, 0)),
        "2020-01-01 12:00:00 +00:00:00"
    );
    assert_eq!(
        f("%Y-%m-%d %H:%M:%S %Z", utc(2020, 1, 1, 12, 0, 0)),
        "2020-01-01 12:00:00 UTC"
    );
    assert_eq!(f("%s", utc(2020, 1, 1, 12, 0, 0)), "1577880000");
    assert_eq!(f("%e", utc(2020, 1, 1, 12, 0, 0)), " 1");
    assert_eq!(f("%3e", utc(2020, 1, 1, 12, 0, 0)), "  1");
    assert_eq!(f("%02e", utc(2020, 1, 1, 12, 0, 0)), "01");
    assert_eq!(f("%p", utc(2020, 1, 1, 12, 0, 0)), "PM");
    assert_eq!(f("%P", utc(2020, 1, 1, 12, 0, 0)), "pm");
    assert_eq!(f("%^P", utc(2020, 1, 1, 12, 0, 0)), "PM");
    assert_eq!(f("%#p", utc(2020, 1, 1, 12, 0, 0)), "pm");
}

#[test]
fn test_reformat_rfc3339() {
    let tz = |secs| Tz::FixedOffset(FixedOffset::east_opt(secs).unwrap());
    let tsr = Timestamp::new("2020-06-27T00:48:30.466249792+00:00");
    let tsr = tsr.as_rfc3339().unwrap();

    let zones = &[0];
    let formats = &[("%y-%m-%d %T.%N"), ("%b %d %T.%N"), ("%Y-%m-%d %T.%N %:z")];

    for tzv in zones {
        for fmt in formats {
            let setup = || {
                let buf = Vec::<u8>::with_capacity(128);
                let format = LinuxDateFormat::new(fmt).compile();
                let formatter = DateTimeFormatter::new(format, tz(*tzv));
                (formatter, buf, tsr)
            };
            let payload = |(formatter, mut buf, tsr): (DateTimeFormatter, Vec<u8>, rfc3339::Timestamp)| {
                formatter.reformat_rfc3339(&mut buf, tsr);
                buf.len()
            };
            assert!(payload(setup()) != 0);
        }
    }
}

#[test]
fn test_century_format_rfc3339() {
    // Test century format %C in reformat_rfc3339 to cover lines 575-576
    let tz = |secs| Tz::FixedOffset(FixedOffset::east_opt(secs).unwrap());
    let tsr = Timestamp::new("2023-05-15T14:30:45+00:00");
    let tsr = tsr.as_rfc3339().unwrap();

    // Create formatter with century format
    let format = LinuxDateFormat::new("%C").compile();
    let formatter = DateTimeFormatter::new(format, tz(0));
    let mut buf = Vec::new();

    formatter.reformat_rfc3339(&mut buf, tsr);
    let result = String::from_utf8(buf).unwrap();
    assert_eq!(result, "20"); // 2023 -> century 20
}

#[test]
fn test_weekday_numeric_formats() {
    // Test different weekday numeric formats to cover various flag combinations
    // in weekday_numeric function (lines 848-849, 851)

    // Monday, May 15, 2023
    let monday = utc(2023, 5, 15, 14, 30, 45);

    // %u format: Monday=1 to Sunday=7 (FromZero=false, FromSunday=false)
    assert_eq!(f("%u", monday), "1");

    // %w format: Sunday=0 to Saturday=6 (FromZero=true, FromSunday=true)
    assert_eq!(f("%w", monday), "1");

    // Test Sunday to cover the FromSunday branch
    let sunday = utc(2023, 5, 14, 14, 30, 45);
    assert_eq!(f("%u", sunday), "7"); // Sunday=7 in %u format
    assert_eq!(f("%w", sunday), "0"); // Sunday=0 in %w format
}

#[test]
fn test_year_padding_flags_rfc3339() {
    // Test year formatting with padding flags in reformat_rfc3339 to cover lines 953-954, 956, 960-961
    let tz = |secs| Tz::FixedOffset(FixedOffset::east_opt(secs).unwrap());
    let tsr = Timestamp::new("2023-05-15T14:30:45+00:00");
    let tsr = tsr.as_rfc3339().unwrap();

    // Test year format with NoPadding flag (%-Y)
    let format = LinuxDateFormat::new("%-Y").compile();
    let formatter = DateTimeFormatter::new(format, tz(0));
    let mut buf = Vec::new();
    formatter.reformat_rfc3339(&mut buf, tsr);
    let result = String::from_utf8(buf).unwrap();
    assert_eq!(result, "2023"); // Should trigger NoPadding branch

    // Test year format with SpacePadding flag (%_Y)
    let format2 = LinuxDateFormat::new("%_Y").compile();
    let formatter2 = DateTimeFormatter::new(format2, tz(0));
    let mut buf2 = Vec::new();
    formatter2.reformat_rfc3339(&mut buf2, tsr);
    let result2 = String::from_utf8(buf2).unwrap();
    assert_eq!(result2, "2023"); // Should trigger SpacePadding branch
}

#[rstest]
#[case("%z", "+0000")]
#[case("%:z", "+00:00")]
#[case("%::z", "+00:00:00")]
fn test_timezone_offset_formats_rfc3339(#[case] format_str: &str, #[case] expected: &str) {
    let tz = Tz::FixedOffset(FixedOffset::east_opt(0).unwrap());
    let tsr = Timestamp::new("2020-06-27T00:48:30.466249792+00:00");
    let tsr = tsr.as_rfc3339().unwrap();

    let format = LinuxDateFormat::new(format_str).compile();
    let formatter = DateTimeFormatter::new(format, tz);
    let mut buf = Vec::new();
    formatter.reformat_rfc3339(&mut buf, tsr);
    let result = String::from_utf8(buf).unwrap();
    assert_eq!(result, expected, "{} should format as {}", format_str, expected);
}

#[rstest]
#[case::utc(
    "UTC",
    FRACTION_FORMAT,
    "2024-02-29 00:15:06.1/12/123/1234/12345/123456/1234567/12345678/123456789 | 060 | 2024-W09-4 | +0000/+00:00 | AM"
)]
#[case::previous_day(
    "America/New_York",
    FRACTION_FORMAT,
    "2024-02-28 19:15:06.1/12/123/1234/12345/123456/1234567/12345678/123456789 | 059 | 2024-W09-3 | -0500/-05:00 | PM"
)]
#[case::fractional_offset(
    "Asia/Kathmandu",
    FRACTION_FORMAT,
    "2024-02-29 06:00:06.1/12/123/1234/12345/123456/1234567/12345678/123456789 | 060 | 2024-W09-4 | +0545/+05:45 | AM"
)]
#[case::calendar_fields(
    "America/New_York",
    CALENDAR_FORMAT,
    "Wednesday  February 28 | 02/28/24 | 02/28/24 | 19:15:06 | Feb | % | 20 | 07:15:06 PM"
)]
#[case::utc_calendar(
    "UTC",
    CALENDAR_FORMAT,
    "Thursday  February 29 | 02/29/24 | 02/29/24 | 00:15:06 | Feb | % | 20 | 12:15:06 AM"
)]
#[case::utc_zone_name("UTC", "%Z/%#Z/%^Z/%:z/%::z | %s", "UTC/utc/UTC/+00:00/+00:00:00 | 1709165706")]
#[case::unix_seconds_new_york("America/New_York", "%s %F %T", "1709165706 2024-02-28 19:15:06")]
#[case::unix_seconds_kathmandu("Asia/Kathmandu", "%s %F %T", "1709165706 2024-02-29 06:00:06")]
fn test_formats_timestamp_in_requested_time_zone(#[case] zone: &str, #[case] format_str: &str, #[case] expected: &str) {
    let value = "2024-02-29T00:15:06.123456789Z";
    let timestamp = Timestamp::new(value);
    let formatter = DateTimeFormatter::new(format(format_str), Tz::IANA(zone.parse().unwrap()));
    let mut output = Vec::new();

    let reformatted = formatter.reformat_rfc3339(&mut output, timestamp.as_rfc3339().unwrap());
    assert_eq!(reformatted.is_some(), zone == "UTC");
    if reformatted.is_none() {
        formatter.format(&mut output, DateTime::parse_from_rfc3339(value).unwrap());
    }
    assert_eq!(String::from_utf8(output).unwrap().trim(), expected);
}
