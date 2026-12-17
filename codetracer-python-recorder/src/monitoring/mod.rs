//! Helpers around CPython's `sys.monitoring` API.

use pyo3::prelude::*;
use pyo3::types::PyCFunction;
use std::sync::OnceLock;

pub(crate) mod api;
pub(crate) mod callbacks;
pub(crate) mod install;
pub mod tracer;

pub use api::{CorrelationMarker, Tracer};
pub use install::{
    ensure_marker_id_on_installed_tracer, flush_installed_tracer, install_tracer,
    installed_tracer_next_step_index, mark_correlation_on_installed_tracer,
    mark_span_coverage_on_installed_tracer, record_uncaught_exception,
    register_span_on_installed_tracer, uninstall_tracer, update_exit_status,
};

const MONITORING_TOOL_NAME: &str = "codetracer";

/// Identifier for a monitoring event bit mask.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(transparent)]
pub struct EventId(pub i32);

#[allow(non_snake_case)]
/// Structured access to CPython's `sys.monitoring.events` values.
#[derive(Clone, Copy, Debug)]
pub struct MonitoringEvents {
    pub BRANCH: EventId,
    pub CALL: EventId,
    pub C_RAISE: EventId,
    pub C_RETURN: EventId,
    pub EXCEPTION_HANDLED: EventId,
    pub INSTRUCTION: EventId,
    pub JUMP: EventId,
    pub LINE: EventId,
    pub PY_RESUME: EventId,
    pub PY_RETURN: EventId,
    pub PY_START: EventId,
    pub PY_THROW: EventId,
    pub PY_UNWIND: EventId,
    pub PY_YIELD: EventId,
    pub RAISE: EventId,
    pub RERAISE: EventId,
    //pub STOP_ITERATION: EventId, //See comment in Tracer trait
}

/// Wrapper returned by `sys.monitoring.use_tool_id`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ToolId {
    pub id: u8,
}

pub type CallbackFn<'py> = Bound<'py, PyCFunction>;

/// Bit-set describing which events are enabled for a tool.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct EventSet(pub i32);

/// Convenience constant representing an empty event mask.
pub const NO_EVENTS: EventSet = EventSet(0);

/// Outcome a *local* `sys.monitoring` callback may return.
///
/// Local events can be turned off for one code location by returning
/// [`DisableLocation`](CallbackOutcome::DisableLocation), which the dispatch
/// layer turns into the cached `sys.monitoring.DISABLE` sentinel. The local
/// events on CPython 3.12 and 3.13 — the versions this crate supports — are
/// `PY_START`, `PY_RESUME`, `PY_RETURN`, `PY_YIELD`, `CALL`, `LINE`,
/// `INSTRUCTION`, `JUMP`, `BRANCH`, and `STOP_ITERATION`.
///
/// `STOP_ITERATION` is local, but this crate does not register a callback for
/// it. The non-local events (`RAISE`, `RERAISE`, `EXCEPTION_HANDLED`,
/// `PY_UNWIND`, `PY_THROW`, `C_RAISE`, `C_RETURN`) use
/// [`NonLocalCallbackResult`] instead: the interpreter raises `ValueError`
/// (`Cannot disable {event} events. Callback removed.`) when their callbacks
/// return `DISABLE`.
///
/// That split is the same in both supported interpreters. In 3.12,
/// `PY_MONITORING_IS_INSTRUMENTED_EVENT` is `(ev) < _PY_MONITORING_LOCAL_EVENTS`
/// and only the ten local events qualify; `RAISE` through `RERAISE` are the
/// "other" events and `C_RETURN` / `C_RAISE` are ancillary. 3.13 keeps the
/// same counts (`_PY_MONITORING_LOCAL_EVENTS == 10`,
/// `_PY_MONITORING_UNGROUPED_EVENTS == 15`, `_PY_MONITORING_EVENTS == 17`) and
/// the same rule. `RERAISE` is missing from the 3.12/3.13 "other events" prose
/// list, but its event id is still outside the local range, so `DISABLE` is
/// rejected for it too.
///
/// <https://docs.python.org/3.12/library/sys.monitoring.html>
/// <https://docs.python.org/3.13/library/sys.monitoring.html>
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CallbackOutcome {
    /// Continue receiving events for the current location.
    Continue,
    /// Disable future events for the current location by returning
    /// `sys.monitoring.DISABLE`.
    ///
    /// Legal only for local events. Non-local callbacks cannot construct this
    /// variant; see [`NonLocalCallbackOutcome`].
    DisableLocation,
}

/// Result of a local-event callback: a Python error, or a
/// [`CallbackOutcome`] that may request a per-location disable.
pub type CallbackResult = PyResult<CallbackOutcome>;

/// Success value of a non-local `sys.monitoring` callback.
///
/// The only variant is [`Continue`](NonLocalCallbackOutcome::Continue). There
/// is no disable variant, so `RAISE`, `RERAISE`, `EXCEPTION_HANDLED`,
/// `PY_UNWIND`, `PY_THROW`, `C_RAISE`, and `C_RETURN` cannot ask CPython to
/// suppress the location. Errors still travel through
/// [`NonLocalCallbackResult`].
///
/// ```compile_fail
/// use codetracer_python_recorder::{CallbackOutcome, NonLocalCallbackResult};
///
/// fn rejected() -> NonLocalCallbackResult {
///     Ok(CallbackOutcome::DisableLocation)
/// }
/// ```
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NonLocalCallbackOutcome {
    /// Keep receiving this event.
    Continue,
}

