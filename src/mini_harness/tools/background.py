"""Background command execution with hard concurrency caps and process-group cancel.

v0.4 / G4 contract (see docs/08-v0.4-concurrency.md):

- At most ``max_concurrency`` background commands run at the same time (workers
  are a fixed-size pool of ``max_concurrency`` threads, so the cap is structural,
  not advisory).
- A bounded submission queue (``max_pending``) provides backpressure: when the
  queue is full ``submit`` either waits (bounded by ``submit_timeout_s``) or
  raises :class:`BackpressureError` with ``block=False``.
- Every command is started in its own process group (``start_new_session``) and
  cancellation terminates the *whole group* (SIGTERM then SIGKILL), so no child
  sleep/worker process survives.
- Completions are pushed to a bounded notification queue and every task owns an
  ``Event``; ``collect`` waits for a specific task, ``wait_for_any`` drains the
  notification queue, ``drain_completions`` clears it.
- Lifecycle is thread-safe: ``submit``/``shutdown`` may race without stranding a
  task in PENDING (S1). Retained task and completion windows are bounded by
  ``max_retained_tasks`` (S5/S6); the manager is designed for a single run's
  lifetime in the CLI.

Integration with the tool contract (`docs/03` §2/§5): ``bash_background`` is
``side_effect="unsafe"`` and ``max_retries=0`` -- it is never auto-replayed by
the harness recovery path.
"""

from __future__ import annotations

import os
import queue
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from mini_harness.tools.base import ToolRegistry, ToolSpec

OUTPUT_LIMIT_CHARS = 50_000
# Upper bound on how long ``bash_cancel`` waits for the worker to publish the
# terminal state after the process-group signal was sent (S3).
CANCEL_SETTLE_TIMEOUT_S = 5.0


class TaskState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_TASK_STATES = frozenset(
    {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED}
)


class BackpressureError(RuntimeError):
    """Raised when the bounded background submission queue cannot accept work."""


@dataclass
class BackgroundTask:
    """A single background command and its observable lifecycle."""

    task_id: str
    command: str
    label: str
    timeout_s: float
    state: TaskState = TaskState.PENDING
    pid: int | None = None
    pgid: int | None = None
    returncode: int | None = None
    output: str = ""
    error: str = ""
    cancel_requested: bool = False
    created_at: float = field(default_factory=time.monotonic)
    started_at: float | None = None
    finished_at: float | None = None
    _event: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)
    _process: subprocess.Popen[str] | None = field(default=None, repr=False, compare=False)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_TASK_STATES

    @property
    def duration_s(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        begin = self.started_at if self.started_at is not None else self.created_at
        return round(max(0.0, end - begin), 4)

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "label": self.label,
            "command": self.command,
            "state": self.state.value,
            "pid": self.pid,
            "pgid": self.pgid,
            "returncode": self.returncode,
            "output": self.output,
            "error": self.error,
            "cancel_requested": self.cancel_requested,
            "duration_s": self.duration_s,
        }


