"""Private worker entry point. The parent supplies the authorized turn over stdin."""
import json
import os
import sys
import threading


def resolve_runner(target):
    if target == "chat":
        from core.copilot_engine import stream_copilot_turn as runner
    elif target == "pro":
        from core.pro_workflow import stream_pro as runner
    elif target == "custom":
        from core.virgil_custom.graph import stream_custom_virgil_agent as runner
    elif target == "resume":
        from core.pcb_agent_graph import resume_virgil_agent as runner
    elif target == "custom_resume":
        from core.virgil_custom.graph import resume_custom_virgil_agent as runner
    else:
        raise ValueError("未知维吉尔任务类型")
    return runner


def main():
    # Reserve a private event pipe. Tool output and library prints go to server logs.
    events = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    from core import copilot_run_control as control
    from core.user_auth import set_current_user_ctx

    lock = threading.Lock()
    def emit(event):
        with lock:
            events.write(json.dumps(event, ensure_ascii=False) + "\n")
            events.flush()

    commands = os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0)
    with open(os.devnull, "rb") as devnull:
        os.dup2(devnull.fileno(), sys.stdin.fileno())
    job = json.loads(commands.readline())
    set_current_user_ctx(job["user"])
    control.gate = control.WorkerGate(emit)

    def read_controls():
        for line in commands:
            control.gate.control(line.decode().strip())
        # Parent died or shut down. Also release suspended descendants.
        from core.copilot_runs import terminate_tree
        import psutil
        try:
            terminate_tree(psutil.Process())
        finally:
            if os.name == "posix" and os.getpgrp() == os.getpid():
                import signal
                os.killpg(os.getpid(), signal.SIGKILL)
            os._exit(1)

    threading.Thread(target=read_controls, daemon=True).start()
    try:
        runner = resolve_runner(job["target"])
        iterator = runner(**job["kwargs"])
        try:
            while True:
                control.checkpoint()
                event = next(iterator, None)
                if event is None:
                    break
                emit(event)
        finally:
            iterator.close()
    except Exception as exc:
        emit({"type": "error", "error": str(exc)})
    finally:
        events.close()


if __name__ == "__main__":
    main()
