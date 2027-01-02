use super::*;

use assert_matches::assert_matches;
use chrono::TimeZone;
use maplit::hashmap;
use rstest::rstest;
use serde_logfmt::logfmt;

use crate::settings::{Field, FieldShowOption, LevelField, RawLevelFieldVariant};

#[test]
fn test_raw_record_parser_empty_line() {
    let parser = RawRecordParser::new();
    let mut stream = parser.parse(b"");
    assert!(matches!(stream, RawRecordStream::Empty));
    assert!(stream.next().is_none());
}

#[test]
fn test_raw_record_parser_empty_object() {
    let parser = RawRecordParser::new();
    let stream = parser.parse(b"{}");
    let RawRecordStream::Json(mut stream) = stream else {
        panic!("expected a JSON stream");
    };

    let rec = stream.next().unwrap().unwrap();
    assert_eq!(rec.prefix, b"");
    assert_eq!(rec.record.fields.as_slices().0.len(), 0);
    assert_eq!(rec.record.fields.as_slices().1.len(), 0);
}

#[test]
fn test_raw_record_parser_invalid_type() {
    let parser = RawRecordParser::new().format(Some(InputFormat::Json));
    let mut stream = parser.parse(b"12");
    assert!(matches!(stream.next(), Some(Err(Error::JsonParseError(_)))));
}

#[test]
fn test_raw_record_parser_default() {
    let parser1 = RawRecordParser::new();
    let parser2 = RawRecordParser::default();

    // Both should behave identically
    let stream1 = parser1.parse(b"{}");
    let stream2 = parser2.parse(b"{}");

    // Verify they both parse empty JSON correctly
    // Use a helper function to check discriminant without requiring Debug on inner types
    fn is_json_stream<Json, Logfmt>(stream: &RawRecordStream<Json, Logfmt>) -> bool {
        matches!(stream, RawRecordStream::Json(_))
    }

    assert!(is_json_stream(&stream1));
    assert!(is_json_stream(&stream2));
}

