//! Environment variable parsing for recorder policy overrides.

use crate::policy::model::{
    apply_policy_update, parse_monitoring_tool_id, MonitoringToolIdUpdate, OnRecorderError,
    PolicyPath, PolicyUpdate,
};
use recorder_errors::{usage, ErrorCode, RecorderResult};
use std::env;
use std::str::FromStr;

/// Environment variable configuring how the recorder reacts to internal errors.
pub const ENV_ON_RECORDER_ERROR: &str = "CODETRACER_ON_RECORDER_ERROR";
/// Environment variable enforcing that a trace file must be produced.
pub const ENV_REQUIRE_TRACE: &str = "CODETRACER_REQUIRE_TRACE";
/// Environment variable toggling whether partial trace files are kept.
pub const ENV_KEEP_PARTIAL_TRACE: &str = "CODETRACER_KEEP_PARTIAL_TRACE";
/// Environment variable controlling log level for the recorder crate.
pub const ENV_LOG_LEVEL: &str = "CODETRACER_LOG_LEVEL";
/// Environment variable pointing to a log destination file.
pub const ENV_LOG_FILE: &str = "CODETRACER_LOG_FILE";
/// Environment variable enabling JSON error trailers on stderr.
pub const ENV_JSON_ERRORS: &str = "CODETRACER_JSON_ERRORS";
/// Environment variable toggling IO capture strategies.
pub const ENV_CAPTURE_IO: &str = "CODETRACER_CAPTURE_IO";
/// Environment variable toggling globals-based module name resolution.
pub const ENV_MODULE_NAME_FROM_GLOBALS: &str = "CODETRACER_MODULE_NAME_FROM_GLOBALS";
/// Environment variable toggling whether the recorder mirrors script exit codes.
pub const ENV_PROPAGATE_SCRIPT_EXIT: &str = "CODETRACER_PROPAGATE_SCRIPT_EXIT";
/// Environment variable pinning the `sys.monitoring` tool id.
///
/// An integer from 0 to 5 pins that id. An empty value or `auto` clears a
/// pin and lets the recorder choose. When the variable is unset, a previous
/// pin is left unchanged.
pub const ENV_MONITORING_TOOL_ID: &str = "CODETRACER_MONITORING_TOOL_ID";

/// Load policy overrides from environment variables.
pub fn configure_policy_from_env() -> RecorderResult<()> {
    let mut update = PolicyUpdate::default();

    if let Ok(value) = env::var(ENV_ON_RECORDER_ERROR) {
        let on_err = OnRecorderError::from_str(&value).map_err(|err| err.0)?;
        update.on_recorder_error = Some(on_err);
    }

    if let Ok(value) = env::var(ENV_REQUIRE_TRACE) {
        update.require_trace = Some(parse_bool(&value)?);
    }

    if let Ok(value) = env::var(ENV_KEEP_PARTIAL_TRACE) {
        update.keep_partial_trace = Some(parse_bool(&value)?);
    }

    if let Ok(value) = env::var(ENV_LOG_LEVEL) {
        update.log_level = Some(value);
    }

    if let Ok(value) = env::var(ENV_LOG_FILE) {
        let path = if value.trim().is_empty() {
            PolicyPath::Clear
        } else {
            PolicyPath::Value(value.into())
        };
        update.log_file = Some(path);
    }

    if let Ok(value) = env::var(ENV_JSON_ERRORS) {
        update.json_errors = Some(parse_bool(&value)?);
    }

    if let Ok(value) = env::var(ENV_CAPTURE_IO) {
        let (line_proxies, fd_fallback) = parse_capture_io(&value)?;
        update.io_capture_line_proxies = Some(line_proxies);
        update.io_capture_fd_fallback = Some(fd_fallback);
    }

    if let Ok(value) = env::var(ENV_MODULE_NAME_FROM_GLOBALS) {
        update.module_name_from_globals = Some(parse_bool(&value)?);
    }

    if let Ok(value) = env::var(ENV_PROPAGATE_SCRIPT_EXIT) {
        update.propagate_script_exit = Some(parse_bool(&value)?);
    }

    if let Ok(value) = env::var(ENV_MONITORING_TOOL_ID) {
        update.monitoring_tool_id = Some(parse_monitoring_tool_id_env(&value)?);
    }

    apply_policy_update(update);
    Ok(())
}

