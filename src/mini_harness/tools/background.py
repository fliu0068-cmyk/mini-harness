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
- Completions are pushed to a notification queue and every task owns an
  ``Event``; ``collect`` waits for a specific task, ``wait_for_any`` drains the
  notification queue.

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

        self._lock = threading.Lock()
        self._tasks: dict[str, BackgroundTask] = {}
        self._queue: queue.Queue[BackgroundTask | None] = queue.Queue(maxsize=max_pending)
        self._completions: queue.Queue[BackgroundTask] = queue.Queue()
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
        """
        if not command or not command.strip():
            raise ValueError("command cannot be empty")
        with self._lock:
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
        try:
            self._queue.put(task, block=block, timeout=submit_timeout_s)
        except queue.Full as exc:
            task.state = TaskState.CANCELLED
            task.error = "background queue full (backpressure)"
            task.cancel_requested = True
            task.finished_at = time.monotonic()
            task._event.set()
            raise BackpressureError(
                f"background queue full: max_concurrency={self.max_concurrency}, "
                f"max_pending={self.max_pending}"
            ) from exc
        return task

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
        self._completions.put(task)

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
                process = None
            else:
                process = task._process
        if process is None and task.state is TaskState.CANCELLED:
            task._event.set()
            self._completions.put(task)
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
            }

    # ---------------------------------------------------------------- lifecycle
    def shutdown(self, wait: bool = True) -> None:
        """Stop workers. ``wait=True`` drains queued/running work first."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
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
        return f"[background] task_id={task.task_id} status={task.state.value}"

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
            description="Cancel a background command by task_id (terminates its process group).",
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
