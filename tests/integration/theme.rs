//! Lookup of theme files in the configuration directories on the file system of the OS.

use std::path::PathBuf;

use hl::{
    appdirs::AppDirs,
    themecfg::{Color, Element, Error, PlainColor, RGB, Theme},
};

use crate::support::{assets, repo::repo_file};

/// The configuration directories with the custom theme fixtures in their `themes` directory.
fn dirs() -> AppDirs {
    dirs_at(assets::file("fixtures"))
}

/// The configuration directories with `config_dir` as the user configuration directory.
fn dirs_at(config_dir: PathBuf) -> AppDirs {
    AppDirs {
        config_dir,
        cache_dir: Default::default(),
        system_config_dirs: Default::default(),
    }
}

#[test]
fn test_load() {
    let dirs = dirs();
    assert_ne!(Theme::load(&dirs, "test").unwrap().elements.len(), 0);
    assert_ne!(Theme::load(&dirs, "test.toml").unwrap().elements.len(), 0);
    assert_ne!(Theme::load(&dirs, "universal").unwrap().elements.len(), 0);
    // A path starting with `./` is relative to the current directory, which cargo sets to the package root for tests.
    assert_ne!(
        Theme::load(&dirs, "./src/testing/assets/themes/test.toml")
            .unwrap()
            .elements
            .len(),
        0
    );
    assert!(matches!(
        Theme::load(&dirs, "non-existent"),
        Err(Error::ThemeNotFound { .. })
    ));
    assert!(matches!(
        Theme::load(&dirs, "invalid"),
        Err(Error::FailedToLoadCustomTheme { .. })
    ));
}

#[test]
fn test_load_theme_path_that_is_not_a_file() {
    // In this directory `invalid-type.yaml` is a directory, which cannot be read as a theme file.
    let dirs = dirs_at(assets::file(""));
    match Theme::load(&dirs, "invalid-type") {
        Err(Error::FailedToLoadCustomTheme { path, .. }) => {
            assert!(
                path.ends_with("invalid-type.yaml"),
                "unexpected path: {}",
                path.display()
            );
        }
        other => panic!("Expected FailedToLoadCustomTheme error, got: {:?}", other),
    }
}

#[test]
fn test_load_with_overlays() {
    let dirs = dirs();

    // Test loading with valid overlay
    let theme = Theme::load_with_overlays(&dirs, "test", &["@accent-italic"]).unwrap();
    assert_ne!(theme.elements.len(), 0);

    // Test loading with empty overlays
    let theme = Theme::load_with_overlays(&dirs, "test", &[] as &[&str]).unwrap();
    assert_ne!(theme.elements.len(), 0);

    // Test loading with multiple overlays (including duplicates)
    let theme = Theme::load_with_overlays(&dirs, "test", &["@accent-italic", "@accent-italic"]).unwrap();
    assert_ne!(theme.elements.len(), 0);

    // Test loading with non-existent overlay
    let result = Theme::load_with_overlays(&dirs, "test", &["@nonexistent"]);
    assert!(result.is_err());
    if let Err(Error::ThemeOverlayNotFound { name, .. }) = result {
        assert_eq!(name.as_ref(), "@nonexistent");
    } else {
        panic!("Expected ThemeOverlayNotFound error");
    }
}

#[test]
fn test_v0_file_format_priority() {
    // Both `dedup-test.yaml` and `dedup-test.toml` exist, and the YAML file wins.
    let theme = Theme::load(&dirs(), "dedup-test").unwrap();
    assert_eq!(
        theme.elements[&Element::Key].foreground,
        Some(Color::Plain(PlainColor::Cyan)),
        "dedup-test.yaml should be loaded before dedup-test.toml"
    );
}

#[test]
fn test_theme_list() {
    let themes = Theme::list(&dirs()).unwrap();

    assert!(themes.contains_key("universal"));

    assert!(themes.contains_key("test"));
}

#[test]
fn test_theme_not_found_error() {
    let result = Theme::load(&dirs(), "nonexistent");

    assert!(result.is_err());
    match result {
        Err(Error::ThemeNotFound { name, .. }) => {
            assert_eq!(name.as_ref(), "nonexistent");
        }
        _ => panic!("Expected ThemeNotFound error"),
    }
}

