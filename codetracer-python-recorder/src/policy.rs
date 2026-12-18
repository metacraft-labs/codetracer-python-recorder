//! Runtime configuration policy for the recorder.

mod env;
mod ffi;
mod model;
#[cfg(test)]
pub(crate) mod test_support;

#[allow(unused_imports)]
pub use env::{
    configure_policy_from_env, ENV_CAPTURE_IO, ENV_JSON_ERRORS, ENV_KEEP_PARTIAL_TRACE,
    ENV_LOG_FILE, ENV_LOG_LEVEL, ENV_MODULE_NAME_FROM_GLOBALS, ENV_MONITORING_TOOL_ID,
    ENV_ON_RECORDER_ERROR, ENV_PROPAGATE_SCRIPT_EXIT, ENV_REQUIRE_TRACE,
};
#[allow(unused_imports)]
pub(crate) use ffi::ToolIdArg;
#[allow(unused_imports)]
pub use ffi::{configure_policy_py, py_configure_policy_from_env, py_policy_snapshot};
#[allow(unused_imports)]
pub use model::PolicyParseError;
pub(crate) use model::MONITORING_TOOL_ID_MAX;
#[allow(unused_imports)]
pub use model::{policy_snapshot, IoCapturePolicy, OnRecorderError, RecorderPolicy};

#[cfg(test)]
mod tests {
    use super::*;
    use crate::policy::model::{
        apply_policy_update, reset_policy_for_tests, PolicyPath, PolicyUpdate,
    };
    use recorder_errors::ErrorCode;
    use std::path::{Path, PathBuf};

    fn reset_policy() {
        reset_policy_for_tests();
    }

    #[test]
    fn default_policy_snapshot() {
        reset_policy();
        let snap = policy_snapshot();
        assert_eq!(snap.on_recorder_error, OnRecorderError::Abort);
        assert!(!snap.require_trace);
        assert!(!snap.keep_partial_trace);
        assert!(!snap.json_errors);
        assert!(snap.log_level.is_none());
        assert!(snap.log_file.is_none());
        assert!(snap.io_capture.line_proxies);
        assert!(!snap.io_capture.fd_fallback);
        assert!(snap.module_name_from_globals);
        assert!(!snap.propagate_script_exit);
        assert!(snap.monitoring_tool_id.is_none());
    }

    #[test]
    fn configure_policy_updates_fields() {
        reset_policy();
        let mut update = PolicyUpdate::default();
        update.on_recorder_error = Some(OnRecorderError::Disable);
        update.require_trace = Some(true);
        update.keep_partial_trace = Some(true);
        update.log_level = Some("debug".to_string());
        update.log_file = Some(PolicyPath::Value(PathBuf::from("/tmp/log.txt")));
        update.json_errors = Some(true);
        update.io_capture_line_proxies = Some(true);
        update.io_capture_fd_fallback = Some(true);
        update.module_name_from_globals = Some(true);
        update.propagate_script_exit = Some(true);
        update.monitoring_tool_id = Some(crate::policy::model::MonitoringToolIdUpdate::Pin(2));

        apply_policy_update(update);

        let snap = policy_snapshot();
        assert_eq!(snap.on_recorder_error, OnRecorderError::Disable);
        assert!(snap.require_trace);
        assert!(snap.keep_partial_trace);
        assert_eq!(snap.log_level.as_deref(), Some("debug"));
        assert_eq!(snap.log_file.as_deref(), Some(Path::new("/tmp/log.txt")));
        assert!(snap.json_errors);
        assert!(snap.io_capture.line_proxies);
        assert!(snap.io_capture.fd_fallback);
        assert!(snap.module_name_from_globals);
        assert!(snap.propagate_script_exit);
        assert_eq!(snap.monitoring_tool_id, Some(2));
        reset_policy();
    }