fn parse_monitoring_tool_id_env(value: &str) -> RecorderResult<MonitoringToolIdUpdate> {
    let trimmed = value.trim();
    if trimmed.is_empty() || trimmed.eq_ignore_ascii_case("auto") {
        return Ok(MonitoringToolIdUpdate::Automatic);
    }
    let parsed = trimmed.parse::<i64>().map_err(|_| {
        usage!(
            ErrorCode::InvalidPolicyValue,
            "invalid monitoring_tool_id '{}' (expected an integer from 0 to 5, or 'auto')",
            trimmed
        )
    })?;
    Ok(MonitoringToolIdUpdate::Pin(parse_monitoring_tool_id(
        parsed,
    )?))
}

fn parse_bool(value: &str) -> RecorderResult<bool> {
    match value.trim().to_ascii_lowercase().as_str() {
        "1" | "true" | "t" | "yes" | "y" => Ok(true),
        "0" | "false" | "f" | "no" | "n" => Ok(false),
        other => Err(usage!(
            ErrorCode::InvalidPolicyValue,
            "invalid boolean value '{}' (expected true/false)",
            other
        )),
    }
}

fn parse_capture_io(value: &str) -> RecorderResult<(bool, bool)> {
    let trimmed = value.trim();
    if trimmed.is_empty() {
        let default = crate::policy::model::IoCapturePolicy::default();
        return Ok((default.line_proxies, default.fd_fallback));
    }

    let lower = trimmed.to_ascii_lowercase();
    if matches!(
        lower.as_str(),
        "0" | "off" | "false" | "disable" | "disabled" | "none"
    ) {
        return Ok((false, false));
    }
    if matches!(lower.as_str(), "1" | "on" | "true" | "enable" | "enabled") {
        return Ok((true, false));
    }

    let mut line_proxies = false;
    let mut fd_fallback = false;
    for token in lower.split(|c| matches!(c, ',' | '+')) {
        match token.trim() {
            "" => {}
            "proxies" | "proxy" => line_proxies = true,
            "fd" | "mirror" | "fallback" => {
                line_proxies = true;
                fd_fallback = true;
            }
            other => {
                return Err(usage!(
                    ErrorCode::InvalidPolicyValue,
                    "invalid CODETRACER_CAPTURE_IO value '{}'",
                    other
                ));
            }
        }
    }

    if !line_proxies && !fd_fallback {
        return Err(usage!(
            ErrorCode::InvalidPolicyValue,
            "CODETRACER_CAPTURE_IO must enable at least 'proxies' or 'fd'"
        ));
    }

    Ok((line_proxies, fd_fallback))
}

#[cfg(test)]
mod tests {
    #[cfg(test)]
    use super::*;
    use crate::policy::model::{policy_snapshot, reset_policy_for_tests, RecorderPolicy};

    #[test]
    fn configure_policy_from_env_updates_fields() {
        let _guard = EnvGuard::new();
        reset_policy_for_tests();
        std::env::set_var(ENV_ON_RECORDER_ERROR, "disable");
        std::env::set_var(ENV_REQUIRE_TRACE, "true");
        std::env::set_var(ENV_KEEP_PARTIAL_TRACE, "1");
        std::env::set_var(ENV_LOG_LEVEL, "info");
        std::env::set_var(ENV_LOG_FILE, "/tmp/out.log");
        std::env::set_var(ENV_JSON_ERRORS, "yes");
        std::env::set_var(ENV_CAPTURE_IO, "proxies,fd");
        std::env::set_var(ENV_MODULE_NAME_FROM_GLOBALS, "true");
        std::env::set_var(ENV_PROPAGATE_SCRIPT_EXIT, "true");
        std::env::set_var(ENV_MONITORING_TOOL_ID, "4");

        configure_policy_from_env().expect("configure from env");
        let snap = policy_snapshot();
        assert_eq!(snap.on_recorder_error, OnRecorderError::Disable);
        assert!(snap.require_trace);
        assert!(snap.keep_partial_trace);
        assert_eq!(snap.log_level.as_deref(), Some("info"));
        assert_eq!(
            snap.log_file.as_ref().map(|p| p.display().to_string()),
            Some("/tmp/out.log".to_string())
        );
        assert!(snap.json_errors);
        assert!(snap.io_capture.line_proxies);
        assert!(snap.io_capture.fd_fallback);
        assert!(snap.module_name_from_globals);
        assert!(snap.propagate_script_exit);
        assert_eq!(snap.monitoring_tool_id, Some(4));
    }

