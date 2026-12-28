"""Finish the recording when the program replaces itself with ``os.exec*``.

``os.exec*`` never returns to the code that closes the trace: a launcher
script (set a variable, ``os.execv`` the real program) left a container
without a single step. CPython raises the ``os.exec`` audit event right before
the system call, in this process, so the recording is finished there.
"""
from __future__ import annotations

import contextlib
import os
import sys
import threading
from typing import Callable, Iterator


class ExecGuard:
    """Calls *finish* once, before the first exec that can succeed.

    ``os.execvp`` raises the event once per ``PATH`` entry it tries, and an
    exec that fails returns to the program, so only an attempt on an existing
    executable file counts. Some of those fail all the same (no ``#!`` line, a
    missing interpreter, too long an argument list): the program then goes on
    unrecorded, and :attr:`ended_early` tells the caller to say so.

    A forked child that execs is left alone: the trace belongs to the process
    that started it.
    """

    def __init__(self, finish: Callable[[], bool]) -> None:
        """*finish* returns whether there was a recording to finish."""
        self._finish = finish
        self._owner = os.getpid()
        self._armed = True
        self._finishing = False
        # Reentrant: a signal handler that execs while its own thread finishes
        # the trace must not wait for itself.
        self._lock = threading.RLock()
        self.ended_early = False
        sys.addaudithook(self._hook)  # cannot be removed, only disarmed

    @contextlib.contextmanager
    def finishing(self) -> Iterator[None]:
        """Hold back every other thread's exec while the trace is finished."""
        with self._lock:
            self._finishing = True
            try:
                yield
            finally:
                self._armed = False

    def _hook(self, event: str, args: tuple[object, ...]) -> None:
        if event != "os.exec" or not self._armed or os.getpid() != self._owner:
            return
        target = args[0]
        if not isinstance(target, int):  # os.execve also takes an open file
            if not os.path.isfile(target) or not os.access(target, os.X_OK):
                return
        with self._lock:  # an exec would cut off a trace another thread is finishing
            if self._finishing:
                return
            # An exception leaving an audit hook would abort the program's exec.
            with self.finishing():
                try:
                    self.ended_early = self._finish()
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"Failed to stop Codetracer session: {exc}\n")


def warn_ended_early(exit_code: int | None = None) -> None:
    """Tell the user that an exec ended the recording but not the program."""
    status = "" if exit_code is None else f" and its exit status ({exit_code})"
    sys.stderr.write(
        "Warning: the recording ends at an os.exec* call that failed; what the "
        f"program did afterwards{status} is not in the trace.\n"
    )
