use std::fmt;

use ::json::value::RawValue as SerdeRawValue;
use serde::de::{self, Deserialize, Deserializer, MapAccess, Visitor};

const TOKEN: &str = "$serde_json::private::RawValue";

/// A slice captured by serde_json's text deserializer after it validates the value.
#[derive(Debug)]
#[repr(transparent)]
pub struct RawValue(str);

impl RawValue {
    #[inline]
    pub fn get(&self) -> &str {
        &self.0
    }
}

// Used only with serde_json's text deserializer, whose raw-value protocol
// supplies an already scanned, UTF-8 checked slice through a synthetic map.
impl<'de: 'a, 'a> Deserialize<'de> for &'a RawValue {
    #[inline]
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_newtype_struct(TOKEN, RawValueVisitor)
    }
}

struct RawValueVisitor;

impl<'de> Visitor<'de> for RawValueVisitor {
    type Value = &'de RawValue;

    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("a borrowed raw JSON value")
    }

    #[inline]
    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
        let Some((TOKEN, value)) = map.next_entry::<&str, &str>()? else {
            return Err(de::Error::invalid_type(de::Unexpected::Map, &self));
        };

        // serde_json 1.0.157's second scan also rejects its reserved marker
        // in nested objects. The leading dollar sign can be literal or escaped.
        let bytes = value.as_bytes();
        if matches!(bytes, [b'{' | b'[', ..])
            && memchr::memchr2_iter(b'$', b'\\', bytes).any(|i| bytes[i] == b'$' || bytes[i..].starts_with(br"\u0024"))
        {
            super::from_str::<&SerdeRawValue>(value).map_err(de::Error::custom)?;
        }

        // SAFETY: RawValue is transparent over str and has the same layout and metadata.
        Ok(unsafe { &*(value as *const str as *const RawValue) })
    }
}

#[cfg(test)]
mod tests;
