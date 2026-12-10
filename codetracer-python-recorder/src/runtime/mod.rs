//! Runtime tracing facade wiring sys.monitoring callbacks into dedicated collaborators.
//!
//! The [`tracer`] module hosts lifecycle, IO, filtering, and event pipelines and re-exports
//! [`RuntimeTracer`] so callers can keep importing it from `crate::runtime`.

mod activation;
pub mod assignment_reconstructor;
pub mod autoformat;
mod frame_inspector;
pub mod io_capture;
mod line_snapshots;
mod logging;
mod output_paths;
mod source_bundle;
pub mod tracer;
mod uncaught_exception;
mod value_capture;
mod value_encoder;

pub use output_paths::TraceOutputPaths;
pub use tracer::RuntimeTracer;
