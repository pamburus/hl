// The other platforms cannot replace files.
#[cfg(any(target_vendor = "apple", target_os = "android", target_os = "linux", windows))]
mod replace;
