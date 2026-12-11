"""CLI entrypoint for the owned pure-Python reference recorder."""

import importlib.util
from pathlib import Path
import stat
import sys
from threading import RLock
from types import ModuleType
from typing import List, Optional

_REFERENCE_NAME = __package__ + "._owned_reference_trace"
_REFERENCE_LOCK = RLock()
_reference: Optional[ModuleType] = None


def _require_owned_regular_file(owned_path: Path) -> None:
    """Refuse ``owned_path`` unless it is a regular file at its canonical path.

    This runs *before* the module is executed. The post-load ownership check
    in ``_owned_reference`` alone is too late: by the time it compares
    ``module.__file__``, the module body has already run, so a ``trace.py``
    symlink would have executed whatever file it points to.

    ``lstat`` inspects the path itself without following a final symlink, so
    a link (dangling or not), a directory, a FIFO or any other non-regular
    entry is refused. Comparing with ``resolve()`` additionally refuses a path
    that does not name itself canonically.
    """
    try:
        mode = owned_path.lstat().st_mode
    except FileNotFoundError:
        raise ImportError(f"Owned recorder module is missing: {owned_path}") from None
    except OSError as error:
        raise ImportError(f"Cannot inspect owned recorder module: {owned_path}") from error
    if not stat.S_ISREG(mode):
        raise ImportError(f"Owned recorder module is not a regular file: {owned_path}")
    try:
        canonical = owned_path.resolve()
    except (OSError, RuntimeError) as error:
        raise ImportError(f"Cannot resolve owned recorder module: {owned_path}") from error
    if canonical != owned_path:
        raise ImportError(f"Owned recorder module is not at its canonical path: {owned_path}")


def _owned_reference() -> ModuleType:
    global _reference
    owned_path = Path(__file__).resolve().parent.parent / "trace.py"
    with _REFERENCE_LOCK:
        _require_owned_regular_file(owned_path)
        if _reference is not None:
            if Path(_reference.__file__).resolve() != owned_path:
                raise ImportError("Cached recorder module does not belong to this package")
            return _reference
        spec = importlib.util.spec_from_file_location(_REFERENCE_NAME, owned_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load owned recorder module: {owned_path}")
        module = importlib.util.module_from_spec(spec)
        previous = sys.modules.get(_REFERENCE_NAME)
        sys.modules[_REFERENCE_NAME] = module
        try:
            spec.loader.exec_module(module)
            # Defence in depth: __file__ is set from owned_path, so this fires
            # only if trace.py was replaced after the pre-load check, or if the
            # module rebinds __file__. The module has already run by then; this
            # keeps it from being cached and used.
            if Path(module.__file__).resolve() != owned_path:
                raise ImportError("Loaded recorder module does not belong to this package")
            if not callable(getattr(module, "main", None)):
                raise ImportError("Owned recorder module has no callable main")
        except BaseException:
            if previous is None:
                sys.modules.pop(_REFERENCE_NAME, None)
            else:
                sys.modules[_REFERENCE_NAME] = previous
            raise
        _reference = module
        return module


def main(argv: Optional[List[str]] = None) -> None:
    return _owned_reference().main(sys.argv[1:] if argv is None else argv)
