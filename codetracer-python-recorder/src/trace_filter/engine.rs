//! Python-aware wrapper around the shared
//! [`codetracer_trace_filter::Classifier`].
//!
//! ## Caching strategy (spec § 6)
//!
//! Per the cross-language trace-filter spec, recorders MUST stash the
//! per-scope classifier decision in the host runtime's native per-scope
//! metadata slot rather than fall back to per-event hash-table lookups.
//!
//! For CPython that slot is `co_extra`. CPython exposes the API
//! `_PyEval_RequestCodeExtraIndex` (allocates one slot index per consumer)
//! plus `_PyCode_GetExtra` / `_PyCode_SetExtra` (read / write a `void*`
//! into the per-code-object slot at the requested index). When the code
//! object is destroyed CPython calls the registered `freefunc` for each
//! occupied slot — this is where the cache entry's refcount gets
//! released, so the cache never leaks memory even though every entry
//! sits behind a raw pointer.
//!
//! The hot path therefore looks like:
//!
//! ```text
//! _PyCode_GetExtra(code, INDEX, &slot);
//! if (slot.skip) return DISABLE;
//! ```
//!
//! One indirection. No hashes. No DashMap.
//!
//! The slot holds everything a per-event callback needs to know about the
//! scope: the classifier's resolution, the recorder's skip bit and the
//! scope's module hint (see [`CachedScope`]). Callers therefore keep no side
//! table keyed by code id, and read the slot once per event.
//!
//! ## Previous design (replaced by this module)
//!
//! Before TF-M6, the engine kept a `DashMap<CodeId, Arc<ScopeResolution>>`
//! keyed by `code as *const _ as usize`. Every per-event resolution paid
//! one DashMap lookup + one Arc clone. The audit doc flagged this as a
//! spec violation; this module is the replacement.

use crate::code_object::{is_real_filename, CodeObjectWrapper};
use crate::module_identity::{is_valid_module_name, module_name_from_packages};
use crate::trace_filter::convert_filter_error;
use codetracer_trace_filter::engine::{Classifier, ScopeQuery};
use codetracer_trace_filter::error::FilterError;
use codetracer_trace_filter::model::FilterSummary;
use codetracer_trace_filter::TraceFilterConfig;

// Re-export the pure types so existing call sites that say
// `crate::trace_filter::engine::ExecDecision` continue to compile.
pub use codetracer_trace_filter::engine::{
    CompiledValuePattern, ExecDecision, ScopeResolution, ValueKind, ValuePolicy,
};
pub use codetracer_trace_filter::model::ValueAction;

use once_cell::sync::{Lazy, OnceCell};
use pyo3::prelude::*;
use pyo3::PyErr;

// Direct FFI bindings to the CPython `co_extra` slot API.  pyo3-ffi 0.25
// declares the old underscored names (`_PyEval_RequestCodeExtraIndex`,
// `_PyCode_GetExtra`, `_PyCode_SetExtra`) but Python 3.13+ no longer
// exports those as ELF symbols — they survive only as `static inline`
// wrappers in the public header — so linking against `pyo3-ffi`'s
// declarations fails. The replacement names blessed by PEP 689 are
// `PyUnstable_*`; we bind them ourselves to keep the migration
// independent of any future pyo3-ffi release.
//
// References:
//   https://peps.python.org/pep-0689/
//   include/python3.13/cpython/code.h  (declares the PyUnstable_* names)
//   include/python3.13/cpython/ceval.h
extern "C" {
    fn PyUnstable_Eval_RequestCodeExtraIndex(
        func: unsafe extern "C" fn(*mut c_void),
    ) -> pyo3::ffi::Py_ssize_t;
    fn PyUnstable_Code_GetExtra(
        code: *mut pyo3::ffi::PyObject,
        index: pyo3::ffi::Py_ssize_t,
        extra: *mut *mut c_void,
    ) -> std::ffi::c_int;
    fn PyUnstable_Code_SetExtra(
        code: *mut pyo3::ffi::PyObject,
        index: pyo3::ffi::Py_ssize_t,
        extra: *mut c_void,
    ) -> std::ffi::c_int;
}
use recorder_errors::{target, ErrorCode, RecorderResult};
use std::ffi::c_void;
use std::path::Path;
use std::sync::atomic::{AtomicIsize, AtomicU64, Ordering};
use std::sync::Arc;

