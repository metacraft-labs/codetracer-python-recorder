//! Trace filter decisions for `RuntimeTracer`.
//!
//! Everything the per-event callbacks need to know about a scope lives in
//! its code object's `co_extra` slot (see `crate::trace_filter::engine`):
//! the classifier's resolution, the skip bit, and the module hint captured
//! at the scope's first `PY_START`. Once a scope is classified, deciding an
//! event therefore takes one slot read and no hash lookup keyed by code id
//! (spec § 6). This module turns that state into per-event decisions and
//! keeps the filter telemetry. Its one table keyed by code id,
//! `ignored_code_ids`, is consulted only for code objects that have no
//! `co_extra` payload.

pub(crate) use crate::code_object::is_real_filename;
use crate::code_object::CodeObjectWrapper;
use crate::logging::{record_dropped_event, with_error_code};
use crate::runtime::io_capture::ScopedMuteIoCapture;
use crate::runtime::value_capture::ValueFilterStats;
use crate::trace_filter::engine::{
    CachedScope, ExecDecision, ModuleHint, ScopeResolution, TraceFilterEngine, ValueKind,
};
use pyo3::prelude::*;
use recorder_errors::RecorderError;
use serde_json::{self, json};
use std::collections::HashSet;
#[cfg(test)]
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

/// Filtering outcome for a code object.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum TraceDecision {
    Trace,
    SkipAndDisable,
}

/// What the filter tells the per-event gate about a scope.
pub(crate) struct ScopeDecision {
    /// Whether to record the scope's events.
    pub(crate) decision: TraceDecision,
    /// The scope's filter resolution, for a traced scope. `None` without a
    /// filter engine or when classifying the scope failed.
    pub(crate) resolution: Option<Arc<ScopeResolution>>,
}

impl ScopeDecision {
    fn trace(resolution: Option<Arc<ScopeResolution>>) -> Self {
        Self {
            decision: TraceDecision::Trace,
            resolution,
        }
    }

    fn skip() -> Self {
        Self {
            decision: TraceDecision::SkipAndDisable,
            resolution: None,
        }
    }

    fn from_cached(scope: CachedScope) -> Self {
        if scope.skip() {
            Self::skip()
        } else {
            Self::trace(Some(scope.into_resolution()))
        }
    }
}

/// Coordinates trace filter execution, caching, and telemetry.
pub(crate) struct FilterCoordinator {
    engine: Option<Arc<TraceFilterEngine>>,
    /// Codes the tracer has permanently disabled (synthetic filenames,
    /// filter-skipped scopes, attribute-lookup failures, ...), one entry per
    /// code object, freed when the tracer resets. A code object's
    /// `co_extra` payload carries the same decision as its skip bit, so the
    /// set is consulted only for code objects without one: no filter
    /// engine, no `co_extra` slot, or a failed classification.
    ignored_code_ids: HashSet<usize>,
    stats: FilterStats,
    #[cfg(test)]
    hash_probes: HashProbeCounters,
}

impl FilterCoordinator {
    pub(crate) fn new(engine: Option<Arc<TraceFilterEngine>>) -> Self {
        Self {
            engine,
            ignored_code_ids: HashSet::new(),
            stats: FilterStats::default(),
            #[cfg(test)]
            hash_probes: HashProbeCounters::default(),
        }
    }

    /// Test-only: the hash-table operations keyed by code id made so far.
    #[cfg(test)]
    pub(crate) fn hash_probes(&self) -> HashProbes {
        self.hash_probes.snapshot()
    }

    pub(crate) fn engine(&self) -> Option<&Arc<TraceFilterEngine>> {
        self.engine.as_ref()
    }

    /// The filter resolution for `code`, for callers outside the per-event
    /// path (function registration). Classifies and caches the scope if no
    /// event has done so yet.
    ///
    /// Returns `None` when filtering is disabled or classification fails.
    pub(crate) fn cached_resolution(
        &self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
    ) -> Option<Arc<ScopeResolution>> {
        let engine = self.engine.as_ref()?;
        engine.resolve(py, code, None).ok()
    }

    /// The module hint of `code`'s scope: `__name__` from its frame globals,
    /// captured at the scope's first `PY_START`. The hint is kept in the
    /// filter engine's `co_extra` payload, so there is none without an
    /// engine.
    pub(crate) fn module_name_hint(
        &self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
    ) -> Option<String> {
        self.engine.as_ref()?.module_hint(py, code)
    }

    pub(crate) fn summary_json(&self) -> serde_json::Value {
        self.stats.summary_json()
    }

    pub(crate) fn values_mut(&mut self) -> &mut ValueFilterStats {
        self.stats.values_mut()
    }

    pub(crate) fn clear_caches(&mut self) {
        self.ignored_code_ids.clear();
        // Note: the per-code-object state stashed in `co_extra` is owned by
        // CPython and freed via the registered `freefunc` when the code
        // object itself is destroyed. We deliberately do not attempt to
        // walk every live code object to clear those slots here — that
        // would be O(every Python code object ever loaded). The state stays
        // valid: it is bound to the engine that wrote it.
    }

    pub(crate) fn reset(&mut self) {
        self.clear_caches();
        self.stats.reset();
    }

    /// Decide whether to record an event of `code` other than its
    /// `PY_START`.
    ///
    /// Once the scope is classified, this is one read of the code object's
    /// `co_extra` slot and no hash lookup (spec § 6). The scope's first
    /// event classifies it.
    pub(crate) fn decide(&mut self, py: Python<'_>, code: &CodeObjectWrapper) -> ScopeDecision {
        self.decide_scope(py, code, None::<fn() -> Option<String>>)
    }

