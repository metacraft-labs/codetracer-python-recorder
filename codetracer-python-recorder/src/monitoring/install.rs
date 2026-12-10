//! Tracer installation plumbing backed by the callbacks module.

use crate::code_object::CodeObjectRegistry;
use crate::ffi;
use codetracer_trace_writer_nim::SpanRecord;
use log::warn;
use pyo3::{prelude::*, types::PyModule};
use recorder_errors::{usage, ErrorCode};

use super::api::{CorrelationMarker, Tracer};
use super::callbacks::{self, Global};
use super::{acquire_tool_id, free_tool_id, monitoring_events, set_events, NO_EVENTS};

pub(super) fn uninstall_locked(py: Python<'_>, guard: &mut Option<Global>) -> PyResult<()> {
    if let Some(mut global) = guard.take() {
        let finish_result = global.tracer.finish(py);

        let cleanup_result = (|| -> PyResult<()> {
            let events = monitoring_events(py)?;
            callbacks::unregister_enabled_callbacks(py, &global.tool, &global.mask, events)?;
            set_events(py, &global.tool, NO_EVENTS)?;
            free_tool_id(py, &global.tool)?;
            Ok(())
        })();

        if let Err(err) = finish_result {
            if let Err(cleanup_err) = cleanup_result {
                warn!(
                    "failed to reset monitoring callbacks after finish error: {}",
                    cleanup_err
                );
            }
            return Err(err);
        }

        cleanup_result?;
    }
    Ok(())
}

/// Install a tracer and hook it into Python's `sys.monitoring`.
pub fn install_tracer(py: Python<'_>, tracer: Box<dyn Tracer>) -> PyResult<()> {
    let mut guard = callbacks::lock_global(py);
    if guard.is_some() {
        return Err(ffi::map_recorder_error(usage!(
            ErrorCode::TracerInstallConflict,
            "tracer already installed"
        )));
    }

    let tool = acquire_tool_id(py)?;
    let events = monitoring_events(py)?;
    let monitoring = py.import("sys")?.getattr("monitoring")?;
    let disable_sentinel = monitoring.getattr("DISABLE")?.unbind();

    let module = PyModule::new(py, "_codetracer_callbacks")?;

    let mask = tracer.interest(events);
    callbacks::register_enabled_callbacks(py, &module, &tool, &mask, events)?;

    set_events(py, &tool, mask)?;

    *guard = Some(Global {
        registry: CodeObjectRegistry::default(),
        tracer,
        mask,
        tool,
        disable_sentinel,
    });
    Ok(())
}

/// Remove the installed tracer if any.
pub fn uninstall_tracer(py: Python<'_>) -> PyResult<()> {
    let mut guard = callbacks::lock_global(py);
    uninstall_locked(py, &mut guard)
}

/// Flush the currently installed tracer if any.
pub fn flush_installed_tracer(py: Python<'_>) -> PyResult<()> {
    if let Some(global) = callbacks::lock_global(py).as_mut() {
        global.tracer.flush(py)?;
    }
    Ok(())
}

/// Run `operation` under [`GLOBAL`] from a thread that is NOT inside a
/// monitoring callback.  See [`callbacks::try_lock_global`] for why the lock is
/// never taken with a plain `GLOBAL.lock()`.
fn lock_global_without_deadlock<T>(
    py: Python<'_>,
    operation: impl FnOnce(&mut Option<Global>) -> T,
) -> Result<T, String> {
    match callbacks::try_lock_global(py) {
        Ok(mut guard) => Ok(operation(&mut guard)),
        Err(callbacks::GlobalPoisoned) => Err("GLOBAL mutex poisoned".to_string()),
    }
}