/// Global `co_extra` slot index, lazily acquired the first time a
/// `TraceFilterEngine` is constructed.
///
/// CPython hands out exactly one index per call to
/// `_PyEval_RequestCodeExtraIndex`; sharing it across all engine instances
/// on the same interpreter is correct (and necessary — repeated allocation
/// would leak indices that CPython never releases). The atomic uses `-1`
/// as the unset sentinel.
static CODE_EXTRA_INDEX: AtomicIsize = AtomicIsize::new(-1);
static NEXT_ENGINE_GENERATION: AtomicU64 = AtomicU64::new(1);

/// The payload an engine leaves in a code object's `co_extra` slot.
///
/// It holds everything a per-event callback needs to know about the scope,
/// so the callback reads the slot once and consults no table keyed by code
/// id (spec § 6).
struct CachedScopeResolution {
    /// The engine that wrote the payload; another engine's payload is stale.
    generation: u64,
    /// The classifier's resolution for the scope.
    resolution: Arc<ScopeResolution>,
    /// The skip bit: the recorder never traces the scope, because the
    /// filter skips it or because CPython compiled it from no source file.
    skip: bool,
    /// `__name__` from the scope's frame globals, captured at its first
    /// `PY_START` and kept from then on. Unset until that `PY_START`; it
    /// holds `None` when the globals had no usable `__name__`.
    module_hint: OnceCell<Option<String>>,
}

impl CachedScopeResolution {
    fn scope(&self) -> CachedScope {
        CachedScope {
            resolution: Arc::clone(&self.resolution),
            skip: self.skip,
            module_hint_captured: self.module_hint.get().is_some(),
        }
    }
}

/// What a code object's `co_extra` payload says about its scope, copied out
/// for a per-event callback.
#[derive(Clone, Debug)]
pub(crate) struct CachedScope {
    resolution: Arc<ScopeResolution>,
    skip: bool,
    module_hint_captured: bool,
}

impl CachedScope {
    /// The classifier's resolution for the scope.
    pub(crate) fn resolution(&self) -> &Arc<ScopeResolution> {
        &self.resolution
    }

    pub(crate) fn into_resolution(self) -> Arc<ScopeResolution> {
        self.resolution
    }

    /// The skip bit: true when the recorder never traces the scope, because
    /// the filter skips it or because CPython compiled it from no source
    /// file (`<string>`, `<stdin>`, `<frozen …>`).
    pub(crate) fn skip(&self) -> bool {
        self.skip
    }

    /// Whether the scope's module hint has been captured, which happens at
    /// its first `PY_START`.
    pub(crate) fn module_hint_captured(&self) -> bool {
        self.module_hint_captured
    }
}

/// A scope's module hint (`__name__` from its frame globals) as known when
/// the scope is classified.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum ModuleHint {
    /// Not looked up: the scope's first event was not its `PY_START`, for
    /// example because tracing started while the scope was running.
    Unknown,
    /// Looked up at the scope's `PY_START`; `None` when the frame globals
    /// carry no usable `__name__`.
    Captured(Option<String>),
}

/// Initialise the `co_extra` index on first call. Subsequent calls return
/// the cached index value.
///
/// # Safety
///
/// Must be called with the GIL held. `_PyEval_RequestCodeExtraIndex` is a
/// CPython API that mutates interpreter-global state and is not thread-safe
/// without the GIL.
fn ensure_code_extra_index(_py: Python<'_>) -> isize {
    let current = CODE_EXTRA_INDEX.load(Ordering::Acquire);
    if current >= 0 {
        return current;
    }

    // SAFETY: GIL is held by the caller (we accept a `Python<'_>` token).
    let new_index = unsafe { PyUnstable_Eval_RequestCodeExtraIndex(scope_resolution_freefunc) };
    if new_index < 0 {
        // CPython returns -1 on failure. We log and fall back to caching
        // disabled (the engine will then recompute the resolution every
        // call — slow but correct).
        log::error!(
            target: "codetracer_python_recorder::trace_filter",
            "_PyEval_RequestCodeExtraIndex returned {} — trace-filter co_extra caching disabled for this session",
            new_index
        );
        return -1;
    }

    let new_index = new_index as isize;
    // Try to publish our value; the first writer wins.  If a parallel
    // initialiser raced us to a different (also-positive) index, we leak
    // one slot but the recorder still works.
    match CODE_EXTRA_INDEX.compare_exchange(-1, new_index, Ordering::AcqRel, Ordering::Acquire) {
        Ok(_) => new_index,
        Err(observed) => {
            // Lost the race — keep the previously published index.
            log::debug!(
                target: "codetracer_python_recorder::trace_filter",
                "co_extra index race: acquired {} but {} was already published",
                new_index,
                observed
            );
            observed
        }
    }
}

