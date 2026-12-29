//! Runtime tracing module backed by PyO3.
//!
//! Local `sys.monitoring` callbacks return [`CallbackResult`] so they can ask
//! CPython to disable further monitoring for a location by propagating the
//! `sys.monitoring.DISABLE` sentinel. Non-local callbacks return
//! [`NonLocalCallbackResult`]: errors still propagate, but the success type
//! cannot request a disable. CPython 3.12 and 3.13 raise `ValueError` when a
//! non-local callback returns the sentinel.

pub mod code_object;
mod errors;
mod ffi;
mod logging;
pub mod markers;
mod module_identity;
pub mod monitoring;
mod policy;
mod runtime;
mod session;
pub mod spans;
pub mod trace_filter;

pub use crate::code_object::{CodeObjectRegistry, CodeObjectWrapper};
pub use crate::monitoring as tracer;
// P6.2: re-export the recorder-side autoformat surface so external
// integrators (and the CLI follow-up that wires the record-cmd hook)
// can call `try_autoformat` / `looks_minified` / etc. directly without
// reaching into the runtime submodule.  See
// `src/runtime/autoformat.rs` for the full API.
pub use crate::monitoring::{
    flush_installed_tracer, install_tracer, uninstall_tracer, CallbackOutcome, CallbackResult,
    EventSet, NonLocalCallbackOutcome, NonLocalCallbackResult, Tracer,
};
pub use crate::runtime::autoformat;
pub use crate::session::{
    flush_tracing, is_tracing, record_uncaught_exception, start_tracing, stop_tracing,
};
// RS-M5: the span-emission surface the WSGI / ASGI middleware call so a
// recorded HTTP request lands in the container's span stream instead of a
// `codetracer_spans.jsonl` sidecar.
pub use crate::spans::{
    read_span_stream_json, register_span, span_allocate_id, span_next_step_index, trace_step_count,
};
// Correlation markers — a value crossing a boundary, declared by the recorded
// program itself.  The shared writer library owns what a marker IS; this is the
// Python spelling of it.  See `src/markers.rs`.
pub use crate::markers::{
    ensure_marker_id, mark_correlation, mark_correlation_by_id, mark_span_coverage,
};

use pyo3::exceptions::PyImportError;
use pyo3::prelude::*;
use std::sync::atomic::{AtomicI64, Ordering};

#[pyfunction]
fn managed_upload_materialized_trace(trace_dir: String) -> PyResult<String> {
    let upload =
        codetracer_ctfs::trace_storage::upload_materialized_artifacts_from_env(trace_dir, "python")
            .map_err(|error| pyo3::exceptions::PyRuntimeError::new_err(error.message))?;
    Ok(upload
        .uploads
        .first()
        .map(|upload| upload.receipt.object_key.clone())
        .unwrap_or_default())
}

#[cfg(test)]
mod shared_trace_storage_adapter_tests {
    use codetracer_ctfs::trace_storage::{
        ManagedTraceSender, ManagedUploadKind, ManagedUploadObject, ManagedUploadReceipt,
        SenderError, SenderHealth, SharedSenderBackend, StorageMode, TraceStorageConfig,
        TRACE_STORAGE_SCHEMA,
    };

    #[test]
    fn python_recorder_binds_shared_trace_storage_config() {
        let config = TraceStorageConfig::from_json(include_str!(
            "../../../codetracer-trace-format/codetracer_ctfs/tests/fixtures/trace_storage/storage_config.full.json"
        ))
        .expect("shared trace-storage fixture parses through codetracer_ctfs");

        assert_eq!(config.schema, TRACE_STORAGE_SCHEMA);
        assert_eq!(config.materialized_artifact_policy.pool, "artifacts-hot");
        assert!(config.split_policy.enabled);
    }

    #[test]
    fn python_recorder_binds_shared_managed_upload_storage_config() {
        let config = TraceStorageConfig::from_json(include_str!(
            "../../../codetracer-trace-format/codetracer_ctfs/tests/fixtures/trace_storage/storage_config.managed_upload.json"
        ))
        .expect("shared managed-upload trace-storage fixture parses through codetracer_ctfs");

        assert_eq!(config.schema, TRACE_STORAGE_SCHEMA);
        match config.mode {
            StorageMode::ManagedUpload { control_plane_url } => {
                assert_eq!(control_plane_url, "https://ci.example.test/managed-upload");
            }
            StorageMode::DirectStorage { .. } => panic!("expected managed upload storage mode"),
        }
        assert_eq!(config.storage_servers[1].credential_ref.provider, "vault");
        assert_eq!(config.replication.target_replicas, 3);
    }

    #[derive(Default)]
    struct PythonBindingBackend {
        uploaded: Vec<String>,
    }

    impl SharedSenderBackend for PythonBindingBackend {
        fn upload_slice(
            &mut self,
            object: &ManagedUploadObject,
        ) -> Result<ManagedUploadReceipt, SenderError> {
            self.upload(object)
        }

