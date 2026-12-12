//! Loading of the configuration from files of the OS.

use hl::config;

use crate::support::{assets, hl::Hl, repo::repo_file};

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
    let mut config = std::ffi::OsString::from("--config=");
    config.push(repo_file(&format!("etc/defaults/config-{name}.toml")));
    assert_cli_formats_record(Hl::command().arg(config), record, "2024-01-01 00:00:00.000 [INF] ready");
}

fn assert_cli_formats_record(command: &mut std::process::Command, record: &str, expected: &str) {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("app.log");
    std::fs::write(&input, format!("{record}\n")).unwrap();
    let output = command.arg(input).output().unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    assert_eq!(String::from_utf8(output.stdout).unwrap().trim_end(), expected);
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
#[rstest::rstest]
#[case::discovered("k8s", None)]
#[case::overridden("ecs", Some("k8s"))]
fn test_cli_discovers_user_config(#[case] discovered: &str, #[case] explicit: Option<&str>) {
    // The CLI's system configuration directory cannot be redirected with XDG_CONFIG_HOME.
    let system_config_dir = std::path::Path::new("/etc/hl");
    match std::fs::symlink_metadata(system_config_dir) {
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {}
        result => {
            eprintln!("Skipping config discovery test because {system_config_dir:?} may affect the result: {result:?}");
            return;
        }
    }

    let dir = tempfile::tempdir().unwrap();
    let config_dir = dir.path().join("hl");
    std::fs::create_dir(&config_dir).unwrap();
    let fixture = std::fs::read_to_string(repo_file(&format!("etc/defaults/config-{discovered}.toml"))).unwrap();
    // The discovered time format must survive even when the explicit config overrides the field names.
    std::fs::write(
        config_dir.join("config.toml"),
        format!("time-format = \"%Y\"\n{fixture}"),
    )
    .unwrap();

    let mut command = Hl::command_with_config_discovery();
    command
        .env("XDG_CONFIG_HOME", dir.path())
        .env("XDG_CACHE_HOME", dir.path());
    if let Some(name) = explicit {
        command
            .arg("--config")
            .arg(repo_file(&format!("etc/defaults/config-{name}.toml")));
    }
    assert_cli_formats_record(
        &mut command,
        r#"{"ts":"2024-01-01T00:00:00Z","v":1,"msg":"ready"}"#,
        "2024 [INF] ready",
    );
}