/// `freefunc` invoked by CPython when a code object holding our slot is
/// destroyed. Drops the cached scope resolution the slot was pointing at.
///
/// # Safety
///
/// CPython invariants: this is only called with a pointer previously
/// stored via `_PyCode_SetExtra` for our index, or NULL. It is called at
/// most once per code-object destruction.
unsafe extern "C" fn scope_resolution_freefunc(payload: *mut c_void) {
    if payload.is_null() {
        return;
    }
    // Recover the box that was leaked when we stored it in the slot.
    drop(Box::from_raw(payload as *mut CachedScopeResolution));
}

/// Python-aware filter engine wrapping the shared crate's [`Classifier`].
///
/// Maintains a singleton-per-recorder `co_extra` slot index so that every
/// `PyCode` object can carry its own classifier decision without ever
/// hitting a hash map on the trace-emission hot path.
pub struct TraceFilterEngine {
    classifier: Arc<Classifier>,
    cache_generation: u64,
    /// Slot index returned by `_PyEval_RequestCodeExtraIndex`. A negative
    /// value disables caching (logged as a warning at construction time).
    code_extra_index: isize,
    /// Test-only count of the `co_extra` slot reads this engine made.
    #[cfg(test)]
    co_extra_reads: AtomicU64,
}

impl TraceFilterEngine {
    /// Construct the engine from a fully resolved configuration.
    pub fn new(config: TraceFilterConfig) -> Self {
        let classifier = Classifier::new(config);
        Python::with_gil(|py| Self {
            classifier: Arc::new(classifier),
            cache_generation: NEXT_ENGINE_GENERATION.fetch_add(1, Ordering::Relaxed),
            code_extra_index: ensure_code_extra_index(py),
            #[cfg(test)]
            co_extra_reads: AtomicU64::new(0),
        })
    }

    /// Test-only: how many times this engine has read a `co_extra` slot.
    #[cfg(test)]
    pub(crate) fn co_extra_reads(&self) -> u64 {
        self.co_extra_reads.load(Ordering::Relaxed)
    }

    /// Resolve the scope decision for `code`, reusing the cached result
    /// stashed in `co_extra` when available.
    ///
    /// On a hit this is one CPython call (`_PyCode_GetExtra`) plus one
    /// `Arc::clone`. On a miss the classifier runs once, the result is
    /// stored, and future calls hit the cache. A `module_hint` only steers
    /// that first classification.
    pub fn resolve(
        &self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        module_hint: Option<&str>,
    ) -> RecorderResult<Arc<ScopeResolution>> {
        if let Some(scope) = self.cached_scope(py, code) {
            return Ok(scope.into_resolution());
        }
        let module_hint = match module_hint {
            Some(hint) => ModuleHint::Captured(Some(hint.to_owned())),
            None => ModuleHint::Unknown,
        };
        Ok(self
            .classify_scope(py, code, module_hint)?
            .into_resolution())
    }

    /// The per-event lookup: what this engine cached about `code`'s scope in
    /// its `co_extra` slot, or `None` when this engine has not classified
    /// `code` yet (or cannot cache).
    ///
    /// One CPython call (`_PyCode_GetExtra`) plus one `Arc::clone`; no
    /// hashing, no allocation.
    pub(crate) fn cached_scope(
        &self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
    ) -> Option<CachedScope> {
        self.with_payload(py, code, CachedScopeResolution::scope)
    }

