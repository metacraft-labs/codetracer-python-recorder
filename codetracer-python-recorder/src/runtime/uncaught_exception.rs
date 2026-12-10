//! The `Error` event recorded for an exception that ends the program.
//!
//! When the recorded program dies of an uncaught exception, the trace must
//! say so: CodeTracer reports a run as failed (instead of "ended normally")
//! when the trace's last event-log entry is an `EventLogKind::Error`, and
//! shows that entry's content as the reason. This module turns a Python
//! exception object into that entry:
//!
//! * the **content** reads like the end of a Python traceback, so it is
//!   useful on its own wherever CodeTracer shows it:
//!   `ZeroDivisionError: division by zero` followed by the raising location
//!   in the traceback's own `File "...", line N, in name` form;
//! * the **metadata** carries the same facts as JSON fields (`type`,
//!   `message`, `path`, `line`, `function`) for tools that want them
//!   structured.
//!
//! Python's rules for naming and printing an exception are mirrored from
//! `traceback.TracebackException.format_exception_only`
//! (<https://docs.python.org/3/library/traceback.html#traceback.TracebackException.format_exception_only>):
//! the type is `module.QualName` except for built-ins, and the line is
//! `Type: message`, or just `Type` when the message is empty.

use pyo3::exceptions::PySyntaxError;
use pyo3::prelude::*;
use serde::Serialize;

/// Where the exception was raised: the innermost frame of its traceback,
/// or, for a `SyntaxError`, the offending source line.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub(crate) struct RaiseLocation {
    pub path: String,
    pub line: i64,
    pub function: Option<String>,
}

/// An uncaught exception, reduced to what the trace records about it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub(crate) struct UncaughtException {
    #[serde(rename = "type")]
    pub type_name: String,
    pub message: String,
    #[serde(flatten)]
    pub location: Option<RaiseLocation>,
}

impl UncaughtException {
    /// Describe `exception`, which may be an exception instance or (for
    /// callers holding only `sys.exc_info()[0]`) anything else; every
    /// attribute lookup is fallible and degrades to a placeholder rather than
    /// raising, because this runs while the program is already failing.
    pub(crate) fn from_exception(exception: &Bound<'_, PyAny>) -> Self {
        Self {
            type_name: exception_type_name(exception),
            message: exception_message(exception),
            location: raise_location(exception),
        }
    }

    /// The `Type: message` line Python prints last in a traceback.
    pub(crate) fn summary(&self) -> String {
        if self.message.is_empty() {
            self.type_name.clone()
        } else {
            format!("{}: {}", self.type_name, self.message)
        }
    }

    /// The `Error` event's content: the summary line, then the raising
    /// location when it is known.
    pub(crate) fn content(&self) -> String {
        let summary = self.summary();
        match &self.location {
            Some(location) => {
                let mut frame = format!("  File \"{}\", line {}", location.path, location.line);
                if let Some(function) = &location.function {
                    frame.push_str(", in ");
                    frame.push_str(function);
                }
                format!("{summary}\n{frame}")
            }
            None => summary,
        }
    }

    /// The `Error` event's metadata: this report as a JSON object.
    pub(crate) fn metadata_json(&self) -> String {
        serde_json::to_string(self).unwrap_or_else(|_| "{}".to_string())
    }
}

fn exception_type_name(exception: &Bound<'_, PyAny>) -> String {
    let ty = exception.get_type();
    let qualname = ty
        .getattr("__qualname__")
        .and_then(|name| name.extract::<String>())
        .unwrap_or_else(|_| "<unknown>".to_string());
    let module = ty
        .getattr("__module__")
        .and_then(|module| module.extract::<String>())
        .ok();
    match module.as_deref() {
        None | Some("builtins") | Some("__main__") => qualname,
        Some(module) => format!("{module}.{qualname}"),
    }
}

fn exception_message(exception: &Bound<'_, PyAny>) -> String {
    match exception.str() {
        Ok(text) => text.to_string_lossy().into_owned(),
        // `traceback` prints the same placeholder for an exception whose
        // `__str__` itself raises.
        Err(_) => "<exception str() failed>".to_string(),
    }
}

fn raise_location(exception: &Bound<'_, PyAny>) -> Option<RaiseLocation> {
    if exception.is_instance_of::<PySyntaxError>() {
        if let Some(location) = syntax_error_location(exception) {
            return Some(location);
        }
    }
    innermost_traceback_location(exception)
}

