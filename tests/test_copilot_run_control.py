"""Run-control integration: real worker/CLI processes, no model traffic or PCB writes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from core import copilot_runs, user_auth


def until(check, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.03)
    pytest.fail("Timed out waiting for worker state")


@pytest.fixture
def fixture_worker(tmp_path, monkeypatch):
    wrapper = tmp_path / "fixture_worker.py"
    wrapper.write_text('''
import sys, time, subprocess
from pathlib import Path
from core import copilot_run_worker as worker
from core.copilot_run_control import controlled_cli, controlled_node, checkpoint

def turn(project_dir, message, **kwargs):
    project = Path(project_dir)
    from core.user_auth import get_current_user_ctx
    yield {"type":"phase","label":get_current_user_ctx()["username"]}
    if message == "safe step":
        @controlled_node
        def step():
            (project/"entered").touch()
            while not (project/"release").exists():
                time.sleep(.02)
        step()
        yield {"type":"delta","content":"first"}
        checkpoint()
        (project/"second").touch()
    else:
        # The tool starts a second process to exercise descendant control.
        child_code = """import sys, time, pathlib
p = pathlib.Path(sys.argv[1])
i = 0
while not (p / 'finish').exists():
    i += 1
    (p / 'ticks').write_text(str(i))
    time.sleep(.03)
"""
        cmd = [sys.executable, "-c", "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))",
               sys.executable, "-c", child_code, project_dir]
        with subprocess.Popen(cmd) as proc, controlled_cli(proc):
            yield {"type":"delta","content":"partial"}
            proc.wait()
    yield {"type":"done", "success":True, "reply":"complete"}

worker.resolve_runner = lambda target: turn
worker.main()
''')
    original = subprocess.Popen
    def start(args, *a, **kw):
        if args[1:] == ["-u", "-m", "core.copilot_run_worker"]:
            kw["env"] = {**os.environ, "PYTHONPATH": str(copilot_runs.ROOT)}
            args = [sys.executable, "-u", str(wrapper)]
        return original(args, *a, **kw)

    monkeypatch.setattr(copilot_runs.subprocess, "Popen", start)
    registry = copilot_runs.RunRegistry()
    monkeypatch.setattr(copilot_runs, "runs", registry)
    yield registry
    registry.shutdown()


@pytest.mark.parametrize("action", ["continue", "stop"])
def test_cli_controls_and_replay(fixture_worker, tmp_path, action):
    job = fixture_worker.start({"username":"owner","role":"user"}, "custom", {"project_dir":str(tmp_path), "message":"test"})
    ticks = tmp_path / "ticks"
    until(lambda: ticks.exists() and ticks.read_text())
    assert fixture_worker.owned("other", job.id) is None
    with pytest.raises(ValueError):
        fixture_worker.start(job.user, "chat", {"project_dir":str(tmp_path)})
    job.control("pause")
    until(lambda: job.state == "paused")
    count = ticks.read_text()
    time.sleep(.18)
    assert ticks.read_text() == count
    assert fixture_worker.active("owner", tmp_path) is job
    job.control(action)
    if action == "continue":
        until(lambda: ticks.read_text() != count)
        (tmp_path / "finish").touch()
    until(lambda: job.finished_at)
    assert job.state == ("finished" if action == "continue" else "stopped")
    if action == "stop":
        time.sleep(.15)
        assert ticks.read_text() == count
        assert job.control("continue")["state"] == "stopped"
        from core.copilot_engine import get_copilot_history
        assert get_copilot_history(str(tmp_path))["pcb"][-1]["content"].startswith("partial")
    import asyncio
    async def replay():
        return b"".join([chunk async for chunk in job.events()])
    events = [json.loads(line[6:]) for line in asyncio.run(replay()).splitlines() if line.startswith(b"data: ")]
    assert [e["label"] for e in events if e["type"] == "phase"] == ["owner"]
    assert any(e.get("state") == "paused" for e in events)
    assert events[-1]["type"] == ("done" if action == "continue" else "stopped")


def test_api_pause_at_safe_boundary_and_stop(fixture_worker, tmp_path):
    from fastapi.testclient import TestClient
    from web.server import app
    client = TestClient(app)
    user_auth.create_user_account("runcontrol", "TestPassword42")
    accounts = user_auth._load_users_db()
    auth = {"X-Vulcan-Token": user_auth.issue_auth_token(accounts["admin"])}
    other = {"X-Vulcan-Token": user_auth.issue_auth_token(accounts["runcontrol"])}
    # Admin workspaces are unrestricted in the local studio.
    project = str(tmp_path)
    payload = {"project_dir": project, "message": "safe step", "virgil_mode":"custom", "run_control":True}
    response = []
    stream = threading.Thread(target=lambda: response.append(client.post("/api/copilot/chat/stream", headers=auth, json=payload)))
    stream.start()
    try:
        until(lambda: (tmp_path / "entered").exists())
        info = client.get("/api/copilot/runs/active", params={"project_dir":project}, headers=auth).json()["run"]
        base = "/api/copilot/runs/" + info["run_id"]
        assert client.post(base+"/stop").status_code == 401
        assert client.post(base+"/stop", headers=other).status_code == 404
        assert client.get(base+"/events", headers=other).status_code == 404
        assert client.post("/api/copilot/sessions/new", headers=auth, json=payload).status_code == 409
        assert client.post(base+"/pause", headers=auth).json()["state"] == "pausing"
        (tmp_path / "release").touch()
        job = fixture_worker.owned("admin", info["run_id"])
        until(lambda: job.state == "paused")
        assert not (tmp_path / "second").exists()
        client.post(base+"/stop", headers=auth)
        stream.join(timeout=8)
        assert not stream.is_alive() and '"type": "stopped"' in response[0].text
        assert not (tmp_path / "second").exists()
    finally:
        fixture_worker.shutdown()
        stream.join(timeout=8)


def test_managed_custom_entry_waits_for_design_confirmation(tmp_path, monkeypatch):
    from core.virgil_custom.config import save_custom_model_route
    monkeypatch.setenv("TURBOPCB_DB_PATH", str(tmp_path / "models.db"))
    save_custom_model_route(dict(provider="openai", api_protocol="openai", model_name="fixture",
                                 base_url="http://127.0.0.1:1", api_key="test"))
    board = tmp_path / "board"
    board.mkdir()
    kwargs = dict(project_dir=str(board), message="设计一块 STM32 控制板", module="pcb",
                  username="tester", role="user", eda_mode="kicad")
    job = copilot_runs.runs.start({"username":"tester","role":"user"}, "custom", kwargs)
    try:
        until(lambda: job.finished_at, timeout=25)
        assert job.state == "finished"
        spec = json.loads((board / "hardware/requirement_spec.json").read_text())
        assert spec["status"] == "draft"
    finally:
        job.control("stop")


def test_stop_running_turn_leaves_other_project_running(fixture_worker, tmp_path):
    user = {"username": "owner", "role": "user"}
    jobs = []
    for name in ("first", "second"):
        project = tmp_path / name
        project.mkdir()
        jobs.append(fixture_worker.start(user, "chat", {"project_dir": str(project), "message": "work"}))
    first, second = jobs
    ticks = tmp_path / "second/ticks"
    until(lambda: (tmp_path / "first/ticks").exists() and ticks.exists())
    first.control("stop")
    until(lambda: first.state == "stopped")
    current = ticks.read_text()
    until(lambda: ticks.read_text() != current)
    (tmp_path / "second/finish").touch()
    until(lambda: second.state == "finished")
