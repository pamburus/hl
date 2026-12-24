// std imports
use std::collections::HashSet;

// third-party imports
use chrono::format::{Parsed, StrftimeItems, parse_and_remainder};
use chrono::{DateTime, Datelike, Duration, FixedOffset, NaiveDateTime, Offset, Utc};
use chrono_english::{Dialect, parse_date_string};
use humantime::parse_duration;

// workspace imports
use enumset_ext::EnumSetExt;

// local imports
use crate::datefmt::{DateTimeFormat, Flag, Flags, Item};
use crate::error::*;
use crate::timezone::Tz;

pub fn parse_time(s: &str, tz: &Tz, format: &DateTimeFormat) -> Result<DateTime<Tz>> {
    let s = s.trim();
    None.or_else(|| relative_past(s))
        .or_else(|| relative_future(s))
        .or_else(|| use_custom_format(s, format, &Utc::now().with_timezone(tz), tz))
        .or_else(|| rfc3339(s, tz))
        .or_else(|| rfc3339_weak(s, tz))
        .or_else(|| human(s, tz))
        .ok_or(Error::UnrecognizedTime(s.into()))
}

fn relative_past(s: &str) -> Option<DateTime<Tz>> {
    if let Some(stripped) = s.strip_prefix('-') {
        let d = parse_duration(stripped).ok()?;
        let ts = Utc::now() - Duration::from_std(d).ok()?;
        Some(ts.with_timezone(&ts.timezone().into()))
    } else {
        None
    }
}

fn relative_future(s: &str) -> Option<DateTime<Tz>> {
    if let Some(stripped) = s.strip_prefix('+') {
        let d = parse_duration(stripped).ok()?;
        let ts = Utc::now() + Duration::from_std(d).ok()?;
        Some(ts.with_timezone(&ts.timezone().into()))
    } else {
        None
    }
}

fn human(s: &str, tz: &Tz) -> Option<DateTime<Tz>> {
    let now = Utc::now().with_timezone(tz);

    // Add "last " prefix to bare weekday/month names for backward compatibility.
    // htp doesn't support these, but chrono-english interprets them as future by default.
    // Also handle "number month" patterns like "15 april".
    let trimmed = s.trim();
    let words: Vec<&str> = trimmed.split_whitespace().collect();
    let first_word = words.first().copied().unwrap_or("");
    let second_word = words.get(1).copied().unwrap_or("");

    let input = if is_bare_weekday(first_word)
        || is_bare_month(first_word)
        || (words.len() == 2 && first_word.chars().all(|c| c.is_ascii_digit()) && is_bare_month(second_word))
    {
        format!("last {}", s)
    } else {
        s.to_string()
    };

    let result = parse_date_string(&input, now, Dialect::Us).ok()?;

    // Reject ambiguous bare duration formats like "1h", "2d", "30m" that would be interpreted
    // as future times. These should use explicit "-1h" (past) or "+1h" (future) syntax instead.
    // Allow other future timestamps like "2027", "tomorrow", etc. to work normally.
    // We detect bare durations by checking if humantime can parse it as a duration.
    if result > now && parse_duration(s).is_ok() {
        return None;
    }

    // Fix "today" and "yesterday" to use start-of-day (00:00:00) for log filtering.
    // chrono-english defaults to current time, which is not useful for querying logs.
    let result = match s.trim().to_lowercase().as_str() {
        "today" | "yesterday" => result
            .date_naive()
            .and_hms_opt(0, 0, 0)?
            .and_local_timezone(result.timezone())
            .earliest()?,
        _ => result,
    };

    Some(result)
}

fn is_bare_weekday(s: &str) -> bool {
    let s = s.trim().to_lowercase();
    matches!(
        s.as_str(),
        "monday"
            | "mon"
            | "tuesday"
            | "tue"
            | "wednesday"
            | "wed"
            | "thursday"
            | "thu"
            | "friday"
            | "fri"
            | "saturday"
            | "sat"
            | "sunday"
            | "sun"
    )
}

fn is_bare_month(s: &str) -> bool {
    let s = s.trim().to_lowercase();
    matches!(
        s.as_str(),
        "january"
            | "jan"
            | "february"
            | "feb"
            | "march"
            | "mar"
            | "april"
            | "apr"
            | "may"
            | "june"
            | "jun"
            | "july"
            | "jul"
            | "august"
            | "aug"
            | "september"
            | "sep"
            | "october"
            | "oct"
            | "november"
            | "nov"
            | "december"
            | "dec"
    )
}

fn rfc3339(s: &str, tz: &Tz) -> Option<DateTime<Tz>> {
    Some(DateTime::parse_from_rfc3339(s).ok()?.with_timezone(tz))
}

fn rfc3339_weak(s: &str, tz: &Tz) -> Option<DateTime<Tz>> {
    let time = DateTime::<Utc>::from(humantime::parse_rfc3339_weak(s).ok()?).with_timezone(tz);
    let fix1 = time.offset().fix().local_minus_utc();
    let time = time - Duration::try_seconds(fix1 as i64)?;
    let fix2 = time.offset().fix().local_minus_utc();
    let time = time - Duration::try_seconds((fix2 - fix1) as i64)?;
    Some(time)
}