    /// Decide whether to record a `PY_START` of `code`, as
    /// [`Self::decide`] does.
    ///
    /// `capture_hint` reads `__name__` from the frame globals. It runs at
    /// the scope's first `PY_START` only; the hint it returns steers package
    /// selectors when that `PY_START` classifies the scope, and is kept in
    /// the scope's `co_extra` payload (see [`Self::module_name_hint`]).
    pub(crate) fn decide_at_start(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        capture_hint: impl FnOnce() -> Option<String>,
    ) -> ScopeDecision {
        self.decide_scope(py, code, Some(capture_hint))
    }

    fn decide_scope<F: FnOnce() -> Option<String>>(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        capture_hint: Option<F>,
    ) -> ScopeDecision {
        if let Some(engine) = &self.engine {
            if let Some(scope) = engine.cached_scope(py, code) {
                if let Some(capture_hint) = capture_hint {
                    if !scope.module_hint_captured() {
                        // The scope's first event was not its PY_START
                        // (tracing began while it was running): its hint is
                        // captured now, once.
                        engine.record_module_hint(py, code, capture_hint());
                    }
                }
                return ScopeDecision::from_cached(scope);
            }
        }
        self.classify(py, code, capture_hint)
    }

    /// The slow path, for a scope's first event and for code objects without
    /// a `co_extra` payload: classify the scope, decide, and record the
    /// telemetry of a skip once.
    fn classify<F: FnOnce() -> Option<String>>(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        capture_hint: Option<F>,
    ) -> ScopeDecision {
        let code_id = code.id();
        #[cfg(test)]
        self.hash_probes.count(&self.hash_probes.ignored_code_ids);
        if self.ignored_code_ids.contains(&code_id) {
            return ScopeDecision::skip();
        }

        if let Some(engine) = &self.engine {
            let module_hint = match capture_hint {
                Some(capture_hint) => ModuleHint::Captured(capture_hint()),
                None => ModuleHint::Unknown,
            };
            match engine.classify_scope(py, code, module_hint) {
                Ok(scope) if scope.skip() => {
                    if scope.resolution().exec() == ExecDecision::Skip {
                        self.stats.record_skip();
                        record_dropped_event("filter_scope_skip");
                    } else {
                        record_dropped_event("synthetic_filename");
                    }
                    self.mark_ignored(code_id);
                    return ScopeDecision::skip();
                }
                Ok(scope) => return ScopeDecision::from_cached(scope),
                // Without a resolution the scope is decided by its filename
                // below, as when there is no filter engine.
                Err(err) => report_resolution_error(code_id, &err),
            }
        }

        let filename = match code.filename(py) {
            Ok(name) => name,
            Err(err) => {
                with_error_code(recorder_errors::ErrorCode::Io, || {
                    let _mute = ScopedMuteIoCapture::new();
                    log::error!("failed to resolve code filename: {err}");
                });
                record_dropped_event("filename_lookup_failed");
                self.mark_ignored(code_id);
                return ScopeDecision::skip();
            }
        };

        if is_real_filename(filename) {
            ScopeDecision::trace(None)
        } else {
            record_dropped_event("synthetic_filename");
            self.mark_ignored(code_id);
            ScopeDecision::skip()
        }
    }

    fn mark_ignored(&mut self, code_id: usize) {
        #[cfg(test)]
        self.hash_probes.count(&self.hash_probes.ignored_code_ids);
        self.ignored_code_ids.insert(code_id);
    }
}

fn report_resolution_error(code_id: usize, err: &RecorderError) {
    let message = err.to_string();
    with_error_code(err.code, || {
        let _mute = ScopedMuteIoCapture::new();
        log::error!(
            "[RuntimeTracer] trace filter resolution failed for code id {}: {}",
            code_id,
            message
        );
    });
    record_dropped_event("filter_resolution_error");
}

/// Test-only tally of the hash-table operations `FilterCoordinator` makes
/// with a code id as the key, one counter per table. Once a scope is
/// classified, the per-event path must make none (spec § 6).
#[cfg(test)]
#[derive(Debug, Default)]
struct HashProbeCounters {
    ignored_code_ids: AtomicU64,
}

#[cfg(test)]
impl HashProbeCounters {
    fn count(&self, table: &AtomicU64) {
        table.fetch_add(1, Ordering::Relaxed);
    }

    fn snapshot(&self) -> HashProbes {
        HashProbes {
            ignored_code_ids: self.ignored_code_ids.load(Ordering::Relaxed),
        }
    }
}

/// Test-only snapshot of [`HashProbeCounters`].
#[cfg(test)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct HashProbes {
    ignored_code_ids: u64,
}

#[cfg(test)]
impl HashProbes {
    /// Operations on every table, summed.
    pub(crate) fn total(&self) -> u64 {
        self.ignored_code_ids
    }
}

#[derive(Debug, Default)]
struct FilterStats {
    skipped_scopes: u64,
    values: ValueFilterStats,
}

impl FilterStats {
    fn record_skip(&mut self) {
        self.skipped_scopes += 1;
    }

    fn values_mut(&mut self) -> &mut ValueFilterStats {
        &mut self.values
    }

    fn reset(&mut self) {
        self.skipped_scopes = 0;
        self.values = ValueFilterStats::default();
    }

    fn summary_json(&self) -> serde_json::Value {
        let mut redactions = serde_json::Map::new();
        let mut drops = serde_json::Map::new();
        for kind in ValueKind::ALL {
            redactions.insert(
                kind.label().to_string(),
                json!(self.values.redacted_count(kind)),
            );
            drops.insert(
                kind.label().to_string(),
                json!(self.values.dropped_count(kind)),
            );
        }
        json!({
            "scopes_skipped": self.skipped_scopes,
            "value_redactions": serde_json::Value::Object(redactions),
            "value_drops": serde_json::Value::Object(drops),
        })
    }
}