#[test]
fn test_raw_value_auto() {
    let value = RawValue::auto("123");
    assert_eq!(value, RawValue::Number("123"));

    let value = RawValue::auto("-123");
    assert_eq!(value, RawValue::Number("-123"));

    let value = RawValue::auto("123.0");
    assert_eq!(value, RawValue::Number("123.0"));

    let value = RawValue::auto("true");
    assert_eq!(value, RawValue::Boolean(true));

    let value = RawValue::auto("false");
    assert_eq!(value, RawValue::Boolean(false));

    let value = RawValue::auto("null");
    assert_eq!(value, RawValue::Null);

    let value = RawValue::auto(r#""123""#);
    assert_eq!(value, RawValue::String(EncodedString::json(r#""123""#)));

    let value = RawValue::auto(r#"something"#);
    assert_eq!(value, RawValue::String(EncodedString::raw(r#"something"#)));
}

#[test]
fn test_raw_value_is_empty() {
    let value = RawValue::Number("0");
    assert!(!value.is_empty());

    let value = RawValue::Number("123");
    assert!(!value.is_empty());

    let value = RawValue::String(EncodedString::raw(""));
    assert!(value.is_empty());

    let value = RawValue::String(EncodedString::raw("aa"));
    assert!(!value.is_empty());

    let value = RawValue::String(EncodedString::json(r#""""#));
    assert!(value.is_empty());

    let value = RawValue::String(EncodedString::json(r#""aa""#));
    assert!(!value.is_empty());

    let value = RawValue::Boolean(true);
    assert!(!value.is_empty());

    let value = RawValue::Null;
    assert!(value.is_empty());

    let value = RawValue::Object(RawObject::Json(json::from_str("{}").unwrap()));
    assert!(value.is_empty());

    let value = RawValue::Object(RawObject::Json(json::from_str(r#"{"a":1}"#).unwrap()));
    assert!(!value.is_empty());

    let value = RawValue::Array(RawArray::Json(json::from_str("[]").unwrap()));
    assert!(value.is_empty());

    let value = RawValue::Array(RawArray::Json(json::from_str(r#"[1]"#).unwrap()));
    assert!(!value.is_empty());
}

#[test]
fn test_raw_value_raw_str() {
    let value = RawValue::Number("123");
    assert_eq!(value.raw_str(), "123");

    let value = RawValue::String(EncodedString::raw("123"));
    assert_eq!(value.raw_str(), "123");

    let value = RawValue::String(EncodedString::json(r#""123""#));
    assert_eq!(value.raw_str(), r#""123""#);

    let value = RawValue::Boolean(true);
    assert_eq!(value.raw_str(), "true");

    let value = RawValue::Null;
    assert_eq!(value.raw_str(), "null");

    let value = RawValue::Object(RawObject::Json(json::from_str("{}").unwrap()));
    assert_eq!(value.raw_str(), "{}");

    let value = RawValue::Array(RawArray::Json(json::from_str("[]").unwrap()));
    assert_eq!(value.raw_str(), "[]");
}

#[test]
fn test_raw_value_parse() {
    let value = RawValue::Number("123");
    assert_eq!(value.parse::<i64>().unwrap(), 123);
    assert_eq!(value.parse::<&str>().unwrap(), "123");

    let value = RawValue::String(EncodedString::raw("123"));
    assert_eq!(value.parse::<i64>().unwrap(), 123);
    assert_eq!(value.parse::<&str>().unwrap(), "123");

    let value = RawValue::String(EncodedString::json(r#""123""#));
    assert_eq!(value.parse::<&str>().unwrap(), "123");

    let value = RawValue::Boolean(true);
    assert!(value.parse::<bool>().unwrap());
    assert_eq!(value.parse::<&str>().unwrap(), "true");

    let value = RawValue::Boolean(false);
    assert!(!value.parse::<bool>().unwrap());
    assert_eq!(value.parse::<&str>().unwrap(), "false");

    let value = RawValue::Null;
    assert!(value.parse::<()>().is_ok());

    let value = RawValue::Object(RawObject::Json(json::from_str(r#"{"a":123}"#).unwrap()));
    assert_eq!(value.parse::<HashMap<_, _>>().unwrap(), hashmap! {"a" => 123});

    let value = RawValue::Array(RawArray::Json(json::from_str("[1,42]").unwrap()));
    assert_eq!(value.parse::<Vec<i64>>().unwrap(), vec![1, 42]);
}

#[test]
fn test_raw_value_object() {
    let v1 = RawObject::Json(json::from_str(r#"{"a":123}"#).unwrap());
    let v2 = RawObject::Json(json::from_str(r#"{"a":42}"#).unwrap());
    assert_eq!(RawValue::Object(v1), RawValue::Object(v1));
    assert_ne!(RawValue::Object(v1), RawValue::Object(v2));
    assert_ne!(RawValue::Object(v1), RawValue::Number("42"));
}

#[test]
fn test_raw_value_array() {
    let v1 = RawArray::Json(json::from_str(r#"[42]"#).unwrap());
    let v2 = RawArray::Json(json::from_str(r#"[43]"#).unwrap());
    assert_eq!(RawValue::Array(v1), RawValue::Array(v1));
    assert_ne!(RawValue::Array(v1), RawValue::Array(v2));
    assert_ne!(RawValue::Array(v1), RawValue::Number("42"));
}

#[test]
fn test_field_filter_json_str_simple() {
    let filter = FieldFilter::parse("mod=test").unwrap();
    let record = parse(r#"{"mod":"test"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":"test2"}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":"\"test\""}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_json_str_empty() {
    let filter = FieldFilter::parse("mod=").unwrap();
    let record = parse(r#"{"mod":""}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":"t"}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"v":""}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_json_str_quoted() {
    let filter = FieldFilter::parse(r#"mod="test""#).unwrap();
    let record = parse(r#"{"mod":"test"}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":"test2"}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":"\"test\""}"#);
    assert!(filter.apply(&record));
}

#[test]
fn test_field_filter_json_str_escaped() {
    let filter = FieldFilter::parse("mod=te st").unwrap();
    let record = parse(r#"{"mod":"te st"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":"test"}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":"te\u0020st"}"#);
    assert!(filter.apply(&record));
}

#[test]
fn test_field_filter_json_int() {
    let filter = FieldFilter::parse("v=42").unwrap();
    let record = parse(r#"{"v":42}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"v":"42"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"v":423}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"v":"423"}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_json_int_escaped() {
    let filter = FieldFilter::parse("v=42").unwrap();
    let record = parse(r#"{"v":42}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"v":"4\u0032"}"#);
    assert!(filter.apply(&record));
}

#[test]
fn test_field_filter_logfmt_str_simple() {
    let filter = FieldFilter::parse("mod=test").unwrap();
    let record = parse("mod=test");
    assert!(filter.apply(&record));
    let record = parse("mod=test2");
    assert!(!filter.apply(&record));
    let record = parse(r#"mod="test""#);
    assert!(filter.apply(&record));
    let record = parse(r#"mod="\"test\"""#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_logfmt_str_empty() {
    let filter = FieldFilter::parse("mod=").unwrap();
    let record = parse(r#"mod="""#);
    assert!(filter.apply(&record));
    let record = parse("mod=t");
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_logfmt_str_quoted() {
    let filter = FieldFilter::parse(r#"mod="test""#).unwrap();
    let record = parse("mod=test");
    assert!(!filter.apply(&record));
    let record = parse(r#"mod=test2"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"mod="test""#);
    assert!(!filter.apply(&record));
    let record = parse(r#"mod="\"test\"""#);
    assert!(filter.apply(&record));
}

#[test]
fn test_field_filter_logfmt_str_escaped() {
    let filter = FieldFilter::parse("mod=te st").unwrap();
    let record = parse(r#"mod="te st""#);
    assert!(filter.apply(&record));
    let record = parse(r#"mod=test"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"mod="te\u0020st""#);
    assert!(filter.apply(&record));
}

#[test]
fn test_field_filter_logfmt_int() {
    let filter = FieldFilter::parse("v=42").unwrap();
    let record = parse(r#"v=42"#);
    assert!(filter.apply(&record));
    let record = parse(r#"v="42""#);
    assert!(filter.apply(&record));
    let record = parse(r#"v=423"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"v="423""#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_logfmt_int_escaped() {
    let filter = FieldFilter::parse("v=42").unwrap();
    let record = parse(r#"v=42"#);
    assert!(filter.apply(&record));
    let record = parse(r#"v="4\u0032""#);
    assert!(filter.apply(&record));
}

#[test]
fn test_parse_single_word() {
    let result = try_parse("test");
    assert!(result.is_err());
    assert!(matches!(
        result.err(),
        Some(Error::LogfmtParseError(logfmt::Error::ExpectedKeyValueDelimiter))
    ));
}

#[test]
fn test_parse_logfmt_quoted_keys() {
    let record = parse(r#""user name"=alice "items[0]"=1 ""=x v=2"#);
    let field_keys: Vec<&str> = record.fields().map(|(k, _)| *k).collect();
    assert_eq!(field_keys, vec!["user name", "items[0]", "", "v"]);
}

#[test]
fn test_field_filter_logfmt_quoted_key() {
    let filter = FieldFilter::parse("mod=test").unwrap();
    let record = parse(r#""mod"=test"#);
    assert!(filter.apply(&record));
    let record = parse(r#""mod"="test2""#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_parse_logfmt_quoted_key_with_escape() {
    // Keys are borrowed from the input, so a key that needs unescaping is rejected,
    // the same way as a JSON key with escape sequences.
    assert!(try_parse(r#""a\"b"=1"#).is_err());
}

#[test]
fn test_parse_logfmt_non_ascii_bare_key_and_value() {
    let record = parse("café=crème naïve=1");
    let fields: Vec<(&str, &str)> = record.fields().map(|(k, v)| (*k, v.raw_str())).collect();
    assert_eq!(fields, vec![("café", "crème"), ("naïve", "1")]);
}

#[rstest]
#[case::opening_brace("a{b=1", b'{')]
#[case::closing_brace("a}b=1", b'}')]
#[case::brackets("a[0]=1", b'[')]
#[case::comma("a,b=1", b',')]
fn test_parse_logfmt_bare_key_with_disallowed_character(#[case] input: &str, #[case] disallowed: u8) {
    // Bare keys must not contain these characters, so the line is not a logfmt record.
    assert_matches!(
        try_parse(input).err(),
        Some(crate::error::Error::LogfmtParseError(logfmt::Error::UnexpectedByte(b))) if b == disallowed
    );
}

#[test]
fn test_record_filter_empty() {
    let filter = Filter::default();
    let record = parse(r#"{"v":42}"#);
    assert!(filter.apply(&record));
}

#[test]
fn test_record_filter_level() {
    let filter = Filter {
        level: Some(Level::Error),
        ..Default::default()
    };
    let record = parse(r#"{"level":"error"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"level":"info"}"#);
    assert!(!filter.apply(&record));

    let filter = Level::Error;
    let record = parse(r#"{"level":"error"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"level":"info"}"#);
    assert!(!filter.apply(&record));

    let filter = Some(Level::Info);
    let record = parse(r#"{"level":"info"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"level":"error"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"level":"debug"}"#);
    assert!(!filter.apply(&record));

    let filter: Option<Level> = None;
    let record = parse(r#"{"level":"info"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"level":"error"}"#);
    assert!(filter.apply(&record));
}

#[test]
fn test_record_filter_since() {
    let filter = Filter {
        since: Some(Utc.with_ymd_and_hms(2021, 1, 1, 0, 0, 0).unwrap()),
        ..Default::default()
    };
    let record = parse(r#"{"ts":"2021-01-01T00:00:00Z"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"ts":"2020-01-01T00:00:00Z"}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_record_filter_until() {
    let filter = Filter {
        until: Some(Utc.with_ymd_and_hms(2021, 1, 1, 0, 0, 0).unwrap()),
        ..Default::default()
    };
    let record = parse(r#"{"ts":"2021-01-01T00:00:00Z"}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"ts":"2022-01-01T00:00:00Z"}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_record_filter_fields() {
    let filter = Filter {
        fields: FieldFilterSet::new(["mod=test", "v=42"]).unwrap(),
        ..Default::default()
    };
    let record = parse(r#"{"mod":"test","v":42}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":"test","v":43}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":"test2","v":42}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_record_filter_all() {
    let filter = Filter {
        level: Some(Level::Error),
        since: Some(Utc.with_ymd_and_hms(2021, 1, 1, 0, 0, 0).unwrap()),
        until: Some(Utc.with_ymd_and_hms(2021, 1, 2, 0, 0, 0).unwrap()),
        fields: FieldFilterSet::new(["mod=test", "v=42"]).unwrap(),
    };
    let record = parse(r#"{"level":"error","ts":"2021-01-01T00:00:00Z","mod":"test","v":42}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"level":"info","ts":"2021-01-01T00:00:00Z","mod":"test","v":42}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"level":"error","ts":"2021-01-01T00:00:00Z","mod":"test","v":43}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"level":"error","ts":"2021-01-01T00:00:00Z","mod":"test2","v":42}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_record_filter_or() {
    let filter = FieldFilter::parse("mod=test")
        .unwrap()
        .or(FieldFilter::parse("v=42").unwrap());
    let record = parse(r#"{"mod":"test","v":42}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":"test","v":43}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":"test2","v":42}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":"test2","v":43}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_record_filter_and() {
    let filter = FieldFilter::parse("mod=test")
        .unwrap()
        .and(FieldFilter::parse("v=42").unwrap());
    let record = parse(r#"{"mod":"test","v":42}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":"test","v":43}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":"test2","v":42}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":"test2","v":43}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_key_match() {
    let filter = FieldFilter::parse("mod.test=42").unwrap();
    let record = parse(r#"{"mod.test":42}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":{"test":42}}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":{"test":43}}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":{"test":42,"test2":42}}"#);
    assert!(filter.apply(&record));
}

#[test]
fn test_field_filter_key_match_partial() {
    let filter = FieldFilter::parse("mod.test=42").unwrap();
    let record = parse(r#"{"mod.test":42}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod.test2":42}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":{"test":42}}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":{"test2":42}}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":{"test":42,"test2":42}}"#);
    assert!(filter.apply(&record));
    let filter = FieldFilter::parse("mod.test.inner=42").unwrap();
    let record = parse(r#"{"mod":{"test":{"inner":42}}}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod.test":{"inner":42}}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":{"test":{"inner":43}}}"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_key_match_partial_nested() {
    let filter = FieldFilter::parse("mod.test=42").unwrap();
    let record = parse(r#"{"mod":{"test":42}}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":{"test2":42}}"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"{"mod":{"test":42,"test2":42}}"#);
    assert!(filter.apply(&record));
    let record = parse(r#"{"mod":{"test":42,"test2":42,"test3":42}}"#);
    assert!(filter.apply(&record));
}

#[test]
fn test_field_filter_caller() {
    let filter = FieldFilter::parse("caller~=somesource.py").unwrap();
    let record = parse(r#"caller=somesource.py:42"#);
    assert!(filter.apply(&record));
    let record = parse(r#"caller=somesource.go:42"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_array() {
    let any = FieldFilter::parse("span.[].name=a").unwrap();
    let first = FieldFilter::parse("span.[0].name=b").unwrap();

    let record = parse(r#"{"span":[{"name":"a"},{"name":"b"}]}"#);
    assert!(any.apply(&record));
    assert!(!first.apply(&record));

    let inv = FieldFilter::parse("span.[0a].name=a").unwrap();
    assert!(!inv.apply(&record));

    let inv = FieldFilter::parse("span.[0]x=a").unwrap();
    assert!(!inv.apply(&record));

    let inv = FieldFilter::parse("span.[0.name=a").unwrap();
    assert!(!inv.apply(&record));

    let record = parse(r#"{"span":[{"name":"b"},{"name":"c"}]}"#);
    assert!(!any.apply(&record));
    assert!(first.apply(&record));

    let record = parse(r#"{"span":[]}"#);
    assert!(!any.apply(&record));
    assert!(!first.apply(&record));

    let record = parse(r#"{"span":{"name":"a"}}"#);
    assert!(!any.apply(&record));
    assert!(!first.apply(&record));

    let inv = FieldFilter::parse("span.[0=b").unwrap();
    assert!(!inv.apply(&record));

    let record = parse(r#"{"span":10}"#);
    assert!(!any.apply(&record));
    assert!(!first.apply(&record));

    let any = FieldFilter::parse("span.[]=a").unwrap();
    let first = FieldFilter::parse("span.[0]=b").unwrap();

    let record = parse(r#"{"span":["a","b"]}"#);
    assert!(any.apply(&record));
    assert!(!first.apply(&record));

    let inv = FieldFilter::parse("span.[0=b").unwrap();
    assert!(!inv.apply(&record));

    let inv = FieldFilter::parse("span.x=b").unwrap();
    assert!(!inv.apply(&record));

    let inv = FieldFilter::parse("span.[98172389172389172312983761823]=b").unwrap();
    assert!(!inv.apply(&record));
}

#[test]
fn test_raw_object() {
    let obj = RawObject::Json(json::from_str(r#"{"a":1,"b":2}"#).unwrap());
    let obj = obj.parse().unwrap();
    assert_eq!(obj.fields.len(), 2);
    assert_eq!(obj.fields[0].0, "a");
    assert_eq!(obj.fields[1].0, "b");
}

#[test]
fn test_raw_array() {
    let arr = RawArray::Json(json::from_str(r#"[1,2]"#).unwrap());
    let arr = arr.parse::<2>().unwrap();
    assert_eq!(arr.items.len(), 2);
    assert_eq!(arr.items[0].raw_str(), "1");
    assert_eq!(arr.items[1].raw_str(), "2");
}

#[test]
fn test_array_parser_invalid_type() {
    let arr = RawArray::Json(json::from_str(r#"12"#).unwrap());
    let result = arr.parse::<2>();
    assert!(matches!(result, Err(Error::JsonParseError(_))));
}

#[rstest]
#[case(br#"{"some":{"deep":{"message":"test"}}}"#, Some(r#""test""#))]
#[case(br#"{"some":{"deep":[{"message":"test"}]}}"#, None)]
fn test_nested_predefined_fields(#[case] input: &[u8], #[case] expected: Option<&str>) {
    let predefined = PredefinedFields {
        message: Field {
            names: vec!["some.deep.message".into()],
            show: FieldShowOption::Always,
        }
        .into(),
        ..Default::default()
    };
    let settings = ParserSettings::new(&predefined, [], None);
    let parser = Parser::new(settings);

    let record = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let record = parser.parse(&record.record);
    assert_eq!(record.message.map(|x| x.raw_str()), expected);
    assert_eq!(
        record.fields_for_search().map(|(key, _)| *key).collect::<Vec<_>>(),
        ["some"]
    );
}

#[test]
fn test_ignore_pattern() {
    let predefined = PredefinedFields::default();
    let ignore = vec!["secret".to_string(), "password*".to_string()];
    let settings = ParserSettings::new(&predefined, &ignore, None);
    let parser = Parser::new(settings);

    let input = br#"{"msg":"test","secret":"value","password123":"hidden","visible":"shown"}"#;
    let record = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let record = parser.parse(&record.record);

    let field_keys: Vec<&str> = record.fields().map(|(k, _)| *k).collect();
    assert!(!field_keys.contains(&"secret"));
    assert!(!field_keys.contains(&"password123"));
    assert!(field_keys.contains(&"visible"));
}

#[rstest]
#[case(br#"{"ts":""}"#, None)]
#[case(br#"{"ts":"3"}"#, Some("3"))]
#[case(br#"ts="""#, None)]
#[case(br#"ts="#, None)]
#[case(br#"ts=1"#, Some("1"))]
#[case(br#"ts="2""#, Some("2"))]
fn test_timestamp(#[case] input: &[u8], #[case] expected: Option<&str>) {
    let parser = Parser::new(ParserSettings::default());
    let record = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let record = parser.parse(&record.record);
    assert_eq!(record.ts.map(|x| x.raw()), expected);
}

#[rstest]
#[case(br#"{"level":""}"#, None)]
#[case(br#"{"level":"info"}"#, Some(Level::Info))]
#[case(br#"level="""#, None)]
#[case(br#"level="#, None)]
#[case(br#"level=info"#, Some(Level::Info))]
#[case(br#"level="info""#, Some(Level::Info))]
fn test_level(#[case] input: &[u8], #[case] expected: Option<Level>) {
    let parser = Parser::new(ParserSettings::default());
    let record = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let record = parser.parse(&record.record);
    assert_eq!(record.level, expected);
}

#[rstest]
#[case(br#"{"logger":""}"#, None)]
#[case(br#"{"logger":"x"}"#, Some("x"))]
#[case(br#"logger="""#, None)]
#[case(br#"logger="#, None)]
#[case(br#"logger=x"#, Some("x"))]
#[case(br#"logger="x""#, Some("x"))]
fn test_logger(#[case] input: &[u8], #[case] expected: Option<&str>) {
    let parser = Parser::new(ParserSettings::default());
    let record = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let record = parser.parse(&record.record);
    assert_eq!(record.logger, expected);
}

#[rstest]
#[case(br#"{"caller":""}"#, Caller::none())]
#[case(br#"{"caller":"x"}"#, Caller::with_name("x"))]
#[case(br#"caller="""#, Caller::none())]
#[case(br#"caller="#, Caller::none())]
#[case(br#"caller=x"#, Caller::with_name("x"))]
#[case(br#"caller="x""#, Caller::with_name("x"))]
fn test_caller(#[case] input: &[u8], #[case] expected: Caller) {
    let parser = Parser::new(ParserSettings::default());
    let record = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let record = parser.parse(&record.record);
    assert_eq!(record.caller, expected);
}

#[rstest]
#[case(br#"{"file":""}"#, Caller::none())] // 1
#[case(br#"{"file":"x"}"#, Caller::with_file_line("x", ""))] // 2
#[case(br#"file="""#, Caller::none())] // 3
#[case(br#"file="#, Caller::none())] // 4
#[case(br#"file=x"#, Caller::with_file_line("x", ""))] // 5
#[case(br#"file="x""#, Caller::with_file_line("x", ""))] // 6
#[case(br#"{"line":""}"#, Caller::none())] // 7
#[case(br#"{"line":"8"}"#, Caller::with_file_line("", "8"))] // 8
#[case(br#"line="""#, Caller::none())] // 9
#[case(br#"line="#, Caller::none())] // 10
#[case(br#"line=11"#, Caller::with_file_line("", "11"))] // 11
#[case(br#"line="12""#, Caller::with_file_line("", "12"))] // 12
#[case(br#"{"file":"","line":""}"#, Caller::none())] // 13
#[case(br#"{"file":"x","line":"14"}"#, Caller::with_file_line("x", "14"))] // 14
#[case(br#"file="" line="""#, Caller::none())] // 15
#[case(br#"file= line="#, Caller::none())] // 16
#[case(br#"file=x line=17"#, Caller::with_file_line("x", "17"))] // 17
#[case(br#"file="x" line="18""#, Caller::with_file_line("x", "18"))] // 18
#[case(br#"{"file":"","line":"19"}"#, Caller::with_file_line("", "19"))] // 19
#[case(br#"{"file":"x","line":""}"#, Caller::with_file_line("x", ""))] // 20
#[case(br#"file="" line="21""#, Caller::with_file_line("", "21"))] // 21
#[case(br#"file= line=22"#, Caller::with_file_line("", "22"))] // 22
#[case(br#"file=x line="#, Caller::with_file_line("x", ""))] // 23
#[case(br#"file="x" line="#, Caller::with_file_line("x", ""))] // 24
#[case(br#"file="x" line=21 line=25"#, Caller::with_file_line("x", "25"))] // 25
#[case(br#"file=x line=26 file=y"#, Caller::with_file_line("y", "26"))] // 26
#[case(br#"{"file":123, "file": {}, "line":27}"#, Caller::with_file_line("", "27"))] // 27
#[case(br#"{"caller":"a", "file": "b", "line":28}"#, Caller{name:"a", file:"b",line:"28"})] // 28
#[case(br#"{"file": "b", "line":{}}"#, Caller::with_file_line("b", ""))] // 29
fn test_caller_file_line(#[case] input: &[u8], #[case] expected: Caller) {
    let predefined = PredefinedFields {
        caller_file: Field {
            names: vec!["file".into()],
            show: FieldShowOption::Always,
        }
        .into(),
        caller_line: Field {
            names: vec!["line".into()],
            show: FieldShowOption::Always,
        }
        .into(),
        ..Default::default()
    };
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));
    let record = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let record = parser.parse(&record.record);
    assert_eq!(record.caller, expected);
}

#[rstest]
#[case(b"price=1", RawValue::Number("1"))] // 1
#[case(b"price=1.1", RawValue::Number("1.1"))] // 2
#[case(b"price=1.1.1", RawValue::String(EncodedString::raw("1.1.1")))] // 3
#[case(b"price=3.787e+04", RawValue::Number("3.787e+04"))] // 4
fn test_logfmt_number(#[case] input: &[u8], #[case] expected: RawValue) {
    let record = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let actual = RawValue::auto(record.record.fields().next().unwrap().1.raw_str());
    assert_eq!(actual, expected);
}

#[rstest]
#[case(br#"message=Synced"#, RawValue::String(EncodedString::raw("Synced")))] // 1
#[case(br#"message="Synced""#, RawValue::String(EncodedString::json(r#""Synced""#)))] // 2
#[case(br#"message="Not synced""#, RawValue::String(EncodedString::json(r#""Not synced""#)))] // 3
fn test_logfmt_string(#[case] input: &[u8], #[case] expected: RawValue) {
    let record = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let actual = RawValue::auto(record.record.fields().next().unwrap().1.raw_str());
    assert_eq!(actual, expected);
}

#[rstest]
#[case(r#"msg=Synced"#, "msg=Synced", true)] // 1
#[case(r#"msg="Synced""#, "msg=Synced", true)] // 2
#[case(r#"msg="Not synced""#, "msg=Not synced", true)] // 3
fn test_logfmt_string_filter(#[case] input: &str, #[case] filter: &str, #[case] expected: bool) {
    let filter = FieldFilter::parse(filter).unwrap();
    let record = parse(input);
    assert_eq!(filter.apply(&record), expected);
}

#[rstest]
#[case("price?!=3", r#"price=3"#, false)] // 1
#[case("price?!=3", r#"price=4"#, true)] // 2
#[case("price?!=3", r#"price=3 price=3"#, false)] // 3
#[case("price?!=3", r#"price=3 price=4"#, true)] // 4
#[case("price?!=3", r#"price=2 price=4"#, true)] // 5
#[case("price?!=3", r#"x=a"#, true)] // 6
#[case("price?=3", r#"price=3"#, true)] // 7
#[case("price?=3", r#"price=4"#, false)] // 8
#[case("price?=3", r#"price=3 price=3"#, true)] // 9
#[case("price?=3", r#"price=3 price=4"#, true)] // 10
#[case("price?=3", r#"price=2 price=4"#, false)] // 11
#[case("price?=3", r#"x=a"#, true)] // 12
fn test_logfmt_filter_include_absent(#[case] filter: &str, #[case] input: &str, #[case] expected: bool) {
    let filter = FieldFilter::parse(filter).unwrap();
    let record = parse(input);
    assert_eq!(filter.apply(&record), expected);
}

#[rstest]
#[case::displayed_message(".msg=short", true)]
#[case::other_value(".msg=long", false)]
#[case::negated(".msg!=short", false)]
#[case::earlier_field(".message=long", true)]
fn test_filter_selected_and_displaced_fields(#[case] filter: &str, #[case] expected: bool) {
    let record = parse("ts=1 time=2 timestamp=3 logger=app level=info message=long file=main.rs line=7 msg=short");
    assert_eq!(record.fields().count(), 3);
    assert_eq!(record.message, Some(RawValue::String(EncodedString::raw("short"))));
    assert_eq!(record.fields_for_search().count(), 9);

    let filter = FieldFilter::parse(filter).unwrap();
    assert_eq!(filter.apply(&record), expected);
}

fn parse(s: &str) -> Record<'_> {
    try_parse(s).unwrap()
}

fn try_parse(s: &str) -> Result<Record<'_>> {
    let items = RawRecord::parser().parse(s.as_bytes()).collect_vec();
    assert_eq!(items.len(), 1);
    let raw = items.into_iter().next().unwrap()?.record;
    let parser = Parser::new(ParserSettings::default());
    Ok(parser.parse(&raw))
}

#[test]
fn test_field_filter_regex_matching() {
    let filter = FieldFilter::parse("caller~~=source\\.py$").unwrap();
    let record = parse(r#"caller=somesource.py"#);
    assert!(filter.apply(&record));
    let record = parse(r#"caller=somesource.go"#);
    assert!(!filter.apply(&record));
}

#[test]
fn test_field_filter_negation_with_match() {
    let filter = FieldFilter::parse("message!=hello").unwrap();
    let record = parse(r#"message=hello"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"message=world"#);
    assert!(filter.apply(&record));
}

#[test]
fn test_field_filter_negation_with_value() {
    let filter = FieldFilter::parse("price!=5").unwrap();
    let record = parse(r#"price=5"#);
    assert!(!filter.apply(&record));
    let record = parse(r#"price=10"#);
    assert!(filter.apply(&record));
}

#[rstest]
#[case("logger=xx", "logger=xx", true)]
#[case("logger=xx", "logger=x", false)]
#[case("logger=xx", r#"{"logger":"xx"}"#, true)]
#[case("logger=xx", r#"{"logger":"x"}"#, false)]
fn test_field_filterlogger(#[case] raw_filter: &str, #[case] input: &str, #[case] should_match: bool) {
    let filter = FieldFilter::parse(raw_filter).unwrap();
    let record = parse(input);
    assert_eq!(
        filter.apply(&record),
        should_match,
        "Filter {:?} should {} input {:?}",
        raw_filter,
        if should_match { "match" } else { "not match" },
        input,
    );
}

#[test]
fn test_wrong_field_filter() {
    let result = FieldFilter::parse("xx");
    assert!(result.is_err_and(|e| matches!(e, Error::WrongFieldFilter(_))));
}

#[rstest]
#[case::integer("42", Number::Integer(42))]
#[case::zero("0", Number::Integer(0))]
#[case::negative_integer("-123", Number::Integer(-123))]
#[case::decimal("2.5", Number::Float(2.5))]
#[case::negative_decimal("-2.5", Number::Float(-2.5))]
#[case::scientific_no_decimal("1e10", Number::Float(1e10))]
#[case::scientific_uppercase_e("1E10", Number::Float(1E10))]
#[case::scientific_negative_base("-1e10", Number::Float(-1e10))]
#[case::scientific_negative_exponent("1e-10", Number::Float(1e-10))]
#[case::scientific_explicit_plus("1e+10", Number::Float(1e+10))]
#[case::scientific_zero("0e0", Number::Float(0e0))]
#[case::scientific_overflow("123e456", Number::Float(f64::INFINITY))]
#[case::scientific_with_decimal("1.5e10", Number::Float(1.5e10))]
#[case::scientific_negative_all("-1.5e-10", Number::Float(-1.5e-10))]
#[case::scientific_positive_exponent("3.787e+04", Number::Float(3.787e+04))]
#[case::scientific_small_value("3.787e-04", Number::Float(3.787e-04))]
#[case::scientific_negative_small("-3.787e-04", Number::Float(-3.787e-04))]
fn test_number_from_str(#[case] input: &str, #[case] expected: Number) {
    let result = input.parse::<Number>();
    assert!(result.is_ok(), "Failed to parse '{}': {:?}", input, result.err());
    let parsed = result.unwrap();

    match (parsed, expected) {
        (Number::Integer(a), Number::Integer(b)) => assert_eq!(a, b, "Integer mismatch for '{}'", input),
        (Number::Float(a), Number::Float(b)) => {
            if b.is_infinite() {
                assert!(a.is_infinite(), "Expected infinity for '{}', got {}", input, a);
            } else {
                assert!((a - b).abs() < 1e-10, "Float mismatch for '{}': {} != {}", input, a, b);
            }
        }
        (a, b) => panic!("Type mismatch for '{}': {:?} != {:?}", input, a, b),
    }
}

#[rstest]
#[case::missing_exponent("1e")]
#[case::missing_base("e10")]
#[case::double_e("1ee10")]
#[case::not_a_number("abc")]
#[case::empty("")]
fn test_number_from_str_invalid(#[case] input: &str) {
    let result = input.parse::<Number>();
    assert!(
        result.is_err(),
        "Expected error parsing '{}', but got: {:?}",
        input,
        result
    );
}

#[test]
fn test_number_equality_scientific() {
    let n1 = "10000000000".parse::<Number>().unwrap();
    let n2 = "1e10".parse::<Number>().unwrap();

    assert_eq!(n1, n2, "10000000000 should equal 1e10");
}

#[test]
fn test_object_key_default() {
    let key = ObjectKey::default();
    assert_eq!(&*key, "");
}

#[test]
fn test_object_key_deserialize_invalid_type() {
    let result = json::from_str::<ObjectKey>(r#"42"#);
    assert!(result.is_err());
}

#[test]
fn test_object_parser_invalid_type() {
    let obj = RawObject::Json(json::from_str(r#"12"#).unwrap());
    let result = obj.parse();
    assert!(matches!(result, Err(Error::JsonParseError(_))));
}

#[test]
fn json_raw_fields_preserve_source() {
    let record: RawRecord = json::from_str(r#"{"value":[1.00e+03, {"text":"é\\n"}, null]}"#).unwrap();
    let (_, value) = record.fields().next().unwrap();
    assert_eq!(value.raw_str(), r#"[1.00e+03, {"text":"é\\n"}, null]"#);

    let array = Array::<4>::from_json(value.raw_str()).unwrap();
    let mut items = array.iter();
    assert_eq!(items.next().unwrap().raw_str(), "1.00e+03");
    let object = Object::<4>::from_json(items.next().unwrap().raw_str()).unwrap();
    assert_eq!(object.fields[0].1.raw_str(), r#""é\\n""#);
    assert_eq!(items.next().unwrap().raw_str(), "null");
}

#[test]
fn json_raw_fields_preserve_validation() {
    for input in [
        &br#"{"value":[1,]}"#[..],
        br#"{"value":{"text":"\q"}}"#,
        b"{\"value\":[\"\xff\"]}",
    ] {
        assert!(json::from_slice::<RawRecord>(input).is_err());
    }
}

#[test]
fn json_raw_fields_preserve_reserved_marker_validation() {
    for rejected in [
        r#"{"value":[{"$serde_json::private::RawValue":"null"}]}"#,
        r#"{"value":[{"\u0024serde_json::private::RawValue":"null"}]}"#,
    ] {
        assert!(json::from_str::<RawRecord>(rejected).is_err(), "{rejected}");
    }

    let accepted = r#"{"value":{"ordinary":"$serde_json::private::RawValue"}}"#;
    let record: RawRecord = json::from_str(accepted).unwrap();
    assert_eq!(
        record.fields().next().unwrap().1.raw_str(),
        r#"{"ordinary":"$serde_json::private::RawValue"}"#
    );
}

#[rstest]
#[case::lower_priority_first(b"@timestamp=1704067200 timestamp=1704153600", &[], "timestamp", &["@timestamp"])]
#[case::higher_priority_first(b"timestamp=1704153600 @timestamp=1704067200", &[], "timestamp", &["@timestamp"])]
#[case::empty_candidate(b"@timestamp=1704067200 timestamp=1704153600 ts=", &[], "timestamp", &["@timestamp", "ts"])]
#[case::empty_then_valid_at_same_priority(
    b"ts= ts=1704153600 @timestamp=1704067200",
    &[],
    "ts",
    &["ts", "@timestamp"]
)]
#[case::empty_higher_priority_before_valid(
    b"ts= timestamp=1704153600 @timestamp=1704067200",
    &[],
    "timestamp",
    &["ts", "@timestamp"]
)]
#[case::ignored_alias(b"@timestamp=1704067200 timestamp=1704153600", &["@timestamp"], "timestamp", &[])]
#[case::ignored_alias_before_later_root(
    b"@timestamp=1704067200 message=old request=42 timestamp=1704153600 msg=new",
    &["@timestamp"],
    "timestamp",
    &["message", "request"]
)]
#[case::nested_winner(br#"{"@timestamp":1704067200,"message":"old","event":{"time":1704153600},"msg":"new"}"#, &[], "event.time", &["@timestamp", "message", "event"])]
#[case::nested_alias_displaced(br#"{"event":{"time":1704067200},"ts":1704153600,"@timestamp":1704067200}"#, &[], "ts", &["event", "@timestamp"])]
fn test_multiple_timestamp_matches_preserve_unused_alias(
    #[case] input: &[u8],
    #[case] ignore: &[&str],
    #[case] winner: &str,
    #[case] custom_keys: &[&str],
) {
    let predefined = PredefinedFields {
        time: Field::new(
            ["ts", "event.time", "timestamp", "@timestamp"]
                .map(str::to_owned)
                .into(),
        )
        .into(),
        ..Default::default()
    };
    let patterns: Vec<_> = ignore.iter().map(|pattern| (*pattern).to_owned()).collect();
    let parser = Parser::new(ParserSettings::new(&predefined, &patterns, None));
    let raw = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(record.ts.as_ref().map(|ts| ts.raw()), Some("1704153600"));
    assert_eq!(
        record
            .fields()
            .find(|(key, _)| *key == "@timestamp")
            .map(|(_, value)| value.raw_str()),
        ignore.is_empty().then_some("1704067200"),
    );
    assert_eq!(record.fields().map(|(key, _)| *key).collect::<Vec<_>>(), custom_keys);
    assert!(
        FieldFilter::parse(&format!(".{winner}=1704153600"))
            .unwrap()
            .apply(&record)
    );
}

#[rstest]
#[case::recognized_alias_first(
    b"severity=info request=42 level=unknown",
    [("severity", "info"), ("request", "42"), ("level", "unknown")]
)]
#[case::fallback_first(
    b"level=unknown severity=info request=42",
    [("level", "unknown"), ("severity", "info"), ("request", "42")]
)]
fn test_level_fallback_preserves_displaced_alias(#[case] input: &[u8], #[case] expected: [(&str, &str); 3]) {
    let mut predefined = PredefinedFields::default();
    predefined.level.variants[0].names.push("severity".into());
    predefined.level.variants[0].level = Some(Level::Warning.into());
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));
    let raw = RawRecord::parser().parse(input).next().unwrap().unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(record.level, Some(Level::Warning));
    let fields: Vec<_> = record.fields().map(|(key, value)| (*key, value.raw_str())).collect();
    assert_eq!(fields, expected);
}

#[rstest]
#[case::lower_priority_first("@timestamp=1704067200 request=42 timestamp=1704153600")]
#[case::higher_priority_first("timestamp=1704153600 @timestamp=1704067200 request=42")]
fn test_displaced_alias_keeps_custom_field_order(#[case] input: &str) {
    let predefined = PredefinedFields {
        time: Field::new(vec!["timestamp".into(), "@timestamp".into()]).into(),
        ..Default::default()
    };
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));
    let raw = RawRecord::parser().parse(input.as_bytes()).next().unwrap().unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(
        record.fields().map(|(key, _)| *key).collect::<Vec<_>>(),
        ["@timestamp", "request"]
    );
}

#[test]
fn test_first_level_variant_wins_when_names_overlap() {
    let predefined = PredefinedFields {
        level: LevelField {
            show: FieldShowOption::Auto,
            variants: vec![
                RawLevelFieldVariant {
                    names: vec!["level".into()],
                    values: vec![
                        (Level::Error.into(), vec!["error".into()]),
                        (Level::Info.into(), vec!["info".into()]),
                    ]
                    .into_iter()
                    .collect(),
                    level: None,
                },
                RawLevelFieldVariant {
                    names: vec!["level".into()],
                    values: HashMap::new(),
                    level: Some(Level::Info.into()),
                },
            ],
        },
        ..Default::default()
    };
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));

    let raw = RawRecord::parser()
        .parse(br#"{"level":"error"}"#)
        .next()
        .unwrap()
        .unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(
        record.level,
        Some(Level::Error),
        "the first variant should win; the second must not overwrite it"
    );
}

#[test]
fn test_fallback_only_variant_resolves_level() {
    let predefined = PredefinedFields {
        level: LevelField {
            show: FieldShowOption::Auto,
            variants: vec![
                RawLevelFieldVariant {
                    names: vec!["v".into()],
                    values: vec![(Level::Info.into(), vec!["1".into()])]
                        .into_iter()
                        .collect(),
                    level: None,
                },
                RawLevelFieldVariant {
                    names: vec!["err".into()],
                    values: HashMap::new(),
                    level: Some(Level::Error.into()),
                },
            ],
        },
        ..Default::default()
    };
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));

    let raw = RawRecord::parser()
        .parse(br#"{"err":"something went wrong"}"#)
        .next()
        .unwrap()
        .unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(
        record.level,
        Some(Level::Error),
        "a variant with only a fallback level should assign the level"
    );
}

#[test]
fn test_fallback_variant_does_not_override_earlier_variant_with_different_names() {
    let predefined = PredefinedFields {
        level: LevelField {
            show: FieldShowOption::Auto,
            variants: vec![
                RawLevelFieldVariant {
                    names: vec!["v".into()],
                    values: vec![
                        (Level::Warning.into(), vec!["0".into()]),
                        (Level::Info.into(), vec!["1".into()]),
                    ]
                    .into_iter()
                    .collect(),
                    level: None,
                },
                RawLevelFieldVariant {
                    names: vec!["err".into()],
                    values: HashMap::new(),
                    level: Some(Level::Error.into()),
                },
            ],
        },
        ..Default::default()
    };
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));

    let raw = RawRecord::parser()
        .parse(br#"{"v":"1","err":"connection reset"}"#)
        .next()
        .unwrap()
        .unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(
        record.level,
        Some(Level::Info),
        "the first variant (v=1 -> info) has higher priority than the fallback"
    );
}

#[test]
fn test_unmatched_value_without_fallback_does_not_block_later_variant() {
    // v=9 is unrecognised and v has no fallback, so the level slot stays
    // unclaimed and err (with fallback Error) should supply the level.
    let predefined = PredefinedFields {
        level: LevelField {
            show: FieldShowOption::Auto,
            variants: vec![
                RawLevelFieldVariant {
                    names: vec!["v".into()],
                    values: vec![
                        (Level::Warning.into(), vec!["0".into()]),
                        (Level::Info.into(), vec!["1".into()]),
                    ]
                    .into_iter()
                    .collect(),
                    level: None,
                },
                RawLevelFieldVariant {
                    names: vec!["err".into()],
                    values: HashMap::new(),
                    level: Some(Level::Error.into()),
                },
            ],
        },
        ..Default::default()
    };
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));

    // v appears before err in the record
    let raw = RawRecord::parser()
        .parse(br#"{"v":"9","err":"connection reset"}"#)
        .next()
        .unwrap()
        .unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(
        record.level,
        Some(Level::Error),
        "unmatched v=9 (no fallback) must not block err from assigning Error"
    );
}

#[test]
fn test_unmatched_value_without_fallback_reversed_field_order() {
    // Same config, but err appears before v in the record — err assigns
    // Error first, v=9 is unrecognised and must not override it.
    let predefined = PredefinedFields {
        level: LevelField {
            show: FieldShowOption::Auto,
            variants: vec![
                RawLevelFieldVariant {
                    names: vec!["v".into()],
                    values: vec![
                        (Level::Warning.into(), vec!["0".into()]),
                        (Level::Info.into(), vec!["1".into()]),
                    ]
                    .into_iter()
                    .collect(),
                    level: None,
                },
                RawLevelFieldVariant {
                    names: vec!["err".into()],
                    values: HashMap::new(),
                    level: Some(Level::Error.into()),
                },
            ],
        },
        ..Default::default()
    };
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));

    let raw = RawRecord::parser()
        .parse(br#"{"err":"connection reset","v":"9"}"#)
        .next()
        .unwrap()
        .unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(
        record.level,
        Some(Level::Error),
        "err assigns Error first; unmatched v=9 must not override it"
    );
}

#[test]
fn test_overlapping_dotted_path_preserves_earlier_level() {
    // `level` is registered first with values; `level.code` must not
    // overwrite it.
    let predefined = PredefinedFields {
        level: LevelField {
            show: FieldShowOption::Auto,
            variants: vec![
                RawLevelFieldVariant {
                    names: vec!["level".into()],
                    values: vec![
                        (Level::Error.into(), vec!["error".into()]),
                        (Level::Info.into(), vec!["info".into()]),
                    ]
                    .into_iter()
                    .collect(),
                    level: None,
                },
                RawLevelFieldVariant {
                    names: vec!["level.code".into()],
                    values: HashMap::new(),
                    level: Some(Level::Warning.into()),
                },
            ],
        },
        ..Default::default()
    };
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));

    let raw = RawRecord::parser()
        .parse(br#"{"level":"error"}"#)
        .next()
        .unwrap()
        .unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(
        record.level,
        Some(Level::Error),
        "level.code must not overwrite an earlier level mapping"
    );
}

#[test]
fn test_overlapping_dotted_path_reversed_preserves_earlier_nested() {
    // `level.code` is registered first with values; `level` must not
    // overwrite the nested entry that routes to it.
    let predefined = PredefinedFields {
        level: LevelField {
            show: FieldShowOption::Auto,
            variants: vec![
                RawLevelFieldVariant {
                    names: vec!["level.code".into()],
                    values: vec![
                        (Level::Error.into(), vec!["error".into()]),
                        (Level::Info.into(), vec!["info".into()]),
                    ]
                    .into_iter()
                    .collect(),
                    level: None,
                },
                RawLevelFieldVariant {
                    names: vec!["level".into()],
                    values: HashMap::new(),
                    level: Some(Level::Warning.into()),
                },
            ],
        },
        ..Default::default()
    };
    let parser = Parser::new(ParserSettings::new(&predefined, [], None));

    let raw = RawRecord::parser()
        .parse(br#"{"level":{"code":"error"}}"#)
        .next()
        .unwrap()
        .unwrap();
    let record = parser.parse(&raw.record);
    assert_eq!(
        record.level,
        Some(Level::Error),
        "level must not overwrite a nested level.code mapping"
    );
}
