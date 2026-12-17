use codetracer_python_recorder::tracer::{
    events_union, CallbackOutcome, CallbackResult, MonitoringEvents, NonLocalCallbackOutcome,
    NonLocalCallbackResult,
};
use codetracer_python_recorder::{
    install_tracer, uninstall_tracer, CodeObjectWrapper, EventSet, Tracer,
};
use pyo3::prelude::*;
use std::ffi::CString;
use std::sync::atomic::{AtomicUsize, Ordering};

static CALL_COUNT: AtomicUsize = AtomicUsize::new(0);

struct PrintTracer;

impl Tracer for PrintTracer {
    fn interest(&self, events: &MonitoringEvents) -> EventSet {
        events_union(&[events.CALL])
    }

    fn on_call(
        &mut self,
        _py: Python<'_>,
        _code: &CodeObjectWrapper,
        _offset: i32,
        _callable: &Bound<'_, PyAny>,
        _arg0: Option<&Bound<'_, PyAny>>,
    ) -> CallbackResult {
        CALL_COUNT.fetch_add(1, Ordering::SeqCst);
        Ok(CallbackOutcome::Continue)
    }
}

#[test]
fn tracer_prints_on_call() {
    Python::with_gil(|py| {
        CALL_COUNT.store(0, Ordering::SeqCst);
        uninstall_tracer(py).ok();
        install_tracer(py, Box::new(PrintTracer)).unwrap();
        let code = CString::new("def foo():\n    return 1\nfoo()").unwrap();
        py.run(code.as_c_str(), None, None).unwrap();
        uninstall_tracer(py).unwrap();
        let count = CALL_COUNT.load(Ordering::SeqCst);
        assert!(
            count >= 1,
            "expected at least one CALL event, got {}",
            count
        );
    });
}

static LINE_COUNT: AtomicUsize = AtomicUsize::new(0);
static INSTRUCTION_COUNT: AtomicUsize = AtomicUsize::new(0);
static JUMP_COUNT: AtomicUsize = AtomicUsize::new(0);
static BRANCH_COUNT: AtomicUsize = AtomicUsize::new(0);
static PY_START_COUNT: AtomicUsize = AtomicUsize::new(0);
static PY_RESUME_COUNT: AtomicUsize = AtomicUsize::new(0);
static PY_RETURN_COUNT: AtomicUsize = AtomicUsize::new(0);
static PY_YIELD_COUNT: AtomicUsize = AtomicUsize::new(0);
static PY_THROW_COUNT: AtomicUsize = AtomicUsize::new(0);
static PY_UNWIND_COUNT: AtomicUsize = AtomicUsize::new(0);
static RAISE_COUNT: AtomicUsize = AtomicUsize::new(0);
static RERAISE_COUNT: AtomicUsize = AtomicUsize::new(0);
static EXCEPTION_HANDLED_COUNT: AtomicUsize = AtomicUsize::new(0);
//static STOP_ITERATION_COUNT: AtomicUsize = AtomicUsize::new(0);
static C_RETURN_COUNT: AtomicUsize = AtomicUsize::new(0);
static C_RAISE_COUNT: AtomicUsize = AtomicUsize::new(0);

fn reset_all_counts() {
    LINE_COUNT.store(0, Ordering::SeqCst);
    INSTRUCTION_COUNT.store(0, Ordering::SeqCst);
    JUMP_COUNT.store(0, Ordering::SeqCst);
    BRANCH_COUNT.store(0, Ordering::SeqCst);
    PY_START_COUNT.store(0, Ordering::SeqCst);
    PY_RESUME_COUNT.store(0, Ordering::SeqCst);
    PY_RETURN_COUNT.store(0, Ordering::SeqCst);
    PY_YIELD_COUNT.store(0, Ordering::SeqCst);
    PY_THROW_COUNT.store(0, Ordering::SeqCst);
    PY_UNWIND_COUNT.store(0, Ordering::SeqCst);
    RAISE_COUNT.store(0, Ordering::SeqCst);
    RERAISE_COUNT.store(0, Ordering::SeqCst);
    EXCEPTION_HANDLED_COUNT.store(0, Ordering::SeqCst);
    // STOP_ITERATION_COUNT.store(0, Ordering::SeqCst); // Not currently triggered in tests.
    C_RETURN_COUNT.store(0, Ordering::SeqCst);
    C_RAISE_COUNT.store(0, Ordering::SeqCst);
}

struct CountingTracer;

impl Tracer for CountingTracer {
    fn interest(&self, events: &MonitoringEvents) -> EventSet {
        events_union(&[
            events.CALL,
            events.LINE,
            events.INSTRUCTION,
            events.JUMP,
            events.BRANCH,
            events.PY_START,
            events.PY_RESUME,
            events.PY_RETURN,
            events.PY_YIELD,
            events.PY_THROW,
            events.PY_UNWIND,
            //events.STOP_ITERATION,
            events.RAISE,
            events.RERAISE,
            events.EXCEPTION_HANDLED,
            events.C_RETURN,
            events.C_RAISE,
        ])
    }