/// RS-M5: append a span to the installed tracer's trace container.
///
/// Returns `Ok(false)` when no tracer is installed — a middleware wrapping an
/// app that is simply not being recorded is not an error, it just has nowhere
/// to put the span.  A tracer that IS installed and rejects the span yields
/// `Err`, so a recorded session cannot lose requests silently.
///
/// Safe to call from any thread; see [`lock_global_without_deadlock`] for the
/// concurrency contract, which is not obvious and was not free.
pub fn register_span_on_installed_tracer(
    py: Python<'_>,
    span: &SpanRecord,
) -> Result<bool, String> {
    lock_global_without_deadlock(py, |guard| match guard.as_mut() {
        Some(global) => global.tracer.register_span(span).map(|()| true),
        None => Ok(false),
    })?
}

/// RS-M5: the step index the next recorded event will occupy, or `None` when no
/// tracer is installed.  Same concurrency contract as
/// [`register_span_on_installed_tracer`].
pub fn installed_tracer_next_step_index(py: Python<'_>) -> Option<u64> {
    lock_global_without_deadlock(py, |guard| {
        guard
            .as_ref()
            .and_then(|global| global.tracer.next_step_index())
    })
    .unwrap_or(None)
}

/// Intern a correlation-marker boundary label on the installed tracer.
///
/// `Ok(None)` when no tracer is installed: a library that declares its
/// boundaries unconditionally is not an error in a process nobody is recording,
/// it just has nowhere to intern them.  Callers must distinguish that from
/// marker id `0`.
///
/// Takes the label as `&str`, already rendered by the host at the PyO3
/// boundary, so no host code can run while the lock below is held — see
/// [`lock_global_without_deadlock`] and contract §11a.5.
pub fn ensure_marker_id_on_installed_tracer(
    py: Python<'_>,
    label: &str,
) -> Result<Option<u64>, String> {
    lock_global_without_deadlock(py, |guard| match guard.as_mut() {
        Some(global) => global.tracer.ensure_marker_id(label).map(Some),
        None => Ok(None),
    })?
}

/// Record one boundary crossing on the installed tracer.
///
/// `Ok(false)` when no tracer is installed; `Err` when one IS installed and
/// refused the marker, so a recorded run never loses a boundary crossing
/// silently.  Same concurrency contract as
/// [`register_span_on_installed_tracer`]: every string in `marker` was rendered
/// before this call, and the lock is held only for the writer call itself.
pub fn mark_correlation_on_installed_tracer(
    py: Python<'_>,
    marker: &CorrelationMarker<'_>,
) -> Result<bool, String> {
    lock_global_without_deadlock(py, |guard| match guard.as_mut() {
        Some(global) => global.tracer.mark_correlation(marker).map(|()| true),
        None => Ok(false),
    })?
}

/// Declare distributed-trace span coverage on the installed tracer.
/// `Ok(false)` when no tracer is installed.
pub fn mark_span_coverage_on_installed_tracer(
    py: Python<'_>,
    trace_id_hex: &str,
    span_id_hex: &str,
    wall_time_unix_ns: u64,
    monotonic_time_ns: u64,
) -> Result<bool, String> {
    lock_global_without_deadlock(py, |guard| match guard.as_mut() {
        Some(global) => global
            .tracer
            .mark_span_coverage(
                trace_id_hex,
                span_id_hex,
                wall_time_unix_ns,
                monotonic_time_ns,
            )
            .map(|()| true),
        None => Ok(false),
    })?
}

/// Forward an uncaught exception to the installed tracer, if any (see
/// [`Tracer::record_uncaught_exception`]). A no-op when nothing is installed.
pub fn record_uncaught_exception(py: Python<'_>, exception: &Bound<'_, PyAny>) -> PyResult<()> {
    if let Some(global) = callbacks::lock_global(py).as_mut() {
        global.tracer.record_uncaught_exception(py, exception)?;
    }
    Ok(())
}

/// Provide the session exit status to the active tracer if one is installed.
pub fn update_exit_status(py: Python<'_>, exit_code: Option<i32>) -> PyResult<()> {
    if let Some(global) = callbacks::lock_global(py).as_mut() {
        global.tracer.set_exit_status(py, exit_code)?;
    }
    Ok(())
}