    #[test]
    fn configure_policy_from_env_parses_values() {
        reset_policy();
        let env_guard = env_lock();
        std::env::set_var(ENV_ON_RECORDER_ERROR, "disable");
        std::env::set_var(ENV_REQUIRE_TRACE, "true");
        std::env::set_var(ENV_KEEP_PARTIAL_TRACE, "1");
        std::env::set_var(ENV_LOG_LEVEL, "info");
        std::env::set_var(ENV_LOG_FILE, "/tmp/out.log");
        std::env::set_var(ENV_JSON_ERRORS, "yes");
        std::env::set_var(ENV_CAPTURE_IO, "proxies,fd");
        std::env::set_var(ENV_MODULE_NAME_FROM_GLOBALS, "true");
        std::env::set_var(ENV_PROPAGATE_SCRIPT_EXIT, "true");
        std::env::set_var(ENV_MONITORING_TOOL_ID, "3");

        configure_policy_from_env().expect("configure from env");

        drop(env_guard);

        let snap = policy_snapshot();
        assert_eq!(snap.on_recorder_error, OnRecorderError::Disable);
        assert!(snap.require_trace);
        assert!(snap.keep_partial_trace);
        assert_eq!(snap.log_level.as_deref(), Some("info"));
        assert_eq!(snap.log_file.as_deref(), Some(Path::new("/tmp/out.log")));
        assert!(snap.json_errors);
        assert!(snap.io_capture.line_proxies);
        assert!(snap.io_capture.fd_fallback);
        assert!(snap.module_name_from_globals);
        assert!(snap.propagate_script_exit);
        assert_eq!(snap.monitoring_tool_id, Some(3));
        reset_policy();
    }

    #[test]
    fn configure_policy_from_env_accepts_plus_separator() {
        reset_policy();
        let env_guard = env_lock();
        std::env::set_var(ENV_CAPTURE_IO, "proxies+fd");

        configure_policy_from_env().expect("configure from env with plus separator");

        drop(env_guard);

        let snap = policy_snapshot();
        assert!(snap.io_capture.line_proxies);
        assert!(snap.io_capture.fd_fallback);
        reset_policy();
    }

    #[test]
    fn configure_policy_from_env_rejects_invalid_boolean() {
        reset_policy();
        let env_guard = env_lock();
        std::env::set_var(ENV_REQUIRE_TRACE, "sometimes");

        let err = configure_policy_from_env().expect_err("invalid bool should error");
        assert_eq!(err.code, ErrorCode::InvalidPolicyValue);

        drop(env_guard);
        reset_policy();
    }

    #[test]
    fn configure_policy_from_env_rejects_invalid_capture_io() {
        reset_policy();
        let env_guard = env_lock();
        std::env::set_var(ENV_CAPTURE_IO, "invalid-token");

        let err = configure_policy_from_env().expect_err("invalid capture io should error");
        assert_eq!(err.code, ErrorCode::InvalidPolicyValue);

        drop(env_guard);
        reset_policy();
    }

    /// Serialise with the other policy tests: the policy is process-global.
    fn policy_lock() -> crate::policy::test_support::EnvGuard {
        crate::policy::test_support::EnvGuard::new(&[])
    }

    fn io_capture_update(line_proxies: Option<bool>, fd_fallback: Option<bool>) -> PolicyUpdate {
        let mut update = PolicyUpdate::default();
        update.io_capture_line_proxies = line_proxies;
        update.io_capture_fd_fallback = fd_fallback;
        update
    }

    #[test]
    fn disabling_line_proxies_also_disables_fd_fallback() {
        let _lock = policy_lock();
        reset_policy();
        apply_policy_update(io_capture_update(Some(true), Some(true)));
        let snap = policy_snapshot();
        assert!(snap.io_capture.line_proxies);
        assert!(snap.io_capture.fd_fallback);

        // The fd mirror diffs against the proxies' ledger, so it cannot
        // outlive them: turning the proxies off turns the mirror off too.
        apply_policy_update(io_capture_update(Some(false), None));
        let snap = policy_snapshot();
        assert!(!snap.io_capture.line_proxies);
        assert!(!snap.io_capture.fd_fallback);
        reset_policy();
    }

