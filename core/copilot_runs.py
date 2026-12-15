"""Single-server registry for owned Virgil jobs and their replayable SSE streams."""
import asyncio
import atexit
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import psutil


ROOT = Path(__file__).resolve().parents[1]
ACTIVE = {"running", "pausing", "paused", "resuming", "stopping"}


def terminate_tree(root):
    # Freeze before traversing so a terminating CLI cannot orphan a new EDA child.
    def visit(proc):
        try:
            proc.suspend()
            for child in proc.children():
                visit(child)
            proc.kill()
        except psutil.NoSuchProcess:
            pass
    if root.pid == os.getpid():
        for child in root.children():
            visit(child)
    else:
        visit(root)


class Run:
    def __init__(self, user, target, kwargs):
        self.id = uuid.uuid4().hex
        self.user = user
        self.owner = user["username"].lower()
        self.project = os.path.realpath(kwargs["project_dir"])
        self.module = kwargs.get("module", "pcb")
        self.message = kwargs.get("message", "")
        self.state = "running"
        self.finished_at = None
        self.completing = False
        self.lock = threading.RLock()
        self.log = tempfile.TemporaryFile()
        self.size = 0
        self.partial = []
        from core.copilot_engine import get_copilot_history
        self.previous_tail = get_copilot_history(self.project)[self.module][-1:]
        self.proc = subprocess.Popen([sys.executable, "-u", "-m", "core.copilot_run_worker"],
                                     cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     start_new_session=os.name == "posix")
        try:
            self.root = psutil.Process(self.proc.pid)
            job = {"target": target, "user": user, "kwargs": kwargs}
            self.proc.stdin.write(json.dumps(job).encode() + b"\n")
            self.proc.stdin.flush()
            self._state_event()
            threading.Thread(target=self._read, daemon=True).start()
        except BaseException:
            self.proc.kill()
            self.proc.wait()
            self.log.close()
            raise

    def describe(self):
        return {"run_id": self.id, "state": self.state, "module": self.module}

    def _append(self, event):
        self.log.seek(self.size)
        data = ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode()
        self.log.write(data)
        self.size += len(data)

    def _state_event(self):
        self._append({"type": "run_state", **self.describe()})

    def _read(self):
        terminal = None
        try:
            for line in self.proc.stdout:
                event = json.loads(line)
                with self.lock:
                    if self.state == "stopping":
                        continue
                    kind = event.get("type")
                    if kind == "worker_state":
                        state = event["state"]
                        if (self.state, state) in (("pausing", "paused"), ("resuming", "running")):
                            self.state = state
                            self._state_event()
                    elif kind == "control_error":
                        self.state = "running"
                        self._state_event()
                        self._append(event)
                    elif kind in ("done", "error", "approval_required"):
                        self.completing = True
                        terminal = event
                    else:
                        if kind == "delta":
                            self.partial.append(event.get("content", ""))
                        self._append(event)
        except (ValueError, OSError) as exc:
            terminal = {"type": "error", "error": f"维吉尔任务输出中断：{exc}"}
            self._kill()
        finally:
            self.proc.wait()
            try:
                self.proc.stdin.close()
            except BrokenPipeError:
                pass
            self.proc.stdout.close()
            with self.lock:
                if self.state == "stopping":
                    reply = "".join(self.partial).rstrip()
                    reply = (reply + "\n\n" if reply else "") + "本轮任务已停止。"
                    terminal = {"type": "stopped", "reply": reply}
                    try:
                        terminal["history"] = self._save_stopped(reply)
                    except Exception:
                        terminal["history_error"] = True
                    self.state = "stopped"
                else:
                    terminal = terminal or {"type": "error", "error": "维吉尔任务意外退出"}
                    self.state = "failed" if terminal["type"] == "error" else "finished"
                self.partial.clear()
                self._append(terminal)
                self.finished_at = time.monotonic()

    def _save_stopped(self, reply):
        from core.copilot_engine import get_copilot_history, _save_copilot_history
        from core.user_auth import set_current_user_ctx, reset_current_user_ctx
        token = set_current_user_ctx(self.user)
        try:
            history = get_copilot_history(self.project)
            msgs = history[self.module]
            stamp = time.strftime("%H:%M:%S")
            if self.message and (msgs[-1:] == self.previous_tail or not msgs or msgs[-1].get("role") != "user"):
                msgs.append({"role": "user", "content": self.message, "timestamp": stamp})
            msgs.append({"role": "assistant", "content": reply, "timestamp": stamp})
            _save_copilot_history(self.project, history, username=self.owner)
            return msgs
        finally:
            reset_current_user_ctx(token)

    def _kill(self):
        # Never address a stale/reused pid. The process group also covers shell pipelines.
        if self.root.is_running() and self.proc.poll() is None:
            try:
                terminate_tree(self.root)
            except (PermissionError, psutil.AccessDenied):
                if os.name != "posix":
                    raise
            finally:
                if os.name == "posix":
                    try:
                        os.killpg(self.proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def control(self, action):
        with self.lock:
            if self.completing or self.state not in ACTIVE or self.proc.poll() is not None:
                return self.describe()
            if action == "stop":
                self.state = "stopping"
                self._state_event()
                self._kill()
            elif (self.state, action) in (("running", "pause"), ("paused", "continue")):
                self.state = "pausing" if action == "pause" else "resuming"
                self._state_event()
                try:
                    self.proc.stdin.write((action + "\n").encode())
                    self.proc.stdin.flush()
                except (BrokenPipeError, ValueError):
                    pass  # The reader publishes the worker's terminal result.
            return self.describe()

    async def events(self):
        offset = 0
        heartbeat = time.monotonic()
        while True:
            with self.lock:
                self.log.seek(offset)
                chunk = self.log.read(min(65536, self.size - offset))
                offset += len(chunk)
                finished = self.finished_at is not None and offset == self.size
            if chunk:
                yield chunk
                heartbeat = time.monotonic()
            if finished:
                return
            if not chunk:
                if time.monotonic() - heartbeat >= 10:
                    yield b": keepalive\n\n"
                    heartbeat = time.monotonic()
                await asyncio.sleep(0.12)


class RunRegistry:
    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = {}

    def _prune(self):
        cutoff = time.monotonic() - 60
        self.jobs = {key: job for key, job in self.jobs.items()
                     if job.finished_at is None or job.finished_at >= cutoff}

    def active(self, owner, project):
        path = os.path.realpath(project)
        with self.lock:
            self._prune()
            return next((r for r in self.jobs.values() if r.owner == owner and r.project == path and r.finished_at is None), None)

    def start(self, user, target, kwargs):
        with self.lock:
            self._prune()
            path = os.path.realpath(kwargs["project_dir"])
            if any(r.owner == user["username"].lower() and r.project == path and r.finished_at is None for r in self.jobs.values()):
                raise ValueError("当前工程已有维吉尔任务，请先完成或停止该任务。")
            run = Run(user, target, kwargs)
            self.jobs[run.id] = run
            return run

    def owned(self, owner, run_id):
        with self.lock:
            self._prune()
            run = self.jobs.get(run_id)
            return run if run and run.owner == owner else None

    def shutdown(self):
        with self.lock:
            jobs = list(self.jobs.values())
        for job in jobs:
            job.control("stop")


runs = RunRegistry()
atexit.register(runs.shutdown)
