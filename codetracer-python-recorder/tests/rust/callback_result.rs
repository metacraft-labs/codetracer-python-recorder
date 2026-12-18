//! Runtime check that local `sys.monitoring` events can still be disabled.
//!
//! The compile-fail doctest on `Tracer::on_raise` is the type-level half of
//! this contract: a non-local callback cannot return
//! `CallbackOutcome::DisableLocation`. This test is the runtime half for the
//! events that can. `LINE` is a local event on every CPython this crate
//! supports (3.12 and 3.13); returning `sys.monitoring.DISABLE` from its
//! callback suppresses later events at that same code location.
//!
//! Splitting the success type must not change error handling: an `Err` from
//! a non-local callback still reaches the interpreter under the default
//! `abort` recorder-error policy, exactly as it did through `CallbackResult`.

use std::ffi::CString;
use std::sync::atomic::{AtomicUsize, Ordering};

use codetracer_python_recorder::tracer::{
    events_union, CallbackOutcome, CallbackResult, MonitoringEvents, NonLocalCallbackResult,
};
use codetracer_python_recorder::{
    install_tracer, uninstall_tracer, CodeObjectWrapper, EventSet, Tracer,
};
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;

static TARGET_LINE_HITS: AtomicUsize = AtomicUsize::new(0);

struct DisableLineTracer;

impl Tracer for DisableLineTracer {
    fn interest(&self, events: &MonitoringEvents) -> EventSet {
        events_union(&[events.LINE])
    }

    fn on_line(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        _lineno: u32,
    ) -> CallbackResult {
        // Only the function under test. Module-level lines (the `def` and
        // the two calls) must keep firing, or a global disable would look
        // like a per-location one.
        if code.qualname(py).ok() == Some("target") {
            TARGET_LINE_HITS.fetch_add(1, Ordering::SeqCst);
            return Ok(CallbackOutcome::DisableLocation);
        }
        Ok(CallbackOutcome::Continue)
    }
}

#[test]
fn local_line_event_can_be_disabled() {
    Python::with_gil(|py| {
        TARGET_LINE_HITS.store(0, Ordering::SeqCst);
        // A previous test in this binary may have left a tool id registered.
        uninstall_tracer(py).ok();
        install_tracer(py, Box::new(DisableLineTracer)).expect("install line tracer");

        // Two distinct lines inside `target`, executed twice. The first call
        // returns DISABLE for each line; the second call must not deliver
        // those locations again.
        let source = CString::new("def target():\n    x = 1\n    return x\ntarget()\ntarget()\n")
            .expect("script contains a nul");
        if let Err(err) = py.run(source.as_c_str(), None, None) {
            err.print(py);
            uninstall_tracer(py).ok();
            panic!("traced script raised");
        }
        uninstall_tracer(py).expect("uninstall line tracer");

        let hits = TARGET_LINE_HITS.load(Ordering::SeqCst);
        assert_eq!(
            hits, 2,
            "each line of target should fire once and then stay disabled, got {hits}"
        );
    });
}

/// Message that marks the error as coming from the tracer, not the script.
const RAISE_ERROR_MESSAGE: &str = "on_raise failed on purpose";

struct FailingRaiseTracer;

impl Tracer for FailingRaiseTracer {
    fn interest(&self, events: &MonitoringEvents) -> EventSet {
        events_union(&[events.RAISE])
    }

    fn on_raise(
        &mut self,
        _py: Python<'_>,
        _code: &CodeObjectWrapper,
        _offset: i32,
        _exception: &Bound<'_, PyAny>,
    ) -> NonLocalCallbackResult {
        Err(PyRuntimeError::new_err(RAISE_ERROR_MESSAGE))
    }
}

#[test]
fn nonlocal_callback_error_still_propagates() {
    Python::with_gil(|py| {
        uninstall_tracer(py).ok();
        install_tracer(py, Box::new(FailingRaiseTracer)).expect("install raise tracer");

        // The script catches its own ValueError. Only the callback error can
        // escape: CPython replaces the in-flight exception with the error the
        // RAISE callback raised, and `except ValueError` does not match it.
        let source =
            CString::new("try:\n    raise ValueError('script')\nexcept ValueError:\n    pass\n")
                .expect("script contains a nul");
        let outcome = py.run(source.as_c_str(), None, None);
        uninstall_tracer(py).expect("uninstall raise tracer");

        let err = match outcome {
            Ok(()) => panic!("the on_raise error was swallowed instead of propagated"),
            Err(err) => err,
        };
        assert!(
            err.is_instance_of::<PyRuntimeError>(py),
            "expected the tracer's RuntimeError, got {err}"
        );
        assert!(
            err.to_string().contains(RAISE_ERROR_MESSAGE),
            "expected the tracer's message, got {err}"
        );
    });
}