    fn on_line(
        &mut self,
        _py: Python<'_>,
        _code: &CodeObjectWrapper,
        lineno: u32,
    ) -> CallbackResult {
        LINE_COUNT.fetch_add(1, Ordering::SeqCst);
        println!("LINE at {}", lineno);
        Ok(CallbackOutcome::Continue)
    }

    fn on_instruction(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
    ) -> CallbackResult {
        INSTRUCTION_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("INSTRUCTION at {}", line);
        }
        Ok(CallbackOutcome::Continue)
    }

    fn on_jump(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _dest: i32,
    ) -> CallbackResult {
        JUMP_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("JUMP at {}", line);
        }
        Ok(CallbackOutcome::Continue)
    }

    fn on_branch(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _dest: i32,
    ) -> CallbackResult {
        BRANCH_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("BRANCH at {}", line);
        }
        Ok(CallbackOutcome::Continue)
    }

    fn on_py_start(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
    ) -> CallbackResult {
        PY_START_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("PY_START at {}", line);
        }
        Ok(CallbackOutcome::Continue)
    }

    fn on_py_resume(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
    ) -> CallbackResult {
        PY_RESUME_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("PY_RESUME at {}", line);
        }
        Ok(CallbackOutcome::Continue)
    }

    fn on_py_return(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _retval: &Bound<'_, PyAny>,
    ) -> CallbackResult {
        PY_RETURN_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("PY_RETURN at {}", line);
        }
        Ok(CallbackOutcome::Continue)
    }

    fn on_py_yield(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _retval: &Bound<'_, PyAny>,
    ) -> CallbackResult {
        PY_YIELD_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("PY_YIELD at {}", line);
        }
        Ok(CallbackOutcome::Continue)
    }

    fn on_py_throw(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _exc: &Bound<'_, PyAny>,
    ) -> NonLocalCallbackResult {
        PY_THROW_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("PY_THROW at {}", line);
        }
        Ok(NonLocalCallbackOutcome::Continue)
    }

    fn on_py_unwind(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _exc: &Bound<'_, PyAny>,
    ) -> NonLocalCallbackResult {
        PY_UNWIND_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("PY_UNWIND at {}", line);
        }
        Ok(NonLocalCallbackOutcome::Continue)
    }

    fn on_raise(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _exc: &Bound<'_, PyAny>,
    ) -> NonLocalCallbackResult {
        RAISE_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("RAISE at {}", line);
        }
        Ok(NonLocalCallbackOutcome::Continue)
    }

    fn on_reraise(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _exc: &Bound<'_, PyAny>,
    ) -> NonLocalCallbackResult {
        RERAISE_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("RERAISE at {}", line);
        }
        Ok(NonLocalCallbackOutcome::Continue)
    }

    fn on_exception_handled(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _exc: &Bound<'_, PyAny>,
    ) -> NonLocalCallbackResult {
        EXCEPTION_HANDLED_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("EXCEPTION_HANDLED at {}", line);
        }
        Ok(NonLocalCallbackOutcome::Continue)
    }

    // fn on_stop_iteration(
    //     &mut self,
    //     _py: Python<'_>,
    //     code: &pyo3::Bound<'_, pyo3::types::PyAny>,
    //     offset: i32,
    //     _exception: &pyo3::Bound<'_, pyo3::types::PyAny>,
    // ) {
    //     STOP_ITERATION_COUNT.fetch_add(1, Ordering::SeqCst);
    //     if let Some(line) = offset_to_line(code, offset) {
    //         println!("STOP_ITERATION at {}", line);
    //     }
    // }

    fn on_c_return(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _call: &Bound<'_, PyAny>,
        _arg0: Option<&Bound<'_, PyAny>>,
    ) -> NonLocalCallbackResult {
        C_RETURN_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("C_RETURN at {}", line);
        }
        Ok(NonLocalCallbackOutcome::Continue)
    }

    fn on_c_raise(
        &mut self,
        py: Python<'_>,
        code: &CodeObjectWrapper,
        offset: i32,
        _call: &Bound<'_, PyAny>,
        _arg0: Option<&Bound<'_, PyAny>>,
    ) -> NonLocalCallbackResult {
        C_RAISE_COUNT.fetch_add(1, Ordering::SeqCst);
        if let Ok(Some(line)) = code.line_for_offset(py, offset as u32) {
            println!("C_RAISE at {}", line);
        }
        Ok(NonLocalCallbackOutcome::Continue)
    }
}