#[test]
fn test_filesystem_error_handling() {
    let result = Theme::load(&dirs(), "definitely-does-not-exist-12345");
    assert!(result.is_err(), "Should fail when theme file doesn't exist");

    match result {
        Err(Error::ThemeNotFound { name, .. }) => {
            assert_eq!(name.as_ref(), "definitely-does-not-exist-12345");
        }
        _ => panic!("Expected ThemeNotFound error for non-existent file"),
    }

    let missing_dirs = dirs_at(repo_file("nonexistent/directory/that/does/not/exist"));
    assert!(
        matches!(
            Theme::load(&missing_dirs, "any-theme"),
            Err(Error::ThemeNotFound { .. })
        ),
        "A missing themes directory should not be an error of its own"
    );
}

#[test]
fn test_overlay_parse_error() {
    let result = Theme::load_with_overlays(&dirs(), "test", &["malformed"]);

    assert!(result.is_err(), "Should fail when overlay has parse error");

    match result {
        Err(Error::FailedToLoadCustomTheme { .. }) => {}
        Err(e) => panic!("Expected parse error for malformed overlay theme, got: {:?}", e),
        Ok(_) => panic!("Expected error but got Ok"),
    }
}

#[test]
fn test_silent_on_success() {
    let result = Theme::load(&dirs(), "test-fullname.yaml");

    assert!(result.is_ok(), "Theme load should succeed silently");

    let result = Theme::load(&dirs(), "test");
    assert!(result.is_ok(), "Theme load via AppDirs should succeed silently");
}

#[test]
fn test_theme_stem_deduplication() {
    let themes = Theme::list(&dirs()).unwrap();

    let dedup_count = themes.keys().filter(|k| k.as_ref() == "dedup-test").count();

    assert_eq!(
        dedup_count, 1,
        "Theme stem 'dedup-test' should appear exactly once in listing, even though both .yaml and .toml exist"
    );

    assert!(
        themes.contains_key("dedup-test"),
        "dedup-test should be present in theme listing"
    );
}

#[test]
fn test_custom_theme_priority_over_stock() {
    let theme = Theme::load(&dirs(), "universal").unwrap();

    assert_eq!(
        theme.elements[&Element::Key].foreground,
        Some(Color::RGB(RGB(255, 0, 255))),
        "Custom universal theme should override stock: key should be bright magenta #FF00FF"
    );
    assert_eq!(
        theme.elements[&Element::Message].foreground,
        Some(Color::RGB(RGB(0, 255, 255))),
        "Custom universal theme should override stock: message should be bright cyan #00FFFF"
    );
    assert_eq!(
        theme.elements[&Element::Time].foreground,
        Some(Color::RGB(RGB(255, 255, 0))),
        "Custom universal theme should override stock: time should be bright yellow #FFFF00"
    );
    assert_eq!(
        theme.elements[&Element::Level].foreground,
        Some(Color::RGB(RGB(255, 0, 0))),
        "Custom universal theme should override stock: level should be bright red #FF0000"
    );
}

#[test]
fn test_lookup_limited_to_config_dir() {
    let theme = Theme::load(&dirs(), "test").unwrap();
    assert!(
        !theme.elements.is_empty(),
        "Theme should load from custom config_dir path via AppDirs"
    );

    let result = Theme::load(&dirs_at(repo_file("etc/defaults")), "test");
    assert!(
        result.is_err(),
        "Theme 'test' should not be found in different config_dir (etc/defaults)"
    );
}

#[test]
fn test_theme_name_suggestions() {
    let result = Theme::load(&dirs(), "universl");
    assert!(result.is_err(), "Loading non-existent theme should fail");

    match result.unwrap_err() {
        Error::ThemeNotFound { name, suggestions } => {
            assert_eq!(name.as_ref(), "universl");
            assert!(
                !suggestions.is_empty(),
                "Should provide suggestions for typo 'universl' (likely 'universal')"
            );
        }
        other => panic!("Expected ThemeNotFound error, got: {:?}", other),
    }

    let result = Theme::load(&dirs(), "tst");
    assert!(result.is_err(), "Loading non-existent theme should fail");

    match result.unwrap_err() {
        Error::ThemeNotFound { name, suggestions } => {
            assert_eq!(name.as_ref(), "tst");
            assert!(
                !suggestions.is_empty(),
                "Should provide suggestions for typo 'tst' (likely 'test')"
            );
        }
        other => panic!("Expected ThemeNotFound error, got: {:?}", other),
    }
}
