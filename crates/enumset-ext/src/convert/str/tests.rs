#![cfg(feature = "clap")]

use super::*;
use clap::{Arg, Command, builder::TypedValueParser, error::ErrorKind};

#[derive(enumset::EnumSetType)]
enum TestValue {
    First,
    Second,
}

impl fmt::Display for TestValue {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::First => f.write_str("first"),
            Self::Second => f.write_str("second"),
        }
    }
}

impl FromStr for TestValue {
    type Err = ();

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s {
            "first" => Ok(Self::First),
            "second-alias" => Ok(Self::Second),
            _ => Err(()),
        }
    }
}

#[test]
fn test_clap_parser_default() {
    let _ = ClapParser::<()>::default();
}

#[test]
fn test_clap_parser_invalid_values() {
    let parser = EnumSet::<TestValue>::clap_parser();
    let cmd = Command::new("test").arg(Arg::new("values").long("values").value_parser(parser.clone()));
    let values: Vec<_> = parser
        .possible_values()
        .unwrap()
        .map(|value| value.get_name().to_owned())
        .collect();
    assert_eq!(values, ["first", "second"]);

    let error = cmd
        .clone()
        .try_get_matches_from(["test", "--values", "first, unknown"])
        .unwrap_err();
    assert_eq!(error.kind(), ErrorKind::InvalidValue);
    assert!(error.to_string().contains("unknown"));

    // A displayed value can be accepted by Clap while FromStr requires an alias.
    let error = cmd
        .try_get_matches_from(["test", "--values", "first, second"])
        .unwrap_err();
    assert_eq!(error.kind(), ErrorKind::InvalidValue);
    assert!(error.to_string().contains("cannot parse \"second\""));
}
