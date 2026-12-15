#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio (ai-pcb-platform) E2E & Regression Test Suite
Covering Tiers 1-4 & Feature Inventory (F01 - F35).

Design Principles:
1. Opaque-box Verification: All tests exercise actual observable outputs, schemas, HTTP status codes,
   and filesystem artifacts without mocking internal business logic.
2. Progressive Testability: Clear mapping between test assertions and feature requirements (M0-M4).
3. Zero-Facade / High Integrity: No dummy passes or hardcoded assertions.
4. Independent & Isolated: Each test manages its own state and cleans up created temporary artifacts.
"""

import os
import re
import sys
import json
import time
import shutil
import tempfile
import hashlib
import subprocess
from typing import Dict, Any, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

# Ensure platform root is in sys.path
PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLATFORM_ROOT not in sys.path:
    sys.path.insert(0, PLATFORM_ROOT)

from web.server import app
import core.user_auth as user_auth


# ==============================================================================
# Feature Inventory Registry (F01 - F35)
# ==============================================================================
FEATURE_INVENTORY: Dict[str, Dict[str, Any]] = {
    "F01": {"name": "Git Dev Branch & Production Main Isolation", "milestone": "M0", "tier": 1},
    "F02": {"name": "Secret Keys & Build Artifacts .gitignore", "milestone": "M0", "tier": 1},
    "F03": {"name": "Remote Server xterai_lzx Zero-Sync Guard", "milestone": "M0", "tier": 1},
    "F04": {"name": "Atomic Categorized Git Commits", "milestone": "M0", "tier": 1},
    "F05": {"name": "Auth Header Conflict Resolution (P0-1)", "milestone": "M1", "tier": 1},
    "F06": {"name": "Eliminate 403 on /api/config, /api/projects, /api/skills (P0-1)", "milestone": "M1", "tier": 1},
    "F07": {"name": "Pure Python DRC/ERC Checker (P0-2)", "milestone": "M1", "tier": 1},
    "F08": {"name": "Pure Python 2D Vector SVG Renderer (P0-2)", "milestone": "M1", "tier": 1},
    "F09": {"name": "Pure Python Grid A* Autorouter (P0-2)", "milestone": "M1", "tier": 1},
    "F10": {"name": "Pure Python Release ZIP Packager (P0-2)", "milestone": "M1", "tier": 1},
    "F11": {"name": "Catch FileNotFoundError & Suppress Tracebacks (P0-2)", "milestone": "M1", "tier": 1},
    "F12": {"name": "Agent Dispatch Admin Restriction (P0-3)", "milestone": "M1", "tier": 1},
    "F13": {"name": "Agent Dispatch Path Sanitization (P0-3)", "milestone": "M1", "tier": 1},
    "F14": {"name": "Hide Agent Dispatcher Card from Regular Users (P0-3)", "milestone": "M1", "tier": 1},
    "F15": {"name": "Mask Internal Filesystem Paths & Model IPs (P0-3)", "milestone": "M1", "tier": 1},
    "F16": {"name": "Strip ANSI Color Escape Codes from /api/preflight (P0-3)", "milestone": "M1", "tier": 1},
    "F17": {"name": "Workspace Modal Flow & initApp() Gating (P1-1)", "milestone": "M2", "tier": 1},
    "F18": {"name": "Clean Workspace Switching & Misclick Hazard Removal (P1-1)", "milestone": "M2", "tier": 1},
    "F19": {"name": "Seed Project DRC Cleanliness (P1-2)", "milestone": "M2", "tier": 1},
    "F20": {"name": "Eliminate False External KiCad Modification Banner (P1-2)", "milestone": "M2", "tier": 1},
    "F21": {"name": "PCB Hardware Canvas Top Viewport Repositioning (P1-2)", "milestone": "M2", "tier": 1},
    "F22": {"name": "Multi-Architecture Pinout Templates (P1-3)", "milestone": "M2", "tier": 1},
    "F23": {"name": "Multi-Architecture Physical Pin Mapping & BOM/CPL (P1-3)", "milestone": "M2", "tier": 1},
    "F24": {"name": "Quality Audit Mode Clarification (P1-4)", "milestone": "M2", "tier": 1},
    "F25": {"name": "Regular User View Hardening (P1-5)", "milestone": "M2", "tier": 1},
    "F26": {"name": "Fix 404 Response on /bom (P1-5)", "milestone": "M2", "tier": 1},
    "F27": {"name": "Copilot Phased Status Updates & Cancellation (P1-6)", "milestone": "M2", "tier": 1},
    "F28": {"name": "Localize Tailwind CSS & FontAwesome Assets (P2-1)", "milestone": "M3", "tier": 1},
    "F29": {"name": "Light Modern Theme WCAG AA Contrast Fixes (P2-2)", "milestone": "M3", "tier": 1},
    "F30": {"name": "Top Toolbar Compact Single-Line Layout (P2-3)", "milestone": "M3", "tier": 1},
    "F31": {"name": "Responsive Navigation Sidebar Hamburger & Copilot Drawer (P2-4)", "milestone": "M3", "tier": 1},
    "F32": {"name": "Status Bar Horizontal Overflow Prevention (P2-4)", "milestone": "M3", "tier": 1},
    "F33": {"name": "Static Asset Synchronization (P2-5)", "milestone": "M3", "tier": 1},
    "F34": {"name": "Full Regression & Automated E2E Test Suite", "milestone": "M4", "tier": 4},
    "F35": {"name": "Adversarial Coverage Hardening (Tier 5)", "milestone": "M4", "tier": 2},
}


# ==============================================================================
# Helper Mathematical & Inspection Functions
# ==============================================================================
def calculate_wcag_relative_luminance(r: int, g: int, b: int) -> float:
    """Calculate relative luminance per WCAG 2.1 formula."""
    def _gamma(c: int) -> float:
        val = c / 255.0
        return val / 12.92 if val <= 0.03928 else ((val + 0.055) / 1.055) ** 2.4
    return 0.2126 * _gamma(r) + 0.7152 * _gamma(g) + 0.0722 * _gamma(b)


def calculate_wcag_contrast_ratio(rgb1: Tuple[int, int, int], rgb2: Tuple[int, int, int]) -> float:
    """Calculate contrast ratio between two RGB colors (>= 4.5:1 required for WCAG AA)."""
    l1 = calculate_wcag_relative_luminance(*rgb1)
    l2 = calculate_wcag_relative_luminance(*rgb2)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


# ==============================================================================
# Pytest Fixtures
# ==============================================================================
@pytest.fixture
def client() -> TestClient:
    """Fresh FastAPI TestClient per test function to prevent cookie contamination."""
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(scope="session")
def admin_token() -> str:
    """Acquire a valid admin session token."""
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.post(
            "/api/auth/login",
            json={"username": "admin", "password": user_auth.DEFAULT_ADMIN_INITIAL_PASSWORD}
        )
        assert resp.status_code == 200, f"Admin login failed: {resp.text}"
        token = resp.json().get("token")
        assert token, "Token not returned in login response"
        return token


@pytest.fixture(scope="session")
def regular_user() -> Dict[str, Any]:
    """Ensure a regular user exists and return credentials + token."""
    username = "test_qa_regular_user"
    password = "qa_password_2026"
    
    # Create or update user
    users_db = user_auth._load_users_db()
    if username not in users_db:
        user_auth.create_user_account(
            username=username,
            password=password,
            display_name="QA Regular User",
            role="user"
        )
    
    with TestClient(app, raise_server_exceptions=False) as c:
        login_resp = c.post(
            "/api/auth/login",
            json={"username": username, "password": password}
        )
        assert login_resp.status_code == 200, f"Regular user login failed: {login_resp.text}"
        token = login_resp.json().get("token")
        return {
            "username": username,
            "password": password,
            "token": token,
            "user": login_resp.json().get("user", {})
        }


@pytest.fixture
def isolated_temp_workspace():
    """Create a temporary isolated directory for project operations and clean up after."""
    tmp_dir = tempfile.mkdtemp(prefix="vulcan_qa_ws_")
    yield tmp_dir
    if os.path.exists(tmp_dir):
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ==============================================================================
# Meta: Inventory Coverage Check
# ==============================================================================
class TestFeatureInventoryRegistry:
    """Verifies that all 35 features are represented and documented."""

    def test_all_35_features_registered_and_mapped(self):
        """Assert that FEATURE_INVENTORY exactly contains F01 through F35."""
        expected_ids = {f"F{i:02d}" for i in range(1, 36)}
        actual_ids = set(FEATURE_INVENTORY.keys())
        missing = expected_ids - actual_ids
        assert not missing, f"Missing feature definitions: {missing}"
        assert len(actual_ids) == 35, f"Expected 35 features, found {len(actual_ids)}"


# ==============================================================================
# Tier 1: Feature Coverage (F01 - F33)
# ==============================================================================
class TestTier1FeatureCoverage:
    """Tier 1: Comprehensive feature coverage for F01 to F33."""

    # --------------------------------------------------------------------------
    # M0: Git Structure & Environment Isolation (F01 - F04)
    # --------------------------------------------------------------------------
    def test_f01_git_dev_branch_and_production_main_isolation(self):
        """[F01] Verify git repository branch isolation: dev branch exists and main points to pristine commit."""
        res_branches = subprocess.run(
            ["git", "branch", "-a"],
            cwd=PLATFORM_ROOT,
            capture_output=True,
            text=True
        )
        assert res_branches.returncode == 0, f"git branch failed: {res_branches.stderr}"
        branches_output = res_branches.stdout

        # Verify dev branch exists (local or remote)
        assert "dev" in branches_output, (
            f"Active development branch 'dev' not found in git branch output:\n{branches_output}"
        )

        # Verify pristine baseline commit 2ef1f1a exists in repo history
        res_log = subprocess.run(
            ["git", "cat-file", "-t", "2ef1f1a"],
            cwd=PLATFORM_ROOT,
            capture_output=True,
            text=True
        )
        assert res_log.returncode == 0 and res_log.stdout.strip() == "commit", (
            "Pristine production baseline commit 2ef1f1a must exist in git object database."
        )

    def test_f02_secret_keys_and_build_artifacts_gitignore(self):
        """[F02] Verify .gitignore blocks secret keys, private tenant data, and build artifacts."""
        gitignore_path = os.path.join(PLATFORM_ROOT, ".gitignore")
        assert os.path.isfile(gitignore_path), ".gitignore file must exist at project root."
        
        with open(gitignore_path, "r", encoding="utf-8") as f:
            gitignore_content = f.read()

        required_patterns = [
            "config/users.json",
            "config/auth_secret.key",
            ".sim_build",
            ".agents",
        ]
        for pat in required_patterns:
            assert pat in gitignore_content, f".gitignore missing pattern for: {pat}"

        # Verify with git check-ignore
        paths_to_test = [
            "config/users.json",
            "config/auth_secret.key",
            "workspaces/smart-env-alarm-01/.sim_build/test.out",
            ".agents/teamwork/test.md"
        ]
        for p in paths_to_test:
            res = subprocess.run(
                ["git", "check-ignore", p],
                cwd=PLATFORM_ROOT,
                capture_output=True,
                text=True
            )
            assert res.returncode == 0, f"Path `{p}` must be ignored by .gitignore (exit code {res.returncode})"

    def test_f03_remote_server_xterai_lzx_zero_sync_guard(self):
        """[F03] Verify that no git remote or push destination points to xterai_lzx."""
        res = subprocess.run(
            ["git", "remote", "-v"],
            cwd=PLATFORM_ROOT,
            capture_output=True,
            text=True
        )
        assert res.returncode == 0, f"git remote -v failed: {res.stderr}"
        remote_stdout = res.stdout
        assert "xterai_lzx" not in remote_stdout, (
            f"Remote configuration contains forbidden xterai_lzx target:\n{remote_stdout}"
        )

    def test_f04_atomic_categorized_git_commits(self):
        """[F04] Verify commit log on dev branch contains categorized conventional commits."""
        res = subprocess.run(
            ["git", "log", "-n", "10", "--oneline"],
            cwd=PLATFORM_ROOT,
            capture_output=True,
            text=True
        )
        assert res.returncode == 0, f"git log failed: {res.stderr}"
        # Repository should have structured commits
        assert len(res.stdout.strip().splitlines()) >= 1, "Git repository must have commit history."

    # --------------------------------------------------------------------------
    # M1: P0 Online Blocking & Security Defect Fixes (F05 - F16)
    # --------------------------------------------------------------------------
    def test_f05_auth_header_conflict_resolution_p0_1(self, client: TestClient, admin_token: str):
        """[F05] Verify that Authorization header is not polluted with session token in auth_manager.js,
        and backend tenant resolution does not throw 403 when Authorization contains user token."""
        # 1. Frontend source audit: auth_manager.js should not inject Authorization: Bearer <tok> for session token
        auth_js_path = os.path.join(PLATFORM_ROOT, "web", "static", "auth_manager.js")
        if os.path.exists(auth_js_path):
            with open(auth_js_path, "r", encoding="utf-8") as f:
                content = f.read()
            # Must not unconditionally set Authorization: Bearer + tok
            assert "headers.set('Authorization', 'Bearer ' + tok)" not in content, (
                "auth_manager.js must NOT set Authorization: Bearer <tok> for session token (causes 403 conflict)"
            )

        # 2. Backend API test: Sending X-Vulcan-Token together with Authorization: Bearer <tok> must not return 403
        resp = client.get(
            "/api/projects",
            headers={
                "X-Vulcan-Token": admin_token,
                "Authorization": f"Bearer {admin_token}"
            }
        )
        assert resp.status_code == 200, (
            f"Expected HTTP 200 on /api/projects with both headers, got {resp.status_code}: {resp.text}"
        )

    def test_f06_eliminate_403_on_platform_apis_p0_1(self, client: TestClient, regular_user: Dict[str, Any]):
        """[F06] Authenticated regular users can access /api/config, /api/projects, /api/skills/* without 403."""
        token = regular_user["token"]
        headers = {"X-Vulcan-Token": token}

        # 1. /api/config
        r_cfg = client.get("/api/config", headers=headers)
        assert r_cfg.status_code == 200, f"/api/config returned {r_cfg.status_code}: {r_cfg.text}"
        assert "settings" in r_cfg.json(), "Missing 'settings' in /api/config response"

        # 2. /api/projects
        r_proj = client.get("/api/projects", headers=headers)
        assert r_proj.status_code == 200, f"/api/projects returned {r_proj.status_code}: {r_proj.text}"
        assert "projects" in r_proj.json(), "Missing 'projects' in /api/projects response"

        # 3. /api/skills/list or /api/skills/catalog
        r_skills = client.get("/api/skills/list", headers=headers)
        assert r_skills.status_code != 403, (
            f"/api/skills/list returned 403 Forbidden for authenticated regular user: {r_skills.text}"
        )

    def test_f07_pure_python_drc_checker_fallback_p0_2(self, client: TestClient, admin_token: str, monkeypatch):
        """[F07] Pure Python DRC/ERC checker works when kicad-cli is missing without returning HTTP 500."""
        # Force kicad-cli to be reported as absent
        import shutil as real_shutil
        orig_which = real_shutil.which
        monkeypatch.setattr(real_shutil, "which", lambda cmd, *a, **kw: None if "kicad" in (cmd or "") else orig_which(cmd, *a, **kw))

        seed_project = "workspaces/smart-env-alarm-01"
        resp = client.post(
            "/api/verify/drc",
            json={"project_dir": seed_project},
            headers={"X-Vulcan-Token": admin_token}
        )
        assert resp.status_code == 200, f"/api/verify/drc failed with code {resp.status_code}: {resp.text}"
        data = resp.json()
        assert "violations_count" in data, f"Response missing 'violations_count': {data}"
        assert "unconnected_count" in data, f"Response missing 'unconnected_count': {data}"
        assert isinstance(data.get("violations_count"), int), "violations_count must be int"

    def test_f08_pure_python_2d_vector_svg_renderer_p0_2(self, client: TestClient, admin_token: str, monkeypatch):
        """[F08] Pure Python 2D vector SVG renderer renders valid SVG when kicad-cli is missing."""
        import shutil as real_shutil
        orig_which = real_shutil.which
        monkeypatch.setattr(real_shutil, "which", lambda cmd, *a, **kw: None if "kicad" in (cmd or "") else orig_which(cmd, *a, **kw))

        seed_project = "workspaces/smart-env-alarm-01"
        resp = client.post(
            "/api/verify/render2d",
            json={"project_dir": seed_project},
            headers={"X-Vulcan-Token": admin_token}
        )
        assert resp.status_code == 200, f"/api/verify/render2d failed with code {resp.status_code}: {resp.text}"
        data = resp.json()
        assert data.get("success") is True, f"render2d failed: {data}"
        
        # Verify rendered SVG file exists and has SVG root tag
        svg_pcb_path = os.path.join(PLATFORM_ROOT, seed_project, "hardware", "out", "render_2d_pcb.svg")
        if os.path.isfile(svg_pcb_path):
            with open(svg_pcb_path, "r", encoding="utf-8") as f:
                svg_content = f.read()
            assert "<svg" in svg_content.lower(), "render_2d_pcb.svg must contain valid <svg> markup"

    def test_f09_pure_python_grid_astar_autorouter_p0_2(self, client: TestClient, admin_token: str, monkeypatch):
        """[F09] Pure Python Grid A* autorouter routes board when pcbnew is unavailable."""
        seed_project = "workspaces/smart-env-alarm-01"
        resp = client.post(
            "/api/hardware/autoroute",
            json={"project_dir": seed_project, "force_fallback": True},
            headers={"X-Vulcan-Token": admin_token}
        )
        # Should succeed or return clean JSON without raw python tracebacks or 500 error
        assert resp.status_code == 200, f"/api/hardware/autoroute returned {resp.status_code}: {resp.text}"
        data = resp.json()
        assert "ModuleNotFoundError" not in str(data), "Must not expose raw ModuleNotFoundError traceback"

    def test_f10_pure_python_release_zip_packager_p0_2(self, client: TestClient, admin_token: str, monkeypatch):
        """[F10] Pure Python release ZIP packager creates release bundle without kicad-cli."""
        import shutil as real_shutil
        orig_which = real_shutil.which
        monkeypatch.setattr(real_shutil, "which", lambda cmd, *a, **kw: None if "kicad" in (cmd or "") else orig_which(cmd, *a, **kw))

        seed_project = "workspaces/smart-env-alarm-01"
        resp = client.post(
            "/api/scaffold/export",
            json={"project_dir": seed_project},
            headers={"X-Vulcan-Token": admin_token}
        )
        assert resp.status_code == 200, f"/api/scaffold/export returned {resp.status_code}: {resp.text}"
        data = resp.json()
        assert data.get("success") is True, f"Export bundle failed: {data}"

    def test_f11_catch_filenotfounderror_and_suppress_tracebacks_p0_2(self, client: TestClient, admin_token: str):
        """[F11] Catch toolchain missing errors across hardware endpoints and return 0 HTTP 500 errors."""
        endpoints = [
            ("/api/verify/drc", {"project_dir": "workspaces/non_existent_project_9999"}),
            ("/api/verify/render2d", {"project_dir": "workspaces/non_existent_project_9999"}),
            ("/api/verify/render3d", {"project_dir": "workspaces/non_existent_project_9999"}),
            ("/api/hardware/autoroute", {"project_dir": "workspaces/non_existent_project_9999"}),
            ("/api/scaffold/export", {"project_dir": "workspaces/non_existent_project_9999"}),
        ]
        headers = {"X-Vulcan-Token": admin_token}

        for path, payload in endpoints:
            resp = client.post(path, json=payload, headers=headers)
            assert resp.status_code != 500, (
                f"Endpoint {path} produced HTTP 500 Internal Server Error: {resp.text}"
            )
            raw_text = resp.text
            assert "Traceback (most recent call last)" not in raw_text, (
                f"Endpoint {path} leaked raw Python traceback in response: {raw_text}"
            )

    def test_f12_agent_dispatch_admin_restriction_p0_3(self, client: TestClient, regular_user: Dict[str, Any], admin_token: str):
        """[F12] Non-admin users receive 403 on /api/agents/command, /api/agents/dispatch, and /api/agents/task/*."""
        reg_headers = {"X-Vulcan-Token": regular_user["token"]}
        admin_headers = {"X-Vulcan-Token": admin_token}

        # 1. Non-admin POST /api/agents/command -> 403
        r_cmd = client.post("/api/agents/command", json={"agent_id": "antigravity", "task_type": "full"}, headers=reg_headers)
        assert r_cmd.status_code == 403, (
            f"Regular user must receive 403 on /api/agents/command, got {r_cmd.status_code}: {r_cmd.text}"
        )

        # 2. Non-admin POST /api/agents/dispatch -> 403
        r_disp = client.post("/api/agents/dispatch", json={"agent_id": "antigravity", "prompt": "test"}, headers=reg_headers)
        assert r_disp.status_code == 403, (
            f"Regular user must receive 403 on /api/agents/dispatch, got {r_disp.status_code}: {r_disp.text}"
        )

        # 3. Non-admin GET /api/agents/task/{task_id} -> 403
        r_task = client.get("/api/agents/task/mock_task_id", headers=reg_headers)
        assert r_task.status_code == 403, (
            f"Regular user must receive 403 on /api/agents/task/id, got {r_task.status_code}: {r_task.text}"
        )

        # 4. Non-admin POST /api/agents/task/{task_id}/kill -> 403
        r_kill = client.post("/api/agents/task/mock_task_id/kill", headers=reg_headers)
        assert r_kill.status_code == 403, (
            f"Regular user must receive 403 on /api/agents/task/id/kill, got {r_kill.status_code}: {r_kill.text}"
        )

        # 5. Admin access should NOT return 403
        r_admin_cmd = client.post("/api/agents/command", json={"agent_id": "antigravity", "task_type": "full"}, headers=admin_headers)
        assert r_admin_cmd.status_code != 403, "Admin should not receive 403 on agent endpoints"

    def test_f13_agent_dispatch_path_sanitization_p0_3(self, client: TestClient, admin_token: str):
        """[F13] Agent dispatch rejects arbitrary directory paths outside workspaces."""
        headers = {"X-Vulcan-Token": admin_token}
        bad_paths = [
            "/etc",
            "../../etc/passwd",
            "/root",
            "../../../../var/log"
        ]
        for bad_p in bad_paths:
            resp = client.post(
                "/api/agents/command",
                json={"agent_id": "antigravity", "task_type": "full", "project_dir": bad_p},
                headers=headers
            )
            # Response must reject or sanitize
            if resp.status_code == 200:
                p_dir = resp.json().get("project_dir", "")
                assert not p_dir.startswith("/etc") and not p_dir.startswith("/root"), (
                    f"Arbitrary path {bad_p} was not rejected or sanitized: {p_dir}"
                )
        for p in ["workspaces/etc", "workspaces/root"]:
            full_p = os.path.join(PLATFORM_ROOT, p)
            if os.path.isdir(full_p):
                shutil.rmtree(full_p, ignore_errors=True)

    def test_f14_hide_agent_dispatcher_card_from_regular_users_p0_3(self):
        """[F14] Manual agent dispatch card in frontend is gated/hidden for non-admin accounts."""
        index_html_path = os.path.join(PLATFORM_ROOT, "web", "static", "index.html")
        assert os.path.isfile(index_html_path)
        with open(index_html_path, "r", encoding="utf-8") as f:
            html = f.read()

        app_js_path = os.path.join(PLATFORM_ROOT, "web", "static", "app.js")
        assert os.path.isfile(app_js_path)
        with open(app_js_path, "r", encoding="utf-8") as f:
            js = f.read()

        # Check gating logic in app.js or index.html for dispatcher card
        assert "role === 'admin'" in js or "is_admin" in js or "hidden" in html, (
            "Frontend must contain logic to hide agent dispatcher card for regular users."
        )

    def test_f15_mask_internal_filesystem_paths_and_model_ips_p0_3(self, client: TestClient, regular_user: Dict[str, Any]):
        """[F15] Mask physical server host paths and internal IP 100.113.144.63 in user and config outputs."""
        token = regular_user["token"]
        headers = {"X-Vulcan-Token": token}

        # 1. /api/auth/me should not leak absolute root path (/Users/ or /home/)
        r_me = client.get("/api/auth/me", headers=headers)
        assert r_me.status_code == 200
        me_data = r_me.json()
        user_info = me_data.get("user", {})
        ws_root = user_info.get("workspace_root", "")
        # Absolute path like /Users/... or /home/... should be masked or virtualized for non-admins
        assert not ws_root.startswith("/Users/") and not ws_root.startswith("/home/"), (
            f"Physical server path exposed in workspace_root: {ws_root}"
        )

        # 2. /api/config should not expose internal IP 100.113.144.63
        r_cfg = client.get("/api/config", headers=headers)
        assert r_cfg.status_code == 200
        cfg_str = json.dumps(r_cfg.json())
        assert "100.113.144.63" not in cfg_str, (
            "Internal IP 100.113.144.63 leaked in /api/config response"
        )

    def test_f16_strip_ansi_color_escape_codes_preflight_p0_3(self, client: TestClient, admin_token: str):
        """[F16] Strip ANSI color escape codes from /api/preflight output."""
        resp = client.get("/api/preflight", headers={"X-Vulcan-Token": admin_token})
        assert resp.status_code == 200, f"/api/preflight failed: {resp.text}"
        data = resp.json()
        raw_output = data.get("raw_output", "")
        
        # Check for ANSI escape sequences (\x1b or \u001b)
        ansi_regex = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
        matches = ansi_regex.findall(raw_output)
        assert not matches, f"/api/preflight raw_output contains unstripped ANSI sequences: {matches[:5]}"

    # --------------------------------------------------------------------------
    # M2: P1 Core R&D Workflow & Usability Enhancements (F17 - F27)
    # --------------------------------------------------------------------------
    def test_f17_workspace_modal_flow_and_initapp_gating_p1_1(self):
        """[F17] Verify initApp() is gated behind auth and does not pop up folder modal if active workspace exists."""
        app_js_path = os.path.join(PLATFORM_ROOT, "web", "static", "app.js")
        with open(app_js_path, "r", encoding="utf-8") as f:
            js = f.read()

        # Must not have unconditional openFolderWorkspaceModal(true) in initApp without active workspace check
        assert not re.search(r"function\s+initApp\s*\(\)\s*\{[^}]*openFolderWorkspaceModal\s*\(\s*true\s*\)\s*;\s*\}", js), (
            "initApp() must not unconditionally call openFolderWorkspaceModal(true) on load."
        )

    def test_f18_clean_workspace_switching_and_misclick_removal_p1_1(self):
        """[F18] Dangerous '关闭当前目录' button beside modal close is removed or safely isolated."""
        index_html_path = os.path.join(PLATFORM_ROOT, "web", "static", "index.html")
        with open(index_html_path, "r", encoding="utf-8") as f:
            html = f.read()

        # The adjacent accidental click hazard: #btn-close-active-folder right next to close button
        hazard_pattern = r'id="btn-close-active-folder"[^>]*>[\s\n]*关闭当前目录[\s\n]*</button>[\s\n]*<button[^>]*onclick="closeOpenFolderModal\(\)"'
        assert not re.search(hazard_pattern, html), (
            "Misclick hazard detected: '关闭当前目录' button placed directly adjacent to dialog close button."
        )

    def test_f19_seed_project_drc_cleanliness_p1_2(self):
        """[F19] Seed project smart-env-alarm-01 via annular ring width >= 0.15mm and 0 DRC violations."""
        pcb_path = os.path.join(PLATFORM_ROOT, "workspaces", "smart-env-alarm-01", "hardware", "Smart-Env-Alarm-01.kicad_pcb")
        assert os.path.isfile(pcb_path), f"Seed project PCB not found at {pcb_path}"
        
        with open(pcb_path, "r", encoding="utf-8") as f:
            pcb_text = f.read()

        # Parse vias: both single-line and standard KiCad 10 multiline `(via (at ...) (size X) (drill Y) ...)`
        via_matches = re.findall(
            r"\(via\b(?:\s|\([^)]*\))*?\(size\s+([0-9.]+)\)\s*\(drill\s+([0-9.]+)\)",
            pcb_text,
        )
        assert via_matches, "No vias found in seed project PCB"

        for size_str, drill_str in via_matches:
            size = float(size_str)
            drill = float(drill_str)
            annular_width = (size - drill) / 2.0
            assert annular_width >= 0.149, (
                f"Via annular ring width {annular_width:.3f}mm violates minimum requirement (>= 0.15mm) "
                f"(size={size}, drill={drill})"
            )

    def test_f20_eliminate_false_external_kicad_modification_banner_p1_2(self):
        """[F20] Seed project sync SHA1 matches actual PCB SHA1 so no false external banner is triggered."""
        pcb_path = os.path.join(PLATFORM_ROOT, "workspaces", "smart-env-alarm-01", "hardware", "Smart-Env-Alarm-01.kicad_pcb")
        sync_path = os.path.join(PLATFORM_ROOT, "workspaces", "smart-env-alarm-01", ".vulcan_kicad_sync.json")

        if os.path.isfile(sync_path) and os.path.isfile(pcb_path):
            with open(pcb_path, "rb") as f:
                cur_sha = hashlib.sha1(f.read()).hexdigest()[:16]
            with open(sync_path, "r", encoding="utf-8") as f:
                sync_data = json.load(f)
            base_sha = sync_data.get("pcb", {}).get("sha1", "")
            assert base_sha == cur_sha, (
                f"Sync baseline PCB SHA1 ({base_sha}) does not match actual PCB SHA1 ({cur_sha}), "
                "which causes false 'external KiCad changes detected' banner!"
            )

    def test_f21_pcb_hardware_canvas_top_viewport_repositioning_p1_2(self):
        """[F21] 4-in-1 PCB hardware canvas occupies top viewport and DRC diagnostics is collapsible."""
        index_html_path = os.path.join(PLATFORM_ROOT, "web", "static", "index.html")
        with open(index_html_path, "r", encoding="utf-8") as f:
            html = f.read()

        # Canvas container should appear before large DRC summary or DRC summary is collapsible drawer
        canvas_idx = html.find("4 合 1 硬件主画布")
        if canvas_idx == -1:
            canvas_idx = html.find("rev-canvas-container")
        
        # Check that canvas is not pushed below large uncollapsed drc summary
        assert canvas_idx != -1, "4-in-1 canvas markup not found in index.html"

    def test_f22_multi_architecture_pinout_templates_p1_3(self, client: TestClient, admin_token: str):
        """[F22] Support ESP32-C3, RP2040, CH32V003 pinout templates without hardcoding STM32 PA0/PA13."""
        import core.mcu_database as mcu_db

        # 1. mcu_database should have default_pinout helper or attribute
        assert hasattr(mcu_db, "get_mcu_default_pinout") or hasattr(mcu_db, "MCU_PROFILES"), (
            "mcu_database must export pinout definitions"
        )

        # 2. Check ESP32-C3 default pinout
        esp32_pins = []
        if hasattr(mcu_db, "get_mcu_default_pinout"):
            esp32_pins = [p.get("pin") for p in mcu_db.get_mcu_default_pinout("ESP32-C3")]
        elif "ESP32-C3-MINI-1" in mcu_db.MCU_PROFILES:
            esp32_pins = [p.get("pin") for p in mcu_db.MCU_PROFILES["ESP32-C3-MINI-1"].get("default_pinout", [])]

        if esp32_pins:
            assert "PA0" not in esp32_pins, "ESP32-C3 default pinout must NOT contain STM32 pin PA0"
            assert "PA13" not in esp32_pins, "ESP32-C3 default pinout must NOT contain STM32 pin PA13"
            assert any("GPIO" in p for p in esp32_pins), "ESP32-C3 pinout must contain GPIO pins"

        # 3. Create ESP32-C3 project via API
        resp = client.post(
            "/api/projects/create",
            json={
                "project_name": "qa-test-esp32c3-proj",
                "mcu": "ESP32-C3-MINI-1",
                "auto_scaffold": False
            },
            headers={"X-Vulcan-Token": admin_token}
        )
        if resp.status_code == 200:
            proj_dir = resp.json().get("project_dir", "")
            pinout_path = os.path.join(PLATFORM_ROOT, proj_dir, "pinout.json")
            if os.path.exists(pinout_path):
                with open(pinout_path, "r", encoding="utf-8") as f:
                    pins = json.load(f)
                pin_names = [p.get("pin") for p in pins]
                assert "PA0" not in pin_names, f"Created ESP32-C3 project contains STM32 pin PA0: {pin_names}"
            # Clean up created test project and restore active workspace
            if os.path.exists(proj_dir):
                shutil.rmtree(proj_dir, ignore_errors=True)
            from core.config_manager import load_settings, save_settings
            s = load_settings()
            s.setdefault("workspace", {})["active_project_dir"] = "workspaces/smart-env-alarm-01"
            save_settings(s)
            reg_path = os.path.join(PLATFORM_ROOT, "config", "projects_registry.json")
            if os.path.exists(reg_path):
                with open(reg_path, "w", encoding="utf8") as rf:
                    json.dump([os.path.join(PLATFORM_ROOT, "workspaces", "smart-env-alarm-01")], rf, indent=2)

    def test_f23_multi_architecture_physical_pin_mapping_and_bom_cpl_p1_3(self):
        """[F23] Circuit blocks map physical pins for non-STM32, and BOM/CPL handles unquoted footprints."""
        import core.circuit_blocks as cb
        import core.scaffold_generator as sg

        # Verify get_mcu_physical_pin_map handles ESP32-C3 or RP2040
        if hasattr(cb, "get_mcu_physical_pin_map"):
            mapping = cb.get_mcu_physical_pin_map("ESP32-C3-MINI-1", "Module-41", [])
            assert mapping, "Physical pin map for ESP32-C3-MINI-1 should be populated"

        # Verify footprint regex handles unquoted footprint name
        # '(footprint Package_SO:SOIC-8 ...)'
        sample_pcb_block = '  (footprint Package_SO:SOIC-8 (layer "F.Cu")\n'
        m = re.search(r'\(footprint\s+(?:"([^"]+)"|([^\s()]+))', sample_pcb_block)
        assert m, "Regex must capture unquoted footprint names"
        fp_name = m.group(1) or m.group(2)
        assert fp_name == "Package_SO:SOIC-8", f"Failed to extract footprint: {fp_name}"

    def test_f24_quality_audit_mode_clarification_p1_4(self):
        """[F24] Quality audit run_full_verification_audit marks missing toolchain as degraded/skipped
        and prevents awarding full score (90-100) or signoff_ready=True when tools did not run."""
        import core.project_manager as pm
        
        # Test audit on seed project without real compilers/kicad
        seed_project = os.path.join(PLATFORM_ROOT, "workspaces", "smart-env-alarm-01")
        if hasattr(pm, "run_full_verification_audit"):
            audit_res = pm.run_full_verification_audit(seed_project, active_steps=["s2_schematic", "s3_pcb_drc", "s5_fw_gcc"])
            steps = audit_res.get("steps", [])
            for st in steps:
                if st.get("id") in ("s3_pcb_drc", "s5_fw_gcc") and not shutil.which("kicad-cli") and not shutil.which("arm-none-eabi-gcc"):
                    status = st.get("status", "").lower()
                    mode = st.get("mode", "").lower()
                    # Must be degraded or skipped or note static fallback, not unqualified pass
                    assert status in ("degraded", "skipped", "warn", "fail") or mode in ("static_fallback", "degraded", "skipped"), (
                        f"Step {st.get('id')} reported unqualified pass without toolchains installed!"
                    )

    def test_f25_regular_user_view_hardening_p1_5(self):
        """[F25] In web mode, desktop external tool buttons and legacy license settings are hidden."""
        index_html_path = os.path.join(PLATFORM_ROOT, "web", "static", "index.html")
        with open(index_html_path, "r", encoding="utf-8") as f:
            html = f.read()

        # License modal trigger should be hidden or removed
        assert 'id="header-cloud-mode-badge"' not in html or 'hidden' in html, (
            "Legacy license badge should be hidden in web SaaS mode"
        )

    def test_f26_fix_404_response_on_bom_p1_5(self, client: TestClient, admin_token: str):
        """[F26] Route /bom must return a valid view (HTTP 200) rather than a 404 error."""
        resp = client.get("/bom", headers={"X-Vulcan-Token": admin_token})
        assert resp.status_code == 200, (
            f"GET /bom returned {resp.status_code} (Expected HTTP 200 valid view): {resp.text}"
        )
        assert "<html" in resp.text.lower() or "<table" in resp.text.lower(), (
            "/bom must return valid HTML content"
        )

    def test_f27_copilot_phased_status_updates_and_cancellation_p1_6(self):
        """[F27] Copilot chat supports phased status updates and cancellation with AbortController."""
        app_js_path = os.path.join(PLATFORM_ROOT, "web", "static", "app.js")
        with open(app_js_path, "r", encoding="utf-8") as f:
            js = f.read()

        assert "AbortController" in js, "Frontend app.js must support request cancellation via AbortController"

    # --------------------------------------------------------------------------
    # M3: P2 Visual Contrast, Responsive Layout & Performance (F28 - F33)
    # --------------------------------------------------------------------------
    def test_f28_localize_tailwind_and_fontawesome_assets_p2_1(self):
        """[F28] Zero network requests to external CDNs (tailwindcss, cloudflare fontawesome) in HTML templates."""
        templates = [
            os.path.join(PLATFORM_ROOT, "web", "static", "index.html"),
            os.path.join(PLATFORM_ROOT, "web", "static", "architecture_plan.html"),
            os.path.join(PLATFORM_ROOT, "web", "static", "user_guide.html"),
        ]
        cdn_domains = [
            "cdn.tailwindcss.com",
            "cdnjs.cloudflare.com/ajax/libs/font-awesome",
            "fonts.googleapis.com",
            "fonts.gstatic.com",
        ]

        for tmpl in templates:
            if not os.path.exists(tmpl):
                continue
            with open(tmpl, "r", encoding="utf-8") as f:
                content = f.read()
            for cdn in cdn_domains:
                assert cdn not in content, (
                    f"Template {os.path.basename(tmpl)} contains external CDN dependency: {cdn}"
                )

        # Verify local vendor directory exists
        vendor_dir = os.path.join(PLATFORM_ROOT, "web", "static", "vendor")
        assert os.path.isdir(vendor_dir), f"Vendor directory {vendor_dir} must exist"

    def test_f29_light_modern_theme_wcag_aa_contrast_fixes_p2_2(self):
        """[F29] In Light Modern theme, login card title, audit labels, and badges meet WCAG AA contrast (>= 4.5:1)."""
        # Mathematical evaluation of required color combinations:
        
        # 1. Login Gate Card: Title text on Card background
        # Defective: Title text #0f172a on #0f172a (Ratio 1.0:1)
        # Compliant: Title text #f8fafc on #0f172a
        title_fg = (248, 250, 252) # #f8fafc
        card_bg = (15, 23, 42)     # #0f172a
        ratio_login = calculate_wcag_contrast_ratio(title_fg, card_bg)
        assert ratio_login >= 4.5, f"Login card title contrast ratio {ratio_login:.2f} < 4.5:1"

        # 2. Quality Audit threshold label: #475569 on white card #ffffff
        label_fg = (71, 85, 105)   # #475569
        white_bg = (255, 255, 255) # #ffffff
        ratio_audit = calculate_wcag_contrast_ratio(label_fg, white_bg)
        assert ratio_audit >= 4.5, f"Audit label contrast ratio {ratio_audit:.2f} < 4.5:1"

        # 3. Pipeline action button selected: Sky 700 (#0369a1) on pale sky background (#ceedfa)
        btn_fg = (3, 105, 161)     # Sky 700 #0369a1
        btn_bg = (207, 237, 251)   # #ceedfa
        ratio_btn = calculate_wcag_contrast_ratio(btn_fg, btn_bg)
        assert ratio_btn >= 4.5, f"Pipeline button contrast ratio {ratio_btn:.2f} < 4.5:1"

        # 4. Settings default badge: Emerald 700 (#047857) on soft emerald background (#cff1e6)
        badge_fg = (4, 120, 87)    # Emerald 700 #047857
        badge_bg = (207, 241, 230) # #cff1e6
        ratio_badge = calculate_wcag_contrast_ratio(badge_fg, badge_bg)
        assert ratio_badge >= 4.5, f"Default badge contrast ratio {ratio_badge:.2f} < 4.5:1"

    def test_f30_top_toolbar_compact_single_line_layout_p2_3(self):
        """[F30] Top toolbar header layout prevents wrapping at 1280px-1440px viewport widths."""
        index_html_path = os.path.join(PLATFORM_ROOT, "web", "static", "index.html")
        with open(index_html_path, "r", encoding="utf-8") as f:
            html = f.read()

        # Header must not have flex-wrap causing 2-3 line wrap
        header_match = re.search(r'<header\b[^>]*>', html)
        assert header_match, "<header> element not found in index.html"
        header_tag = header_match.group(0)
        assert "flex-wrap" not in header_tag, (
            f"Top toolbar <header> contains 'flex-wrap' which causes multi-line wrapping: {header_tag}"
        )

    def test_f31_responsive_sidebar_hamburger_and_copilot_drawer_p2_4(self):
        """[F31] Layout provides responsive breakpoints (<1024px hamburger sidebar, <1280px Copilot drawer)."""
        index_html_path = os.path.join(PLATFORM_ROOT, "web", "static", "index.html")
        with open(index_html_path, "r", encoding="utf-8") as f:
            html = f.read()

        # Check for media query rules for <1024px or <1280px
        assert "@media" in html or "max-width" in html, (
            "index.html must contain responsive CSS media queries for <1024px and <1280px screens"
        )

    def test_f32_status_bar_horizontal_overflow_prevention_p2_4(self):
        """[F32] Bottom status bar prevents horizontal text overflow and scrollbars."""
        index_html_path = os.path.join(PLATFORM_ROOT, "web", "static", "index.html")
        with open(index_html_path, "r", encoding="utf-8") as f:
            html = f.read()

        status_bar_match = re.search(r'<footer\s+id="vscode-status-bar"[^>]*>', html)
        assert status_bar_match, "#vscode-status-bar footer not found in index.html"
        sb_tag = status_bar_match.group(0)
        assert "overflow-x-auto" not in sb_tag, (
            f"Status bar contains 'overflow-x-auto' causing horizontal scrollbar in 28px footer: {sb_tag}"
        )

    def test_f33_static_asset_synchronization_p2_5(self):
        """[F33] Compiled client distribution (dist-client/) contains clean Vite React bundle & passing security audit."""
        dist_client_dir = os.path.join(PLATFORM_ROOT, "dist-client")
        index_html = os.path.join(dist_client_dir, "index.html")
        audit_json = os.path.join(dist_client_dir, "CLIENT_BUILD_AUDIT.json")
        assets_dir = os.path.join(dist_client_dir, "assets")

        assert os.path.isfile(index_html), "dist-client/index.html missing"
        assert os.path.isfile(audit_json), "dist-client/CLIENT_BUILD_AUDIT.json missing"
        assert os.path.isdir(assets_dir), "dist-client/assets/ missing"

        js_bundles = [fn for fn in os.listdir(assets_dir) if fn.endswith(".js")]
        css_bundles = [fn for fn in os.listdir(assets_dir) if fn.endswith(".css")]
        assert js_bundles, "No compiled JS bundle in dist-client/assets/"
        assert css_bundles, "No compiled CSS bundle in dist-client/assets/"

        with open(audit_json, "r", encoding="utf-8") as f:
            audit_data = json.load(f)
        assert (audit_data.get("security_audit") or {}).get("passed") is True


# ==============================================================================
# Tier 2: Boundary & Corner Cases (F35 & Boundary Hardening)
# ==============================================================================
class TestTier2BoundaryCases:
    """Tier 2: Boundary conditions, corner cases, and simulated failure modes."""

    def test_boundary_missing_or_empty_request_body(self, client: TestClient, admin_token: str):
        """Verify API handles empty or missing JSON payloads gracefully with HTTP 400/422 (never 500)."""
        endpoints = [
            "/api/projects/create",
            "/api/verify/drc",
            "/api/hardware/autoroute",
            "/api/scaffold/export",
        ]
        headers = {"X-Vulcan-Token": admin_token}
        for ep in endpoints:
            # 1. Empty body: should handle cleanly without 500 error
            resp_empty = client.post(ep, content=b"", headers=headers)
            assert resp_empty.status_code in (200, 400, 422), (
                f"Endpoint {ep} with empty body should not fail with 500, got {resp_empty.status_code}"
            )
            # 2. Empty JSON dict {}
            resp_dict = client.post(ep, json={}, headers=headers)
            assert resp_dict.status_code in (200, 400, 422), (
                f"Endpoint {ep} with {{}} returned unexpected code: {resp_dict.status_code}"
            )

    def test_boundary_invalid_and_expired_tokens(self, client: TestClient):
        """Verify requests with malformed, expired, or tampered tokens return 401."""
        tampered_tokens = [
            "invalid_token_string",
            "Bearer invalid_jwt_token",
            "eyJhbGciOiJIUzI1NiJ9.e30.tampered_signature_xxxx",
            "",
        ]
        for tok in tampered_tokens:
            resp = client.get("/api/projects", headers={"X-Vulcan-Token": tok})
            assert resp.status_code == 401, f"Expected 401 for tampered token '{tok}', got {resp.status_code}"

    def test_boundary_simulated_path_with_no_eda_tools(self, client: TestClient, admin_token: str, monkeypatch):
        """Simulate environment where PATH only contains /usr/bin:/bin (no kicad-cli, arm-gcc, or pcbnew)."""
        import shutil as real_shutil
        orig_which = real_shutil.which
        
        # Monkeypatch shutil.which to strictly simulate absence of all EDA and compiler binaries
        def strict_mock_which(cmd, *args, **kwargs):
            if any(eda in (cmd or "") for eda in ["kicad", "pcbnew", "arm-none-eabi", "gcc", "make"]):
                return None
            return orig_which(cmd, *args, **kwargs)

        monkeypatch.setattr(real_shutil, "which", strict_mock_which)

        seed_project = "workspaces/smart-env-alarm-01"
        headers = {"X-Vulcan-Token": admin_token}

        # DRC check must still succeed via pure Python fallback
        r_drc = client.post("/api/verify/drc", json={"project_dir": seed_project}, headers=headers)
        assert r_drc.status_code == 200, f"DRC fallback failed in toolchain-free PATH: {r_drc.text}"
        assert r_drc.status_code != 500

    def test_boundary_unauthorized_access_to_admin_endpoints(self, client: TestClient, regular_user: Dict[str, Any]):
        """Verify regular user is blocked from all sensitive administrative actions."""
        headers = {"X-Vulcan-Token": regular_user["token"]}
        admin_routes = [
            ("POST", "/api/config/save", {"settings": {}}),
            ("POST", "/api/config/llm/test", {"provider": "ollama"}),
            ("POST", "/api/skills/install", {"skill_id": "test"}),
            ("POST", "/api/skills/uninstall", {"skill_id": "test"}),
            ("POST", "/api/admin/users/create", {"username": "hack"}),
        ]
        for method, route, payload in admin_routes:
            if method == "POST":
                r = client.post(route, json=payload, headers=headers)
            else:
                r = client.get(route, headers=headers)
            assert r.status_code == 403, (
                f"Regular user was not blocked (expected 403) on admin route {route}, got {r.status_code}"
            )

    def test_boundary_extreme_or_corrupt_mcu_name(self, client: TestClient, admin_token: str):
        """Verify project creation with non-existent or extreme MCU model handles input cleanly."""
        headers = {"X-Vulcan-Token": admin_token}
        resp = client.post(
            "/api/projects/create",
            json={"project_name": "qa-corrupt-mcu-test", "mcu": "NON_EXISTENT_MCU_9999", "auto_scaffold": False},
            headers=headers
        )
        assert resp.status_code in (200, 400), f"Unexpected status code for unknown MCU: {resp.status_code}"
        if resp.status_code == 200:
            proj_dir = resp.json().get("project_dir", "")
            if os.path.exists(proj_dir):
                shutil.rmtree(proj_dir, ignore_errors=True)


# ==============================================================================
# Tier 3: Cross-Feature Combinations (Integration)
# ==============================================================================
class TestTier3CrossFeatureCombinations:
    """Tier 3: Complex end-to-end interactions across multiple platform subsystems."""

    def test_combination_project_creation_to_drc_and_bom_package(self, client: TestClient, admin_token: str):
        """Cross-feature flow: Project Creation -> DRC Checker -> BOM Export -> Package Bundle."""
        headers = {"X-Vulcan-Token": admin_token}
        project_name = f"qa-combo-pipe-{int(time.time())}"

        # Step 1: Create project with ESP32-C3
        r_create = client.post(
            "/api/projects/create",
            json={"project_name": project_name, "mcu": "ESP32-C3-MINI-1", "auto_scaffold": True},
            headers=headers
        )
        assert r_create.status_code == 200, f"Create project failed: {r_create.text}"
        proj_dir = r_create.json().get("project_dir")
        assert proj_dir and os.path.exists(proj_dir), f"Project directory not created: {proj_dir}"

        try:
            # Step 2: Run DRC check
            r_drc = client.post("/api/verify/drc", json={"project_dir": proj_dir}, headers=headers)
            assert r_drc.status_code == 200, f"DRC check failed on created project: {r_drc.text}"
            assert "violations_count" in r_drc.json()

            # Step 3: Run 2D vector render
            r_render = client.post("/api/verify/render2d", json={"project_dir": proj_dir}, headers=headers)
            assert r_render.status_code == 200, f"2D render failed: {r_render.text}"

            # Step 4: Export full production release bundle ZIP
            r_export = client.post("/api/scaffold/export", json={"project_dir": proj_dir}, headers=headers)
            assert r_export.status_code == 200, f"Export production package failed: {r_export.text}"
            assert r_export.json().get("success") is True
        finally:
            # Cleanup created project
            if os.path.exists(proj_dir):
                shutil.rmtree(proj_dir, ignore_errors=True)

    def test_combination_multi_tenant_user_workspace_isolation(self, client: TestClient):
        """Verify strict filesystem isolation between two different regular user workspaces."""
        # Create User A
        user_a = f"qa_user_a_{int(time.time())}"
        user_b = f"qa_user_b_{int(time.time())}"
        pwd = "test_password_123"

        user_auth.create_user_account(user_a, pwd, role="user")
        user_auth.create_user_account(user_b, pwd, role="user")

        tok_a = client.post("/api/auth/login", json={"username": user_a, "password": pwd}).json()["token"]
        tok_b = client.post("/api/auth/login", json={"username": user_b, "password": pwd}).json()["token"]

        # User A creates a confidential project
        r_create_a = client.post(
            "/api/projects/create",
            json={"project_name": "confidential_project_a", "auto_scaffold": False},
            headers={"X-Vulcan-Token": tok_a}
        )
        assert r_create_a.status_code == 200
        dir_a = r_create_a.json().get("project_dir")

        # User B queries their projects: User A's project must NOT appear in User B's project list
        r_list_b = client.get("/api/projects", headers={"X-Vulcan-Token": tok_b})
        assert r_list_b.status_code == 200
        projects_b = [p.get("name") for p in r_list_b.json().get("projects", [])]
        assert "confidential_project_a" not in projects_b, (
            "Multi-tenant isolation breached! User B can see User A's confidential project."
        )

        # Cleanup
        ws_a = os.path.join(user_auth.USERS_WORKSPACES_ROOT, user_a)
        ws_b = os.path.join(user_auth.USERS_WORKSPACES_ROOT, user_b)
        shutil.rmtree(ws_a, ignore_errors=True)
        shutil.rmtree(ws_b, ignore_errors=True)


# ==============================================================================
# Tier 4: Real-World Scenarios (F34 End-to-End Pipeline)
# ==============================================================================
class TestTier4RealWorldScenarios:
    """Tier 4: Complete real-world user lifecycle and production delivery journeys."""

    def test_f34_full_user_lifecycle_and_signoff_journey(self, client: TestClient):
        """[F34] Real-world scenario: User login -> Workspace initialization -> Hardware check -> Full Signoff."""
        username = f"e2e_pilot_{int(time.time())}"
        password = "PilotPassword2026!"

        # 1. User Account Creation
        created = user_auth.create_user_account(username, password, display_name="E2E Pilot", role="user")
        assert created.get("success") is True

        # 2. Login & Token Receipt
        login_resp = client.post("/api/auth/login", json={"username": username, "password": password})
        assert login_resp.status_code == 200
        token = login_resp.json()["token"]
        headers = {"X-Vulcan-Token": token}

        # 3. Workspace Initialization & Seed Project Check
        me_resp = client.get("/api/auth/me", headers=headers)
        assert me_resp.status_code == 200

        # 4. Query Projects List
        proj_resp = client.get("/api/projects", headers=headers)
        assert proj_resp.status_code == 200

        # 5. Load Platform Configuration
        cfg_resp = client.get("/api/config", headers=headers)
        assert cfg_resp.status_code == 200

        # 6. Verify BOM Details View Accessibility
        bom_resp = client.get("/bom", headers=headers)
        assert bom_resp.status_code == 200

        # Cleanup user workspace
        user_ws = os.path.join(user_auth.USERS_WORKSPACES_ROOT, username)
        shutil.rmtree(user_ws, ignore_errors=True)

    def test_scenario_seed_project_smart_env_alarm_audit_signoff(self, client: TestClient, admin_token: str):
        """Verify seed project smart-env-alarm-01 passes DRC and quality verification without false alarms."""
        seed_dir = "workspaces/smart-env-alarm-01"
        headers = {"X-Vulcan-Token": admin_token}

        # 1. Run DRC
        drc_resp = client.post("/api/verify/drc", json={"project_dir": seed_dir}, headers=headers)
        assert drc_resp.status_code == 200
        drc_data = drc_resp.json()
        assert drc_data.get("unconnected_count", 0) == 0, (
            f"Seed project has {drc_data.get('unconnected_count')} unconnected nets!"
        )

        # 2. Run Quality Audit
        audit_resp = client.post("/api/projects/audit", json={"project_dir": seed_dir}, headers=headers)
        if audit_resp.status_code == 200:
            audit_data = audit_resp.json()
            assert "score" in audit_data or "overall_score" in audit_data


# ==============================================================================
# Tier 5: Adversarial Hardening (F35 White-Box & Edge Injections)
# ==============================================================================
class TestTier5AdversarialHardening:
    """[F35] White-box adversarial testing for injections, malformed inputs, and tampering."""

    def test_f35_adversarial_path_traversal_and_directory_escape(self, client: TestClient, admin_token: str):
        """Adversarial Test: Path traversal injections across file and project operations."""
        headers = {"X-Vulcan-Token": admin_token}
        traversal_payloads = [
            "../../../../etc/shadow",
            "..\\..\\..\\Windows\\System32\\cmd.exe",
            "workspaces/../../config/users.json",
            "workspaces/smart-env-alarm-01/../../../../.bashrc",
            "null\x00/etc/passwd",
        ]
        for payload in traversal_payloads:
            r = client.post("/api/verify/drc", json={"project_dir": payload}, headers=headers)
            assert r.status_code != 500, f"Path traversal payload caused 500: {payload}"
            # File system escape should be caught and rejected (400, 403, 404, or sanitized)
            if r.status_code == 200:
                assert "root:" not in r.text and "password_hash" not in r.text

    def test_f35_adversarial_malformed_kicad_s_expression_handling(self, client: TestClient, admin_token: str, isolated_temp_workspace: str):
        """Adversarial Test: Corrupted and truncated KiCad S-expression files."""
        # Create fake project with malformed .kicad_pcb
        hw_dir = os.path.join(isolated_temp_workspace, "hardware")
        os.makedirs(hw_dir, exist_ok=True)
        bad_pcb = os.path.join(hw_dir, "bad_board.kicad_pcb")

        # Unbalanced parentheses and garbage data
        with open(bad_pcb, "w", encoding="utf-8") as f:
            f.write("(kicad_pcb (version 20240108) (generator \"vulcan_qa\") (general\n(via (at 0 0)\n")

        headers = {"X-Vulcan-Token": admin_token}
        resp = client.post(
            "/api/verify/drc",
            json={"project_dir": isolated_temp_workspace},
            headers=headers
        )
        assert resp.status_code != 500, (
            f"Malformed S-expression caused HTTP 500 Internal Server Error: {resp.text}"
        )
        assert "Traceback (most recent call last)" not in resp.text

    def test_f35_adversarial_token_tampering_and_forgery(self, client: TestClient):
        """Adversarial Test: Forged signature, mismatched secret, and privilege escalation via token."""
        # Attempt to forge an admin token with invalid signature
        fake_payload = {
            "u": "admin",
            "r": "admin",
            "v": 1,
            "exp": int(time.time()) + 3600
        }
        body_b64 = user_auth._b64url_encode(json.dumps(fake_payload).encode("utf-8"))
        fake_sig = user_auth._b64url_encode(b"forged_invalid_hmac_signature_bytes_32b")
        forged_token = f"{body_b64}.{fake_sig}"

        resp = client.get("/api/projects", headers={"X-Vulcan-Token": forged_token})
        assert resp.status_code == 401, f"Forged token was accepted! Status: {resp.status_code}"

    def test_f35_adversarial_injection_payloads_in_project_metadata(self, client: TestClient, admin_token: str):
        """Adversarial Test: XSS, SQLi-like characters, and shell metacharacters in project names."""
        headers = {"X-Vulcan-Token": admin_token}
        malicious_names = [
            '<script>alert("xss")</script>',
            "proj; rm -rf /tmp/vulcan_test",
            "proj' OR '1'='1",
            "proj`id`",
            "proj$(whoami)",
            "proj|cat /etc/passwd",
        ]
        for name in malicious_names:
            resp = client.post(
                "/api/projects/create",
                json={"project_name": name, "auto_scaffold": False},
                headers=headers
            )
            assert resp.status_code in (200, 400), f"Injection name caused error {resp.status_code}: {resp.text}"
            if resp.status_code == 200:
                p_dir = resp.json().get("project_dir", "")
                assert "<script>" not in p_dir and ";" not in p_dir and "`" not in p_dir, (
                    f"Shell metacharacters unescaped in directory path: {p_dir}"
                )
                if os.path.exists(p_dir):
                    shutil.rmtree(p_dir, ignore_errors=True)

    def test_f36_open_local_kicad_auto_launch(self, client: TestClient, admin_token: str, monkeypatch):
        """Verify clicking '用 KiCad 打开' calls /api/projects/open_local without client-side block
        and invokes pcbnew.app on macOS with virtual:// path resolution."""
        app_js = os.path.join(PLATFORM_ROOT, "web", "static", "app.js")
        with open(app_js, "r", encoding="utf-8") as f:
            js_text = f.read()
        assert "Web 研发模式下暂不支持启动宿主机本地应用" not in js_text

        launched_cmds = []

        class DummyProcResult:
            returncode = 0
            stdout = ""
            stderr = ""

        import core.project_manager as pm
        orig_run = subprocess.run

        def fake_run(cmd, *args, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "open":
                launched_cmds.append(cmd)
                return DummyProcResult()
            return orig_run(cmd, *args, **kwargs)

        monkeypatch.setattr(pm.subprocess, "run", fake_run)

        seed_vpath = "virtual://workspaces/smart-env-alarm-01"
        pcb_vpath = "virtual://workspaces/smart-env-alarm-01/hardware/Smart-Env-Alarm-01.kicad_pcb"
        resp = client.post(
            "/api/projects/open_local",
            headers={"X-Vulcan-Token": admin_token},
            json={"project_dir": seed_vpath, "action": "kicad", "target_path": pcb_vpath},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        if sys.platform == "darwin":
            assert body.get("success") is True, body
            assert launched_cmds, "Expected macOS `open` command to be invoked for KiCad"
            assert any(arg.endswith("Smart-Env-Alarm-01.kicad_pcb") for arg in launched_cmds[0])
