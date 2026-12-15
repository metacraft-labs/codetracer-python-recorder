//! Minimal helpers for deriving Python module identifiers from filesystem metadata.

use std::borrow::Cow;
use std::env;
use std::path::{Component, Path};

use pyo3::prelude::*;
use pyo3::types::PyList;

/// Convert a normalised relative path (e.g., `pkg/foo.py`) into a dotted module name.
pub fn module_from_relative(relative: &str) -> Option<String> {
    let mut parts: Vec<&str> = relative
        .split('/')
        .filter(|segment| !segment.is_empty())
        .collect();
    if parts.is_empty() {
        return None;
    }
    let last = parts.pop().expect("non-empty");
    if let Some(stem) = last.strip_suffix(".py") {
        if stem != "__init__" {
            parts.push(stem);
        }
    } else {
        parts.push(last);
    }
    if parts.is_empty() {
        return None;
    }
    Some(parts.join("."))
}

fn strip_posix_prefix<'a>(path: &'a str, base: &str) -> Option<&'a str> {
    if base.is_empty() {
        return None;
    }
    let base = if base == "/" {
        String::from("")
    } else {
        base.to_string()
    };
    if path == base {
        return None;
    }
    if path.starts_with(&base) {
        let mut remainder = &path[base.len()..];
        if remainder.starts_with('/') {
            remainder = &remainder[1..];
        } else if !base.is_empty() && !base.ends_with('/') {
            // `base` stops inside one of `path`'s components, as `/srv/app`
            // does in `/srv/application/run.py`, so `path` is not under it.
            // (The root, emptied above, and a `base` written with a trailing
            // `/` already end at a separator.)
            return None;
        }
        if remainder.is_empty() {
            None
        } else {
            Some(remainder)
        }
    } else {
        None
    }
}

/// Attempt to infer a module name by traversing `__init__.py` packages containing `path`.
pub fn module_name_from_packages(path: &Path) -> Option<String> {
    let mut segments: Vec<String> = Vec::new();
    let mut current = path.parent();
    while let Some(dir) = current {
        if dir.join("__init__.py").exists() {
            if let Some(component) = dir.file_name().and_then(|s| s.to_str()) {
                if is_module_segment(component) {
                    segments.push(component.to_string());
                    current = dir.parent();
                    continue;
                }
            }
        }
        break;
    }
    segments.reverse();

    // The file's own name ends the module name. When it cannot be one
    // segment of one, the file has no name here: falling back to the
    // packages alone would give it its package's name, and filter rules
    // written for that package would then apply to it. A scope with no
    // name fails closed in the filter crate (SEC-749).
    match path.file_stem().and_then(|s| s.to_str()) {
        Some("__init__") => {}
        Some(stem) if is_module_segment(stem) => segments.push(stem.to_string()),
        _ => return None,
    }

    if segments.is_empty() {
        None
    } else {
        Some(segments.join("."))
    }
}

// Whether a name is a dotted module name. SEC-749: this is the shared
// filter crate's rule, re-exported, so the recorder and the filter engine
// name a file the same way on every path. A segment may start with a digit:
// CPython imports such modules (`importlib.import_module` takes any
// `sys.modules` key; https://docs.python.org/3/library/importlib.html#importlib.import_module),
// and Django migrations (`app/migrations/0001_initial.py`) and Alembic
// revisions are named that way.
pub use codetracer_trace_filter::engine::is_valid_module_name;

/// Whether a file or directory name can be one segment of a module name: a
/// valid name with no `.` in it. Python imports `pkg/public.api.py` as no
/// module, so its stem must not become the two segments `public.api`.
fn is_module_segment(name: &str) -> bool {
    !name.contains('.') && is_valid_module_name(name)
}

