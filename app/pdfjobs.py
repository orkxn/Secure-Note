"""Run PDF work (PyMuPDF) in worker processes.

MuPDF is not thread-safe, so inside one process every PDF operation waits for a single
lock (app/watermark.py). Worker processes each have their own MuPDF and their own lock,
so they run in parallel. There are two pools:

- `download_pool`: watermarking for downloads. Short jobs; users wait for them.
- `heavy_pool`: processing uploads and leak investigations. They may take long, and in
  their own pool they never hold up a download.

With a pool size of 0 the function runs in the calling thread (tests, development).
"""

import multiprocessing
import threading
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from concurrent.futures.process import BrokenProcessPool
from typing import TypeVar

from app.config import get_settings

T = TypeVar("T")

# A fresh interpreter per worker: forking a process that runs threads can copy held locks.
_CONTEXT = multiprocessing.get_context("spawn")
# Workers are replaced now and then, so memory that MuPDF does not give back is released.
_TASKS_PER_WORKER = 200


class PdfWorkerError(RuntimeError):
    """A worker process died or did not finish in time."""


class PdfPool:
    def __init__(self, name: str, size: Callable[[], int]) -> None:
        self.name = name
        self._size = size
        self._executor: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()

    def _get_executor(self, size: int) -> ProcessPoolExecutor:
        with self._lock:
            if self._executor is None:
                self._executor = ProcessPoolExecutor(
                    max_workers=size,
                    mp_context=_CONTEXT,
                    max_tasks_per_child=_TASKS_PER_WORKER,
                )
            return self._executor

    def _discard(self, executor: ProcessPoolExecutor, kill: bool) -> None:
        with self._lock:
            if self._executor is executor:
                self._executor = None
        if kill:
            # A job that ran too long keeps its worker busy; end the workers (not public API,
            # but the only way before Python 3.14's terminate_workers()).
            for process in list(getattr(executor, "_processes", {}).values()):
                process.kill()
        executor.shutdown(wait=False, cancel_futures=True)

    def run(self, function: Callable[..., T], *args, timeout: float | None = None) -> T:
        """Run `function(*args)` in a worker and return its result.

        Exceptions raised by the function are raised here unchanged. A dead or timed-out
        worker raises PdfWorkerError; the pool is then rebuilt for the next job.
        """
        size = self._size()
        if size == 0:
            return function(*args)
        executor = self._get_executor(size)
        try:
            future = executor.submit(function, *args)
        except (BrokenProcessPool, RuntimeError):
            self._discard(executor, kill=False)
            executor = self._get_executor(size)
            future = executor.submit(function, *args)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            self._discard(executor, kill=True)
            raise PdfWorkerError(f"{self.name}: job did not finish in {timeout} s") from None
        except BrokenProcessPool:
            self._discard(executor, kill=False)
            raise PdfWorkerError(f"{self.name}: worker process died") from None

    def shutdown(self) -> None:
        with self._lock:
            executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)


download_pool = PdfPool("download", lambda: get_settings().pdf_workers)
heavy_pool = PdfPool("heavy", lambda: get_settings().pdf_heavy_workers)
