mod batcher;
mod enricher;
mod types;

pub use batcher::IoChunkBatcher;
pub use enricher::EventEnricher;
pub use types::{IoChunk, IoChunkConsumer, IoChunkFlags};

use crate::runtime::io_capture::events::{IoStream, ProxyEvent, ProxySink};
use crate::runtime::line_snapshots::LineSnapshotStore;
use pyo3::Python;
use std::sync::Arc;
use std::thread::ThreadId;

/// Batching sink that groups proxy events into line-aware IO chunks.
pub struct IoEventSink {
    enricher: EventEnricher,
    batcher: IoChunkBatcher,
}

impl IoEventSink {
    pub fn new(consumer: Arc<dyn IoChunkConsumer>, snapshots: Arc<LineSnapshotStore>) -> Self {
        let enricher = EventEnricher::new(Arc::clone(&snapshots));
        let batcher = IoChunkBatcher::new(consumer);
        Self { enricher, batcher }
    }

    #[cfg(test)]
    pub(crate) fn with_time_source(
        consumer: Arc<dyn IoChunkConsumer>,
        snapshots: Arc<LineSnapshotStore>,
        time_source: Arc<dyn Fn() -> std::time::Instant + Send + Sync>,
    ) -> Self {
        let enricher = EventEnricher::new(Arc::clone(&snapshots));
        let batcher = IoChunkBatcher::with_time_source(consumer, time_source);
        Self { enricher, batcher }
    }

    fn handle_enriched_event(&self, event: ProxyEvent) {
        match event.stream {
            IoStream::Stdout | IoStream::Stderr => self.batcher.handle_output(event),
            IoStream::Stdin => self.batcher.handle_input(event),
        }
    }

    pub fn flush_before_step(&self, thread_id: ThreadId) {
        self.batcher.flush_before_step(thread_id);
    }

    pub fn flush_all(&self) {
        self.batcher.flush_all();
    }
}