class BackgroundTaskManager:
    """Fixed-size worker pool + bounded queue enforcing ``max_concurrency``."""

    def __init__(
        self,
        max_concurrency: int = 4,
        max_pending: int = 8,
        default_timeout_s: float = 60.0,
        poll_interval_s: float = 0.05,
        workdir: Path | str | None = None,
        output_limit_chars: int = OUTPUT_LIMIT_CHARS,
        max_retained_tasks: int = 10_000,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if max_pending < 1:
            raise ValueError("max_pending must be >= 1")
        if default_timeout_s <= 0:
            raise ValueError("default_timeout_s must be > 0")
        if poll_interval_s <= 0:
            raise ValueError("poll_interval_s must be > 0")

        self.max_concurrency = max_concurrency
        self.max_pending = max_pending
        self.default_timeout_s = default_timeout_s
        self.poll_interval_s = poll_interval_s
        self.workdir = Path(workdir).resolve() if workdir is not None else None
        self.output_limit_chars = output_limit_chars
        self.max_retained_tasks = max_retained_tasks

        if max_retained_tasks < 1:
            raise ValueError("max_retained_tasks must be >= 1")

        self._lock = threading.Lock()
        # Lifecycle condition shares ``_lock``: ``shutdown`` waits here for in-flight
        # ``submit`` calls that already passed the ``_closed`` check (fixes S1 TOCTOU
        # deterministically, without holding the lock during a blocking ``queue.put``).
        self._lifecycle = threading.Condition(self._lock)
        self._tasks: dict[str, BackgroundTask] = {}
        self._queue: queue.Queue[BackgroundTask | None] = queue.Queue(maxsize=max_pending)
        # Bounded completion notifications (S5/S6): keep the most recent entries.
        self._completions: queue.Queue[BackgroundTask] = queue.Queue(maxsize=max_retained_tasks)
        self._workers = [
            threading.Thread(target=self._worker_loop, name=f"bg-worker-{idx}", daemon=True)
            for idx in range(max_concurrency)
        ]
        for worker in self._workers:
            worker.start()

        self._active = 0
        self._peak_active = 0
        self._submitted = 0
        self._completed = 0
        self._closed = False
        self._in_flight_submits = 0

    # ------------------------------------------------------------------ submit
    def submit(
        self,
        command: str,
        *,
        label: str | None = None,
        timeout_s: float | None = None,
        block: bool = True,
        submit_timeout_s: float | None = None,
    ) -> BackgroundTask:
        """Queue a background command, applying backpressure when full.

        ``block=False`` raises :class:`BackpressureError` if the pending queue is
        full. ``block=True`` waits up to ``submit_timeout_s`` (indefinitely when
        ``None``) before raising the same error.

        Concurrency contract (S1): ``submit`` and ``shutdown`` are safe to call
        from different threads. A submit that passed the ``_closed`` check is
        counted as in-flight; ``shutdown`` waits for it to finish enqueueing
        before draining, so an accepted task can never be stranded in PENDING.
        """
        if not command or not command.strip():
            raise ValueError("command cannot be empty")
        with self._lifecycle:
            if self._closed:
                raise RuntimeError("BackgroundTaskManager is shut down")
            task = BackgroundTask(
                task_id=f"bg_{uuid.uuid4().hex[:12]}",
                command=command,
                label=label or command,
                timeout_s=timeout_s if timeout_s is not None else self.default_timeout_s,
            )
            self._tasks[task.task_id] = task
            self._submitted += 1
            self._in_flight_submits += 1
        try:
            try:
                self._queue.put(task, block=block, timeout=submit_timeout_s)
            except queue.Full as exc:
                with self._lock:
                    task.state = TaskState.CANCELLED
                    task.error = "background queue full (backpressure)"
                    task.cancel_requested = True
                    task.finished_at = time.monotonic()
                    task._event.set()
                    # S4: rejected tasks are terminal, so notify consumers too.
                    self._notify_completion_locked(task)
                    self._prune_tasks_locked()
                raise BackpressureError(
                    f"background queue full: max_concurrency={self.max_concurrency}, "
                    f"max_pending={self.max_pending}"
                ) from exc
            with self._lock:
                self._prune_tasks_locked()
            return task
        finally:
            with self._lifecycle:
                self._in_flight_submits -= 1
                self._lifecycle.notify_all()

    # ---------------------------------------------------------------- workers
    def _worker_loop(self) -> None:
        while True:
            task = self._queue.get()
            try:
                if task is None:
                    return
                with self._lock:
                    if task.state is not TaskState.PENDING:
                        # Cancelled while still queued; never started.
                        continue
                    task.state = TaskState.RUNNING
                    task.started_at = time.monotonic()
                    self._active += 1
                    self._peak_active = max(self._peak_active, self._active)
                try:
                    self._run_task(task)
                except Exception as exc:  # defensive: a worker must never die
                    self._finish(task, TaskState.FAILED, error=f"{type(exc).__name__}: {exc}")
                finally:
                    with self._lock:
                        self._active -= 1
            finally:
                self._queue.task_done()

    def _run_task(self, task: BackgroundTask) -> None:
        popen_kwargs: dict[str, Any] = {}
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        try:
            process = subprocess.Popen(
                task.command,
                shell=True,
                cwd=str(self.workdir) if self.workdir is not None else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                **popen_kwargs,
            )
        except Exception as exc:
            self._finish(task, TaskState.FAILED, error=f"{type(exc).__name__}: {exc}")
            return

        task.pid = process.pid
        task._process = process
        if os.name != "nt":
            try:
                task.pgid = os.getpgid(process.pid)
            except (ProcessLookupError, OSError):
                task.pgid = process.pid

        deadline = time.monotonic() + task.timeout_s
        while True:
            if task.cancel_requested:
                self._terminate_process_group(process, task.pgid)
                stdout, stderr = process.communicate()
                task.returncode = process.returncode
                self._finish(
                    task,
                    TaskState.CANCELLED,
                    output=self._combine_output(stdout, stderr),
                    error="cancelled by caller",
                )
                return

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._terminate_process_group(process, task.pgid)
                stdout, stderr = process.communicate()
                task.returncode = process.returncode
                self._finish(
                    task,
                    TaskState.FAILED,
                    output=self._combine_output(stdout, stderr),
                    error=f"timeout after {task.timeout_s}s",
                )
                return

            try:
                stdout, stderr = process.communicate(timeout=min(self.poll_interval_s, remaining))
            except subprocess.TimeoutExpired:
                continue

            task.returncode = process.returncode
            output = self._combine_output(stdout, stderr)
            if task.cancel_requested:
                self._finish(task, TaskState.CANCELLED, output=output, error="cancelled by caller")
            elif process.returncode == 0:
                self._finish(task, TaskState.SUCCEEDED, output=output)
            else:
                self._finish(
                    task,
                    TaskState.FAILED,
                    output=output,
                    error=f"exit status {process.returncode}",
                )
            return

    def _finish(
        self,
        task: BackgroundTask,
        state: TaskState,
        *,
        output: str = "",
        error: str = "",
    ) -> None:
        with self._lock:
            if task.state in TERMINAL_TASK_STATES:
                return  # already finalized (e.g. cancelled while queued)
            task.state = state
            task.output = output
            task.error = error
            task.finished_at = time.monotonic()
            self._completed += 1
            task._event.set()
            # S4/S6: completion notification and bounded retention happen together.
            self._notify_completion_locked(task)
            self._prune_tasks_locked()

    def _notify_completion_locked(self, task: BackgroundTask) -> None:
        """Publish a completion without ever blocking a worker (caller holds the lock).

        The notification queue is bounded by ``max_retained_tasks`` (S5/S6); when
        full, the oldest notification is dropped so a long-lived manager cannot
        grow without bound. ``wait_for_any`` therefore means "next recent
        completion", not "every completion since process start".
        """
        while True:
            try:
                self._completions.put_nowait(task)
                return
            except queue.Full:
                try:
                    self._completions.get_nowait()
                except queue.Empty:
                    return

    def _prune_tasks_locked(self) -> None:
        """Evict oldest terminal tasks once the retained map exceeds the cap (S6).

        Pending/running tasks are never evicted; only terminal tasks are eligible.
        Callers that hold a :class:`BackgroundTask` object directly are unaffected
        (collect/cancel still work); ``get(task_id)``/``results()`` only see the
        retained window once the cap is exceeded.
        """
        excess = len(self._tasks) - self.max_retained_tasks
        if excess <= 0:
            return
        for task_id, candidate in list(self._tasks.items()):
            if excess <= 0:
                break
            if candidate.is_terminal:
                del self._tasks[task_id]
                excess -= 1

    def drain_completions(self) -> list[BackgroundTask]:
        """Drain pending completion notifications (bounded memory, S5/S6)."""
        drained: list[BackgroundTask] = []
        while True:
            try:
                drained.append(self._completions.get_nowait())
            except queue.Empty:
                return drained

    def _combine_output(self, stdout: str | None, stderr: str | None) -> str:
        combined = ((stdout or "") + (stderr or "")).strip()
        if not combined:
            return "(no output)"
        return combined[: self.output_limit_chars]

    # ------------------------------------------------------------- cancellation
    def cancel(self, task_or_id: BackgroundTask | str) -> bool:
        """Cancel a pending/running task; terminates the whole process group."""
        task = self._resolve(task_or_id)
        process: subprocess.Popen[str] | None
        with self._lock:
            if task.state in TERMINAL_TASK_STATES:
                return False
            task.cancel_requested = True
            if task.state is TaskState.PENDING:
                task.state = TaskState.CANCELLED
                task.error = "cancelled before start"
                task.finished_at = time.monotonic()
                self._completed += 1
                self._notify_completion_locked(task)
                self._prune_tasks_locked()
                process = None
            else:
                process = task._process
        if process is None and task.state is TaskState.CANCELLED:
            task._event.set()
            return True
        if process is not None:
            self._terminate_process_group(process, task.pgid)
        return True

    def cancel_all(self) -> int:
        """Request cancellation of every non-terminal task; returns count."""
        cancelled = 0
        for task in self.results():
            if not task.is_terminal and self.cancel(task):
                cancelled += 1
        return cancelled

    # ---------------------------------------------------------------- collection
    def collect(self, task_or_id: BackgroundTask | str, timeout: float | None = None) -> BackgroundTask:
        task = self._resolve(task_or_id)
        task.wait(timeout)
        return task

    def collect_all(
        self,
        timeout: float | None = None,
        tasks: list[BackgroundTask] | None = None,
    ) -> list[BackgroundTask]:
        selected = tasks if tasks is not None else self.results()
        deadline = time.monotonic() + timeout if timeout is not None else None
        for task in selected:
            if deadline is None:
                task.wait(None)
            else:
                task.wait(max(0.0, deadline - time.monotonic()))
        return selected

    def wait_for_any(self, timeout: float | None = None) -> BackgroundTask | None:
        """Block for the next completion notification, or None on timeout."""
        try:
            return self._completions.get(timeout=timeout)
        except queue.Empty:
            return None

    def get(self, task_id: str) -> BackgroundTask | None:
        with self._lock:
            return self._tasks.get(task_id)

    def results(self) -> list[BackgroundTask]:
        with self._lock:
            return list(self._tasks.values())

    def _resolve(self, task_or_id: BackgroundTask | str) -> BackgroundTask:
        if isinstance(task_or_id, BackgroundTask):
            return task_or_id
        task = self.get(task_or_id)
        if task is None:
            raise KeyError(f"unknown background task: {task_or_id}")
        return task

    # ------------------------------------------------------------------ metrics
    @property
    def active_count(self) -> int:
        with self._lock:
            return self._active

    @property
    def peak_active(self) -> int:
        with self._lock:
            return self._peak_active

    @property
    def submitted_count(self) -> int:
        with self._lock:
            return self._submitted

    @property
    def completed_count(self) -> int:
        with self._lock:
            return self._completed

    @property
    def queue_depth(self) -> int:
        return self._queue.qsize()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "max_concurrency": self.max_concurrency,
                "max_pending": self.max_pending,
                "active": self._active,
                "peak_active": self._peak_active,
                "submitted": self._submitted,
                "completed": self._completed,
                "queue_depth": self._queue.qsize(),
                "retained_tasks": len(self._tasks),
                "completion_queue_depth": self._completions.qsize(),
                "max_retained_tasks": self.max_retained_tasks,
            }

    # ---------------------------------------------------------------- lifecycle
    def shutdown(self, wait: bool = True) -> None:
        """Stop workers. ``wait=True`` drains queued/running work first.

        Concurrent with ``submit`` (S1): after ``_closed`` is set, shutdown waits
        for any in-flight submit that already passed the closed check to finish
        enqueueing before cancelling/draining, so no accepted task can be left
        PENDING forever. CLI paths are single-threaded, but the library-level
        contract is now explicit and race-free.
        """
        with self._lifecycle:
            if self._closed:
                return
            self._closed = True
            while self._in_flight_submits > 0:
                self._lifecycle.wait(timeout=1.0)
        if not wait:
            self.cancel_all()
        self._queue.join()
        for _ in self._workers:
            self._queue.put(None)
        for worker in self._workers:
            worker.join(timeout=10.0)

    def __enter__(self) -> BackgroundTaskManager:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.shutdown(wait=exc is None)

    # -------------------------------------------------------------- termination
    @staticmethod
    def _terminate_process_group(
        process: subprocess.Popen[str], pgid: int | None
    ) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt":  # pragma: no cover - POSIX is the supported target
            process.terminate()
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                process.kill()
            return
        target = pgid or process.pid
        _signal_group(target, signal.SIGTERM)
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        _signal_group(target, getattr(signal, "SIGKILL", signal.SIGTERM))
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        return


