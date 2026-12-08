use std::iter::empty;

use serde::de::value::{Error, MapDeserializer};

use super::*;

#[test]
fn rejects_missing_raw_value() {
    let map = MapDeserializer::<_, Error>::new(empty::<(&str, &str)>());
    let error = RawValueVisitor.visit_map(map).unwrap_err();
    assert_eq!(
        error.to_string(),
        "invalid type: map, expected a borrowed raw JSON value"
    );
}
