#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Adversarial stress-test suite for Milestone M1 (Challenger 2).

Systematic empirical attacks against:
1. Pure-Python EDA fallbacks (malformed .kicad_pcb, 0 pads, missing files, corrupted S-expressions) -> 0 HTTP 500s.
2. Agent API endpoints (/api/agents/command, /api/agents/dispatch, /api/agents/task/*) RBAC & parameter injection.
3. ANSI stripping on /api/preflight.
4. config/settings.json line 20 API key sanitization & IP masking.
"""

import os
import re
import json
import shutil
import tempfile
import pytest
from typing import Dict, Any
from fastapi.testclient import TestClient

from web.server import app
from core import user_auth
from core.drc_engine import run_pure_python_drc, _extract_pcb_elements
from core.autorouter import run_pure_python_grid_astar_autoroute
from core.scaffold_generator import (
    _render_pcb_to_svg_pure_python,
    _render_sch_to_svg_pure_python,
    export_production_package,
    render_project_2d_svg,
)
from core.project_manager import _render_pcb_3d_fallback, render_project_3d

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def client() -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(scope="session")
def admin_token() -> str:
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.post(
            "/api/auth/login",
            json={"username": "admin", "password": user_auth.DEFAULT_ADMIN_INITIAL_PASSWORD}
        )
        assert resp.status_code == 200, f"Admin login failed: {resp.text}"
        token = resp.json().get("token")
        assert token, "Token not returned"
        return token


@pytest.fixture(scope="session")
def regular_user() -> Dict[str, Any]:
    username = "challenger_m1_regular_user"
    password = "challenger_password_2026"
    users_db = user_auth._load_users_db()
    if username not in users_db:
        user_auth.create_user_account(
            username=username,
            password=password,
            display_name="Challenger Regular User",
            role="user"
        )
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.post(
            "/api/auth/login",
            json={"username": username, "password": password}
        )
        assert resp.status_code == 200, f"Regular user login failed: {resp.text}"
        data = resp.json()
        return {"username": username, "token": data.get("token")}


# ==============================================================================
# Challenge Area 1: Attack Pure-Python EDA Fallbacks
# ==============================================================================
class TestAdversarialEDAFallbacks:
    """Attack EDA fallbacks with malformed, empty, corrupted, and 0-pad boards."""

    @pytest.fixture
    def malformed_pcb_workspace(self, tmp_path):
        """Create a temp workspace with various corrupted .kicad_pcb files."""
        ws = tmp_path / "test_workspace"
        hw = ws / "hardware"
        hw.mkdir(parents=True)
        out = hw / "out"
        out.mkdir(parents=True)

        files = {
            "empty.kicad_pcb": "",
            "truncated.kicad_pcb": "(kicad_pcb (version 20221018) (generator pcbnew) (general (thickness 1.6)",
            "unbalanced.kicad_pcb": "((((((kicad_pcb (version 20221018))))",
            "binary_garbage.kicad_pcb": "\x00\xff\xfe\x01\x80\x90\xaa\xbb\xcc",
            "not_sexpr.kicad_pcb": "This is completely invalid plaintext with no S-expressions.",
            "zero_pads.kicad_pcb": (
                '(kicad_pcb (version 20221018) (generator pcbnew)\n'
                '  (general (thickness 1.6))\n'
                '  (net 0 "")\n'
                '  (gr_line (start 10 10) (end 50 10) (layer "Edge.Cuts") (width 0.1))\n'
                '  (gr_line (start 50 10) (end 50 40) (layer "Edge.Cuts") (width 0.1))\n'
                '  (gr_line (start 50 40) (end 10 40) (layer "Edge.Cuts") (width 0.1))\n'
                '  (gr_line (start 10 40) (end 10 10) (layer "Edge.Cuts") (width 0.1))\n'
                ')'
            ),
            "single_pad.kicad_pcb": (
                '(kicad_pcb (version 20221018) (generator pcbnew)\n'
                '  (general (thickness 1.6))\n'
                '  (net 0 "")\n'
                '  (net 1 "VCC")\n'
                '  (footprint "Test:FP" (layer "F.Cu") (at 20 20)\n'
                '    (property "Reference" "R1")\n'
                '    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (net 1 "VCC"))\n'
                '  )\n'
                ')'
            ),
            "overlapping_pads.kicad_pcb": (
                '(kicad_pcb (version 20221018) (generator pcbnew)\n'
                '  (general (thickness 1.6))\n'
                '  (net 0 "")\n'
                '  (net 1 "NET1")\n'
                '  (net 2 "NET2")\n'
                '  (footprint "Test:FP1" (layer "F.Cu") (at 20 20)\n'
                '    (property "Reference" "U1")\n'
                '    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (net 1 "NET1"))\n'
                '  )\n'
                '  (footprint "Test:FP2" (layer "F.Cu") (at 20 20)\n'
                '    (property "Reference" "U2")\n'
                '    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (net 2 "NET2"))\n'
                '  )\n'
                ')'
            ),
        }

        for fname, content in files.items():
            fpath = hw / fname
            with open(fpath, "w", encoding="utf-8", errors="ignore") as f:
                f.write(content)

        return str(ws)

    def test_pure_python_drc_against_malformed_inputs(self, malformed_pcb_workspace):
        """Test run_pure_python_drc on empty, broken, truncated, and corrupted files."""
        ws = malformed_pcb_workspace
        hw = os.path.join(ws, "hardware")

        corrupted_files = [
            "empty.kicad_pcb",
            "truncated.kicad_pcb",
            "unbalanced.kicad_pcb",
            "binary_garbage.kicad_pcb",
            "not_sexpr.kicad_pcb",
            "zero_pads.kicad_pcb",
            "single_pad.kicad_pcb",
            "overlapping_pads.kicad_pcb",
            "nonexistent_file_9999.kicad_pcb",
        ]

        for fname in corrupted_files:
            fpath = os.path.join(hw, fname)
            res = run_pure_python_drc(fpath)
            assert isinstance(res, dict), f"run_pure_python_drc failed to return dict for {fname}"
            assert "violations_count" in res, f"Missing violations_count for {fname}: {res}"
            assert "unconnected_count" in res, f"Missing unconnected_count for {fname}: {res}"

    def test_pure_python_autorouter_against_malformed_inputs(self, malformed_pcb_workspace):
        """Test run_pure_python_grid_astar_autoroute on corrupted and edge-case boards."""
        ws = malformed_pcb_workspace
        hw = os.path.join(ws, "hardware")

        test_files = [
            "empty.kicad_pcb",
            "truncated.kicad_pcb",
            "zero_pads.kicad_pcb",
            "single_pad.kicad_pcb",
            "overlapping_pads.kicad_pcb",
            "nonexistent_file_9999.kicad_pcb",
        ]

        for fname in test_files:
            fpath = os.path.join(hw, fname)
            res = run_pure_python_grid_astar_autoroute(fpath)
            assert isinstance(res, dict), f"Autorouter did not return dict for {fname}"
            assert res.get("success") is True, f"Autorouter should gracefully succeed (0 pairs) for {fname}: {res}"

    def test_pure_python_svg_renderer_against_malformed_inputs(self, malformed_pcb_workspace, tmp_path):
        """Test _render_pcb_to_svg_pure_python with corrupted and 0-pad files."""
        ws = malformed_pcb_workspace
        hw = os.path.join(ws, "hardware")
        out_svg = str(tmp_path / "out.svg")

        for fname in ["empty.kicad_pcb", "truncated.kicad_pcb", "zero_pads.kicad_pcb", "nonexistent.kicad_pcb"]:
            fpath = os.path.join(hw, fname)
            # Should not raise exception
            ret = _render_pcb_to_svg_pure_python(fpath, out_svg)
            assert isinstance(ret, bool), f"Renderer should return bool for {fname}"

    def test_pure_python_3d_renderer_against_malformed_inputs(self, malformed_pcb_workspace, tmp_path):
        """Test _render_pcb_3d_fallback with corrupted and 0-pad files."""
        ws = malformed_pcb_workspace
        hw = os.path.join(ws, "hardware")
        top_img = str(tmp_path / "top.png")
        bot_img = str(tmp_path / "bot.png")

        for fname in ["empty.kicad_pcb", "truncated.kicad_pcb", "zero_pads.kicad_pcb", "nonexistent.kicad_pcb"]:
            fpath = os.path.join(hw, fname)
            # Should not raise uncaught exception
            ret = _render_pcb_3d_fallback(fpath, top_img, bot_img)
            assert isinstance(ret, bool), f"3D renderer should return bool for {fname}"

    def test_http_endpoints_zero_500_errors_on_malformed_pcb(
        self, client: TestClient, admin_token: str, malformed_pcb_workspace, monkeypatch
    ):
        """Send corrupted board requests to all hardware/verify endpoints and assert 0 HTTP 500s."""
        # Force kicad-cli absence to ensure pure-python fallbacks are exercised
        orig_which = shutil.which
        monkeypatch.setattr(shutil, "which", lambda cmd, *a, **kw: None if "kicad" in (cmd or "") else orig_which(cmd, *a, **kw))

        ws = malformed_pcb_workspace
        headers = {"X-Vulcan-Token": admin_token}

        endpoints = [
            "/api/verify/drc",
            "/api/verify/render2d",
            "/api/verify/render3d",
            "/api/hardware/autoroute",
            "/api/scaffold/export",
        ]

        test_payloads = [
            {"project_dir": ws, "pcb_path": os.path.join(ws, "hardware", "empty.kicad_pcb")},
            {"project_dir": ws, "pcb_path": os.path.join(ws, "hardware", "truncated.kicad_pcb")},
            {"project_dir": ws, "pcb_path": os.path.join(ws, "hardware", "zero_pads.kicad_pcb")},
            {"project_dir": ws, "pcb_path": os.path.join(ws, "hardware", "binary_garbage.kicad_pcb")},
            {"project_dir": ws, "pcb_path": "hardware/completely_missing_board.kicad_pcb"},
            {"project_dir": "workspaces/completely_missing_project_directory_404"},
            {"project_dir": ws, "pcb_path": ws},  # directory path passed as pcb_path
        ]

        for ep in endpoints:
            for payload in test_payloads:
                resp = client.post(ep, json=payload, headers=headers)
                assert resp.status_code != 500, (
                    f"HTTP 500 Internal Server Error encountered on endpoint {ep} with payload {payload}: {resp.text}"
                )
                assert "Traceback (most recent call last)" not in resp.text, (
                    f"Raw Python traceback leaked on endpoint {ep}: {resp.text}"
                )


# ==============================================================================
# Challenge Area 2: Probe Agent API Endpoints RBAC & Parameter Injection
# ==============================================================================
class TestAdversarialAgentEndpoints:
    """Probe agent endpoints with unauthorized users, nonexistent tasks, and injection vectors."""

    def test_unauthenticated_requests_denied(self, client: TestClient):
        """Unauthenticated requests must be rejected with 401 Unauthorized (never 200 or 500)."""
        endpoints = [
            ("POST", "/api/agents/command", {"agent_id": "antigravity"}),
            ("POST", "/api/agents/dispatch", {"agent_id": "antigravity", "prompt": "test"}),
            ("GET", "/api/agents/task/mock_id", None),
            ("POST", "/api/agents/task/mock_id/kill", None),
            ("GET", "/api/agents/task/nonexistent_task_id", None),
        ]
        for method, path, payload in endpoints:
            if method == "POST":
                resp = client.post(path, json=payload)
            else:
                resp = client.get(path)
            assert resp.status_code == 401, (
                f"Unauthenticated request to {path} must yield 401, got {resp.status_code}: {resp.text}"
            )

    def test_regular_user_forbidden_on_all_agent_endpoints(self, client: TestClient, regular_user: Dict[str, Any]):
        """Regular non-admin user must receive 403 Forbidden across all agent endpoints."""
        headers = {"X-Vulcan-Token": regular_user["token"]}

        endpoints = [
            ("POST", "/api/agents/command", {"agent_id": "antigravity"}),
            ("POST", "/api/agents/dispatch", {"agent_id": "antigravity", "prompt": "test"}),
            ("GET", "/api/agents/task/task_12345", None),
            ("POST", "/api/agents/task/task_12345/kill", None),
            ("GET", "/api/agents/task/nonexistent_id", None),
            ("POST", "/api/agents/task/nonexistent_id/kill", None),
            # Traversal attempts in task_id (URL-encoded to reach middleware)
            ("GET", "/api/agents/task/..%2F..%2Fetc%2Fpasswd", None),
            ("GET", "/api/agents/task/fake_id%00inject", None),
            ("GET", "/api/agents/task/' OR 1=1--", None),
        ]

        for method, path, payload in endpoints:
            if method == "POST":
                resp = client.post(path, json=payload, headers=headers)
            else:
                resp = client.get(path, headers=headers)
            assert resp.status_code == 403, (
                f"Regular user must receive 403 on {path}, got {resp.status_code}: {resp.text}"
            )

    def test_agent_parameter_injection_as_admin(self, client: TestClient, admin_token: str):
        """Admin attempting command/path injection must be safely sanitized without 500 errors."""
        headers = {"X-Vulcan-Token": admin_token}

        injection_payloads = [
            {"agent_id": "antigravity; rm -rf /", "task_type": "full"},
            {"agent_id": "antigravity && whoami", "task_type": "full"},
            {"agent_id": "$(id)", "task_type": "full"},
            {"agent_id": "antigravity", "task_type": "full; ls -la"},
            {"agent_id": "antigravity", "project_dir": "../../../../etc"},
            {"agent_id": "antigravity", "project_dir": "/etc/passwd"},
            {"agent_id": "antigravity", "project_dir": "/root/.ssh"},
            {"agent_id": "antigravity", "project_dir": "workspaces/safe\x00/../../etc"},
        ]

        for p in injection_payloads:
            r1 = client.post("/api/agents/command", json=p, headers=headers)
            assert r1.status_code != 500, f"/api/agents/command 500 on injection {p}: {r1.text}"

            # If project_dir is returned, it must not point to sensitive system dirs
            if r1.status_code == 200:
                p_dir = r1.json().get("project_dir", "")
                assert not p_dir.startswith("/etc") and not p_dir.startswith("/root"), (
                    f"Project dir not sanitized: {p_dir}"
                )

    def test_nonexistent_task_id_behavior(self, client: TestClient, admin_token: str):
        """Admin querying nonexistent task returns clean JSON or 404, never 500."""
        headers = {"X-Vulcan-Token": admin_token}
        resp = client.get("/api/agents/task/nonexistent_task_9999", headers=headers)
        assert resp.status_code != 500, f"Nonexistent task query gave 500: {resp.text}"


# ==============================================================================
# Challenge Area 3: Test ANSI Stripping on /api/preflight
# ==============================================================================
class TestAdversarialANSIStripping:
    """Stress test ANSI stripping logic on /api/preflight output."""

    def test_preflight_endpoint_returns_no_ansi(self, client: TestClient, admin_token: str):
        """Live /api/preflight call must return 200 and zero ANSI escape sequences."""
        headers = {"X-Vulcan-Token": admin_token}
        resp = client.get("/api/preflight", headers=headers)
        assert resp.status_code == 200, f"/api/preflight failed: {resp.text}"
        data = resp.json()
        raw = data.get("raw_output", "")

        # Any \x1b or \033 escape sequence is forbidden
        assert "\x1b" not in raw, f"Raw \\x1b found in preflight raw_output: {repr(raw)}"
        assert "\033" not in raw, f"Raw \\033 found in preflight raw_output: {repr(raw)}"

    def test_ansi_regex_coverage_stress(self):
        """Stress-test ANSI regex against edge case sequences (256-color, 24-bit, cursor codes)."""
        # The regex used in web/server.py line 451:
        # clean_output = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", res.stdout or "")
        regex = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")

        samples = [
            ("\x1b[31mRed\x1b[0m", "Red"),
            ("\x1b[1;32;40mGreen Bold\x1b[0m", "Green Bold"),
            ("\x1b[38;5;196m256 Color\x1b[0m", "256 Color"),
            ("\x1b[38;2;255;100;50mTrueColor\x1b[0m", "TrueColor"),
            ("\x1b[2KClearedLine", "ClearedLine"),
            ("\x1b[1ACursorUp", "CursorUp"),
        ]

        for original, expected in samples:
            cleaned = regex.sub("", original)
            assert cleaned == expected, f"Regex failed on {repr(original)}: got {repr(cleaned)}, expected {repr(expected)}"

        # Edge cases: sequences with '?' like \x1b[?25h (show cursor)
        cursor_show = "\x1b[?25h"
        cleaned_cursor = regex.sub("", cursor_show)
        # Note: if regex only has [0-9;]*, [?25h will NOT be stripped!
        # Check if cursor_show is stripped or preserved:
        cursor_stripped = (cleaned_cursor == "")
        # Record whether current server regex strips cursor mode:
        print(f"Cursor sequence \\x1b[?25h stripped: {cursor_stripped}")


# ==============================================================================
# Challenge Area 4: Verify config/settings.json Line 20 API Key & IP Masking
# ==============================================================================
class TestAdversarialSettingsAndMasking:
    """Verify config/settings.json line 20 API key sanitization and internal IP masking."""

    def test_settings_json_line_20_api_key_status(self):
        """Inspect config/settings.json line 20 for real credentials vs sanitized placeholder."""
        settings_path = os.path.join(PLATFORM_ROOT, "config", "settings.json")
        assert os.path.isfile(settings_path), "config/settings.json must exist"

        with open(settings_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

        assert len(lines) >= 20, f"settings.json has only {len(lines)} lines"
        line_20 = lines[19]  # 0-indexed line 19 is line 20

        print(f"settings.json line 20: {line_20.strip()}")

        # Check if line 20 contains an unsanitized API key
        # Worker claimed: "sanitized API key on line 20"
        is_empty_or_placeholder = (
            '"api_key": ""' in line_20
            or '"api_key": "EMPTY"' in line_20
            or '"api_key": "sk-placeholder' in line_20
            or '"api_key": "YOUR_API_KEY"' in line_20
            or 'sk-****' in line_20
        )

        has_potential_secret = "sk-aciekitzwdjxpefliugtuaukreaultwkojahbjfthbzjvoqn" in line_20

        # Assert whether line 20 is sanitized
        if has_potential_secret:
            pytest.fail(
                f"Defect: config/settings.json line 20 still contains raw key {line_20.strip()}! "
                "Worker M1 claimed it was sanitized, but it was not sanitized in git commit a4c73f3."
            )

    def test_internal_ip_100_113_144_63_masked_everywhere(self, client: TestClient, regular_user: Dict[str, Any]):
        """Verify internal IP 100.113.144.63 is masked in settings.json and API responses."""
        settings_path = os.path.join(PLATFORM_ROOT, "config", "settings.json")
        with open(settings_path, "r", encoding="utf-8") as f:
            content = f.read()
        assert "100.113.144.63" not in content, "Internal IP 100.113.144.63 found in config/settings.json"

        # Verify /api/config for regular user
        headers = {"X-Vulcan-Token": regular_user["token"]}
        resp = client.get("/api/config", headers=headers)
        assert resp.status_code == 200
        cfg_str = json.dumps(resp.json())
        assert "100.113.144.63" not in cfg_str, "Internal IP leaked in /api/config for regular user"

    def test_settings_json_dirty_active_project_dir_check(self):
        """Check if config/settings.json contains unintended dirty strings in active_project_dir."""
        settings_path = os.path.join(PLATFORM_ROOT, "config", "settings.json")
        with open(settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        active_dir = data.get("workspace", {}).get("active_project_dir", "")
        print(f"Current active_project_dir in settings.json: {active_dir}")
        assert "<script>" not in active_dir, (
            f"Dirty active_project_dir containing '<script>' found in config/settings.json: {active_dir}"
        )

    def test_regular_user_api_config_no_physical_path_leak(self, client: TestClient, regular_user: Dict[str, Any]):
        """Verify /api/config for regular users does not leak server host paths (/Users/... or /home/...)."""
        headers = {"X-Vulcan-Token": regular_user["token"]}
        resp = client.get("/api/config", headers=headers)
        assert resp.status_code == 200
        ws = resp.json().get("settings", {}).get("workspace", {})
        p_root = ws.get("projects_root", "")
        act_dir = ws.get("active_project_dir", "")
        
        assert not p_root.startswith("/Users/") and not p_root.startswith("/home/"), (
            f"Physical server path exposed in /api/config workspace.projects_root: {p_root}"
        )
        assert not act_dir.startswith("/Users/") and not act_dir.startswith("/home/"), (
            f"Physical server path exposed in /api/config workspace.active_project_dir: {act_dir}"
        )