/// Result of a non-local-event callback.
///
/// `Ok(NonLocalCallbackOutcome::Continue)` tells the interpreter to keep
/// monitoring. `Err` propagates so the recorder error policy can abort or
/// detach. The type cannot represent `sys.monitoring.DISABLE`.
pub type NonLocalCallbackResult = PyResult<NonLocalCallbackOutcome>;

static MONITORING_EVENTS: OnceLock<MonitoringEvents> = OnceLock::new();

impl EventSet {
    /// Create an empty event mask.
    pub const fn empty() -> Self {
        NO_EVENTS
    }

    /// Return true when the set includes the provided event identifier.
    pub fn contains(&self, ev: &EventId) -> bool {
        (self.0 & ev.0) != 0
    }
}

/// Acquire a monitoring tool id for Codetracer.
pub fn acquire_tool_id(py: Python<'_>) -> PyResult<ToolId> {
    let monitoring = py.import("sys")?.getattr("monitoring")?;
    const FALLBACK_ID: u8 = 5;
    monitoring.call_method1("use_tool_id", (FALLBACK_ID, MONITORING_TOOL_NAME))?;
    Ok(ToolId { id: FALLBACK_ID })
}

/// Load monitoring event identifiers from CPython.
pub fn load_monitoring_events(py: Python<'_>) -> PyResult<MonitoringEvents> {
    let monitoring = py.import("sys")?.getattr("monitoring")?;
    let events = monitoring.getattr("events")?;
    Ok(MonitoringEvents {
        BRANCH: EventId(events.getattr("BRANCH")?.extract()?),
        CALL: EventId(events.getattr("CALL")?.extract()?),
        C_RAISE: EventId(events.getattr("C_RAISE")?.extract()?),
        C_RETURN: EventId(events.getattr("C_RETURN")?.extract()?),
        EXCEPTION_HANDLED: EventId(events.getattr("EXCEPTION_HANDLED")?.extract()?),
        INSTRUCTION: EventId(events.getattr("INSTRUCTION")?.extract()?),
        JUMP: EventId(events.getattr("JUMP")?.extract()?),
        LINE: EventId(events.getattr("LINE")?.extract()?),
        PY_RESUME: EventId(events.getattr("PY_RESUME")?.extract()?),
        PY_RETURN: EventId(events.getattr("PY_RETURN")?.extract()?),
        PY_START: EventId(events.getattr("PY_START")?.extract()?),
        PY_THROW: EventId(events.getattr("PY_THROW")?.extract()?),
        PY_UNWIND: EventId(events.getattr("PY_UNWIND")?.extract()?),
        PY_YIELD: EventId(events.getattr("PY_YIELD")?.extract()?),
        RAISE: EventId(events.getattr("RAISE")?.extract()?),
        RERAISE: EventId(events.getattr("RERAISE")?.extract()?),
        //STOP_ITERATION: EventId(events.getattr("STOP_ITERATION")?.extract()?), //See comment in Tracer trait
    })
}

/// Cache and return the monitoring event structure for the current interpreter.
pub fn monitoring_events(py: Python<'_>) -> PyResult<&'static MonitoringEvents> {
    if let Some(ev) = MONITORING_EVENTS.get() {
        return Ok(ev);
    }
    let ev = load_monitoring_events(py)?;
    let _ = MONITORING_EVENTS.set(ev);
    Ok(MONITORING_EVENTS.get().unwrap())
}

/// Register or unregister a single callback for the provided event.
pub fn register_callback(
    py: Python<'_>,
    tool: &ToolId,
    event: &EventId,
    cb: Option<&CallbackFn<'_>>,
) -> PyResult<()> {
    let monitoring = py.import("sys")?.getattr("monitoring")?;
    match cb {
        Some(cb) => {
            monitoring.call_method("register_callback", (tool.id, event.0, cb), None)?;
        }
        None => {
            monitoring.call_method("register_callback", (tool.id, event.0, py.None()), None)?;
        }
    }
    Ok(())
}

/// Combine multiple event ids into a single bit mask.
pub fn events_union(ids: &[EventId]) -> EventSet {
    let mut bits = 0i32;
    for id in ids {
        bits |= id.0;
    }
    EventSet(bits)
}

/// Enable events for the given tool id.
pub fn set_events(py: Python<'_>, tool: &ToolId, set: EventSet) -> PyResult<()> {
    let monitoring = py.import("sys")?.getattr("monitoring")?;
    monitoring.call_method1("set_events", (tool.id, set.0))?;
    Ok(())
}

/// Release a previously acquired monitoring tool id.
pub fn free_tool_id(py: Python<'_>, tool: &ToolId) -> PyResult<()> {
    let monitoring = py.import("sys")?.getattr("monitoring")?;
    monitoring.call_method1("free_tool_id", (tool.id,))?;
    Ok(())
}