/// A `SyntaxError` is raised by the compiler, so its traceback ends inside
/// the code that called `compile`; the offending source line is in its
/// `filename` / `lineno` attributes instead.
fn syntax_error_location(exception: &Bound<'_, PyAny>) -> Option<RaiseLocation> {
    let path = exception
        .getattr("filename")
        .ok()?
        .extract::<String>()
        .ok()?;
    let line = exception.getattr("lineno").ok()?.extract::<i64>().ok()?;
    Some(RaiseLocation {
        path,
        line,
        function: None,
    })
}

fn innermost_traceback_location(exception: &Bound<'_, PyAny>) -> Option<RaiseLocation> {
    let mut tb = exception.getattr("__traceback__").ok()?;
    if tb.is_none() {
        return None;
    }
    loop {
        let next = tb.getattr("tb_next").ok()?;
        if next.is_none() {
            break;
        }
        tb = next;
    }
    let line = tb.getattr("tb_lineno").ok()?.extract::<i64>().ok()?;
    let code = tb.getattr("tb_frame").ok()?.getattr("f_code").ok()?;
    let path = code.getattr("co_filename").ok()?.extract::<String>().ok()?;
    let function = code
        .getattr("co_name")
        .ok()
        .and_then(|name| name.extract::<String>().ok());
    Some(RaiseLocation {
        path,
        line,
        function,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use pyo3::types::PyDict;
    use std::ffi::CString;

    /// Run `body` (which must leave the caught exception in `exc`) and
    /// describe that exception.
    fn describe(body: &str) -> UncaughtException {
        Python::with_gil(|py| {
            let globals = PyDict::new(py);
            let code = CString::new(body).expect("no NUL in test source");
            py.run(code.as_c_str(), Some(&globals), None)
                .expect("test source runs");
            let exc = globals
                .get_item("exc")
                .expect("dict lookup")
                .expect("test source binds exc");
            UncaughtException::from_exception(&exc)
        })
    }

    #[test]
    fn a_builtin_exception_reports_type_message_and_innermost_frame() {
        let report = describe(
            "def mean(xs):\n    return sum(xs) / len(xs)\n\ntry:\n    mean([])\nexcept Exception as e:\n    exc = e\n",
        );
        assert_eq!(report.type_name, "ZeroDivisionError");
        assert_eq!(report.message, "division by zero");
        let location = report.location.clone().expect("raised from a frame");
        assert_eq!(location.line, 2);
        assert_eq!(location.function.as_deref(), Some("mean"));
        assert_eq!(
            report.content(),
            format!(
                "ZeroDivisionError: division by zero\n  File \"{}\", line 2, in mean",
                location.path
            )
        );
        let metadata: serde_json::Value =
            serde_json::from_str(&report.metadata_json()).expect("metadata is JSON");
        assert_eq!(metadata["type"], "ZeroDivisionError");
        assert_eq!(metadata["message"], "division by zero");
        assert_eq!(metadata["line"], 2);
        assert_eq!(metadata["function"], "mean");
    }

    #[test]
    fn a_non_builtin_type_is_module_qualified_and_empty_messages_drop_the_colon() {
        let report = describe(
            "import json\ntry:\n    raise json.JSONDecodeError('bad', '', 0)\nexcept Exception as e:\n    exc = e\n",
        );
        assert_eq!(report.type_name, "json.decoder.JSONDecodeError");

        let report = describe(
            "try:\n    raise KeyboardInterrupt\nexcept BaseException as e:\n    exc = e\n",
        );
        assert_eq!(report.summary(), "KeyboardInterrupt");
    }

    #[test]
    fn a_syntax_error_reports_the_offending_source_line() {
        let report = describe(
            "try:\n    compile('x = (', '/src/broken.py', 'exec')\nexcept SyntaxError as e:\n    exc = e\n",
        );
        assert_eq!(report.type_name, "SyntaxError");
        let location = report.location.expect("syntax errors carry a location");
        assert_eq!(location.path, "/src/broken.py");
        assert_eq!(location.line, 1);
        assert_eq!(location.function, None);
    }

    #[test]
    fn an_exception_without_a_traceback_has_no_location() {
        let report = describe("exc = ValueError('never raised')\n");
        assert_eq!(report.location, None);
        assert_eq!(report.content(), "ValueError: never raised");
    }
}