    #[test]
    fn fd_fallback_is_refused_while_line_proxies_are_off() {
        let _lock = policy_lock();
        reset_policy();
        // Requested together with proxies off: the mirror stays off.
        apply_policy_update(io_capture_update(Some(false), Some(true)));
        let snap = policy_snapshot();
        assert!(!snap.io_capture.line_proxies);
        assert!(!snap.io_capture.fd_fallback);

        // Requested on its own after proxies were turned off: still off.
        apply_policy_update(io_capture_update(None, Some(true)));
        assert!(!policy_snapshot().io_capture.fd_fallback);

        // Once the proxies are back on, the mirror can be enabled.
        apply_policy_update(io_capture_update(Some(true), Some(true)));
        assert!(policy_snapshot().io_capture.fd_fallback);
        reset_policy();
    }

    #[test]
    fn policy_update_leaves_unset_fields_untouched() {
        let _lock = policy_lock();
        reset_policy();
        let mut update = PolicyUpdate::default();
        update.require_trace = Some(true);
        update.log_level = Some("info".to_string());
        update.log_file = Some(PolicyPath::Value(PathBuf::from("/tmp/a.log")));
        apply_policy_update(update);

        // An update that only touches `json_errors` keeps everything else.
        let mut update = PolicyUpdate::default();
        update.json_errors = Some(true);
        apply_policy_update(update);

        let snap = policy_snapshot();
        assert!(snap.require_trace);
        assert!(snap.json_errors);
        assert_eq!(snap.log_level.as_deref(), Some("info"));
        assert_eq!(snap.log_file.as_deref(), Some(Path::new("/tmp/a.log")));
        reset_policy();
    }

    #[test]
    fn clearing_log_file_and_blank_log_level_reset_them() {
        let _lock = policy_lock();
        reset_policy();
        let mut update = PolicyUpdate::default();
        update.log_level = Some("  warn  ".to_string());
        update.log_file = Some(PolicyPath::Value(PathBuf::from("/tmp/a.log")));
        apply_policy_update(update);
        let snap = policy_snapshot();
        assert_eq!(snap.log_level.as_deref(), Some("warn"));
        assert!(snap.log_file.is_some());

        let mut update = PolicyUpdate::default();
        update.log_level = Some("   ".to_string());
        update.log_file = Some(PolicyPath::Clear);
        apply_policy_update(update);
        let snap = policy_snapshot();
        assert_eq!(snap.log_level, None);
        assert_eq!(snap.log_file, None);
        reset_policy();
    }

    // Process-wide mutex serialising env-var-mutating tests.  Without
    // it, cargo test's default parallel execution lets two tests race
    // on the global env block (e.g. test A sets `CAPTURE_IO=proxies,fd`
    // while test B sets `CAPTURE_IO=invalid-token`), so test A's
    // `configure_policy_from_env` reads test B's value and asserts
    // fail with `Some(0)` shapes that don't match the test's literal
    // pin.  On Windows the symptom is especially loud because env
    // var visibility flips per-thread without warning.
    static ENV_MUTEX: std::sync::Mutex<()> = std::sync::Mutex::new(());

    fn env_lock() -> EnvGuard {
        // Hold the mutex for the duration of the test (released in
        // Drop AFTER the per-test env-var cleanup).
        let guard = ENV_MUTEX.lock().unwrap_or_else(|p| p.into_inner());
        EnvGuard {
            _guard: Some(guard),
        }
    }

    struct EnvGuard {
        _guard: Option<std::sync::MutexGuard<'static, ()>>,
    }

    impl Drop for EnvGuard {
        fn drop(&mut self) {
            for key in [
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
            ] {
                std::env::remove_var(key);
            }
            // _guard drops automatically, releasing the mutex.
        }
    }
}
