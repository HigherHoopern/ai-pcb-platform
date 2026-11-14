#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Adversarial stress-test suite for Milestone M1 Iteration 2 (Challenger 3).

Empirical verification of commit 4ae7067 on branch dev:
1. Malformed and invalid PCB paths / directory inputs on /api/scaffold/export (0x 500 errors).
2. config/settings.json line 20 API key sanitization across all save_settings() triggers.
3. /api/config path virtualization & host path leak prevention (/Users/, /home/, server user).
4. Pure-Python EDA fallbacks and tenant auth regression-free stability.
"""

import os
import json
import shutil
import tempfile
import pytest
from typing import Dict, Any, List
from unittest.mock import patch
from fastapi.testclient import TestClient

from web.server import app
from core import user_auth, tenant_auth
from core.config_manager import load_settings, save_settings, resolve_llm_config, PLATFORM_ROOT, SETTINGS_FILE
from core.drc_engine import run_pure_python_drc
from core.autorouter import run_pure_python_grid_astar_autoroute
from core.scaffold_generator import (
    _render_pcb_to_svg_pure_python,
    _render_sch_to_svg_pure_python,
    export_production_package,
    export_jlcpcb_smt_files,
)
from core.project_manager import _render_pcb_3d_fallback

SEED_PROJECT_DIR = os.path.join(PLATFORM_ROOT, "workspaces", "smart-env-alarm-01")
SEED_PCB_PATH = os.path.join(SEED_PROJECT_DIR, "hardware", "Smart-Env-Alarm-01.kicad_pcb")
SEED_SCH_PATH = os.path.join(SEED_PROJECT_DIR, "hardware", "Smart-Env-Alarm-01.kicad_sch")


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
    username = "challenger_m1_3_user"
    password = "challenger_password_2026_m1_3"
    users_db = user_auth._load_users_db()
    if username not in users_db:
        user_auth.create_user_account(
            username=username,
            password=password,
            display_name="Challenger M1.3 Regular User",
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
# Suite 1: Malformed & Invalid PCB Paths and Directory Inputs on /api/scaffold/export
# ==============================================================================
class TestScaffoldExportAdversarialProbes:
    """Stress-test /api/scaffold/export with edge cases, directories, corrupted files, and traversals."""

    @pytest.fixture
    def scaffold_fixture_workspace(self, tmp_path):
        ws = tmp_path / "scaffold_ws"
        hw = ws / "hardware"
        hw.mkdir(parents=True)
        out = hw / "out"
        out.mkdir(parents=True)

        # 0-byte file
        (hw / "zero_byte.kicad_pcb").write_text("", encoding="utf-8")
        # Text file
        (hw / "readme.txt").write_text("Hello World", encoding="utf-8")
        # Broken sexpr
        (hw / "corrupt.kicad_pcb").write_text("(((((kicad_pcb", encoding="utf-8")
        # Subdirectory
        sub = hw / "sub_folder"
        sub.mkdir()
        # Binary garbage
        (hw / "garbage.bin").write_bytes(b"\x00\x01\x02\xff\xfe\xaa\xbb")

        return str(ws)

    def test_export_directory_as_pcb_path_returns_400(
        self, client: TestClient, admin_token: str, scaffold_fixture_workspace
    ):
        """Pass various directory paths as pcb_path: must return 400 and zero 500s."""
        ws = scaffold_fixture_workspace
        headers = {"X-Vulcan-Token": admin_token}

        dir_targets = [
            ws,                                    # workspace root dir
            os.path.join(ws, "hardware"),          # hardware subdir
            os.path.join(ws, "hardware", "out"),   # out subdir
            os.path.join(ws, "hardware", "sub_folder"),
            ".",
            "..",
            os.path.dirname(PLATFORM_ROOT),
        ]

        for d in dir_targets:
            resp = client.post(
                "/api/scaffold/export",
                json={"project_dir": ws, "pcb_path": d},
                headers=headers
            )
            assert resp.status_code == 400, (
                f"Directory passed as pcb_path {d} did not yield HTTP 400: got {resp.status_code}, text: {resp.text}"
            )
            data = resp.json()
            assert data.get("success") is False, f"Expected success=False for dir {d}: {data}"
            assert "error" in data, f"Expected error key in response for dir {d}: {data}"
            assert "Traceback" not in resp.text, f"Raw traceback leaked for dir {d}: {resp.text}"

    def test_export_corrupted_and_non_pcb_files_returns_clean_response(
        self, client: TestClient, admin_token: str, scaffold_fixture_workspace
    ):
        """Pass zero-byte, non-pcb, binary, or corrupted files: must not throw 500."""
        ws = scaffold_fixture_workspace
        hw = os.path.join(ws, "hardware")
        headers = {"X-Vulcan-Token": admin_token}

        test_files = [
            os.path.join(hw, "zero_byte.kicad_pcb"),
            os.path.join(hw, "readme.txt"),
            os.path.join(hw, "corrupt.kicad_pcb"),
            os.path.join(hw, "garbage.bin"),
            os.path.join(hw, "nonexistent_9999.kicad_pcb"),
            "nonexistent_relative.kicad_pcb",
        ]

        for tf in test_files:
            resp = client.post(
                "/api/scaffold/export",
                json={"project_dir": ws, "pcb_path": tf},
                headers=headers
            )
            assert resp.status_code in (200, 400), (
                f"Unexpected status code {resp.status_code} for file {tf}: {resp.text}"
            )
            assert resp.status_code != 500, f"HTTP 500 on file {tf}: {resp.text}"
            assert "Traceback" not in resp.text, f"Traceback leaked on file {tf}: {resp.text}"

    def test_export_extreme_payload_types(self, client: TestClient, admin_token: str):
        """Pass abnormal payload schemas (nulls, numbers, lists, empty dicts)."""
        headers = {"X-Vulcan-Token": admin_token}

        payloads = [
            {},
            {"project_dir": None, "pcb_path": None},
            {"project_dir": "", "pcb_path": ""},
            {"project_dir": 12345, "pcb_path": 67890},
            {"project_dir": ["invalid", "list"], "pcb_path": {"nested": "dict"}},
            {"project_dir": "../../../../etc", "pcb_path": "/etc/passwd"},
            {"project_dir": "workspaces/safe", "pcb_path": "\x00nullbyte.pcb"},
            {"project_dir": "workspaces/safe", "pcb_path": "board.kicad_pcb; echo hacked"},
        ]

        for p in payloads:
            resp = client.post("/api/scaffold/export", json=p, headers=headers)
            assert resp.status_code != 500, f"HTTP 500 on payload {p}: {resp.text}"
            assert "Traceback" not in resp.text, f"Traceback on payload {p}: {resp.text}"

    def test_export_unauthenticated_request_rejected(self, client: TestClient):
        """Unauthenticated request must be rejected with 401 Unauthorized."""
        resp = client.post(
            "/api/scaffold/export",
            json={"project_dir": "workspaces/smart-env-alarm-01", "pcb_path": SEED_PCB_PATH}
        )
        assert resp.status_code == 401, f"Expected 401 for unauthenticated export, got {resp.status_code}"

    def test_export_pure_python_path_with_no_kicad_tools(
        self, client: TestClient, admin_token: str, monkeypatch
    ):
        """Force complete absence of kicad-cli / pcbnew and verify export completes cleanly."""
        monkeypatch.setattr(shutil, "which", lambda cmd, *a, **kw: None)

        headers = {"X-Vulcan-Token": admin_token}
        resp = client.post(
            "/api/scaffold/export",
            json={"project_dir": SEED_PROJECT_DIR, "pcb_path": SEED_PCB_PATH},
            headers=headers
        )
        assert resp.status_code == 200, f"Export with seed project failed: {resp.text}"
        data = resp.json()
        assert data.get("success") is True, f"Export success is false: {data}"
        assert "export" in data, f"Missing export key: {data}"
        exp = data["export"]
        assert exp.get("success") is True, f"Export detail success false: {exp}"


# ==============================================================================
# Suite 2: Line 20 API Key Sanitization Across All save_settings() Invocations
# ==============================================================================
class TestSettingsApiKeySanitizationStability:
    """Stress-test settings.json line 20 API key persistence and sanitization."""

    def _read_settings_line_20(self) -> str:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()
        assert len(lines) >= 20, f"settings.json has only {len(lines)} lines"
        return lines[19].strip()

    def test_line_20_initially_empty_string(self):
        """Verify baseline settings.json line 20 contains empty string api_key."""
        line_20 = self._read_settings_line_20()
        assert line_20 == '"api_key": "",', (
            f"Expected line 20 to be '\"api_key\": \"\",', but found: {line_20}"
        )

    def test_save_settings_never_repopulates_siliconflow_api_key(self):
        """Call load_settings() then save_settings() multiple times and assert line 20 stays empty."""
        initial_line_20 = self._read_settings_line_20()
        assert initial_line_20 == '"api_key": "",'

        for i in range(5):
            current = load_settings()
            sf_key = current.get("llm", {}).get("providers", {}).get("siliconflow", {}).get("api_key")
            assert sf_key == "", f"Iteration {i}: load_settings returned non-empty siliconflow api_key: {sf_key}"
            save_settings(current)
            after_line_20 = self._read_settings_line_20()
            assert after_line_20 == '"api_key": "",', (
                f"Iteration {i}: save_settings polluted line 20: {after_line_20}"
            )

    def test_api_config_save_preserves_empty_api_key(self, client: TestClient, admin_token: str):
        """Trigger /api/config/save with various setting updates and assert line 20 remains empty."""
        headers = {"X-Vulcan-Token": admin_token}
        cfg_resp = client.get("/api/config", headers=headers)
        assert cfg_resp.status_code == 200
        settings = cfg_resp.json().get("settings", {})

        # Mutate a non-sensitive field
        settings.setdefault("eda", {})["preferred_router"] = "freerouting"
        save_resp = client.post("/api/config/save", json={"settings": settings}, headers=headers)
        assert save_resp.status_code == 200

        line_20 = self._read_settings_line_20()
        assert line_20 == '"api_key": "",', f"/api/config/save polluted line 20: {line_20}"

    def test_api_close_project_preserves_empty_api_key(self, client: TestClient, admin_token: str):
        """Trigger /api/projects/close and assert line 20 remains empty."""
        headers = {"X-Vulcan-Token": admin_token}
        resp = client.post(
            "/api/projects/close",
            headers=headers
        )
        assert resp.status_code == 200

        line_20 = self._read_settings_line_20()
        assert line_20 == '"api_key": "",', f"/api/projects/close polluted line 20: {line_20}"

    def test_api_copilot_clear_preserves_empty_api_key(self, client: TestClient, admin_token: str):
        """Trigger /api/copilot/clear and assert line 20 remains empty."""
        headers = {"X-Vulcan-Token": admin_token}
        resp = client.post(
            "/api/copilot/clear",
            json={"project_dir": SEED_PROJECT_DIR},
            headers=headers
        )
        assert resp.status_code == 200

        line_20 = self._read_settings_line_20()
        assert line_20 == '"api_key": "",', f"/api/copilot/clear polluted line 20: {line_20}"

    def test_resolve_llm_config_dynamic_runtime_resolution(self):
        """Verify resolve_llm_config does not mutate settings.json while resolving keys."""
        resolved = resolve_llm_config("req_distill")
        assert isinstance(resolved, dict)
        assert "provider_id" in resolved
        assert "api_key" in resolved

        # settings.json line 20 must remain empty
        line_20 = self._read_settings_line_20()
        assert line_20 == '"api_key": "",', f"resolve_llm_config mutated line 20: {line_20}"


# ==============================================================================
# Suite 3: Path Virtualization and Server Host Path Leak Prevention
# ==============================================================================
class TestPathVirtualizationAndLeakPrevention:
    """Verify /api/config returns virtualized paths and never leaks server physical paths."""

    def test_regular_user_api_config_has_virtualized_workspace_paths(
        self, client: TestClient, regular_user: Dict[str, Any]
    ):
        """Regular user /api/config response must show virtual:// paths for workspace."""
        headers = {"X-Vulcan-Token": regular_user["token"]}
        resp = client.get("/api/config", headers=headers)
        assert resp.status_code == 200
        data = resp.json()

        settings = data.get("settings", {})
        ws = settings.get("workspace", {})
        p_root = ws.get("projects_root", "")
        act_dir = ws.get("active_project_dir", "")

        assert p_root.startswith("virtual://"), (
            f"projects_root for regular user not virtualized: {p_root}"
        )
        assert act_dir.startswith("virtual://"), (
            f"active_project_dir for regular user not virtualized: {act_dir}"
        )
        assert not p_root.startswith("/Users/") and not p_root.startswith("/home/"), (
            f"Server host path exposed in projects_root: {p_root}"
        )
        assert not act_dir.startswith("/Users/") and not act_dir.startswith("/home/"), (
            f"Server host path exposed in active_project_dir: {act_dir}"
        )

        user_info = data.get("current_user", {})
        ws_root = user_info.get("workspace_root", "")
        assert ws_root.startswith("virtual://"), (
            f"current_user.workspace_root not virtualized: {ws_root}"
        )

    def test_unauthenticated_api_config_requires_auth(self, client: TestClient):
        """Unauthenticated /api/config must be rejected with 401 Unauthorized."""
        resp = client.get("/api/config")
        assert resp.status_code == 401, f"Expected 401 for unauthenticated /api/config, got {resp.status_code}"

    def test_virtual_path_roundtrip_resolution(
        self, client: TestClient, regular_user: Dict[str, Any]
    ):
        """Verify client sending virtual://workspaces/... back to server resolves correctly."""
        headers = {"X-Vulcan-Token": regular_user["token"]}

        # 1. Fetch user config to obtain virtual active project dir
        cfg = client.get("/api/config", headers=headers).json()
        virtual_pdir = cfg.get("settings", {}).get("workspace", {}).get("active_project_dir", "")
        assert virtual_pdir.startswith("virtual://workspaces"), f"Unexpected virtual path: {virtual_pdir}"

        # 2. Query project details using virtual path
        detail_resp = client.get(
            f"/api/projects/detail?project_dir={virtual_pdir}",
            headers=headers
        )
        assert detail_resp.status_code == 200, (
            f"Failed to query project detail with virtual path {virtual_pdir}: {detail_resp.text}"
        )
        detail_data = detail_resp.json()
        assert "detail" in detail_data, f"Detail data missing 'detail' key: {detail_data}"

    def test_tenant_cloud_masking_unit(self):
        """Directly test tenant_auth.mask_cloud_settings path virtualization logic."""
        sample_resp = {
            "settings": {
                "workspace": {
                    "projects_root": "/Users/zhenxian/Documents/XXG/Xter/projects/ai-pcb-platform/workspaces",
                    "active_project_dir": "/Users/zhenxian/Documents/XXG/Xter/projects/ai-pcb-platform/workspaces/smart-env-alarm-01",
                }
            }
        }
        masked = tenant_auth.mask_cloud_settings(
            sample_resp, {"tenant_id": "cust_1", "tier": "standard", "is_cloud_mode": True}
        )
        ws = masked["settings"]["workspace"]
        assert ws["projects_root"] == "virtual://workspaces", f"Failed to mask projects_root: {ws}"
        assert ws["active_project_dir"] == "virtual://workspaces/smart-env-alarm-01", f"Failed to mask active_project_dir: {ws}"


