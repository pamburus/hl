//! Loading of the configuration from files of the OS.

use hl::config;

use crate::support::{assets, repo::repo_file};

#[test]
fn test_load_toml_file() {
    let settings = config::at([repo_file("etc/defaults/config-k8s.toml")])
        .no_default(true)
        .load()
        .unwrap();
    assert_eq!(settings.fields.predefined.time.0.names, &["ts"]);
}

#[test]
fn test_load_yaml_file() {
    let settings = config::at([assets::file("configs/issue-288.yaml")])
        .no_default(true)
        .load()
        .unwrap();
    assert_eq!(settings.fields.predefined.level.variants.len(), 1);
    assert_eq!(settings.fields.predefined.level.variants[0].names, &["level"]);
}

#[test]
fn test_load_missing_file() {
    let err = config::at([repo_file("etc/defaults/missing.toml")])
        .no_default(true)
        .load()
        .unwrap_err();
    assert!(err.to_string().contains("missing.toml"), "{err}");
}

#[rstest::rstest]
#[case::kubernetes("k8s", r#"{"ts":"2024-01-01T00:00:00Z","v":1,"msg":"ready"}"#)]
#[case::elastic(
    "ecs",
    r#"{"@timestamp":"2024-01-01T00:00:00Z","log.level":"info","message":"ready"}"#
)]
fn test_cli_uses_bundled_config(#[case] name: &str, #[case] record: &str) {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("app.log");
    std::fs::write(&input, format!("{record}\n")).unwrap();
    let mut config = std::ffi::OsString::from("--config=");
    config.push(repo_file(&format!("etc/defaults/config-{name}.toml")));
    let output = crate::support::hl::Hl::command()
        .arg(config)
        .arg(input)
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    assert_eq!(
        String::from_utf8(output.stdout).unwrap().trim_end(),
        "2024-01-01 00:00:00.000 [INF] ready"
    );
}

#[test]
fn test_load_auto() {
    config::load().unwrap();
}
