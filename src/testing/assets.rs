//! Test assets in `src/testing/assets/`, embedded at compile time.
//!
//! Each macro takes the path of an asset relative to that directory, as a string literal or a macro call that expands to one, such as [`concat!`].

/// The absolute path of the test assets directory, with a trailing slash.
macro_rules! root {
    () => {
        concat!(env!("CARGO_MANIFEST_DIR"), "/src/testing/assets/")
    };
}
pub(crate) use root;

/// Embeds the test asset at `$path` as a string, like [`include_str!`].
macro_rules! str {
    ($path:expr) => {
        include_str!(concat!($crate::testing::assets::root!(), $path))
    };
}
pub(crate) use str;

/// Embeds the test asset at `$path` as a byte array, like [`include_bytes!`].
macro_rules! bytes {
    ($path:expr) => {
        include_bytes!(concat!($crate::testing::assets::root!(), $path))
    };
}
pub(crate) use bytes;