# ==============================================================================
# Suite 4: Pure-Python EDA Fallbacks and Tenant Auth Regressions
# ==============================================================================
class TestPurePythonEDAFallbacksAndTenantStability:
    """Verify core EDA fallbacks and auth flows execute without errors."""

    def test_seed_project_pure_python_drc(self):
        """run_pure_python_drc on seed board returns 0 violations and 0 unconnected."""
        assert os.path.isfile(SEED_PCB_PATH), f"Seed board not found at {SEED_PCB_PATH}"
        res = run_pure_python_drc(SEED_PCB_PATH)
        assert isinstance(res, dict)
        assert res.get("violations_count") == 0, f"Expected 0 DRC violations, got: {res}"
        assert res.get("unconnected_count") == 0, f"Expected 0 unconnected nets, got: {res}"

    def test_seed_project_pure_python_svg_renderer(self, tmp_path):
        """_render_pcb_to_svg_pure_python produces a valid SVG on seed board."""
        out_svg = str(tmp_path / "pcb.svg")
        ok = _render_pcb_to_svg_pure_python(SEED_PCB_PATH, out_svg)
        assert ok is True, "_render_pcb_to_svg_pure_python returned False"
        assert os.path.isfile(out_svg)
        with open(out_svg, "r", encoding="utf-8") as f:
            content = f.read()
        assert "<svg" in content and "</svg>" in content, "Invalid SVG output produced"

    def test_seed_project_pure_python_sch_renderer(self, tmp_path):
        """_render_sch_to_svg_pure_python produces a valid SVG on seed schematic."""
        out_svg = str(tmp_path / "sch.svg")
        ok = _render_sch_to_svg_pure_python(SEED_SCH_PATH, out_svg)
        assert ok is True, "_render_sch_to_svg_pure_python returned False"
        assert os.path.isfile(out_svg)
        with open(out_svg, "r", encoding="utf-8") as f:
            content = f.read()
        assert "<svg" in content and "</svg>" in content, "Invalid SVG output produced"

    def test_seed_project_pure_python_autorouter(self):
        """run_pure_python_grid_astar_autoroute executes and returns success."""
        res = run_pure_python_grid_astar_autoroute(SEED_PCB_PATH)
        assert isinstance(res, dict)
        assert res.get("success") is True, f"Autorouter failed: {res}"

    def test_seed_project_pure_python_3d_fallback(self, tmp_path):
        """_render_pcb_3d_fallback creates top and bottom PNG images."""
        top_png = str(tmp_path / "top.png")
        bot_png = str(tmp_path / "bot.png")
        ok = _render_pcb_3d_fallback(SEED_PCB_PATH, top_png, bot_png)
        assert ok is True, "_render_pcb_3d_fallback returned False"
        assert os.path.isfile(top_png) and os.path.getsize(top_png) > 0
        assert os.path.isfile(bot_png) and os.path.getsize(bot_png) > 0

    def test_seed_project_export_jlcpcb_smt(self):
        """export_jlcpcb_smt_files produces BOM and CPL files successfully."""
        res = export_jlcpcb_smt_files(SEED_PROJECT_DIR, SEED_PCB_PATH)
        assert isinstance(res, dict)
        assert res.get("success") is True, f"SMT export failed: {res}"
        assert "jlc_bom_path" in res and os.path.isfile(res["jlc_bom_path"])
        assert "jlc_cpl_path" in res and os.path.isfile(res["jlc_cpl_path"])

    def test_tenant_auth_dual_header_handling(self, client: TestClient, admin_token: str):
        """Test X-Vulcan-Token works when Authorization header is present with different data."""
        headers = {
            "X-Vulcan-Token": admin_token,
            "Authorization": "Bearer some_unrelated_upstream_token",
        }
        resp = client.get("/api/auth/me", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data.get("authenticated") is True
        assert data.get("user", {}).get("username") == "admin"