    #[test]
    fn configure_policy_from_env_disables_module_name_from_globals() {
        let _guard = EnvGuard::new();
        reset_policy_for_tests();
        std::env::set_var(ENV_MODULE_NAME_FROM_GLOBALS, "false");
        std::env::set_var(ENV_PROPAGATE_SCRIPT_EXIT, "false");

        configure_policy_from_env().expect("configure from env");
        let snap = policy_snapshot();
        assert!(!snap.module_name_from_globals);
        assert!(!snap.propagate_script_exit);
    }

    #[test]
    fn parse_capture_io_handles_aliases() {
        assert_eq!(
            parse_capture_io("proxies+fd").expect("parse proxies+fd"),
            (true, true)
        );
        assert_eq!(
            parse_capture_io("proxies").expect("parse proxies"),
            (true, false)
        );

        assert!(parse_capture_io("invalid-token").is_err());
    }

    #[test]
    fn parse_bool_rejects_invalid() {
        assert!(parse_bool("sometimes").is_err());
    }

    /// Apply a single env var through the public loader, starting from the
    /// default policy, and return the resulting snapshot.
    fn configure_with(key: &str, value: &str) -> RecorderResult<RecorderPolicy> {
        reset_policy_for_tests();
        std::env::set_var(key, value);
        let result = configure_policy_from_env().map(|()| policy_snapshot());
        std::env::remove_var(key);
        result
    }

    /// Like [`configure_with`] but the value must be accepted.
    fn accepted(key: &str, value: &str) -> RecorderPolicy {
        let result = configure_with(key, value);
        assert!(
            result.is_ok(),
            "{key}={value:?} should be accepted: {:?}",
            result.as_ref().err()
        );
        result.expect("checked above")
    }

    #[test]
    fn boolean_env_values_accept_every_documented_spelling() {
        let _guard = EnvGuard::new();
        // `require_trace` defaults to false, so every truthy spelling must
        // visibly flip it on.
        for raw in [
            "1", "true", "TRUE", "t", "yes", "Yes", "y", " true\t", "\n1 ",
        ] {
            let snap = accepted(ENV_REQUIRE_TRACE, raw);
            assert!(snap.require_trace, "{raw:?} should enable require_trace");
        }
        // `module_name_from_globals` defaults to true, so every falsy
        // spelling must visibly flip it off.
        for raw in ["0", "false", "False", "f", "no", "NO", "n", "  false  "] {
            let snap = accepted(ENV_MODULE_NAME_FROM_GLOBALS, raw);
            assert!(
                !snap.module_name_from_globals,
                "{raw:?} should disable module_name_from_globals"
            );
        }
    }

    #[test]
    fn boolean_env_values_reject_unknown_spellings() {
        let _guard = EnvGuard::new();
        for raw in ["2", "maybe", "enabled", "yess"] {
            let err = configure_with(ENV_JSON_ERRORS, raw)
                .expect_err(&format!("{raw:?} must not parse as a boolean"));
            assert_eq!(err.code, ErrorCode::InvalidPolicyValue, "{raw:?}");
        }
        // A rejected value leaves the policy untouched.
        assert!(!policy_snapshot().json_errors);
    }

    #[test]
    fn capture_io_env_maps_every_mode_to_the_documented_strategy() {
        let _guard = EnvGuard::new();
        // (raw value, expected (line_proxies, fd_fallback))
        let cases: &[(&str, (bool, bool))] = &[
            // Blank keeps the defaults (proxies on, fd mirror off).
            ("", (true, false)),
            ("   ", (true, false)),
            // Off switches.
            ("off", (false, false)),
            ("OFF", (false, false)),
            ("0", (false, false)),
            ("false", (false, false)),
            ("disable", (false, false)),
            ("disabled", (false, false)),
            ("none", (false, false)),
            // On switches enable the proxies only.
            ("1", (true, false)),
            ("on", (true, false)),
            ("true", (true, false)),
            ("enable", (true, false)),
            ("Enabled", (true, false)),
            // Explicit strategy lists.
            ("proxies", (true, false)),
            ("proxy", (true, false)),
            ("proxies+fd", (true, true)),
            ("proxies,fd", (true, true)),
            (" Proxies + FD ", (true, true)),
            ("proxies,fd,", (true, true)),
            // The fd mirror needs the proxies' ledger, so asking for it
            // alone turns the proxies on too.
            ("fd", (true, true)),
            ("mirror", (true, true)),
            ("fallback", (true, true)),
        ];
        for &(raw, expected) in cases {
            let snap = accepted(ENV_CAPTURE_IO, raw);
            assert_eq!(
                (snap.io_capture.line_proxies, snap.io_capture.fd_fallback),
                expected,
                "CODETRACER_CAPTURE_IO={raw:?}"
            );
        }
    }