    /// Classify `code` and cache the outcome, with `module_hint`, in its
    /// `co_extra` slot, replacing whatever the slot held.
    ///
    /// This always runs the classifier: look in the cache first
    /// ([`Self::cached_scope`]).
    pub(crate) fn classify_scope(
        &self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        module_hint: ModuleHint,
    ) -> RecorderResult<CachedScope> {
        let query_hint = match &module_hint {
            ModuleHint::Captured(hint) => hint.as_deref(),
            ModuleHint::Unknown => None,
        };
        let resolution = Arc::new(self.classify(py, code, query_hint)?);
        // `classify` has read the filename, so this is the wrapper's cache.
        let filename = code
            .filename(py)
            .map_err(|err| py_attr_error("co_filename", err))?;
        let payload = CachedScopeResolution {
            generation: self.cache_generation,
            skip: resolution.exec() == ExecDecision::Skip || !is_real_filename(filename),
            resolution,
            module_hint: match module_hint {
                ModuleHint::Captured(hint) => OnceCell::with_value(hint),
                ModuleHint::Unknown => OnceCell::new(),
            },
        };
        let scope = payload.scope();
        self.store_payload(py, code, payload);
        Ok(scope)
    }

    /// Keep `hint`, captured at a `PY_START` of `code`, as the module hint
    /// of its cached scope, unless the scope already has one: only the
    /// first `PY_START`'s hint is kept. Does nothing when `code` has no
    /// payload of this engine.
    pub(crate) fn record_module_hint(
        &self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        hint: Option<String>,
    ) {
        self.with_payload(py, code, |payload| {
            // `set` refuses to replace a hint captured earlier; that is
            // the point, so the refusal is not an error.
            let _ = payload.module_hint.set(hint);
        });
    }

    /// The module hint captured at the first `PY_START` of `code`'s scope:
    /// `__name__` from its frame globals.
    pub(crate) fn module_hint(&self, py: Python<'_>, code: &CodeObjectWrapper) -> Option<String> {
        self.with_payload(py, code, |payload| payload.module_hint.get().cloned())
            .flatten()
            .flatten()
    }

    /// Run `read` on the payload this engine left in `code`'s `co_extra`
    /// slot. `None` when caching is disabled, the slot is empty, or the
    /// payload is another engine's (stale).
    ///
    /// `read` must not call into Python: Python code can release the GIL,
    /// and another engine could then replace the payload `read` borrows,
    /// which frees it.
    fn with_payload<R>(
        &self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        read: impl FnOnce(&CachedScopeResolution) -> R,
    ) -> Option<R> {
        if self.code_extra_index < 0 {
            return None;
        }
        #[cfg(test)]
        self.co_extra_reads.fetch_add(1, Ordering::Relaxed);
        let mut slot: *mut c_void = std::ptr::null_mut();
        // SAFETY: the GIL is held (we have a `Python` token), and the index
        // came from `PyUnstable_Eval_RequestCodeExtraIndex`, so it is valid
        // for the lifetime of the interpreter.
        let rc = unsafe {
            PyUnstable_Code_GetExtra(code.as_bound(py).as_ptr(), self.code_extra_index, &mut slot)
        };
        if rc != 0 {
            // CPython fails only for an object that is not a code object;
            // drop the exception it raised and treat the slot as empty.
            drop(PyErr::take(py));
            return None;
        }
        if slot.is_null() {
            return None;
        }
        // SAFETY: a non-null value at our index is a `CachedScopeResolution`
        // that `store_payload` leaked into the slot. CPython frees it only
        // when it destroys `code`, which the wrapper keeps alive, or when
        // the slot is overwritten, which needs the GIL, held until `read`
        // returns because `read` does not call into Python.
        let payload = unsafe { &*(slot as *const CachedScopeResolution) };
        (payload.generation == self.cache_generation).then(|| read(payload))
    }

    /// Leak `payload` into `code`'s `co_extra` slot. CPython frees the value
    /// it replaces, and later this one, through `scope_resolution_freefunc`.
    fn store_payload(
        &self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        payload: CachedScopeResolution,
    ) {
        if self.code_extra_index < 0 {
            return;
        }
        let raw = Box::into_raw(Box::new(payload)) as *mut c_void;
        // SAFETY: as in `with_payload`; on success the slot owns `raw`.
        let rc = unsafe {
            PyUnstable_Code_SetExtra(code.as_bound(py).as_ptr(), self.code_extra_index, raw)
        };
        if rc != 0 {
            // CPython refused the write (out of memory). Reclaim the box;
            // the scope then misses the cache on every event, which is slow
            // but correct, and leaks nothing.
            // SAFETY: CPython did not take ownership of `raw`.
            drop(unsafe { Box::from_raw(raw as *mut CachedScopeResolution) });
            drop(PyErr::take(py));
            log::warn!(
                target: "codetracer_python_recorder::trace_filter",
                "_PyCode_SetExtra returned {} — trace-filter cache write failed",
                rc
            );
        }
    }

