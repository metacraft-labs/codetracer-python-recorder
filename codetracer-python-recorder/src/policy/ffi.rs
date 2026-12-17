//! PyO3 bindings exposing policy configuration to Python callers.

use super::env::configure_policy_from_env;
use super::model::{
    apply_policy_update, parse_monitoring_tool_id, policy_snapshot, MonitoringToolIdUpdate,
    OnRecorderError, PolicyPath, PolicyUpdate,
};
use crate::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict};
use std::path::PathBuf;
use std::str::FromStr;

/// Argument for `configure_policy(monitoring_tool_id=...)`.
///
/// Omitted arguments stay as [`ToolIdArg::Leave`] (the PyO3 default, inserted
/// as Rust when the caller does not pass the keyword). An explicit Python
/// `None` is [`ToolIdArg::Auto`] and clears a pin. An int is [`ToolIdArg::Value`].
#[derive(Clone, Copy, Debug)]
pub(crate) enum ToolIdArg {
    /// The caller did not pass `monitoring_tool_id`.
    Leave,
    /// Select a tool id automatically.
    Auto,
    /// Caller-supplied id, validated before it is stored.
    Value(i64),
}

impl<'py> FromPyObject<'py> for ToolIdArg {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        if ob.is_none() {
            return Ok(ToolIdArg::Auto);
        }
        // `bool` is a subclass of `int`; reject it so `True` does not pin id 1.
        if ob.is_instance_of::<PyBool>() {
            return Err(pyo3::exceptions::PyTypeError::new_err(
                "monitoring_tool_id must be an integer from 0 to 5, or None",
            ));
        }
        Ok(ToolIdArg::Value(ob.extract()?))
    }
}

#[pyfunction(name = "configure_policy")]
#[pyo3(signature = (on_recorder_error=None, require_trace=None, keep_partial_trace=None, log_level=None, log_file=None, json_errors=None, io_capture_line_proxies=None, io_capture_fd_fallback=None, module_name_from_globals=None, propagate_script_exit=None, monitoring_tool_id=ToolIdArg::Leave))]
pub fn configure_policy_py(
    on_recorder_error: Option<&str>,
    require_trace: Option<bool>,
    keep_partial_trace: Option<bool>,
    log_level: Option<&str>,
    log_file: Option<&str>,
    json_errors: Option<bool>,
    io_capture_line_proxies: Option<bool>,
    io_capture_fd_fallback: Option<bool>,
    module_name_from_globals: Option<bool>,
    propagate_script_exit: Option<bool>,
    monitoring_tool_id: ToolIdArg,
) -> PyResult<()> {
    let mut update = PolicyUpdate::default();

    if let Some(value) = on_recorder_error {
        match OnRecorderError::from_str(value) {
            Ok(parsed) => update.on_recorder_error = Some(parsed),
            Err(err) => return Err(ffi::map_recorder_error(err.0)),
        }
    }

    if let Some(value) = require_trace {
        update.require_trace = Some(value);
    }

    if let Some(value) = keep_partial_trace {
        update.keep_partial_trace = Some(value);
    }

    if let Some(value) = log_level {
        update.log_level = Some(value.to_string());
    }

    if let Some(value) = log_file {
        let path = if value.trim().is_empty() {
            PolicyPath::Clear
        } else {
            PolicyPath::Value(PathBuf::from(value))
        };
        update.log_file = Some(path);
    }

    if let Some(value) = json_errors {
        update.json_errors = Some(value);
    }

    if let Some(value) = io_capture_line_proxies {
        update.io_capture_line_proxies = Some(value);
    }

    if let Some(value) = io_capture_fd_fallback {
        update.io_capture_fd_fallback = Some(value);
    }

    if let Some(value) = module_name_from_globals {
        update.module_name_from_globals = Some(value);
    }

    if let Some(value) = propagate_script_exit {
        update.propagate_script_exit = Some(value);
    }

    match monitoring_tool_id {
        ToolIdArg::Leave => {}
        ToolIdArg::Auto => {
            update.monitoring_tool_id = Some(MonitoringToolIdUpdate::Automatic);
        }
        ToolIdArg::Value(value) => {
            let id = parse_monitoring_tool_id(value).map_err(ffi::map_recorder_error)?;
            update.monitoring_tool_id = Some(MonitoringToolIdUpdate::Pin(id));
        }
    }

    apply_policy_update(update);
    Ok(())
}

#[pyfunction(name = "configure_policy_from_env")]
pub fn py_configure_policy_from_env() -> PyResult<()> {
    configure_policy_from_env().map_err(ffi::map_recorder_error)
}