        fn upload_materialized_artifact(
            &mut self,
            object: &ManagedUploadObject,
        ) -> Result<ManagedUploadReceipt, SenderError> {
            self.upload(object)
        }

        fn upload_manifest(
            &mut self,
            object: &ManagedUploadObject,
        ) -> Result<ManagedUploadReceipt, SenderError> {
            self.upload(object)
        }

        fn finalize(
            &mut self,
            _request: &codetracer_ctfs::trace_storage::ManagedFinalizeRequest,
        ) -> Result<(), SenderError> {
            Ok(())
        }

        fn health(&self) -> SenderHealth {
            SenderHealth {
                healthy: true,
                message: "python binding backend".to_string(),
            }
        }
    }

    impl PythonBindingBackend {
        fn upload(
            &mut self,
            object: &ManagedUploadObject,
        ) -> Result<ManagedUploadReceipt, SenderError> {
            self.uploaded.push(object.object_key.clone());
            Ok(ManagedUploadReceipt {
                object_key: object.object_key.clone(),
                storage_pool_id: "shared-local".to_string(),
                storage_server_id: "local-storage-1".to_string(),
                storage_endpoint_uri: "local://codetracer-ci/storage-service".to_string(),
            })
        }
    }

    #[test]
    fn python_recorder_uses_shared_managed_sender_for_materialized_artifacts() {
        let mut sender =
            ManagedTraceSender::new(PythonBindingBackend::default(), "python-finalize");
        sender
            .upload_materialized_artifact(ManagedUploadObject {
                object_key: "traces/tenant/python/materialized-trace-v1.json".to_string(),
                local_path: "/tmp/python/materialized-trace-v1.json".to_string(),
                content_length: 256,
                sha256: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
                    .to_string(),
                kind: ManagedUploadKind::MaterializedArtifact {
                    artifact_kind: "materialized_trace_v1".to_string(),
                },
            })
            .expect("shared managed sender accepts materialized artifact");
        assert_eq!(sender.backend().uploaded.len(), 1);
    }
}

/// Refuse to load in a second interpreter of the process: the recorder keeps its
/// session and its exception types in statics, which interpreters must not share.
fn require_single_interpreter(py: Python<'_>) -> PyResult<()> {
    static LOADED_IN: AtomicI64 = AtomicI64::new(-1);
    let current =
        unsafe { pyo3::ffi::PyInterpreterState_GetID(pyo3::ffi::PyInterpreterState_Get()) };
    if current < 0 {
        return Err(PyErr::fetch(py));
    }
    match LOADED_IN.compare_exchange(-1, current, Ordering::SeqCst, Ordering::SeqCst) {
        Err(first) if first != current => Err(PyImportError::new_err(
            "codetracer_python_recorder is already loaded in another interpreter of this process",
        )),
        _ => Ok(()),
    }
}

/// Python module definition.
// The recorder relies on the GIL, so a free-threaded interpreter turns it on
// when it imports this module.
#[pymodule(gil_used = true)]
fn codetracer_python_recorder(py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
    require_single_interpreter(py)?;
    // Initialize logging on import so users see logs without extra setup.
    // Respect RUST_LOG if present; otherwise keep our crate quiet unless warnings/errors occur.
    logging::init_rust_logging_with_default("codetracer_python_recorder=warn");
    ffi::register_exceptions(m)?;
    m.add_function(wrap_pyfunction!(start_tracing, m)?)?;
    m.add_function(wrap_pyfunction!(stop_tracing, m)?)?;
    m.add_function(wrap_pyfunction!(is_tracing, m)?)?;
    m.add_function(wrap_pyfunction!(flush_tracing, m)?)?;
    m.add_function(wrap_pyfunction!(record_uncaught_exception, m)?)?;
    m.add_function(wrap_pyfunction!(policy::configure_policy_py, m)?)?;
    m.add_function(wrap_pyfunction!(policy::py_configure_policy_from_env, m)?)?;
    m.add_function(wrap_pyfunction!(policy::py_policy_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(managed_upload_materialized_trace, m)?)?;
    // RS-M5 span emission (see `src/spans.rs`).
    m.add_function(wrap_pyfunction!(spans::register_span, m)?)?;
    m.add_function(wrap_pyfunction!(spans::span_allocate_id, m)?)?;
    m.add_function(wrap_pyfunction!(spans::span_next_step_index, m)?)?;
    m.add_function(wrap_pyfunction!(spans::read_span_stream_json, m)?)?;
    m.add_function(wrap_pyfunction!(spans::trace_step_count, m)?)?;
    // Correlation markers (see `src/markers.rs`).  `ensure_marker_id` is the
    // primary operation — hoisted out of a hot path so the per-crossing call
    // does no string lookup.
    m.add_function(wrap_pyfunction!(markers::ensure_marker_id, m)?)?;
    m.add_function(wrap_pyfunction!(markers::mark_correlation_by_id, m)?)?;
    m.add_function(wrap_pyfunction!(markers::mark_correlation, m)?)?;
    m.add_function(wrap_pyfunction!(markers::mark_span_coverage, m)?)?;
    Ok(())
}
