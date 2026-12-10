//! Copies of the recorded source files, bundled next to the trace.
//!
//! A trace is meant to be replayable on a machine that does not have the
//! recorded program checked out at the same place, so the recorder copies
//! every source file the trace refers to into the trace directory. The
//! layout is the one CodeTracer reads back (and the one the other
//! CodeTracer recorders write): `<trace dir>/files/<absolute path>` with the
//! root (and, on Windows, the drive prefix) stripped, e.g.
//! `/home/me/app/main.py` lands at `<trace dir>/files/home/me/app/main.py`.
//! See the `files/` entry of the trace format's directory layout:
//! <https://github.com/metacraft-labs/codetracer-trace-format/blob/main/docs/trace_json_spec.md>.
//!
//! Copying is best effort: a source that cannot be copied (deleted while
//! the program ran, unreadable, ...) costs the trace its offline copy of that
//! one file, never the trace itself, so failures are reported to the caller
//! and logged rather than propagated as recorder errors.

use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};

/// Name of the directory, inside the trace directory, holding the copies.
pub(crate) const SOURCE_COPY_DIR: &str = "files";

/// Outcome of [`bundle_sources`]: which sources were copied and which were
/// skipped, with the reason, so callers can log and tests can assert.
#[derive(Debug, Default)]
pub(crate) struct SourceBundleReport {
    pub copied: Vec<PathBuf>,
    pub skipped: Vec<(PathBuf, String)>,
}

/// The path, relative to the copy directory, at which `source` is stored.
///
/// Only absolute paths made of plain components are accepted: a relative
/// path has no stable location to mirror, and a `..` component could
/// escape the copy directory (`<trace>/files/../../etc/...`). The root and
/// any Windows drive prefix are dropped, matching CodeTracer's lookup.
pub(crate) fn bundled_relative_path(source: &Path) -> Option<PathBuf> {
    if !source.is_absolute() {
        return None;
    }
    let mut relative = PathBuf::new();
    for component in source.components() {
        match component {
            Component::Prefix(_) | Component::RootDir | Component::CurDir => {}
            Component::Normal(part) => relative.push(part),
            Component::ParentDir => return None,
        }
    }
    if relative.as_os_str().is_empty() {
        None
    } else {
        Some(relative)
    }
}

/// Copy each of `sources` into `<trace_dir>/files/`, preserving its absolute
/// path below that directory.
///
/// Paths that are not regular files (synthetic code names such as
/// `<string>`, directories, files that no longer exist) and paths that
/// [`bundled_relative_path`] refuses are skipped. A file already present at
/// the destination is overwritten, so a re-recording into the same
/// directory never keeps a stale copy.
pub(crate) fn bundle_sources<'a, I>(trace_dir: &Path, sources: I) -> SourceBundleReport
where
    I: IntoIterator<Item = &'a Path>,
{
    let copy_root = trace_dir.join(SOURCE_COPY_DIR);
    let mut report = SourceBundleReport::default();
    for source in sources {
        let Some(relative) = bundled_relative_path(source) else {
            report.skipped.push((
                source.to_path_buf(),
                "not a plain absolute path".to_string(),
            ));
            continue;
        };
        if !source.is_file() {
            report
                .skipped
                .push((source.to_path_buf(), "not a regular file".to_string()));
            continue;
        }
        let destination = copy_root.join(relative);
        match copy_one(source, &destination) {
            Ok(()) => report.copied.push(source.to_path_buf()),
            Err(err) => report.skipped.push((source.to_path_buf(), err.to_string())),
        }
    }
    report
}

fn copy_one(source: &Path, destination: &Path) -> io::Result<()> {
    if let Some(parent) = destination.parent() {
        fs::create_dir_all(parent)?;
    }
    fs::copy(source, destination).map(|_| ())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn absolute_paths_map_below_the_copy_root() {
        assert_eq!(
            bundled_relative_path(Path::new("/home/me/app/main.py")),
            Some(PathBuf::from("home/me/app/main.py"))
        );
    }

    #[test]
    fn relative_synthetic_and_escaping_paths_are_refused() {
        assert_eq!(bundled_relative_path(Path::new("main.py")), None);
        assert_eq!(bundled_relative_path(Path::new("<string>")), None);
        assert_eq!(bundled_relative_path(Path::new("/")), None);
        assert_eq!(bundled_relative_path(Path::new("/a/../etc/passwd")), None);
    }

    #[test]
    fn sources_are_copied_and_non_files_skipped() {
        let src = tempdir().expect("src dir");
        let trace = tempdir().expect("trace dir");
        let script = src.path().join("main.py");
        fs::write(&script, "print('hi')\n").expect("write script");
        let missing = src.path().join("gone.py");

        let report = bundle_sources(
            trace.path(),
            [
                script.as_path(),
                missing.as_path(),
                src.path(),
                Path::new("<string>"),
            ],
        );

        assert_eq!(report.copied, vec![script.clone()]);
        assert_eq!(report.skipped.len(), 3, "{:?}", report.skipped);
        let copy = trace
            .path()
            .join(SOURCE_COPY_DIR)
            .join(bundled_relative_path(&script).expect("absolute"));
        assert_eq!(fs::read_to_string(copy).expect("copy"), "print('hi')\n");
    }

    #[test]
    fn an_existing_copy_is_overwritten() {
        let src = tempdir().expect("src dir");
        let trace = tempdir().expect("trace dir");
        let script = src.path().join("main.py");
        fs::write(&script, "old\n").expect("write");
        bundle_sources(trace.path(), [script.as_path()]);
        fs::write(&script, "new\n").expect("rewrite");
        bundle_sources(trace.path(), [script.as_path()]);
        let copy = trace
            .path()
            .join(SOURCE_COPY_DIR)
            .join(bundled_relative_path(&script).expect("absolute"));
        assert_eq!(fs::read_to_string(copy).expect("copy"), "new\n");
    }
}