fn use_custom_format(s: &str, format: &DateTimeFormat, now: &DateTime<Tz>, tz: &Tz) -> Option<DateTime<Tz>> {
    let unsupported = || None;
    let mut buf = Vec::new();
    let mut segments: Vec<Vec<u8>> = Vec::new();
    let mut has_year = false;
    let mut has_month = false;
    let mut has_day = false;
    let mut has_ampm = false;
    let mut has_hour = false;
    let mut has_minute = false;
    let mut has_second = false;
    let mut has_offset = false;

    for item in format {
        match *item {
            Item::Char(b) => {
                buf.push(b);
            }
            Item::Century(_) => {
                return unsupported();
            }
            Item::Year(flags) => {
                add_format_item(&mut buf, b"Y", flags)?;
                has_year = true;
            }
            Item::YearShort(flags) => {
                add_format_item(&mut buf, b"y", flags)?;
                has_year = true;
            }
            Item::YearQuarter(_) => {
                return unsupported();
            }
            Item::MonthNumeric(flags) => {
                add_format_item(&mut buf, b"m", flags)?;
                has_month = true;
            }
            Item::MonthShort(flags) => {
                add_format_item(&mut buf, b"b", flags)?;
                has_month = true;
            }
            Item::MonthLong(flags) => {
                add_format_item(&mut buf, b"B", flags)?;
                has_month = true;
            }
            Item::Day(flags) => {
                add_format_item(&mut buf, b"d", flags)?;
                has_day = true;
            }
            Item::WeekdayNumeric(flags) => {
                let item = if flags.includes(Flag::FromSunday | Flag::FromZero) {
                    b"w"
                } else if !flags.intersects(Flag::FromSunday | Flag::FromZero) {
                    b"u"
                } else {
                    return None;
                };
                add_format_item(&mut buf, item, flags & !(Flag::FromSunday | Flag::FromZero))?;
            }
            Item::WeekdayShort(flags) => {
                add_format_item(&mut buf, b"a", flags)?;
            }
            Item::WeekdayLong(flags) => {
                add_format_item(&mut buf, b"A", flags)?;
            }
            Item::YearDay(_) => {
                return unsupported();
            }
            Item::IsoWeek(_) => {
                return unsupported();
            }
            Item::IsoYear(_) => {
                return unsupported();
            }
            Item::IsoYearShort(_) => {
                return unsupported();
            }
            Item::Hour(flags) => {
                add_format_item(&mut buf, b"H", flags)?;
                has_hour = true;
                has_ampm = true;
            }
            Item::Hour12(flags) => {
                add_format_item(&mut buf, b"I", flags)?;
                has_hour = true;
            }
            Item::AmPm(flags) => {
                let item = if flags.contains(Flag::LowerCase) { b"p" } else { b"P" };
                add_format_item(&mut buf, item, Flags::empty())?;
                has_ampm = true;
            }
            Item::Minute(flags) => {
                add_format_item(&mut buf, b"M", flags)?;
                has_minute = true;
            }
            Item::Second(flags) => {
                add_format_item(&mut buf, b"S", flags)?;
                has_second = true;
            }
            Item::Nanosecond((_, _)) => match buf.last() {
                Some(&b'.') => {
                    buf.pop();
                    add_format_item(&mut buf, b".f", Flags::empty())?;
                }
                Some(&b',') => {
                    buf.pop();
                    segments.push(std::mem::take(&mut buf));
                }
                _ => {
                    return unsupported();
                }
            },
            Item::UnixTimestamp(flags) => {
                add_format_item(&mut buf, b"s", flags)?;
            }
            Item::TimeZoneOffset((flags, precision)) => {
                let format: &[u8] = match precision {
                    0 => b"z",
                    1 => b":z",
                    _ => b"::z",
                };
                add_format_item(&mut buf, format, flags)?;
                has_offset = true;
            }
            Item::TimeZoneName(_) => {}
        }
    }
    let mut extra = Vec::new();
    if !has_year {
        buf.extend_from_slice(b" %Y");
        extra.extend_from_slice(b" %Y");
    }
    if !has_month {
        buf.extend_from_slice(b" %m");
        extra.extend_from_slice(b" %m");
    }
    if !has_day {
        buf.extend_from_slice(b" %d");
        extra.extend_from_slice(b" %d");
    }
    if !has_hour {
        if has_ampm {
            buf.extend_from_slice(b" %I");
            extra.extend_from_slice(b" 12");
            buf.extend_from_slice(b" %p");
            extra.extend_from_slice(b" %p");
        } else {
            buf.extend_from_slice(b" %H");
            extra.extend_from_slice(b" 00");
        }
    }
    if !has_minute {
        buf.extend_from_slice(b" %M");
        extra.extend_from_slice(b" 00");
    }
    if !has_second {
        buf.extend_from_slice(b" %S");
        extra.extend_from_slice(b" 00");
    }
    if !has_offset {
        buf.extend_from_slice(b" %:z");
        extra.extend_from_slice(b" %:z");
    }
    let now = now.with_timezone(tz);
    let f2 = std::str::from_utf8(&extra).ok()?;
    let s = format!("{}{}", s, now.format(f2));
    let result = if segments.is_empty() {
        let f1 = std::str::from_utf8(&buf).ok()?;
        DateTime::parse_from_str(&s, f1).ok()?.with_timezone(tz)
    } else {
        segments.push(buf);
        let mut failed = HashSet::new();
        parse_comma_segments(&s, &segments, Parsed::new(), &mut failed)?.with_timezone(tz)
    };
    let initial_offset = (if has_offset { result } else { now }).offset().fix();
    let result = smart_adjust(&result, &now, has_year, has_month, has_day).unwrap_or(result);
    let shift = initial_offset.local_minus_utc() - result.offset().fix().local_minus_utc();
    Some(result + Duration::try_seconds(shift as i64)?)
}