impl ProxySink for IoEventSink {
    fn record(&self, py: Python<'_>, event: ProxyEvent) {
        if let Some(enriched) = self.enricher.enrich(py, event) {
            self.handle_enriched_event(enriched);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::runtime::line_snapshots::LineSnapshotStore;
    use codetracer_trace_types::{Line, PathId};
    use std::sync::{Arc, Mutex};
    use std::thread;
    use std::time::{Duration, Instant};

    use crate::runtime::io_capture::events::IoOperation;

    #[derive(Default)]
    struct ChunkRecorder {
        chunks: Mutex<Vec<IoChunk>>,
    }

    impl ChunkRecorder {
        fn chunks(&self) -> Vec<IoChunk> {
            self.chunks.lock().expect("lock poisoned").clone()
        }
    }

    impl IoChunkConsumer for ChunkRecorder {
        fn consume(&self, chunk: IoChunk) {
            self.chunks.lock().expect("lock poisoned").push(chunk);
        }
    }

    fn make_write_event(
        thread_id: ThreadId,
        stream: IoStream,
        payload: &[u8],
        timestamp: Instant,
        path_id: PathId,
        line: Line,
    ) -> ProxyEvent {
        ProxyEvent {
            stream,
            operation: IoOperation::Write,
            payload: payload.to_vec(),
            thread_id,
            timestamp,
            frame_id: Some(crate::runtime::line_snapshots::FrameId::from_raw(42)),
            path_id: Some(path_id),
            line: Some(line),
            path: Some(format!("/tmp/test{}_{}.py", path_id.0, line.0)),
        }
    }

    #[test]
    fn sink_batches_until_newline_flushes() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let snapshots = Arc::new(LineSnapshotStore::new());
            let sink = IoEventSink::new(collector.clone(), snapshots);
            let thread_id = thread::current().id();
            let base = Instant::now();

            sink.record(
                py,
                make_write_event(
                    thread_id,
                    IoStream::Stdout,
                    b"hello",
                    base,
                    PathId(1),
                    Line(10),
                ),
            );
            assert!(collector.chunks().is_empty());

            sink.record(
                py,
                make_write_event(
                    thread_id,
                    IoStream::Stdout,
                    b" world\ntrailing",
                    base + std::time::Duration::from_millis(1),
                    PathId(1),
                    Line(10),
                ),
            );

            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1);
            assert_eq!(chunks[0].payload, b"hello world\n");
            assert!(chunks[0].flags.contains(IoChunkFlags::NEWLINE_TERMINATED));
            assert_eq!(
                chunks[0].frame_id,
                Some(crate::runtime::line_snapshots::FrameId::from_raw(42))
            );
            assert_eq!(chunks[0].path_id, Some(PathId(1)));
            assert_eq!(chunks[0].line, Some(Line(10)));
            assert_eq!(chunks[0].path.as_deref(), Some("/tmp/test1_10.py"));

            sink.flush_before_step(thread_id);
            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 2);
            assert_eq!(chunks[1].payload, b"trailing");
            assert!(chunks[1].flags.contains(IoChunkFlags::STEP_BOUNDARY));
            assert_eq!(chunks[1].path_id, Some(PathId(1)));
            assert_eq!(chunks[1].line, Some(Line(10)));
            assert_eq!(chunks[1].path.as_deref(), Some("/tmp/test1_10.py"));
        });
    }

    #[test]
    fn sink_flushes_on_time_gap() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let snapshots = Arc::new(LineSnapshotStore::new());
            let sink = IoEventSink::new(collector.clone(), snapshots);
            let thread_id = thread::current().id();
            let base = Instant::now();

            sink.record(
                py,
                make_write_event(thread_id, IoStream::Stdout, b"a", base, PathId(2), Line(20)),
            );
            sink.record(
                py,
                make_write_event(
                    thread_id,
                    IoStream::Stdout,
                    b"b",
                    base + std::time::Duration::from_millis(10),
                    PathId(2),
                    Line(20),
                ),
            );

            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1);
            assert_eq!(chunks[0].payload, b"a");
            assert!(chunks[0].flags.contains(IoChunkFlags::TIME_SPLIT));
            assert_eq!(chunks[0].path_id, Some(PathId(2)));
            assert_eq!(chunks[0].line, Some(Line(20)));
            assert_eq!(chunks[0].path.as_deref(), Some("/tmp/test2_20.py"));

            sink.flush_before_step(thread_id);
            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 2);
            assert_eq!(chunks[1].payload, b"b");
            assert_eq!(chunks[1].path_id, Some(PathId(2)));
            assert_eq!(chunks[1].line, Some(Line(20)));
            assert_eq!(chunks[1].path.as_deref(), Some("/tmp/test2_20.py"));
        });
    }

    #[test]
    fn sink_flushes_on_explicit_flush() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let snapshots = Arc::new(LineSnapshotStore::new());
            let sink = IoEventSink::new(collector.clone(), snapshots);
            let thread_id = thread::current().id();
            let base = Instant::now();

            sink.record(
                py,
                ProxyEvent {
                    stream: IoStream::Stderr,
                    operation: IoOperation::Write,
                    payload: b"log".to_vec(),
                    thread_id,
                    timestamp: base,
                    frame_id: Some(crate::runtime::line_snapshots::FrameId::from_raw(99)),
                    path_id: Some(PathId(3)),
                    line: Some(Line(30)),
                    path: Some("/tmp/test3_30.py".to_string()),
                },
            );
            sink.record(
                py,
                ProxyEvent {
                    stream: IoStream::Stderr,
                    operation: IoOperation::Flush,
                    payload: Vec::new(),
                    thread_id,
                    timestamp: base + std::time::Duration::from_millis(1),
                    frame_id: Some(crate::runtime::line_snapshots::FrameId::from_raw(99)),
                    path_id: Some(PathId(3)),
                    line: Some(Line(30)),
                    path: Some("/tmp/test3_30.py".to_string()),
                },
            );

            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1);
            assert_eq!(chunks[0].payload, b"log");
            assert!(chunks[0].flags.contains(IoChunkFlags::EXPLICIT_FLUSH));
        });
    }

    #[test]
    fn flush_before_step_uses_custom_time_source() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let snapshots = Arc::new(LineSnapshotStore::new());
            let fixed = Instant::now() + Duration::from_secs(5);
            let time_source = Arc::new(move || fixed);
            let sink = IoEventSink::with_time_source(collector.clone(), snapshots, time_source);
            let thread_id = thread::current().id();
            let base = Instant::now();

            sink.record(
                py,
                make_write_event(
                    thread_id,
                    IoStream::Stdout,
                    b"pending",
                    base,
                    PathId(7),
                    Line(70),
                ),
            );

            sink.flush_before_step(thread_id);

            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1);
            assert_eq!(chunks[0].timestamp, fixed);
        });
    }

    /// Build an event with explicit operation and optional metadata.
    fn make_event(
        thread_id: ThreadId,
        stream: IoStream,
        operation: IoOperation,
        payload: &[u8],
        timestamp: Instant,
        frame_id: Option<u64>,
        location: Option<(PathId, Line)>,
    ) -> ProxyEvent {
        ProxyEvent {
            stream,
            operation,
            payload: payload.to_vec(),
            thread_id,
            timestamp,
            frame_id: frame_id.map(crate::runtime::line_snapshots::FrameId::from_raw),
            path_id: location.map(|(path_id, _)| path_id),
            line: location.map(|(_, line)| line),
            path: location.map(|(path_id, line)| format!("/tmp/test{}_{}.py", path_id.0, line.0)),
        }
    }

    fn other_thread_id() -> ThreadId {
        thread::spawn(|| thread::current().id())
            .join()
            .expect("join helper thread")
    }

    fn new_sink(collector: &Arc<ChunkRecorder>) -> IoEventSink {
        IoEventSink::new(collector.clone(), Arc::new(LineSnapshotStore::new()))
    }

    #[test]
    fn flush_all_drains_both_streams_of_every_thread() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let sink = new_sink(&collector);
            let main = thread::current().id();
            let other = other_thread_id();
            let base = Instant::now();

            sink.record(
                py,
                make_write_event(main, IoStream::Stdout, b"out", base, PathId(1), Line(1)),
            );
            sink.record(
                py,
                make_write_event(main, IoStream::Stderr, b"err", base, PathId(1), Line(1)),
            );
            sink.record(
                py,
                make_write_event(other, IoStream::Stdout, b"bg", base, PathId(2), Line(2)),
            );
            assert!(collector.chunks().is_empty(), "partial lines stay buffered");

            sink.flush_all();

            let mut seen: Vec<(ThreadId, IoStream, Vec<u8>)> = collector
                .chunks()
                .into_iter()
                .map(|chunk| {
                    assert!(chunk.flags.contains(IoChunkFlags::STEP_BOUNDARY));
                    (chunk.thread_id, chunk.stream, chunk.payload)
                })
                .collect();
            seen.sort_by_key(|(_, _, payload)| payload.clone());
            assert_eq!(
                seen,
                vec![
                    (other, IoStream::Stdout, b"bg".to_vec()),
                    (main, IoStream::Stderr, b"err".to_vec()),
                    (main, IoStream::Stdout, b"out".to_vec()),
                ]
            );

            // Nothing is left to emit afterwards.
            sink.flush_all();
            assert_eq!(collector.chunks().len(), 3);
        });
    }

    #[test]
    fn flush_before_step_drains_stderr_and_only_the_stepping_thread() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let sink = new_sink(&collector);
            let main = thread::current().id();
            let other = other_thread_id();
            let base = Instant::now();

            sink.record(
                py,
                make_write_event(main, IoStream::Stderr, b"warn", base, PathId(3), Line(3)),
            );
            sink.record(
                py,
                make_write_event(other, IoStream::Stdout, b"bg", base, PathId(4), Line(4)),
            );

            sink.flush_before_step(main);

            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1);
            assert_eq!(chunks[0].thread_id, main);
            assert_eq!(chunks[0].stream, IoStream::Stderr);
            assert_eq!(chunks[0].payload, b"warn");
            assert!(chunks[0].flags.contains(IoChunkFlags::STEP_BOUNDARY));
        });
    }

    #[test]
    fn stdin_reads_are_emitted_immediately_as_input_chunks() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let sink = new_sink(&collector);
            let thread_id = thread::current().id();
            let base = Instant::now();

            sink.record(
                py,
                make_event(
                    thread_id,
                    IoStream::Stdin,
                    IoOperation::ReadLine,
                    b"answer\n",
                    base,
                    Some(5),
                    Some((PathId(5), Line(50))),
                ),
            );
            // A read that returned nothing (EOF) produces no chunk.
            sink.record(
                py,
                make_event(
                    thread_id,
                    IoStream::Stdin,
                    IoOperation::Read,
                    b"",
                    base,
                    Some(5),
                    Some((PathId(5), Line(50))),
                ),
            );

            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1, "stdin is not batched and EOF is dropped");
            let chunk = &chunks[0];
            assert_eq!(chunk.stream, IoStream::Stdin);
            assert_eq!(chunk.payload, b"answer\n");
            assert_eq!(chunk.flags, IoChunkFlags::INPUT_CHUNK);
            assert_eq!(chunk.timestamp, base);
            assert_eq!(chunk.path_id, Some(PathId(5)));
            assert_eq!(chunk.line, Some(Line(50)));
            assert_eq!(chunk.path.as_deref(), Some("/tmp/test5_50.py"));
        });
    }

    #[test]
    fn writelines_is_batched_like_write() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let sink = new_sink(&collector);
            let thread_id = thread::current().id();
            let base = Instant::now();

            sink.record(
                py,
                make_event(
                    thread_id,
                    IoStream::Stdout,
                    IoOperation::Writelines,
                    b"one\ntwo",
                    base,
                    Some(6),
                    Some((PathId(6), Line(60))),
                ),
            );

            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1);
            assert_eq!(chunks[0].payload, b"one\n");
            assert!(chunks[0].flags.contains(IoChunkFlags::NEWLINE_TERMINATED));
        });
    }

    #[test]
    fn time_split_happens_at_five_milliseconds_and_keeps_the_batch_timestamp() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let sink = new_sink(&collector);
            let thread_id = thread::current().id();
            let base = Instant::now();
            let write = |payload: &[u8], at: Duration| {
                make_write_event(
                    thread_id,
                    IoStream::Stdout,
                    payload,
                    base + at,
                    PathId(8),
                    Line(80),
                )
            };

            // 4 ms after the last write: still the same batch.
            sink.record(py, write(b"a", Duration::ZERO));
            sink.record(py, write(b"b", Duration::from_millis(4)));
            assert!(collector.chunks().is_empty());

            // Exactly 5 ms after the last write: the batch is split off and
            // stamped with the time of its own last write, not the new one.
            sink.record(py, write(b"c", Duration::from_millis(9)));
            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1);
            assert_eq!(chunks[0].payload, b"ab");
            assert!(chunks[0].flags.contains(IoChunkFlags::TIME_SPLIT));
            assert_eq!(chunks[0].timestamp, base + Duration::from_millis(4));
        });
    }

    #[test]
    fn empty_writes_neither_emit_nor_extend_the_batch_window() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let sink = new_sink(&collector);
            let thread_id = thread::current().id();
            let base = Instant::now();

            sink.record(
                py,
                make_write_event(thread_id, IoStream::Stdout, b"a", base, PathId(9), Line(90)),
            );
            // An empty write 4 ms later is not output and must not reset the
            // age of the pending batch.
            sink.record(
                py,
                make_write_event(
                    thread_id,
                    IoStream::Stdout,
                    b"",
                    base + Duration::from_millis(4),
                    PathId(9),
                    Line(91),
                ),
            );
            assert!(collector.chunks().is_empty());

            sink.record(
                py,
                make_write_event(
                    thread_id,
                    IoStream::Stdout,
                    b"b",
                    base + Duration::from_millis(6),
                    PathId(9),
                    Line(90),
                ),
            );
            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1, "6 ms after `a` the batch is stale");
            assert_eq!(chunks[0].payload, b"a");
            assert_eq!(chunks[0].line, Some(Line(90)));
        });
    }

    #[test]
    fn batch_keeps_location_known_from_an_earlier_write() {
        Python::with_gil(|py| {
            let collector: Arc<ChunkRecorder> = Arc::new(ChunkRecorder::default());
            let sink = new_sink(&collector);
            let thread_id = thread::current().id();
            let base = Instant::now();

            sink.record(
                py,
                make_write_event(
                    thread_id,
                    IoStream::Stdout,
                    b"x",
                    base,
                    PathId(10),
                    Line(100),
                ),
            );
            // A later write in the same batch without a frame id must not
            // erase the frame id the batch already carries.
            let mut tail = make_write_event(
                thread_id,
                IoStream::Stdout,
                b"y\n",
                base + Duration::from_millis(1),
                PathId(10),
                Line(100),
            );
            tail.frame_id = None;
            sink.record(py, tail);

            let chunks = collector.chunks();
            assert_eq!(chunks.len(), 1);
            assert_eq!(chunks[0].payload, b"xy\n");
            assert_eq!(
                chunks[0].frame_id,
                Some(crate::runtime::line_snapshots::FrameId::from_raw(42))
            );
        });
    }

    #[test]
    fn enrich_fills_only_the_missing_location_fields_from_the_line_snapshot() {
        Python::with_gil(|py| {
            let snapshots = Arc::new(LineSnapshotStore::new());
            let thread_id = thread::current().id();
            let snapshot_frame = crate::runtime::line_snapshots::FrameId::from_raw(7);
            snapshots.record(thread_id, PathId(70), Line(700), snapshot_frame);
            let enricher = EventEnricher::new(snapshots);
            let base = Instant::now();

            // Only the line is missing.
            let mut event =
                make_write_event(thread_id, IoStream::Stdout, b"a", base, PathId(1), Line(1));
            event.line = None;
            let enriched = enricher.enrich(py, event).expect("not muted");
            assert_eq!(enriched.line, Some(Line(700)));
            assert_eq!(enriched.path_id, Some(PathId(1)));
            assert_eq!(
                enriched.frame_id,
                Some(crate::runtime::line_snapshots::FrameId::from_raw(42))
            );

            // Only the path id is missing.
            let mut event =
                make_write_event(thread_id, IoStream::Stdout, b"a", base, PathId(1), Line(1));
            event.path_id = None;
            let enriched = enricher.enrich(py, event).expect("not muted");
            assert_eq!(enriched.path_id, Some(PathId(70)));
            assert_eq!(enriched.line, Some(Line(1)));

            // Only the frame id is missing.
            let mut event =
                make_write_event(thread_id, IoStream::Stdout, b"a", base, PathId(1), Line(1));
            event.frame_id = None;
            let enriched = enricher.enrich(py, event).expect("not muted");
            assert_eq!(enriched.frame_id, Some(snapshot_frame));
            assert_eq!(enriched.path_id, Some(PathId(1)));
            assert_eq!(enriched.line, Some(Line(1)));
        });
    }

    #[test]
    fn enrich_drops_events_while_capture_is_muted() {
        Python::with_gil(|py| {
            let enricher = EventEnricher::new(Arc::new(LineSnapshotStore::new()));
            let thread_id = thread::current().id();
            let event = make_write_event(
                thread_id,
                IoStream::Stdout,
                b"recorder log",
                Instant::now(),
                PathId(1),
                Line(1),
            );
            {
                let _mute = crate::runtime::io_capture::ScopedMuteIoCapture::new();
                assert!(enricher.enrich(py, event.clone()).is_none());
            }
            assert!(enricher.enrich(py, event).is_some());
        });
    }

    /// Call `enricher.enrich(event)` from inside a Python function defined in
    /// a file named `filename` at line 2, so the stack fallback has a real
    /// source frame to find.
    fn enrich_from_python_frame(
        py: Python<'_>,
        enricher: Arc<EventEnricher>,
        event: ProxyEvent,
        filename: &str,
    ) -> Option<ProxyEvent> {
        use pyo3::prelude::*;
        use pyo3::types::PyCFunction;
        use std::ffi::CString;

        let module = PyModule::from_code(
            py,
            c"def run(probe):\n    probe()\n",
            CString::new(filename).expect("filename").as_c_str(),
            c"ct_enrich_probe",
        )
        .expect("compile probe module");
        let result: Arc<Mutex<Option<ProxyEvent>>> = Arc::new(Mutex::new(None));
        let slot = Arc::clone(&result);
        let probe = PyCFunction::new_closure(py, None, None, move |args, _kwargs| {
            let enriched = enricher.enrich(args.py(), event.clone());
            *slot.lock().expect("lock poisoned") = enriched;
        })
        .expect("probe closure");
        module
            .getattr("run")
            .and_then(|run| run.call1((probe,)))
            .expect("run probe");
        let enriched = result.lock().expect("lock poisoned").take();
        enriched
    }

    #[test]
    fn enrich_takes_a_missing_line_from_the_calling_python_frame() {
        Python::with_gil(|py| {
            // No line snapshot for this thread: the stack is the only source.
            let enricher = Arc::new(EventEnricher::new(Arc::new(LineSnapshotStore::new())));
            let mut event = make_write_event(
                thread::current().id(),
                IoStream::Stdout,
                b"a",
                Instant::now(),
                PathId(1),
                Line(1),
            );
            event.line = None;
            let enriched =
                enrich_from_python_frame(py, enricher, event, "/tmp/ct_enrich_probe_line.py")
                    .expect("not muted");
            assert_eq!(enriched.line, Some(Line(2)));
            // Already-known fields are kept.
            assert_eq!(enriched.path.as_deref(), Some("/tmp/test1_1.py"));
            assert_eq!(enriched.path_id, Some(PathId(1)));
        });
    }

    #[test]
    fn enrich_takes_a_missing_path_from_the_calling_python_frame() {
        Python::with_gil(|py| {
            let enricher = Arc::new(EventEnricher::new(Arc::new(LineSnapshotStore::new())));
            let mut event = make_write_event(
                thread::current().id(),
                IoStream::Stdout,
                b"a",
                Instant::now(),
                PathId(1),
                Line(11),
            );
            event.path_id = None;
            event.path = None;
            let enriched =
                enrich_from_python_frame(py, enricher, event, "/tmp/ct_enrich_probe_path.py")
                    .expect("not muted");
            assert_eq!(
                enriched.path.as_deref(),
                Some("/tmp/ct_enrich_probe_path.py")
            );
            // The known line is not overwritten by the frame's line.
            assert_eq!(enriched.line, Some(Line(11)));
        });
    }
}
