"""Control points inside an isolated Virgil worker. In-process API callers run normally."""
from contextlib import contextmanager
from functools import wraps
from threading import Condition, get_ident
import subprocess
import time

import psutil


class WorkerGate:
    def __init__(self, emit):
        self.emit = emit
        self.condition = Condition()
        self.requested = False
        self.acknowledged = False
        self.steps = set()
        self.waiting = set()
        self.clis = {}
        self.suspended = []
        self.paused_since = None
        self.paused_seconds = 0.0

    def _acknowledge(self):
        parked = self.waiting | set(self.clis.values())
        if self.requested and not self.acknowledged and parked and self.steps <= parked:
            self.acknowledged = True
            self.paused_since = time.monotonic()
            self.emit({"type": "worker_state", "state": "paused"})

    def _suspend_cli(self, proc):
        # Freeze each parent before enumerating its children so it cannot spawn more.
        try:
            proc.suspend()
            self.suspended.append(proc)
            for child in proc.children():
                self._suspend_cli(child)
        except psutil.NoSuchProcess:
            pass

    def _resume_clis(self):
        for proc in reversed(self.suspended):
            try:
                proc.resume()
            except psutil.NoSuchProcess:
                pass
        self.suspended.clear()

    def _try_suspend(self, pid):
        try:
            self._suspend_cli(psutil.Process(pid))
        except psutil.NoSuchProcess:
            pass
        except (PermissionError, psutil.AccessDenied):
            self._resume_clis()
            self.requested = False
            self.emit({"type": "control_error", "error": "系统未允许暂停工位子进程，本轮继续运行。"})
            self.condition.notify_all()

    def control(self, action):
        with self.condition:
            if action == "pause" and not self.requested:
                self.requested = True
                for pid in self.clis:
                    self._try_suspend(pid)
                    if not self.requested:
                        break
                self._acknowledge()
            elif action == "continue" and self.requested:
                self._resume_clis()
                if self.paused_since is not None:
                    self.paused_seconds += time.monotonic() - self.paused_since
                self.paused_since = None
                self.requested = self.acknowledged = False
                self.emit({"type": "worker_state", "state": "running"})
                self.condition.notify_all()

    def checkpoint(self):
        with self.condition:
            if self.requested:
                ident = get_ident()
                self.waiting.add(ident)
                try:
                    self._acknowledge()
                    self.condition.wait_for(lambda: not self.requested)
                finally:
                    self.waiting.discard(ident)

    def active_clock(self):
        with self.condition:
            return (self.paused_since or time.monotonic()) - self.paused_seconds


# Each managed turn has a dedicated interpreter, shared by its LangGraph threads.
gate = None


def checkpoint():
    if gate is not None:
        gate.checkpoint()


def controlled_node(func):
    @wraps(func)
    def node(*args, **kwargs):
        if gate is None:
            return func(*args, **kwargs)
        ident = get_ident()
        with gate.condition:
            gate.checkpoint()
            gate.steps.add(ident)
        try:
            return func(*args, **kwargs)
        finally:
            with gate.condition:
                gate.steps.discard(ident)
                gate._acknowledge()
    return node


@contextmanager
def controlled_cli(proc):
    if gate is None:
        yield
        return
    with gate.condition:
        gate.clis[proc.pid] = get_ident()
        if gate.requested:
            gate._try_suspend(proc.pid)
            gate._acknowledge()
    try:
        yield
    finally:
        with gate.condition:
            gate.clis.pop(proc.pid, None)


def active_clock():
    return gate.active_clock() if gate else time.monotonic()

def run_cli_with_timeout(cmd, *, cwd, env, timeout):
    if gate is None:
        return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    deadline = active_clock() + timeout
    with subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        with controlled_cli(proc):
            while True:
                try:
                    stdout, stderr = proc.communicate(timeout=0.5)
                    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
                except subprocess.TimeoutExpired:
                    if active_clock() >= deadline:
                        from core.copilot_runs import terminate_tree
                        terminate_tree(psutil.Process(proc.pid))
                        proc.wait()
                        raise