/// Normalise a filesystem path to a POSIX-style string used by trace filters.
pub fn normalise_to_posix(path: &Path) -> Option<String> {
    if path.as_os_str().is_empty() {
        return None;
    }
    let mut parts = Vec::new();
    for component in path.components() {
        match component {
            Component::Normal(part) => parts.push(part.to_string_lossy()),
            Component::Prefix(prefix) => parts.push(prefix.as_os_str().to_string_lossy()),
            Component::RootDir => parts.push(Cow::Borrowed("")),
            Component::CurDir => continue,
            Component::ParentDir => {
                parts.push(Cow::Borrowed(".."));
            }
        }
    }
    if parts.is_empty() {
        None
    } else {
        Some(parts.join("/"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use pyo3::types::{PyBytes, PyString};
    use pyo3::Python;
    use std::fs;
    use tempfile::tempdir;

    #[test]
    fn module_from_relative_strips_init() {
        assert_eq!(
            module_from_relative("pkg/module/__init__.py").as_deref(),
            Some("pkg.module")
        );
        assert_eq!(
            module_from_relative("pkg/module/sub.py").as_deref(),
            Some("pkg.module.sub")
        );
    }

    #[test]
    fn module_name_from_packages_detects_package_hierarchy() {
        let tmp = tempdir().expect("tempdir");
        let pkg_dir = tmp.path().join("pkg").join("sub");
        fs::create_dir_all(&pkg_dir).expect("create dirs");
        fs::write(pkg_dir.join("__init__.py"), "# pkg\n").expect("write __init__");
        fs::write(tmp.path().join("pkg").join("__init__.py"), "# pkg\n").expect("write init");

        let module_path = pkg_dir.join("mod.py");
        fs::write(&module_path, "value = 1\n").expect("write module");

        let derived = module_name_from_packages(module_path.as_path());
        assert_eq!(derived.as_deref(), Some("pkg.sub.mod"));
    }

    #[test]
    fn module_name_from_packages_ignores_non_packages() {
        let tmp = tempdir().expect("tempdir");
        let module_path = tmp.path().join("script.py");
        fs::write(&module_path, "value = 1\n").expect("write module");

        assert_eq!(
            module_name_from_packages(module_path.as_path()).as_deref(),
            Some("script")
        );
    }

    #[test]
    fn module_name_from_sys_path_uses_roots() {
        Python::with_gil(|py| {
            let tmp = tempdir().expect("tempdir");
            let pkg_dir = tmp.path().join("pkg");
            fs::create_dir_all(&pkg_dir).expect("create pkg");
            let module_path = pkg_dir.join("mod.py");
            fs::write(&module_path, "value = 1\n").expect("write module");

            let sys = py.import("sys").expect("import sys");
            let sys_path = sys.getattr("path").expect("sys.path");
            sys_path
                .call_method1("insert", (0, tmp.path().to_string_lossy().as_ref()))
                .expect("insert tmp root");

            let derived = module_name_from_sys_path(py, module_path.as_path());
            assert_eq!(derived.as_deref(), Some("pkg.mod"));

            sys_path
                .call_method1("pop", (0,))
                .expect("restore sys.path");
        });
    }

    #[test]
    fn normalise_to_posix_handles_common_paths() {
        let path = Path::new("src/lib/foo.py");
        assert_eq!(normalise_to_posix(path).as_deref(), Some("src/lib/foo.py"));
    }

    #[test]
    fn normalise_to_posix_keeps_root_and_parent_components() {
        assert_eq!(
            normalise_to_posix(Path::new("/srv/app/main.py")).as_deref(),
            Some("/srv/app/main.py")
        );
        assert_eq!(
            normalise_to_posix(Path::new("../lib/util.py")).as_deref(),
            Some("../lib/util.py")
        );
        // `.` components carry no information and are dropped.
        assert_eq!(
            normalise_to_posix(Path::new("./pkg/./mod.py")).as_deref(),
            Some("pkg/mod.py")
        );
        assert_eq!(normalise_to_posix(Path::new("")), None);
    }

    #[test]
    fn module_from_relative_handles_packages_and_degenerate_paths() {
        // A bare package directory maps to its dotted name.
        assert_eq!(module_from_relative("pkg/sub").as_deref(), Some("pkg.sub"));
        // Repeated or leading separators do not create empty segments.
        assert_eq!(
            module_from_relative("/pkg//mod.py").as_deref(),
            Some("pkg.mod")
        );
        // A top-level `__init__.py` names no module.
        assert_eq!(module_from_relative("__init__.py"), None);
        assert_eq!(module_from_relative(""), None);
        assert_eq!(module_from_relative("///"), None);
    }

    #[test]
    fn is_valid_module_name_accepts_dotted_identifiers_only() {
        for name in ["pkg", "pkg.mod", "_private", "pkg._impl.mod_2", "A1"] {
            assert!(is_valid_module_name(name), "{name:?} should be valid");
        }
        for name in [
            "",
            ".",
            "pkg.",
            ".pkg",
            "pkg..mod",
            "my-pkg",
            "pkg.my-mod",
            "pkg mod",
            "pkg/mod",
        ] {
            assert!(!is_valid_module_name(name), "{name:?} should be invalid");
        }
    }

    #[test]
    fn is_valid_module_name_accepts_segments_starting_with_a_digit() {
        // SEC-749: CPython imports `myapp.migrations.0001_initial`
        // (`importlib.import_module`), so a digit-leading segment is part of
        // a real module name. The validator is the filter crate's, so the
        // recorder and the filter engine agree.
        for name in [
            "0001_initial",
            "myapp.migrations.0001_initial",
            "2pkg.mod",
            "0",
        ] {
            assert!(is_valid_module_name(name), "{name:?} should be valid");
        }
    }

    /// Lay out `<root>/myapp/migrations/` as packages and return the
    /// `migrations` directory.
    fn migrations_package(root: &Path) -> std::path::PathBuf {
        let migrations = root.join("myapp").join("migrations");
        fs::create_dir_all(&migrations).expect("create packages");
        fs::write(root.join("myapp").join("__init__.py"), "").expect("write __init__");
        fs::write(migrations.join("__init__.py"), "").expect("write __init__");
        migrations
    }

    #[test]
    fn module_name_from_packages_names_a_digit_leading_module_by_its_full_path() {
        let tmp = tempdir().expect("tempdir");
        let migration = migrations_package(tmp.path()).join("0001_initial.py");
        fs::write(&migration, "").expect("write migration");
        assert_eq!(
            module_name_from_packages(migration.as_path()).as_deref(),
            Some("myapp.migrations.0001_initial")
        );

        let digit_pkg = tmp.path().join("2pkg");
        fs::create_dir_all(&digit_pkg).expect("create 2pkg");
        fs::write(digit_pkg.join("__init__.py"), "").expect("write __init__");
        let module = digit_pkg.join("mod.py");
        fs::write(&module, "").expect("write module");
        assert_eq!(
            module_name_from_packages(module.as_path()).as_deref(),
            Some("2pkg.mod")
        );
    }

    #[test]
    fn module_name_from_packages_does_not_split_a_dotted_file_or_directory_name() {
        // A file or directory name is one segment: `public.api.py` and a
        // `my.pkg/` directory are no importable module or package, so their
        // dots must not become segment boundaries.
        let tmp = tempdir().expect("tempdir");
        let pkg = tmp.path().join("pkg");
        fs::create_dir_all(&pkg).expect("create pkg");
        fs::write(pkg.join("__init__.py"), "").expect("write __init__");
        let dotted_file = pkg.join("public.api.py");
        fs::write(&dotted_file, "").expect("write module");
        assert_ne!(
            module_name_from_packages(dotted_file.as_path()).as_deref(),
            Some("pkg.public.api")
        );

        let dotted_dir = tmp.path().join("my.pkg");
        fs::create_dir_all(&dotted_dir).expect("create my.pkg");
        fs::write(dotted_dir.join("__init__.py"), "").expect("write __init__");
        let module = dotted_dir.join("mod.py");
        fs::write(&module, "").expect("write module");
        assert_ne!(
            module_name_from_packages(module.as_path()).as_deref(),
            Some("my.pkg.mod")
        );
    }

    #[test]
    fn module_name_from_packages_never_names_a_module_after_its_package() {
        // A file whose own name cannot be one segment of a module name gets
        // no name, never its package's (SEC-749).
        let tmp = tempdir().expect("tempdir");
        let migrations = migrations_package(tmp.path());
        for name in ["0001-initial.py", "public.api.py"] {
            let file = migrations.join(name);
            fs::write(&file, "").expect("write module");
            assert_eq!(module_name_from_packages(file.as_path()), None, "{name}");
        }
        // The package itself is still named by its `__init__.py`.
        assert_eq!(
            module_name_from_packages(migrations.join("__init__.py").as_path()).as_deref(),
            Some("myapp.migrations")
        );
    }

    #[test]
    fn module_name_from_packages_names_a_package_by_its_init() {
        let tmp = tempdir().expect("tempdir");
        let pkg_dir = tmp.path().join("pkg");
        fs::create_dir_all(&pkg_dir).expect("create pkg");
        let init = pkg_dir.join("__init__.py");
        fs::write(&init, "").expect("write __init__");

        assert_eq!(
            module_name_from_packages(init.as_path()).as_deref(),
            Some("pkg")
        );
    }

    #[test]
    fn module_name_from_packages_rejects_non_identifier_names() {
        let tmp = tempdir().expect("tempdir");
        // A script whose stem is not an identifier cannot be imported.
        let script = tmp.path().join("my-script.py");
        fs::write(&script, "").expect("write script");
        assert_eq!(module_name_from_packages(script.as_path()), None);

        // A directory with `__init__.py` but a non-identifier name is not
        // an importable package, so the walk stops below it.
        let bad_pkg = tmp.path().join("my-pkg");
        fs::create_dir_all(&bad_pkg).expect("create my-pkg");
        fs::write(bad_pkg.join("__init__.py"), "").expect("write __init__");
        let module = bad_pkg.join("mod.py");
        fs::write(&module, "").expect("write module");
        assert_eq!(
            module_name_from_packages(module.as_path()).as_deref(),
            Some("mod")
        );
    }

    #[test]
    fn module_name_from_sys_path_treats_empty_entry_as_cwd() {
        Python::with_gil(|py| {
            // `""` on sys.path means the current directory. Build the
            // package under the cwd so no other sys.path root matches it.
            let cwd = env::current_dir().expect("cwd");
            let tmp = tempfile::Builder::new()
                .prefix("ct_module_identity_")
                .tempdir_in(&cwd)
                .expect("tempdir in cwd");
            let dir_name = tmp
                .path()
                .file_name()
                .and_then(|n| n.to_str())
                .expect("utf-8 dir name")
                .to_string();
            let pkg_dir = tmp.path().join("pkg");
            fs::create_dir_all(&pkg_dir).expect("create pkg");
            let module_path = pkg_dir.join("mod.py");
            fs::write(&module_path, "").expect("write module");

            let sys = py.import("sys").expect("import sys");
            let sys_path = sys.getattr("path").expect("sys.path");
            sys_path
                .call_method1("insert", (0, ""))
                .expect("insert empty entry");

            let derived = module_name_from_sys_path(py, module_path.as_path());

            sys_path
                .call_method1("pop", (0,))
                .expect("restore sys.path");
            assert_eq!(derived, Some(format!("{dir_name}.pkg.mod")));
        });
    }

    #[test]
    fn module_name_from_sys_path_skips_non_string_entries() {
        Python::with_gil(|py| {
            // Python ignores sys.path entries that are not `str` ("Only
            // strings should be added to sys.path; all other data types are
            // ignored during import",
            // https://docs.python.org/3/library/sys.html#sys.path), so such
            // an entry must not hide a later string root holding the module.
            let tmp = tempdir().expect("tempdir");
            let pkg_dir = tmp.path().join("pkg");
            fs::create_dir_all(&pkg_dir).expect("create pkg");
            let module_path = pkg_dir.join("mod.py");
            fs::write(&module_path, "value = 1\n").expect("write module");

            // The Path and bytes entries name `pkg` itself: a lookup that
            // read them as roots instead of skipping them would derive `mod`.
            let pkg_root = pkg_dir.to_string_lossy().into_owned();
            let path_entry = py
                .import("pathlib")
                .and_then(|pathlib| pathlib.getattr("Path"))
                .and_then(|path_type| path_type.call1((pkg_root.as_str(),)))
                .expect("pathlib.Path entry");
            let entries = [
                path_entry,
                PyBytes::new(py, pkg_root.as_bytes()).into_any(),
                py.None().into_bound(py),
                PyString::new(py, &tmp.path().to_string_lossy()).into_any(),
            ];

            // sys.path becomes [Path, bytes, None, tmp root, <original>...].
            let sys = py.import("sys").expect("import sys");
            let sys_path = sys.getattr("path").expect("sys.path");
            for entry in entries.iter().rev() {
                sys_path
                    .call_method1("insert", (0, entry))
                    .expect("prepend entry");
            }

            let derived = module_name_from_sys_path(py, module_path.as_path());

            for _ in &entries {
                sys_path
                    .call_method1("pop", (0,))
                    .expect("restore sys.path");
            }
            assert_eq!(derived.as_deref(), Some("pkg.mod"));
        });
    }

    /// Run `probe` with `sys.path` holding exactly `entries`, then restore the
    /// interpreter's own entries, so the probe cannot match an unrelated root.
    fn with_sys_path<T>(py: Python<'_>, entries: &[&str], probe: impl FnOnce() -> T) -> T {
        let sys = py.import("sys").expect("import sys");
        let sys_path = sys.getattr("path").expect("sys.path");
        let saved = sys_path.call_method0("copy").expect("copy sys.path");
        sys_path.call_method0("clear").expect("clear sys.path");
        for entry in entries {
            sys_path
                .call_method1("append", (*entry,))
                .expect("append sys.path entry");
        }
        let result = probe();
        sys_path.call_method0("clear").expect("clear sys.path");
        sys_path
            .call_method1("extend", (saved,))
            .expect("restore sys.path");
        result
    }

    #[test]
    fn module_name_from_sys_path_matches_entries_only_at_separators() {
        // Python imports a file through a `sys.path` entry only when the
        // entry is one of the file's directories
        // (https://docs.python.org/3/reference/import.html#path-entry-finders).
        // `/srv/app` is a string prefix of `/srv/application/...` but not a
        // directory above it, so it must not name the file `lication.tools.run`.
        Python::with_gil(|py| {
            let outside = Path::new("/srv/application/tools/run.py");
            let inside = Path::new("/srv/app/tools/run.py");

            let (outside_name, inside_name) = with_sys_path(py, &["/srv/app"], || {
                (
                    module_name_from_sys_path(py, outside),
                    module_name_from_sys_path(py, inside),
                )
            });
            assert_eq!(outside_name, None);
            assert_eq!(inside_name.as_deref(), Some("tools.run"));

            // The entry that does contain the file still names it, as
            // `import application.tools.run` would find it there.
            let from_parent = with_sys_path(py, &["/srv/app", "/srv"], || {
                module_name_from_sys_path(py, outside)
            });
            assert_eq!(from_parent.as_deref(), Some("application.tools.run"));
        });
    }
}
pub fn module_name_from_sys_path(py: Python<'_>, path: &Path) -> Option<String> {
    let absolute = normalise_to_posix(path)?;
    let sys = py.import("sys").ok()?;
    let sys_path_obj = sys.getattr("path").ok()?;
    let sys_path = sys_path_obj.downcast::<PyList>().ok()?;

    let cwd = env::current_dir()
        .ok()
        .and_then(|dir| normalise_to_posix(dir.as_path()));

    for entry in sys_path.iter() {
        // Python's import system ignores sys.path entries that are not `str`
        // (e.g. a `pathlib.Path` or `bytes` appended by user code), so skip
        // them too rather than abandoning the whole lookup on the first one:
        // https://docs.python.org/3/library/sys.html#sys.path
        // https://docs.python.org/3/reference/import.html#path-entry-finders
        let Ok(raw) = entry.extract::<String>() else {
            continue;
        };
        let root = if raw.is_empty() {
            match cwd.as_ref() {
                Some(current) => current.clone(),
                None => continue,
            }
        } else if let Some(norm) = normalise_to_posix(Path::new(&raw)) {
            norm
        } else {
            continue;
        };

        if let Some(remainder) = strip_posix_prefix(&absolute, &root) {
            if let Some(name) = module_from_relative(remainder) {
                return Some(name);
            }
        }
    }

    None
}