#[test]
fn tracer_handles_all_events() {
    Python::with_gil(|py| {
        reset_all_counts();
        if let Err(e) = install_tracer(py, Box::new(CountingTracer)) {
            e.print(py);
            panic!("Install Tracer failed");
        }
        let code = CString::new(
            r#"
def test_all():
    x = 0
    if x == 0:
        x += 1
    for i in range(1):
        x += i
    def foo():
        return 1
    foo()
    try:
        raise ValueError("err")
    except ValueError:
        pass
    def gen():
        try:
            yield 1
            yield 2
        except ValueError:
            pass
    g = gen()
    next(g)
    next(g)
    try:
        g.throw(ValueError())
    except StopIteration:
        pass
    for _ in []:
        pass
    def gen2():
        yield 1
        return 2
    for _ in gen2():
        pass
    len("abc")
    try:
        int("a")
    except ValueError:
        pass
    def f_unwind():
        raise KeyError
    try:
        f_unwind()
    except KeyError:
        pass
    try:
        try:
            raise OSError()
        except OSError:
            raise
    except OSError:
        pass
test_all()
def only_stop_iter():
    if False:
        yield
for _ in only_stop_iter():
    pass
"#,
        )
        .expect("CString::new failed");
        if let Err(e) = py.run(code.as_c_str(), None, None) {
            e.print(py);
            uninstall_tracer(py).ok();
            panic!("Python raised an exception");
        }
        uninstall_tracer(py).unwrap();
        assert!(
            LINE_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one LINE event, got {}",
            LINE_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            INSTRUCTION_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one INSTRUCTION event, got {}",
            INSTRUCTION_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            JUMP_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one JUMP event, got {}",
            JUMP_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            BRANCH_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one BRANCH event, got {}",
            BRANCH_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            PY_START_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one PY_START event, got {}",
            PY_START_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            PY_RESUME_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one PY_RESUME event, got {}",
            PY_RESUME_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            PY_RETURN_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one PY_RETURN event, got {}",
            PY_RETURN_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            PY_YIELD_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one PY_YIELD event, got {}",
            PY_YIELD_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            PY_THROW_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one PY_THROW event, got {}",
            PY_THROW_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            PY_UNWIND_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one PY_UNWIND event, got {}",
            PY_UNWIND_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            RAISE_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one RAISE event, got {}",
            RAISE_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            RERAISE_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one RERAISE event, got {}",
            RERAISE_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            EXCEPTION_HANDLED_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one EXCEPTION_HANDLED event, got {}",
            EXCEPTION_HANDLED_COUNT.load(Ordering::SeqCst)
        );
        // assert!(STOP_ITERATION_COUNT.load(Ordering::SeqCst) >= 1, "expected at least one STOP_ITERATION event, got {}", STOP_ITERATION_COUNT.load(Ordering::SeqCst)); //Issue
        assert!(
            C_RETURN_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one C_RETURN event, got {}",
            C_RETURN_COUNT.load(Ordering::SeqCst)
        );
        assert!(
            C_RAISE_COUNT.load(Ordering::SeqCst) >= 1,
            "expected at least one C_RAISE event, got {}",
            C_RAISE_COUNT.load(Ordering::SeqCst)
        );
    });
}

#[test]
fn tracer_counts_resume_throw_and_unwind_events() {
    Python::with_gil(|py| {
        reset_all_counts();
        if let Err(e) = install_tracer(py, Box::new(CountingTracer)) {
            e.print(py);
            panic!("Install Tracer failed");
        }
        let code = CString::new(
            r#"
def ticker():
    try:
        yield "tick"
        yield "tock"
    except RuntimeError:
        return "handled"

g = ticker()
next(g)
next(g)
try:
    g.throw(RuntimeError("boom"))
except StopIteration:
    pass

def explode():
    raise ValueError("kaboom")

try:
    explode()
except ValueError:
    pass
"#,
        )
        .expect("CString::new failed");
        if let Err(e) = py.run(code.as_c_str(), None, None) {
            e.print(py);
            uninstall_tracer(py).ok();
            panic!("Python raised an exception");
        }
        uninstall_tracer(py).unwrap();
        assert_eq!(
            PY_RESUME_COUNT.load(Ordering::SeqCst),
            1,
            "expected exactly one PY_RESUME event from next(g)"
        );
        assert_eq!(
            PY_THROW_COUNT.load(Ordering::SeqCst),
            1,
            "expected exactly one PY_THROW event from g.throw(...)"
        );
        assert_eq!(
            PY_YIELD_COUNT.load(Ordering::SeqCst),
            2,
            "expected two PY_YIELD events from the generator body"
        );
        assert_eq!(
            PY_UNWIND_COUNT.load(Ordering::SeqCst),
            1,
            "expected one PY_UNWIND event from explode()"
        );
    });
}
