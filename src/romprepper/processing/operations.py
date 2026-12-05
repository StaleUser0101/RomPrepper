"""Single-operation lifecycle and Qt-safe delivery of worker updates."""

import json
import logging
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from threading import Thread
from time import monotonic

from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot

from .cancellation import Cancellation, Cancelled
from .files import UnsafePath, absolute, directory_identity, open_directory, publish_output, stamp_at
from .plans import Plan
from .replacement import capture_replacement
from .processes import ProcessFailure

LOG = logging.getLogger("romprepper.operations")


class State(StrEnum):
    IDLE = "Idle"
    PLANNING = "Planning"
    READY = "Ready"
    RUNNING = "Running"
    CANCELLING = "Cancelling"
    COMPLETED = "Completed"
    WARNINGS = "Completed with warnings"
    FAILED = "Failed"
    CANCELLED = "Cancelled"


@dataclass(frozen=True)
class Progress:
    current: str = ""
    items: int = 0
    total_items: int | None = None
    bytes: int = 0
    total_bytes: int | None = None
    elapsed: float = 0.0
    estimate_remaining: bool = True
    immediate: bool = False

    @property
    def fraction(self):
        for done, total in ((self.bytes, self.total_bytes), (self.items, self.total_items)):
            if total is not None and 0 <= done <= total and total > 0:
                return done / total
        return None

    @property
    def remaining(self):
        fraction = self.fraction
        if self.estimate_remaining and fraction is not None and self.elapsed >= 1 and 0 < fraction <= 1:
            return self.elapsed * (1 / fraction - 1)
        return None


@dataclass(frozen=True)
class Result:
    completed: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    summary: str = ""
    state: State = State.COMPLETED
    elapsed: float = 0.0
    committed: bool = False


def export_result(result, path, cancellation, *, confirm_replace=lambda _path: False,
                  on_recovery=lambda _path: None):
    path = absolute(path)
    with open_directory(path.parent) as parent:
        identity = directory_identity(parent)
        existing = stamp_at(parent, path.name)
    approval = capture_replacement(path, existing, cancellation) if existing is not None else None
    if approval is not None and not confirm_replace(path):
        return False
    payload = (json.dumps(asdict(result), indent=2, ensure_ascii=True) + "\n").encode()
    def write_verified(stream):
        stream.write(payload)
        stream.seek(0)
        if stream.read(len(payload) + 1) != payload:
            raise UnsafePath("Report verification failed")

    recovery = publish_output(path, existing, identity, cancellation, write_verified,
                              replacement=approval is not None, approval=approval)
    if recovery is not None:
        on_recovery(recovery)
    return True


class OperationManager(QObject):
    """Controller calls run on its owning Qt thread. Workers receive a cancellation and reporter."""

    state_changed = Signal(object)
    progress_changed = Signal(object)
    activity = Signal(str)
    finished = Signal(object)
    _report = Signal(object, object)
    _done = Signal(object, object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.state = State.IDLE
        self.plan = None
        self.result = None
        self._worker = None
        self._cancellation = None
        self._closed = False
        self._report.connect(self._deliver_progress, Qt.ConnectionType.QueuedConnection)
        self._done.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    @property
    def active(self):
        return self.state in (State.PLANNING, State.RUNNING, State.CANCELLING)

    def _owner(self):
        if QThread.currentThread() != self.thread():
            raise RuntimeError("Call the operation manager from its owning thread")

    def _set_state(self, state):
        self.state = state
        self.state_changed.emit(state)

    def prepare(self, planner):
        self._owner()
        if self.active or self._closed:
            raise RuntimeError("An operation is already active or the manager is closed")
        self.plan = self.result = None
        self._start(State.PLANNING, planner)

    def discard_ready(self, plan):
        self._owner()
        if self.state is State.READY and self.plan is plan:
            self.plan = None
            self._set_state(State.IDLE)

    def revise_ready(self, previous, revised):
        self._owner()
        if self.state is not State.READY or self.plan is not previous or not isinstance(revised, Plan):
            raise RuntimeError("Only the current ready preview can be revised")
        self.plan = revised

    def execute(self, worker, authorization=None, *, available_dependencies=frozenset()):
        self._owner()
        if self.state is not State.READY or self._closed:
            raise RuntimeError("An unconsumed plan must be ready")
        plan, self.plan = self.plan, None

        def run(token, report):
            plan.revalidate(token, authorization, available_dependencies=available_dependencies)
            return worker(plan, token, report)

        self._start(State.RUNNING, run)

    def _start(self, state, work):
        token = self._cancellation = Cancellation()
        started = monotonic()

        def target():
            last_update = started - 1
            pending = None
            last_stage = None

            def report(progress):
                nonlocal last_update, last_stage, pending
                now = monotonic()
                stage = (progress.current, progress.fraction is not None)
                if (progress.immediate and stage != last_stage) or now - last_update >= 0.05:
                    last_stage = stage
                    last_update = now
                    self._report.emit(token, replace(progress, elapsed=now - started))
                    pending = None
                else:
                    pending = progress

            try:
                value = work(token, report)
                if state is State.PLANNING and not isinstance(value, Plan):
                    raise TypeError("Planner did not return a plan")
                if state is State.RUNNING and not isinstance(value, Result):
                    raise TypeError("Worker did not return a result")
            except Cancelled as error:
                value = Result(state=State.CANCELLED, summary=str(error) or "Operation cancelled")
            except Exception as error:
                LOG.error("Worker failed (%s)", type(error).__name__)
                detail = str(error) if isinstance(error, (OSError, UnsafePath, ProcessFailure)) else "Unexpected worker error"
                value = Result(errors=(detail,), state=State.FAILED, summary="Operation failed")
            elapsed = monotonic() - started
            if pending is not None:
                self._report.emit(token, replace(pending, elapsed=elapsed))
            self._done.emit(token, value, elapsed)

        self._worker = Thread(target=target, name="RomPrepper operation")
        self._worker.start()
        self._set_state(state)

    def cancel(self):
        self._owner()
        if self.state in (State.PLANNING, State.RUNNING):
            self._cancellation.cancel()
            self._set_state(State.CANCELLING)

    def shutdown(self):
        self._owner()
        self._closed = True
        self.cancel()
        if self._worker is not None:
            self._worker.join()

    @Slot(object, object)
    def _deliver_progress(self, token, progress):
        if token is self._cancellation and self.active:
            self.progress_changed.emit(progress)
            if progress.current:
                self.activity.emit(progress.current)

    @Slot(object, object, object)
    def _finish(self, token, value, elapsed):
        if token is not self._cancellation:
            return
        self._worker.join()
        self._worker = self._cancellation = None
        if isinstance(value, Plan) and not token.requested:
            self.plan = value
            self._set_state(State.READY)
            return
        if isinstance(value, Plan):
            value = Result(state=State.CANCELLED)
        state = value.state
        if state is not State.FAILED and token.requested and not value.committed:
            state = State.CANCELLED
        elif state is State.COMPLETED:
            if value.errors:
                state = State.FAILED
            elif value.warnings:
                state = State.WARNINGS
        self.result = replace(value, state=state, elapsed=elapsed)
        LOG.log(logging.WARNING if state is State.WARNINGS else logging.INFO, "Operation %s", state.value)
        result = self.result
        self._set_state(state)
        self.finished.emit(result)