    fn classify(
        &self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        module_hint: Option<&str>,
    ) -> RecorderResult<ScopeResolution> {
        // Resolve the filename + qualname from the code object once;
        // these strings are then borrowed into the ScopeQuery without
        // further allocation.
        let filename = code
            .filename(py)
            .map_err(|err| py_attr_error("co_filename", err))?;
        let qualname = code
            .qualname(py)
            .map_err(|err| py_attr_error("co_qualname", err))?;

        // Build the initial ScopeQuery and run a first classification pass.
        // The classifier itself does best-effort module-name derivation from
        // the filename. If it still couldn't produce a module name we try
        // the `__init__.py`-walking fallback (Python-specific) before
        // running a second classification pass.
        let mut query = ScopeQuery::new(filename).with_qualname(qualname);
        if let Some(hint) = module_hint {
            query = query.with_module_hint(hint);
        }
        let resolution = self.classifier.classify(&query);

        // If the classifier saw no usable module name, try the package
        // discovery fallback from the recorder's module_identity helpers.
        if resolution.module_name().is_none() {
            if let Some(absolute) = resolution.absolute_path() {
                if let Some(derived) = module_name_from_packages(Path::new(absolute)) {
                    if is_valid_module_name(&derived) {
                        let query = ScopeQuery::new(filename)
                            .with_qualname(qualname)
                            .with_module_hint(&derived);
                        return Ok(self.classifier.classify(&query));
                    }
                }
            }
        }

        Ok(resolution)
    }

    /// Return a summary of the filters that produced this engine.
    pub fn summary(&self) -> FilterSummary {
        self.classifier.summary()
    }

    /// Borrow the underlying compiled classifier.  Useful for unit tests
    /// that bypass the Python code-object layer.
    pub fn classifier(&self) -> &Classifier {
        &self.classifier
    }
}

/// Adapter so callers in the recorder that historically reached for
/// `crate::trace_filter::engine::TraceFilterEngine` continue to receive
/// the `RecorderResult` flavour of errors.
#[allow(dead_code)]
pub(crate) fn convert_error(err: FilterError) -> recorder_errors::RecorderError {
    convert_filter_error(err)
}

fn py_attr_error(attr: &str, err: PyErr) -> recorder_errors::RecorderError {
    target!(
        ErrorCode::FrameIntrospectionFailed,
        "failed to read {} from code object: {}",
        attr,
        err
    )
}

/// Lazy access to the global code-extra index for tests that want to
/// observe its current state.
#[cfg(test)]
pub(crate) fn current_code_extra_index() -> Option<isize> {
    let value = CODE_EXTRA_INDEX.load(Ordering::Acquire);
    if value < 0 {
        None
    } else {
        Some(value)
    }
}

// The Lazy import is here only to discourage future contributors from
// reintroducing a HashMap cache "for tests"; the `co_extra`-based path is
// the only blessed one.
#[allow(dead_code)]
static _DO_NOT_USE_HASH_CACHE: Lazy<()> = Lazy::new(|| ());

#[cfg(test)]
mod tests {
    use super::*;
    use crate::trace_filter::config::TraceFilterConfig;
    use pyo3::types::{PyAny, PyCode, PyDict, PyList, PyModule};
    use recorder_errors::ErrorCode;
    use std::ffi::CString;
    use std::fs;
    use std::io::Write;
    use std::path::{Path, PathBuf};
    use tempfile::tempdir;

    fn filter_with_pkg_rule(body: &str) -> RecorderResult<(TraceFilterConfig, String)> {
        let temp = tempdir().expect("temp dir");
        let project_root = temp.path();
        let codetracer_dir = project_root.join(".codetracer");
        fs::create_dir(&codetracer_dir).expect("create .codetracer dir");

        let filter_path = codetracer_dir.join("filters.toml");
        write_filter(&filter_path, body);

        let config = TraceFilterConfig::from_paths(&[filter_path]).map_err(convert_error)?;

        let file_path = project_root.join("app").join("foo.py");
        fs::create_dir_all(file_path.parent().expect("parent")).expect("create parent dirs");
        fs::File::create(&file_path).expect("create file");
        // Keep the temp directory alive for the duration of the test.
        std::mem::forget(temp);

        Ok((config, file_path.to_string_lossy().to_string()))
    }

