//! Lookup of theme files in the configuration directories on the file system of the OS.

use std::path::PathBuf;

use enumset::{EnumSet, enum_set};
use hl::{
    app::list_themes,
    appdirs::AppDirs,
    config,
    help::Formatter,
    themecfg::{Color, Element, Error, Mode, PlainColor, RGB, Tag, Theme},
};

use crate::support::{assets, hl::Hl, repo::repo_file};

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

    let base = Theme::load_with_overlays(&dirs, "frostline", &[] as &[&str]).unwrap();
    let single = Theme::load_with_overlays(&dirs, "frostline", &["@accent-italic"]).unwrap();
    let repeated = Theme::load_with_overlays(&dirs, "frostline", &["@accent-italic", "@accent-italic"]).unwrap();

    assert!(!base.elements[&Element::Key].modes.adds.contains(Mode::Italic));
    assert!(single.elements[&Element::Key].modes.adds.contains(Mode::Italic));
    assert_eq!(repeated.elements[&Element::Key], single.elements[&Element::Key]);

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

#[rstest::rstest]
#[case::all("--list-themes", None)]
#[case::dark_16color("--list-themes=dark,16color", Some(enum_set!(Tag::Dark | Tag::Palette16)))]
fn test_cli_lists_themes(#[case] arg: &str, #[case] tags: Option<EnumSet<Tag>>) {
    // Compare the CLI with the listing for the same directories, which can contain user overrides.
    let mut expected = Vec::new();
    list_themes(
        &config::app_dirs().unwrap(),
        tags,
        Formatter::with_width(&mut expected, None),
    )
    .unwrap();
    let output = Hl::command().arg(arg).output().unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    assert_eq!(
        String::from_utf8(output.stdout).unwrap(),
        String::from_utf8(expected).unwrap()
    );
}

#[rstest::rstest]
#[case::all(None, true)]
#[case::dark_16color(Some(enum_set!(Tag::Dark | Tag::Palette16)), false)]
fn test_lists_bundled_themes(#[case] tags: Option<EnumSet<Tag>>, #[case] unfiltered: bool) {
    let config = tempfile::tempdir().unwrap();
    let mut output = Vec::new();
    list_themes(
        &dirs_at(config.path().to_path_buf()),
        tags,
        Formatter::with_width(&mut output, None),
    )
    .unwrap();
    let themes = String::from_utf8(output).unwrap();
    assert!(themes.lines().any(|line| line == "frostline"), "{themes}");
    for excluded in ["classic-light", "ayu-dark-24"] {
        assert_eq!(themes.lines().any(|line| line == excluded), unfiltered, "{themes}");
    }
}

#[test]
fn test_cli_applies_frostline_with_forced_color() {
    let render = |theme: &str| {
        let output = Hl::command()
            .args(["--color=always", "--theme"])
            .arg(repo_file(&format!("etc/defaults/themes/{theme}.toml")))
            .arg(repo_file("sample/prometheus.log"))
            .output()
            .unwrap();
        assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
        let stdout = String::from_utf8(output.stdout).unwrap();
        let record = stdout.lines().find(|line| line.contains("Starting Prometheus Server"));
        record
            .unwrap_or_else(|| panic!("missing record in {stdout}"))
            .to_owned()
    };

    let frostline = render("frostline");
    assert!(frostline.contains("\x1b["), "{frostline}");
    assert_ne!(frostline, render("classic"));
}