fn smart_adjust(
    result: &DateTime<Tz>,
    now: &DateTime<Tz>,
    has_year: bool,
    has_month: bool,
    has_day: bool,
) -> Option<DateTime<Tz>> {
    if result <= now {
        return None;
    }

    if !has_day {
        let pred = result.date_naive().pred_opt()?;
        let pred = NaiveDateTime::new(pred, result.time());
        let fixed = pred.and_local_timezone(result.timezone()).latest()?;
        if &fixed <= now {
            return Some(fixed);
        }
    }

    if !has_month {
        let month = result.month();
        let fixed = result
            .with_year(if month > 1 { result.year() } else { result.year() - 1 })?
            .with_month(if month > 1 { month - 1 } else { 12 })?;
        if &fixed <= now {
            return Some(fixed);
        }
    }

    if !has_year {
        let fixed = result.with_year(result.year() - 1)?;
        if &fixed <= now {
            return Some(fixed);
        }
    }

    None
}

type ParsedStateKey = (
    Option<i32>,
    Option<i32>,
    Option<u32>,
    Option<u32>,
    Option<u32>,
    Option<u32>,
    Option<u32>,
    Option<u32>,
    Option<u32>,
    Option<u32>,
    Option<i64>,
    Option<i32>,
);

fn parsed_state_key(parsed: &Parsed) -> ParsedStateKey {
    (
        parsed.year,
        parsed.year_mod_100,
        parsed.month,
        parsed.day,
        parsed.weekday.map(|w| w.num_days_from_monday()),
        parsed.hour_div_12,
        parsed.hour_mod_12,
        parsed.minute,
        parsed.second,
        parsed.nanosecond,
        parsed.timestamp,
        parsed.offset,
    )
}

fn parse_comma_segments(
    rem: &str,
    segments: &[Vec<u8>],
    mut parsed: Parsed,
    failed: &mut HashSet<(usize, usize, ParsedStateKey)>,
) -> Option<DateTime<FixedOffset>> {
    let state = (segments.len(), rem.len(), parsed_state_key(&parsed));
    if failed.contains(&state) {
        return None;
    }
    let Some((first, rest)) = segments.split_first() else {
        failed.insert(state);
        return None;
    };
    let Ok(fmt) = std::str::from_utf8(first) else {
        failed.insert(state);
        return None;
    };
    let Ok(rem) = parse_and_remainder(&mut parsed, rem, StrftimeItems::new(fmt)) else {
        failed.insert(state);
        return None;
    };
    let result = if rest.is_empty() {
        rem.is_empty().then(|| parsed.to_datetime().ok()).flatten()
    } else {
        try_parse_comma_fraction(rem, parsed.clone())
            .and_then(|(after_frac, with_frac)| parse_comma_segments(after_frac, rest, with_frac, failed))
            .or_else(|| parse_comma_segments(rem, rest, parsed, failed))
    };
    if result.is_none() {
        failed.insert(state);
    }
    result
}

fn try_parse_comma_fraction(s: &str, mut parsed: Parsed) -> Option<(&str, Parsed)> {
    let after_comma = s.strip_prefix(',')?;
    let digit_len = after_comma.bytes().take_while(u8::is_ascii_digit).count();
    if digit_len == 0 {
        return None;
    }
    let frac_len = digit_len.min(9);
    let frac: u32 = after_comma[..frac_len].parse().ok()?;
    let nanos = frac * 10u32.pow(9 - frac_len as u32);
    parsed.set_nanosecond(i64::from(nanos)).ok()?;
    Some((&after_comma[frac_len..], parsed))
}

fn add_format_item(buf: &mut Vec<u8>, item: &[u8], flags: Flags) -> Option<()> {
    if flags.intersects(Flag::UpperCase | Flag::LowerCase | Flag::FromZero | Flag::FromSunday) {
        return None;
    }

    buf.push(b'%');
    if flags.contains(Flag::SpacePadding) {
        buf.push(b'_');
    } else if flags.contains(Flag::ZeroPadding) {
        buf.push(b'0');
    } else if flags.contains(Flag::NoPadding) {
        buf.push(b'-');
    }
    buf.extend_from_slice(item);

    Some(())
}

#[cfg(test)]
mod tests;
