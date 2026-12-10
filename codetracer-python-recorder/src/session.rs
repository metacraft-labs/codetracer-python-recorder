//! PyO3 entry points for starting and managing trace sessions.

mod bootstrap;

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};

use pyo3::prelude::*;
use recorder_errors::{usage, ErrorCode};

use crate::ffi;
use crate::logging::init_rust_logging_with_default;
use crate::monitoring::{
    flush_installed_tracer, install_tracer,
    record_uncaught_exception as record_on_installed_tracer, uninstall_tracer, update_exit_status,
};
use crate::policy::policy_snapshot;
use crate::runtime::{RuntimeTracer, TraceOutputPaths};
use bootstrap::TraceSessionBootstrap;

/// Global flag tracking whether tracing is active.
static ACTIVE: AtomicBool = AtomicBool::new(false);

/// Start tracing using sys.monitoring and runtime_tracing writer.
#[pyfunction(signature = (path, format, activation_path=None, trace_filter=None, test_framework=None))]
pub fn start_tracing(
    path: &str,
    format: &str,
    activation_path: Option<&str>,
    trace_filter: Option<Vec<String>>,
    test_framework: Option<&str>,
) -> PyResult<()> {
    ffi::wrap_pyfunction("start_tracing", || {
        // Ensure logging is ready before any tracer logs might be emitted.
        // Default our crate to warnings-only so tests stay quiet unless explicitly enabled.
        init_rust_logging_with_default("codetracer_python_recorder=warn");
        if ACTIVE.load(Ordering::SeqCst) {
            return Err(ffi::map_recorder_error(usage!(
                ErrorCode::AlreadyTracing,
                "tracing already active"
            )));
        }

        let activation_path = activation_path.map(PathBuf::from);
        let filter_paths: Option<Vec<PathBuf>> =
            trace_filter.map(|items| items.into_iter().map(PathBuf::from).collect());

        Python::with_gil(|py| {
            let bootstrap = TraceSessionBootstrap::prepare_with_framework(
                py,
                Path::new(path),
                format,
                activation_path.as_deref(),
                filter_paths.as_ref().map(|paths| paths.as_slice()),
                test_framework,
            )
            .map_err(ffi::map_recorder_error)?;

            let outputs = TraceOutputPaths::new(
                bootstrap.trace_directory(),
                bootstrap.format(),
                bootstrap.program(),
            );
            let policy = policy_snapshot();

            let mut tracer = RuntimeTracer::new(
                bootstrap.program(),
                bootstrap.args(),
                bootstrap.format(),
                bootstrap.activation_path(),
                bootstrap.trace_filter(),
                policy.module_name_from_globals,
            );
            tracer.begin(&outputs, 1)?;
            tracer.install_io_capture(py, &policy)?;
            // RS-M5: span ids are 1-based and monotonic *within a container*,
            // so a second session in the same process restarts the sequence.
            crate::spans::reset_span_ids();

            // Install callbacks
            install_tracer(py, Box::new(tracer))?;
            ACTIVE.store(true, Ordering::SeqCst);
            Ok(())
        })
    })
}

/// Stop tracing by resetting the global flag.
#[pyfunction(signature = (exit_code=None))]
pub fn stop_tracing(exit_code: Option<i32>) -> PyResult<()> {
    ffi::wrap_pyfunction("stop_tracing", || {
        Python::with_gil(|py| {
            update_exit_status(py, exit_code)?;
            // Uninstall triggers finish() on tracer implementation.
            uninstall_tracer(py)?;
            ACTIVE.store(false, Ordering::SeqCst);
            Ok(())
        })
    })
}

/// Record that `exception` escaped the recorded program and ends it.
///
/// The entry point calls this after writing the program's traceback to
/// `sys.stderr` and before `stop_tracing`, so the trace ends with the
/// traceback output followed by an `Error` event naming the exception, its
/// message and where it was raised. A no-op when no session is active.
#[pyfunction]
pub fn record_uncaught_exception(exception: Bound<'_, PyAny>) -> PyResult<()> {
    ffi::wrap_pyfunction("record_uncaught_exception", || {
        if !ACTIVE.load(Ordering::SeqCst) {
            return Ok(());
        }
        record_on_installed_tracer(exception.py(), &exception)
    })
}

/// Query whether tracing is currently active.
#[pyfunction]
pub fn is_tracing() -> PyResult<bool> {
    ffi::wrap_pyfunction("is_tracing", || Ok(ACTIVE.load(Ordering::SeqCst)))
}

/// Flush buffered trace data (best-effort, non-streaming formats only).
#[pyfunction]
pub fn flush_tracing() -> PyResult<()> {
    ffi::wrap_pyfunction("flush_tracing", || {
        Python::with_gil(|py| flush_installed_tracer(py))
    })
}