    fn write_filter(path: &Path, body: &str) {
        let mut file = fs::File::create(path).expect("create filter file");
        writeln!(
            file,
            r#"
            [meta]
            name = "test"
            version = 1

            {}
            "#,
            body.trim()
        )
        .expect("write filter content");
    }

    fn load_module<'py>(
        py: Python<'py>,
        module_name: &str,
        file_path: &str,
        source: &str,
    ) -> RecorderResult<Bound<'py, PyModule>> {
        let code_c = CString::new(source).expect("source without NUL");
        let file_c = CString::new(file_path).expect("path without NUL");
        let module_c = CString::new(module_name).expect("module without NUL");

        let module = PyModule::from_code(
            py,
            code_c.as_c_str(),
            file_c.as_c_str(),
            module_c.as_c_str(),
        )
        .map_err(|err| {
            target!(
                ErrorCode::FrameIntrospectionFailed,
                "failed to load module for engine test: {}",
                err
            )
        })?;
        Ok(module)
    }

    fn get_code<'py>(
        module: &Bound<'py, PyModule>,
        func_name: &str,
    ) -> RecorderResult<Bound<'py, PyCode>> {
        let func: Bound<'py, PyAny> = module
            .getattr(func_name)
            .map_err(|err| py_attr_error("function", err))?;
        let code_obj = func
            .getattr("__code__")
            .map_err(|err| py_attr_error("__code__", err))?
            .downcast_into::<PyCode>()
            .map_err(|err| py_attr_error("__code__", err.into()))?;
        Ok(code_obj)
    }

    #[test]
    fn caches_resolution_via_co_extra() -> RecorderResult<()> {
        let (config, file_path) = filter_with_pkg_rule(
            r#"
            [scope]
            default_exec = "skip"
            default_value_action = "redact"

            [[scope.rules]]
            selector = "pkg:app.foo"
            exec = "trace"
            value_default = "allow"

            [[scope.rules.value_patterns]]
            selector = "local:literal:user"
            action = "allow"

            [[scope.rules.value_patterns]]
            selector = "arg:password"
            action = "redact"
            "#,
        )?;

        Python::with_gil(|py| -> RecorderResult<()> {
            let module = load_module(
                py,
                "app.foo",
                &file_path,
                "def foo(user, password):\n    return user\n",
            )?;
            let code_obj = get_code(&module, "foo")?;
            let wrapper = CodeObjectWrapper::new(py, &code_obj);
            let engine = TraceFilterEngine::new(config.clone());

            let first = engine.resolve(py, &wrapper, None)?;
            assert_eq!(first.exec(), ExecDecision::Trace);
            assert_eq!(first.module_name(), Some("app.foo"));
            assert_eq!(first.relative_path(), Some("app/foo.py"));

            let policy = first.value_policy();
            assert_eq!(policy.default_action(), ValueAction::Allow);
            assert_eq!(policy.decide(ValueKind::Local, "user"), ValueAction::Allow);
            assert_eq!(
                policy.decide(ValueKind::Arg, "password"),
                ValueAction::Redact
            );

            // Second resolve should observe the cached value (co_extra hit).
            let second = engine.resolve(py, &wrapper, None)?;
            assert_eq!(second.exec(), ExecDecision::Trace);

            // The slot is reachable through CPython directly.
            let index = current_code_extra_index().expect("co_extra index allocated");
            let mut slot: *mut std::ffi::c_void = std::ptr::null_mut();
            let rc = unsafe { PyUnstable_Code_GetExtra(code_obj.as_ptr(), index, &mut slot) };
            assert_eq!(rc, 0, "_PyCode_GetExtra failed");
            assert!(!slot.is_null(), "co_extra slot must be populated");
            Ok(())
        })
    }

    const TRACE_ALL: &str = r#"
            [scope]
            default_exec = "trace"
            default_value_action = "allow"
            "#;

    #[test]
    fn the_skip_bit_covers_filter_skips_and_synthetic_files() -> RecorderResult<()> {
        let (config, skipped_path) = filter_with_pkg_rule(
            r#"
            [scope]
            default_exec = "trace"
            default_value_action = "allow"

            [[scope.rules]]
            selector = "pkg:app.foo"
            exec = "skip"
            "#,
        )?;
        let traced_path = Path::new(&skipped_path).with_file_name("bar.py");
        fs::write(&traced_path, "").expect("create traced module");
        let traced_path = traced_path.to_string_lossy().to_string();

        Python::with_gil(|py| -> RecorderResult<()> {
            let engine = TraceFilterEngine::new(config);
            // (module, file, skip bit, the filter's own decision)
            let cases = [
                ("app.foo", skipped_path.as_str(), true, ExecDecision::Skip),
                ("app.bar", traced_path.as_str(), false, ExecDecision::Trace),
                ("app.synthetic", "<string>", true, ExecDecision::Trace),
            ];
            for (module_name, file_path, skip, exec) in cases {
                let module = load_module(py, module_name, file_path, "def f():\n    return 1\n")?;
                let wrapper = CodeObjectWrapper::new(py, &get_code(&module, "f")?);

                let scope = engine.classify_scope(py, &wrapper, ModuleHint::Unknown)?;
                assert_eq!(
                    (scope.skip(), scope.resolution().exec()),
                    (skip, exec),
                    "{file_path}"
                );
                let cached = engine
                    .cached_scope(py, &wrapper)
                    .expect("the scope is cached in co_extra");
                assert_eq!(cached.skip(), skip, "{file_path}: cached skip bit");
            }
            Ok(())
        })
    }

    #[test]
    fn a_scope_keeps_the_module_hint_captured_first() -> RecorderResult<()> {
        let (config, file_path) = filter_with_pkg_rule(TRACE_ALL)?;

        Python::with_gil(|py| -> RecorderResult<()> {
            let engine = TraceFilterEngine::new(config);
            let module = load_module(
                py,
                "app.foo",
                &file_path,
                "def at_start():\n    return 1\n\
                 def mid_call():\n    return 2\n\
                 def nameless():\n    return 3\n",
            )?;
            let code = |name: &str| -> RecorderResult<CodeObjectWrapper> {
                Ok(CodeObjectWrapper::new(py, &get_code(&module, name)?))
            };

            // Classified at its PY_START: the hint captured then is kept.
            let at_start = code("at_start")?;
            let scope = engine.classify_scope(
                py,
                &at_start,
                ModuleHint::Captured(Some("first".to_string())),
            )?;
            assert!(scope.module_hint_captured());
            engine.record_module_hint(py, &at_start, Some("second".to_string()));
            assert_eq!(engine.module_hint(py, &at_start).as_deref(), Some("first"));

            // Classified by another event: the first PY_START after it
            // supplies the hint, later ones do not.
            let mid_call = code("mid_call")?;
            let scope = engine.classify_scope(py, &mid_call, ModuleHint::Unknown)?;
            assert!(!scope.module_hint_captured());
            assert_eq!(engine.module_hint(py, &mid_call), None);
            engine.record_module_hint(py, &mid_call, Some("late".to_string()));
            engine.record_module_hint(py, &mid_call, Some("later".to_string()));
            assert_eq!(engine.module_hint(py, &mid_call).as_deref(), Some("late"));
            let cached = engine.cached_scope(py, &mid_call).expect("cached scope");
            assert!(cached.module_hint_captured());

            // Globals without a usable `__name__` are a captured answer too.
            let nameless = code("nameless")?;
            engine.classify_scope(py, &nameless, ModuleHint::Captured(None))?;
            engine.record_module_hint(py, &nameless, Some("ignored".to_string()));
            assert_eq!(engine.module_hint(py, &nameless), None);
            let cached = engine.cached_scope(py, &nameless).expect("cached scope");
            assert!(cached.module_hint_captured());
            Ok(())
        })
    }

    #[test]
    fn a_payload_left_by_another_engine_is_stale() -> RecorderResult<()> {
        let (config, file_path) = filter_with_pkg_rule(TRACE_ALL)?;

        Python::with_gil(|py| -> RecorderResult<()> {
            let module = load_module(py, "app.foo", &file_path, "def foo():\n    return 1\n")?;
            let wrapper = CodeObjectWrapper::new(py, &get_code(&module, "foo")?);
            let first = TraceFilterEngine::new(config.clone());
            let second = TraceFilterEngine::new(config);

            first.classify_scope(
                py,
                &wrapper,
                ModuleHint::Captured(Some("first".to_string())),
            )?;
            assert!(second.cached_scope(py, &wrapper).is_none());
            assert_eq!(second.module_hint(py, &wrapper), None);
            // Without a payload of its own the second engine has nothing to
            // update, and leaves the first engine's payload alone.
            second.record_module_hint(py, &wrapper, Some("second".to_string()));
            assert_eq!(first.module_hint(py, &wrapper).as_deref(), Some("first"));

            // Resolving classifies the scope again and replaces the payload,
            // which CPython frees through the slot's free function.
            second.resolve(py, &wrapper, None)?;
            assert!(second.cached_scope(py, &wrapper).is_some());
            assert!(first.cached_scope(py, &wrapper).is_none());
            Ok(())
        })
    }

    #[test]
    fn object_rule_overrides_package_rule() -> RecorderResult<()> {
        let (config, file_path) = filter_with_pkg_rule(
            r#"
            [scope]
            default_exec = "trace"
            default_value_action = "allow"

            [[scope.rules]]
            selector = "pkg:app.foo"
            exec = "skip"

            [[scope.rules]]
            selector = "obj:app.foo.bar"
            exec = "trace"
            value_default = "redact"
            "#,
        )?;

        Python::with_gil(|py| -> RecorderResult<()> {
            let module = load_module(
                py,
                "app.foo",
                &file_path,
                "def bar():\n    secret = 1\n    return secret\n",
            )?;
            let code_obj = get_code(&module, "bar")?;
            let wrapper = CodeObjectWrapper::new(py, &code_obj);

            let engine = TraceFilterEngine::new(config);
            let resolution = engine.resolve(py, &wrapper, None)?;

            assert_eq!(resolution.exec(), ExecDecision::Trace);
            assert_eq!(resolution.matched_rule_index(), Some(1));
            assert_eq!(
                resolution.value_policy().default_action(),
                ValueAction::Redact
            );
            Ok(())
        })
    }

    #[test]
    fn inline_pkg_rule_uses_sys_modules_fallback() -> RecorderResult<()> {
        let inline = r#"
            [meta]
            name = "inline"
            version = 1

            [scope]
            default_exec = "trace"
            default_value_action = "allow"

            [[scope.rules]]
            selector = "pkg:literal:app.foo"
            exec = "skip"
        "#;
        let config = TraceFilterConfig::from_inline_and_paths(&[("inline", inline)], &[])
            .map_err(convert_error)?;

        Python::with_gil(|py| -> RecorderResult<()> {
            let project = tempdir().expect("project");
            let project_root = project.path();
            let app_dir = project_root.join("app");
            fs::create_dir_all(&app_dir).expect("create app dir");
            let file_path = app_dir.join("foo.py");
            fs::write(
                &file_path,
                "def foo():\n    secret = 42\n    return secret\n",
            )
            .expect("write module");

            fs::write(app_dir.join("__init__.py"), "\n").expect("write __init__");
            let sys = py.import("sys").expect("import sys");
            let sys_path_any = sys.getattr("path").expect("sys.path");
            let sys_path: Bound<'_, PyList> =
                sys_path_any.downcast_into::<PyList>().expect("path list");
            let sys_modules_any = sys.getattr("modules").expect("sys.modules");
            let sys_modules: Bound<'_, PyDict> = sys_modules_any
                .downcast_into::<PyDict>()
                .expect("modules dict");
            let _ = sys_modules.del_item("app.foo");
            let _ = sys_modules.del_item("app");
            sys_path
                .insert(0, project_root.to_string_lossy().to_string())
                .expect("insert project root");

            let module = py.import("app.foo").expect("import app.foo");
            let func: Bound<'_, PyAny> = module.getattr("foo").expect("get foo");
            let code_obj = func
                .getattr("__code__")
                .expect("__code__")
                .downcast_into::<PyCode>()
                .expect("PyCode");
            let wrapper = CodeObjectWrapper::new(py, &code_obj);

            let engine = TraceFilterEngine::new(config);
            let resolution = engine.resolve(py, &wrapper, None)?;
            assert_eq!(resolution.module_name(), Some("app.foo"));
            assert_eq!(resolution.exec(), ExecDecision::Skip);

            sys_path.del_item(0).expect("restore sys.path");
            let _ = sys_modules.del_item("app.foo");
            let _ = sys_modules.del_item("app");
            // Keep the temp dir alive across the rest of the test.
            std::mem::forget(project);
            // Silence the "imported PyList unused" warning by referencing
            // `PathBuf` (used by the convert_error utility import path).
            let _ = PathBuf::new();
            Ok(())
        })
    }
}
