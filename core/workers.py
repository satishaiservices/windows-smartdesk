"""QThreadPool worker infrastructure so disk and network work never block the UI."""

from __future__ import annotations

import threading
import traceback
from typing import Any, Callable

import shiboken6
from PySide6.QtCore import QCoreApplication, QObject, QRunnable, QThreadPool, Qt, Signal, Slot


_IN_FLIGHT_LOCK = threading.Lock()
_IN_FLIGHT_WORKERS: set["AsyncWorker"] = set()


class WorkerSignals(QObject):
    """Qt signals living on the creator (UI) thread for safe main-thread callback delivery."""

    finished = Signal(object)
    error = Signal(str)
    progress = Signal(object)

    def __init__(
        self,
        owner: "AsyncWorker",
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__()
        self._owner = owner
        self._on_success = on_success
        self._on_error = on_error
        self._cancelled = False
        self._receivers: list[QObject] = []

        for cb in (on_success, on_error):
            if cb is None:
                continue
            target = getattr(cb, "__self__", None)
            if isinstance(target, QObject):
                self._receivers.append(target)
                target.destroyed.connect(self._mark_cancelled)

        conn_type = (
            Qt.ConnectionType.QueuedConnection
            if QCoreApplication.instance() is not None
            else Qt.ConnectionType.DirectConnection
        )
        self.finished.connect(self._handle_finished, conn_type)
        self.error.connect(self._handle_error, conn_type)

    @Slot()
    def _mark_cancelled(self) -> None:
        self._cancelled = True

    def _can_deliver(self) -> bool:
        if self._cancelled:
            return False
        return all(shiboken6.isValid(r) for r in self._receivers)

    @Slot(object)
    def _handle_finished(self, result: object) -> None:
        try:
            if self._on_success is not None and self._can_deliver():
                self._on_success(result)
        finally:
            self._release_owner()

    @Slot(str)
    def _handle_error(self, detail: str) -> None:
        try:
            if self._on_error is not None and self._can_deliver():
                self._on_error(detail)
        finally:
            self._release_owner()

    def _release_owner(self) -> None:
        with _IN_FLIGHT_LOCK:
            _IN_FLIGHT_WORKERS.discard(self._owner)


class AsyncWorker(QRunnable):
    """Generic QRunnable wrapping a callable for execution on QThreadPool."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *args: Any,
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.setAutoDelete(False)
        self.signals = WorkerSignals(self, on_success=on_success, on_error=on_error)

        with _IN_FLIGHT_LOCK:
            _IN_FLIGHT_WORKERS.add(self)

    @Slot()
    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
        except Exception as exc:  # noqa: BLE001
            detail = f"{exc}\n{traceback.format_exc()}"
            self.signals.error.emit(detail)
        else:
            self.signals.finished.emit(result)


def submit_task(
    fn: Callable[..., Any],
    *args: Any,
    on_success: Callable[[Any], None] | None = None,
    on_error: Callable[[str], None] | None = None,
    pool: QThreadPool | None = None,
    **kwargs: Any,
) -> AsyncWorker:
    """Schedule a callable on the global (or provided) QThreadPool."""
    worker = AsyncWorker(fn, *args, on_success=on_success, on_error=on_error, **kwargs)
    target_pool = pool or QThreadPool.globalInstance()
    target_pool.start(worker)
    return worker