    #[test]
    fn capture_io_env_rejects_lists_without_a_strategy() {
        let _guard = EnvGuard::new();
        for raw in [",", "+", " , + ", "proxies,bogus", "stdout"] {
            let err = configure_with(ENV_CAPTURE_IO, raw)
                .expect_err(&format!("{raw:?} must be rejected"));
            assert_eq!(err.code, ErrorCode::InvalidPolicyValue, "{raw:?}");
        }
    }

    #[test]
    fn on_recorder_error_env_is_case_and_whitespace_insensitive() {
        let _guard = EnvGuard::new();
        let snap = configure_with(ENV_ON_RECORDER_ERROR, "  DISABLE\n").expect("parse");
        assert_eq!(snap.on_recorder_error, OnRecorderError::Disable);
        let err = configure_with(ENV_ON_RECORDER_ERROR, "ignore").expect_err("unknown");
        assert_eq!(err.code, ErrorCode::InvalidPolicyValue);
    }

    #[test]
    fn blank_log_file_env_clears_a_configured_log_file() {
        let _guard = EnvGuard::new();
        reset_policy_for_tests();
        let mut update = PolicyUpdate::default();
        update.log_file = Some(PolicyPath::Value("/tmp/recorder.log".into()));
        apply_policy_update(update);
        assert!(policy_snapshot().log_file.is_some());

        std::env::set_var(ENV_LOG_FILE, "   ");
        configure_policy_from_env().expect("configure from env");
        assert_eq!(policy_snapshot().log_file, None);
    }

    #[test]
    fn monitoring_tool_id_env_pins_trims_and_auto_clears() {
        let _guard = EnvGuard::new();
        let snap = accepted(ENV_MONITORING_TOOL_ID, "  2\n");
        assert_eq!(snap.monitoring_tool_id, Some(2));

        std::env::set_var(ENV_MONITORING_TOOL_ID, "auto");
        configure_policy_from_env().expect("clear pin");
        assert_eq!(policy_snapshot().monitoring_tool_id, None);

        std::env::set_var(ENV_MONITORING_TOOL_ID, "5");
        configure_policy_from_env().expect("pin optimizer id");
        assert_eq!(policy_snapshot().monitoring_tool_id, Some(5));
        std::env::set_var(ENV_MONITORING_TOOL_ID, "   ");
        configure_policy_from_env().expect("blank clears the pin");
        assert_eq!(policy_snapshot().monitoring_tool_id, None);
    }

    #[test]
    fn monitoring_tool_id_env_rejects_out_of_range_and_non_integers() {
        let _guard = EnvGuard::new();
        for raw in ["6", "-1", "1.5", "debugger", "99"] {
            let err = configure_with(ENV_MONITORING_TOOL_ID, raw)
                .expect_err(&format!("{raw:?} must be rejected"));
            assert_eq!(err.code, ErrorCode::InvalidPolicyValue, "{raw:?}");
        }
        assert!(policy_snapshot().monitoring_tool_id.is_none());
    }

    #[test]
    fn log_level_env_is_trimmed_and_blank_clears_it() {
        let _guard = EnvGuard::new();
        let snap = configure_with(ENV_LOG_LEVEL, "  debug \n").expect("parse");
        assert_eq!(snap.log_level.as_deref(), Some("debug"));

        std::env::set_var(ENV_LOG_LEVEL, "  ");
        configure_policy_from_env().expect("configure from env");
        assert_eq!(policy_snapshot().log_level, None);
    }

    struct EnvGuard;
    impl EnvGuard {
        fn new() -> crate::policy::test_support::EnvGuard {
            crate::policy::test_support::EnvGuard::new(&[
                ENV_ON_RECORDER_ERROR,
                ENV_REQUIRE_TRACE,
                ENV_KEEP_PARTIAL_TRACE,
                ENV_LOG_LEVEL,
                ENV_LOG_FILE,
                ENV_JSON_ERRORS,
                ENV_CAPTURE_IO,
                ENV_MODULE_NAME_FROM_GLOBALS,
                ENV_PROPAGATE_SCRIPT_EXIT,
                ENV_MONITORING_TOOL_ID,
            ])
        }
    }
}
