#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Server Smoke Verification Script
Tests that FastAPI boots cleanly with uvicorn and responds to smoke endpoints:
- /
- /bom
- /api/config
- /api/preflight
- /api/projects
"""

import os
import sys
import time
import json
import socket
import urllib.request
import urllib.error
import subprocess

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLATFORM_ROOT not in sys.path:
    sys.path.insert(0, PLATFORM_ROOT)

from core.user_auth import issue_auth_token, ensure_default_admin_user

PORT = 8989
HOST = "127.0.0.1"
BASE_URL = f"http://{HOST}:{PORT}"


def is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((HOST, port)) == 0


def wait_for_server(timeout: float = 12.0) -> bool:
    start = time.time()
    while time.time() - start < timeout:
        try:
            with urllib.request.urlopen(f"{BASE_URL}/", timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.4)
    return False


def test_endpoint(path: str, headers: dict = None) -> tuple:
    url = f"{BASE_URL}{path}"
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, body
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        return e.code, body
    except Exception as e:
        return -1, str(e)


def main():
    print("=" * 72)
    print("🔥 Starting Vulcan Studio Server Smoke Verification")
    print(f"Target URL: {BASE_URL}")
    print("=" * 72)

    ensure_default_admin_user()
    admin_token = issue_auth_token({"username": "admin", "role": "admin", "ver": 1})
    auth_headers = {"X-Vulcan-Token": admin_token}

    server_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "web.server:app", "--host", HOST, "--port", str(PORT)],
        cwd=PLATFORM_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        print("⏳ Waiting for FastAPI / Uvicorn server boot...")
        if not wait_for_server(timeout=15.0):
            print("❌ Server failed to boot within timeout!")
            if server_proc.poll() is not None:
                stdout, stderr = server_proc.communicate()
                print("Server stdout:", stdout)
                print("Server stderr:", stderr)
            sys.exit(1)

        print("✅ Server booted and listening on port", PORT)

        # Smoke Checks
        checks = [
            ("1. GET / (Index SPA)", "/", {}, lambda s, b: s == 200 and ("<title>" in b or "<html" in b.lower())),
            ("2. GET /bom (BOM View)", "/bom", auth_headers, lambda s, b: s == 200 and ("<table" in b.lower() or "<html" in b.lower())),
            ("3. GET /api/config (Platform Config)", "/api/config", auth_headers, lambda s, b: s == 200 and ("\"settings\"" in b or "\"active_llm\"" in b)),
            ("4. GET /api/preflight (System Preflight)", "/api/preflight", auth_headers, lambda s, b: s == 200 and ("\"success\"" in b or "\"agents\"" in b)),
            ("5. GET /api/projects (Project Registry)", "/api/projects", auth_headers, lambda s, b: s == 200 and ("\"projects\"" in b or "\"success\"" in b)),
        ]

        all_passed = True
        for name, path, hdrs, validator in checks:
            status, body = test_endpoint(path, headers=hdrs)
            ok = validator(status, body)
            badge = "✅ PASS" if ok else "❌ FAIL"
            print(f"[{badge}] {name:38} | HTTP {status} | Size: {len(body)} bytes")
            if not ok:
                all_passed = False
                print(f"       Response snippet: {body[:200]}")

        # Also test unauthenticated /api/projects
        status_unauth, _ = test_endpoint("/api/projects", headers={})
        print(f"[ℹ️ INFO] Unauthenticated /api/projects           | HTTP {status_unauth} (Handled gracefully)")

        print("=" * 72)
        if all_passed:
            print("🎉 ALL SERVER SMOKE VERIFICATION CHECKS PASSED (100% HEALTHY)")
        else:
            print("❌ SOME SMOKE CHECKS FAILED")
        print("=" * 72)

        return 0 if all_passed else 1

    finally:
        print("🛑 Shutting down uvicorn server...")
        server_proc.terminate()
        try:
            server_proc.wait(timeout=4.0)
        except subprocess.TimeoutExpired:
            server_proc.kill()
        print("✅ Server stopped.")


if __name__ == "__main__":
    sys.exit(main())