#[pyfunction(name = "policy_snapshot")]
pub fn py_policy_snapshot(py: Python<'_>) -> PyResult<PyObject> {
    let snapshot = policy_snapshot();
    let dict = PyDict::new(py);
    dict.set_item(
        "on_recorder_error",
        match snapshot.on_recorder_error {
            OnRecorderError::Abort => "abort",
            OnRecorderError::Disable => "disable",
        },
    )?;
    dict.set_item("require_trace", snapshot.require_trace)?;
    dict.set_item("keep_partial_trace", snapshot.keep_partial_trace)?;
    if let Some(level) = snapshot.log_level.as_deref() {
        dict.set_item("log_level", level)?;
    } else {
        dict.set_item("log_level", py.None())?;
    }
    if let Some(path) = snapshot.log_file.as_ref() {
        dict.set_item("log_file", path.display().to_string())?;
    } else {
        dict.set_item("log_file", py.None())?;
    }
    dict.set_item("json_errors", snapshot.json_errors)?;
    dict.set_item(
        "module_name_from_globals",
        snapshot.module_name_from_globals,
    )?;
    dict.set_item("propagate_script_exit", snapshot.propagate_script_exit)?;
    match snapshot.monitoring_tool_id {
        Some(id) => dict.set_item("monitoring_tool_id", id)?,
        None => dict.set_item("monitoring_tool_id", py.None())?,
    }

    let io_dict = PyDict::new(py);
    io_dict.set_item("line_proxies", snapshot.io_capture.line_proxies)?;
    io_dict.set_item("fd_fallback", snapshot.io_capture.fd_fallback)?;
    dict.set_item("io_capture", io_dict)?;
    Ok(dict.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::policy::model::{policy_snapshot, reset_policy_for_tests};
    use pyo3::Python;

    #[test]
    fn configure_policy_py_updates_policy() {
        reset_policy_for_tests();
        configure_policy_py(
            Some("disable"),
            Some(true),
            Some(true),
            Some("debug"),
            Some("/tmp/log.txt"),
            Some(true),
            Some(true),
            Some(true),
            Some(true),
            Some(true),
            ToolIdArg::Value(4),
        )
        .expect("configure policy via PyO3 facade");

        let snap = policy_snapshot();
        assert_eq!(snap.on_recorder_error, OnRecorderError::Disable);
        assert!(snap.require_trace);
        assert!(snap.keep_partial_trace);
        assert_eq!(snap.log_level.as_deref(), Some("debug"));
        assert_eq!(
            snap.log_file
                .as_ref()
                .map(|p| p.display().to_string())
                .as_deref(),
            Some("/tmp/log.txt")
        );
        assert!(snap.json_errors);
        assert!(snap.io_capture.line_proxies);
        assert!(snap.io_capture.fd_fallback);
        assert!(snap.module_name_from_globals);
        assert!(snap.propagate_script_exit);
        assert_eq!(snap.monitoring_tool_id, Some(4));
        reset_policy_for_tests();
    }

    #[test]
    fn configure_policy_py_rejects_invalid_on_recorder_error() {
        reset_policy_for_tests();
        let err = configure_policy_py(
            Some("unknown"),
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            ToolIdArg::Leave,
        )
        .expect_err("invalid variant should error");
        // Ensure the error maps through map_recorder_error by checking the display text.
        let message = Python::with_gil(|py| err.value(py).to_string());
        assert!(
            message.contains("invalid on_recorder_error value"),
            "unexpected error message: {message}"
        );
        reset_policy_for_tests();
    }

    #[test]
    fn py_configure_policy_from_env_propagates_error() {
        reset_policy_for_tests();
        let _guard = EnvGuard::new();
        std::env::set_var(super::super::env::ENV_REQUIRE_TRACE, "maybe");
        Python::with_gil(|py| {
            let err = py_configure_policy_from_env().expect_err("invalid env should error");
            let message = err.value(py).to_string();
            assert!(
                message.contains("invalid boolean value"),
                "unexpected error message: {message}"
            );
        });
        reset_policy_for_tests();
    }

    #[test]
    fn py_policy_snapshot_matches_model() {
        reset_policy_for_tests();
        configure_policy_py(
            Some("disable"),
            Some(true),
            Some(true),
            Some("info"),
            Some(""),
            Some(true),
            Some(false),
            Some(false),
            Some(false),
            Some(true),
            ToolIdArg::Leave,
        )
        .expect("configure policy");

        Python::with_gil(|py| {
            let obj = py_policy_snapshot(py).expect("snapshot dict");
            let dict = obj.bind(py).downcast::<PyDict>().expect("dict");

            assert!(
                dict.contains("on_recorder_error")
                    .expect("check on_recorder_error key"),
                "expected on_recorder_error in snapshot"
            );
            assert!(
                dict.contains("io_capture").expect("check io_capture key"),
                "expected io_capture in snapshot"
            );
            assert!(
                dict.contains("propagate_script_exit")
                    .expect("check propagate_script_exit key"),
                "expected propagate_script_exit in snapshot"
            );
        });
        reset_policy_for_tests();
    }

    /// Read `key` from a snapshot dict as `T`, failing loudly if absent.
    fn item<'py, T: FromPyObject<'py>>(dict: &Bound<'py, PyDict>, key: &str) -> T {
        let value = dict.get_item(key).expect("get_item");
        assert!(value.is_some(), "snapshot is missing {key}");
        let extracted = value.expect("checked above").extract::<T>();
        assert!(extracted.is_ok(), "snapshot {key} has the wrong type");
        extracted.expect("checked above")
    }

    #[test]
    fn py_policy_snapshot_reports_every_configured_value() {
        let _guard = EnvGuard::new();
        reset_policy_for_tests();
        // Distinct values per field so a key wired to the wrong field shows.
        configure_policy_py(
            Some("disable"),
            Some(true),
            Some(false),
            Some("info"),
            Some("/tmp/recorder.log"),
            Some(true),
            Some(true),
            Some(false),
            Some(false),
            Some(true),
            ToolIdArg::Value(3),
        )
        .expect("configure policy");

        Python::with_gil(|py| {
            let obj = py_policy_snapshot(py).expect("snapshot dict");
            let dict = obj.bind(py).downcast::<PyDict>().expect("dict");
            assert_eq!(item::<String>(dict, "on_recorder_error"), "disable");
            assert!(item::<bool>(dict, "require_trace"));
            assert!(!item::<bool>(dict, "keep_partial_trace"));
            assert_eq!(
                item::<Option<String>>(dict, "log_level").as_deref(),
                Some("info")
            );
            assert_eq!(
                item::<Option<String>>(dict, "log_file").as_deref(),
                Some("/tmp/recorder.log")
            );
            assert!(item::<bool>(dict, "json_errors"));
            assert!(!item::<bool>(dict, "module_name_from_globals"));
            assert!(item::<bool>(dict, "propagate_script_exit"));
            assert_eq!(item::<Option<u8>>(dict, "monitoring_tool_id"), Some(3));
            let io = dict
                .get_item("io_capture")
                .expect("get_item")
                .expect("io_capture present");
            let io = io.downcast::<PyDict>().expect("io_capture dict");
            assert!(item::<bool>(io, "line_proxies"));
            assert!(!item::<bool>(io, "fd_fallback"));
        });

        // Flip every flag the other way to catch keys pinned to constants.
        configure_policy_py(
            Some("abort"),
            Some(false),
            Some(true),
            None,
            None,
            Some(false),
            Some(true),
            Some(true),
            Some(true),
            Some(false),
            ToolIdArg::Auto,
        )
        .expect("configure policy");
        Python::with_gil(|py| {
            let obj = py_policy_snapshot(py).expect("snapshot dict");
            let dict = obj.bind(py).downcast::<PyDict>().expect("dict");
            assert_eq!(item::<String>(dict, "on_recorder_error"), "abort");
            assert!(!item::<bool>(dict, "require_trace"));
            assert!(item::<bool>(dict, "keep_partial_trace"));
            assert!(!item::<bool>(dict, "json_errors"));
            assert!(item::<bool>(dict, "module_name_from_globals"));
            assert!(!item::<bool>(dict, "propagate_script_exit"));
            assert_eq!(item::<Option<u8>>(dict, "monitoring_tool_id"), None);
            let io = dict
                .get_item("io_capture")
                .expect("get_item")
                .expect("io_capture present");
            let io = io.downcast::<PyDict>().expect("io_capture dict");
            assert!(item::<bool>(io, "line_proxies"));
            assert!(item::<bool>(io, "fd_fallback"));
        });
        reset_policy_for_tests();
    }

    #[test]
    fn blank_log_file_and_log_level_clear_them_in_the_snapshot() {
        let _guard = EnvGuard::new();
        reset_policy_for_tests();
        configure_policy_py(
            None,
            None,
            None,
            Some("debug"),
            Some("/tmp/recorder.log"),
            None,
            None,
            None,
            None,
            None,
            ToolIdArg::Value(1),
        )
        .expect("configure policy");
        configure_policy_py(
            None,
            None,
            None,
            Some(" "),
            Some("  "),
            None,
            None,
            None,
            None,
            None,
            ToolIdArg::Leave,
        )
        .expect("clear policy paths");

        let snap = policy_snapshot();
        assert_eq!(snap.log_level, None);
        assert_eq!(snap.log_file, None);
        Python::with_gil(|py| {
            let obj = py_policy_snapshot(py).expect("snapshot dict");
            let dict = obj.bind(py).downcast::<PyDict>().expect("dict");
            assert!(item::<Option<String>>(dict, "log_level").is_none());
            assert!(item::<Option<String>>(dict, "log_file").is_none());
        });
        reset_policy_for_tests();
    }

    struct EnvGuard;
    impl EnvGuard {
        fn new() -> crate::policy::test_support::EnvGuard {
            crate::policy::test_support::EnvGuard::new(&[
                super::super::env::ENV_ON_RECORDER_ERROR,
                super::super::env::ENV_REQUIRE_TRACE,
                super::super::env::ENV_KEEP_PARTIAL_TRACE,
                super::super::env::ENV_LOG_LEVEL,
                super::super::env::ENV_LOG_FILE,
                super::super::env::ENV_JSON_ERRORS,
                super::super::env::ENV_CAPTURE_IO,
                super::super::env::ENV_MODULE_NAME_FROM_GLOBALS,
                super::super::env::ENV_PROPAGATE_SCRIPT_EXIT,
                super::super::env::ENV_MONITORING_TOOL_ID,
            ])
        }
    }
}