# ---------------------------------------------------------------------------
# Tool-layer integration (docs/03 §5): bash_background / bash_collect / bash_cancel
# ---------------------------------------------------------------------------


def format_task(task: BackgroundTask) -> str:
    if task.state is TaskState.SUCCEEDED:
        return task.output
    if task.state is TaskState.FAILED:
        detail = task.output if task.output and task.output != "(no output)" else ""
        prefix = f"Error: {task.error}" if task.error else "Error: background command failed"
        return f"{prefix}\n{detail}".strip()
    if task.state is TaskState.CANCELLED:
        return f"[background] task_id={task.task_id} status=cancelled"
    return (
        f"[background] task_id={task.task_id} status={task.state.value}"
        f" (use bash_collect with this task_id)"
    )


def register_background_tools(registry: ToolRegistry, manager: BackgroundTaskManager) -> None:
    """Register the background-command tools bound to ``manager``.

    Only called when the caller opts in with an explicit manager, so the
    in-memory v0.2/v0.3 tool schema (and their benchmark baselines) is unchanged.
    """

    def bash_background(command: str, wait_s: float = 0.0, timeout_s: float | None = None) -> str:
        task = manager.submit(command, timeout_s=timeout_s)
        if wait_s and wait_s > 0:
            manager.collect(task, timeout=wait_s)
            if task.is_terminal:
                return format_task(task)
            return (
                f"[background] task_id={task.task_id} status={task.state.value} "
                f"(still running after {wait_s}s; use bash_collect)"
            )
        return f"[background] task_id={task.task_id} status={task.state.value}"

    def bash_collect(task_id: str, timeout_s: float = 0.0) -> str:
        task = manager.get(task_id)
        if task is None:
            return f"Error: unknown background task_id '{task_id}'"
        if timeout_s and timeout_s > 0:
            manager.collect(task, timeout=timeout_s)
            if not task.is_terminal:
                return f"[background] task_id={task.task_id} status={task.state.value} (still running)"
        return format_task(task)

    def bash_cancel(task_id: str) -> str:
        task = manager.get(task_id)
        if task is None:
            return f"Error: unknown background task_id '{task_id}'"
        manager.cancel(task)
        # S3: cancel only *requests* cancellation for a running task; the worker
        # writes the terminal state asynchronously. Wait (bounded) for the settle
        # so the model sees the real final status instead of a stale `running`.
        manager.collect(task, timeout=CANCEL_SETTLE_TIMEOUT_S)
        return (
            f"[background] task_id={task.task_id} status={task.state.value} "
            f"cancel_requested={str(task.cancel_requested).lower()}"
        )

    registry.register(
        ToolSpec(
            name="bash_background",
            description=(
                "Run a shell command in the background inside workspace "
                "(unsafe side effect, never auto-replayed)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "wait_s": {"type": "number"},
                    "timeout_s": {"type": "number"},
                },
                "required": ["command"],
            },
            side_effect="unsafe",
            supports_idempotency_key=False,
            compensatable=False,
            timeout_s=60.0,
            max_retries=0,
        ),
        bash_background,
    )
    registry.register(
        ToolSpec(
            name="bash_collect",
            description="Collect the status/output of a background command by task_id.",
            input_schema={
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "timeout_s": {"type": "number"},
                },
                "required": ["task_id"],
            },
            side_effect="idempotent",
            supports_idempotency_key=False,
            compensatable=False,
            timeout_s=10.0,
            max_retries=1,
        ),
        bash_collect,
    )
    registry.register(
        ToolSpec(
            name="bash_cancel",
            description=(
                "Cancel a background command by task_id (terminates its process group) "
                "and return the settled terminal status."
            ),
            input_schema={
                "type": "object",
                "properties": {"task_id": {"type": "string"}},
                "required": ["task_id"],
            },
            side_effect="unsafe",
            supports_idempotency_key=False,
            compensatable=False,
            timeout_s=10.0,
            max_retries=0,
        ),
        bash_cancel,
    )
