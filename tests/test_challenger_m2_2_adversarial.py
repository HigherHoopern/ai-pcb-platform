#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Adversarial stress-test suite for Milestone M2 (Challenger 2).

Empirical verification of commit ac5e634 on branch dev:
1. Copilot cancellation, AbortController handling, and phased dynamic updates.
2. BOM/CPL exporter resilience with complex quoted/unquoted footprint tokens and parser limits.
3. Regular user configuration lock, authorization enforcement, and UI banner hardening.
4. Seed project re-baseline integrity and external modification alert verification.
5. Multi-architecture pinouts and quality audit degraded mode clarification.
"""

import os
import re
import csv
import json
import time
import shutil
import tempfile
import pytest
from typing import Dict, Any, List
from unittest.mock import patch
from fastapi.testclient import TestClient

from web.server import app
from core import user_auth, tenant_auth
from core.config_manager import load_settings, save_settings, resolve_llm_config, PLATFORM_ROOT, SETTINGS_FILE
from core.drc_engine import run_pure_python_drc, _extract_pcb_elements
from core.autorouter import (
    run_pure_python_grid_astar_autoroute,
    extract_existing_pcb_placements,
    get_desktop_kicad_sync_state,
    record_desktop_kicad_sync_baseline,
)
from core.scaffold_generator import export_jlcpcb_smt_files
from core.mcu_database import get_mcu_default_pinout, match_mcu_profile
from core.project_manager import run_full_verification_audit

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
        assert token, "Admin login response missing token"
        return token


@pytest.fixture(scope="session")
def regular_user_token() -> str:
    username = "m2_challenger_reg_user"
    password = "Password123!"
    user_auth.create_user_account(username, password, "Challenger Tester", role="user")
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.post("/api/auth/login", json={"username": username, "password": password})
        assert resp.status_code == 200, f"Login failed: {resp.text}"
        return resp.json()["token"]


@pytest.fixture(autouse=True, scope="module")
def cleanup_workspace_pollution():
    orig_settings = load_settings()
    yield
    save_settings(orig_settings)
    ws_dir = os.path.join(PLATFORM_ROOT, "workspaces")
    if os.path.isdir(ws_dir):
        for p in os.listdir(ws_dir):
            if p.startswith("user-project-") or p.startswith("qa-test-") or p.startswith("challenger-test-") or p in ("etc", "root"):
                full_p = os.path.join(ws_dir, p)
                if os.path.isdir(full_p):
                    shutil.rmtree(full_p, ignore_errors=True)
    drc_report = os.path.join(PLATFORM_ROOT, "Smart-Env-Alarm-01-drc.json")
    if os.path.exists(drc_report):
        try:
            os.remove(drc_report)
        except OSError:
            pass
    reg_path = os.path.join(PLATFORM_ROOT, "config", "projects_registry.json")
    if os.path.exists(reg_path):
        with open(reg_path, "w", encoding="utf8") as rf:
            json.dump([os.path.join(PLATFORM_ROOT, "workspaces", "smart-env-alarm-01")], rf, indent=2)


# ==============================================================================
# Suite 1: Copilot Cancellation and Phased Updates
# ==============================================================================
class TestCopilotCancellationAndPhasedUpdates:
    """Stress-test Copilot chat cancellation, AbortController lifecycle, and phased updates."""

    def test_frontend_copilot_cancellation_and_phase_structures(self):
        """Verify frontend app.js contains AbortController, phase updates, and cancellation handlers."""
        app_js_path = os.path.join(PLATFORM_ROOT, "web", "static", "app.js")
        with open(app_js_path, "r", encoding="utf8") as f:
            app_js = f.read()

        # 1. AbortController instantiation and signal attachment
        assert "window.activeCopilotAbortController = new AbortController()" in app_js, (
            "Frontend must create window.activeCopilotAbortController before calling /api/copilot/chat"
        )
        assert "signal: window.activeCopilotAbortController.signal" in app_js, (
            "fetch('/api/copilot/chat') must accept activeCopilotAbortController.signal"
        )

        # 2. Cancel button creation and click handler
        assert "cancelBtn.id = `copilot-cancel-btn-${listKey}`" in app_js, (
            "Frontend must render cancel button with copilot-cancel-btn ID"
        )
        assert "window.activeCopilotAbortController.abort()" in app_js, (
            "Cancel button onclick must invoke activeCopilotAbortController.abort()"
        )

        # 3. Phased update messages
        assert "copilot-phase-text" in app_js, "Frontend must provide copilot-phase-text element"
        assert "const phases = [" in app_js, "Frontend must declare phased progress states"
        assert "AI 正在解析用户修改意图与工程上下文" in app_js, "Phase 1 intent analysis text missing"
        assert "AI 正在汇总生成最终回复摘要" in app_js, "Phase 5 summary text missing"

        # 4. AbortError handling
        assert "err.name === 'AbortError'" in app_js, (
            "Frontend catch block must specifically handle AbortError"
        )
        assert "已取消本次 Copilot 修改请求" in app_js, (
            "Frontend must append cancellation note to Copilot history"
        )
        assert "window.activeCopilotAbortController = null" in app_js, (
            "Frontend finally block must clear activeCopilotAbortController"
        )

    def test_copilot_chat_adversarial_payloads_backend(self, client: TestClient, admin_token: str):
        """Verify backend /api/copilot/chat handles empty, malformed, or hostile inputs cleanly."""
        headers = {"X-Vulcan-Token": admin_token}

        # 1. Empty message
        r_empty = client.post("/api/copilot/chat", json={"project_dir": SEED_PROJECT_DIR, "message": ""}, headers=headers)
        assert r_empty.status_code == 200, f"Expected 200 with clean error, got {r_empty.status_code}"
        d_empty = r_empty.json()
        assert d_empty.get("success") is False, "Empty message must not succeed"
        assert "请输入对话指令" in d_empty.get("error", "")

        # 2. Whitespace message
        r_ws = client.post("/api/copilot/chat", json={"project_dir": SEED_PROJECT_DIR, "message": "   \n\t  "}, headers=headers)
        assert r_ws.status_code == 200
        assert r_ws.json().get("success") is False

        # 3. Non-existent project directory
        r_non = client.post("/api/copilot/chat", json={"project_dir": "workspaces/invalid_99999", "message": "增加电容"}, headers=headers)
        assert r_non.status_code != 500, f"Server crashed with 500 on non-existent project: {r_non.text}"
        assert "Traceback (most recent call last)" not in r_non.text
        # Clean up created user project directory if initialized
        created_pdir = r_non.json().get("project_dir")
        if created_pdir and os.path.isdir(created_pdir) and "user-project-" in created_pdir:
            shutil.rmtree(created_pdir, ignore_errors=True)

        # 4. Unknown module fallback
        r_mod = client.post("/api/copilot/chat", json={"project_dir": SEED_PROJECT_DIR, "module": "unknown_module", "message": "ping"}, headers=headers)
        assert r_mod.status_code != 500
        assert "Traceback (most recent call last)" not in r_mod.text

    def test_copilot_rollback_and_clear_robustness(self, client: TestClient, admin_token: str):
        """Verify /api/copilot/rollback and /api/copilot/clear robustness against invalid snapshot IDs."""
        headers = {"X-Vulcan-Token": admin_token}

        # Rollback with invalid snapshot ID
        r_rb = client.post(
            "/api/copilot/rollback",
            json={"project_dir": SEED_PROJECT_DIR, "snapshot_id": "non_existent_snapshot_id_xyz"},
            headers=headers
        )
        assert r_rb.status_code != 500
        assert "Traceback (most recent call last)" not in r_rb.text

        # Clear with invalid module
        r_clr = client.post(
            "/api/copilot/clear",
            json={"project_dir": SEED_PROJECT_DIR, "module": "invalid_mod"},
            headers=headers
        )
        assert r_clr.status_code != 500
        assert "Traceback (most recent call last)" not in r_clr.text


# ==============================================================================
# Suite 2: BOM/CPL Exporter Footprint Variations and Parser Stress Testing
# ==============================================================================
class TestBomCplExporterFootprintVariations:
    """Stress-test BOM/CPL exporter with quoted, unquoted, and complex footprint tokens."""

    def test_quoted_and_unquoted_footprints_export_success(self):
        """Verify export_jlcpcb_smt_files successfully parses both quoted and unquoted footprint tokens."""
        pcb_content = """(kicad_pcb (version 20211014) (generator pcbnew)
  (general (thickness 1.6))
  (net 0 "")
  (net 1 "GND")
  (net 2 "+3V3")
  (footprint "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
    (layer "F.Cu")
    (at 100 80 0)
    (property "Reference" "U1" (at 0 0) (layer "F.SilkS"))
    (property "Value" "CH32V003F4P6" (at 0 0) (layer "F.Fab"))
  )
  (footprint Package_TO_SOT_SMD:SOT-23-6
    (layer "F.Cu")
    (at 120 85 90)
    (property "Reference" "U2" (at 0 0) (layer "F.SilkS"))
    (property "Value" "TVS_ARRAY" (at 0 0) (layer "F.Fab"))
  )
  (footprint "Resistor_SMD:R_0603_1608Metric"
    (layer "B.Cu")
    (at 130 95 -90)
    (property "Reference" "R1" (at 0 0) (layer "B.SilkS"))
    (property "Value" "10k" (at 0 0) (layer "B.Fab"))
  )
  (footprint Capacitor_SMD:C_0402_1005Metric
    (layer "F.Cu")
    (at 140 100)
    (property "Reference" "C1" (at 0 0) (layer "F.SilkS"))
    (property "Value" "100nF" (at 0 0) (layer "F.Fab"))
  )
)"""

        with tempfile.TemporaryDirectory() as tmp_dir:
            hw_dir = os.path.join(tmp_dir, "hardware")
            os.makedirs(hw_dir, exist_ok=True)
            pcb_path = os.path.join(hw_dir, "test_multi_fp.kicad_pcb")
            with open(pcb_path, "w", encoding="utf8") as f:
                f.write(pcb_content)
            with open(os.path.join(tmp_dir, "spec.json"), "w", encoding="utf8") as f:
                json.dump({"project_name": "test_multi_fp"}, f)

            res = export_jlcpcb_smt_files(tmp_dir, pcb_path)
            assert res.get("success") is True, f"BOM/CPL export failed: {res}"
            assert res.get("components_count") == 4, (
                f"Expected 4 components (U1, U2, R1, C1), got {res.get('components_count')}"
            )

            # Check CPL contents
            cpl_path = res.get("jlc_cpl_path")
            assert os.path.isfile(cpl_path), f"CPL file not created: {cpl_path}"
            with open(cpl_path, "r", encoding="utf8") as cf:
                reader = list(csv.DictReader(cf))
                designators = {r["Designator"]: r for r in reader}

                assert "U1" in designators, "Quoted footprint U1 missing from CPL"
                assert "U2" in designators, "Unquoted footprint U2 missing from CPL"
                assert "R1" in designators, "Bottom layer R1 missing from CPL"
                assert "C1" in designators, "Unquoted capacitor C1 missing from CPL"

                # Check layers
                assert designators["U1"]["Layer"] == "Top"
                assert designators["U2"]["Layer"] == "Top"
                assert designators["R1"]["Layer"] == "Bottom"
                assert designators["C1"]["Layer"] == "Top"

                # Check rotation
                assert float(designators["U2"]["Rotation"]) == 90.0
                assert float(designators["C1"]["Rotation"]) == 0.0

            # Check BOM contents
            bom_path = res.get("jlc_bom_path")
            assert os.path.isfile(bom_path), f"BOM file not created: {bom_path}"
            with open(bom_path, "r", encoding="utf8") as bf:
                bom_rows = list(csv.DictReader(bf))
                all_desigs = ",".join(r["Designator"] for r in bom_rows)
                for des in ["U1", "U2", "R1", "C1"]:
                    assert des in all_desigs, f"Designator {des} missing from BOM: {bom_rows}"

    def test_footprints_with_special_names_and_parentheses(self):
        """Stress-test footprint names containing spaces, parentheses, slashes, and hyphens."""
        pcb_content = """(kicad_pcb (version 20211014) (generator pcbnew)
  (general (thickness 1.6))
  (footprint "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical (Custom Rev1.0)"
    (layer "F.Cu")
    (at 50.5 60.25 45.0)
    (property "Reference" "J1" (at 0 0) (layer "F.SilkS"))
    (property "Value" "PWR_IN" (at 0 0) (layer "F.Fab"))
  )
  (footprint "Vendor-Parts/Special_ICs:QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm"
    (layer "F.Cu")
    (at 75.123 85.987 180.0)
    (property "Reference" "U3" (at 0 0) (layer "F.SilkS"))
    (property "Value" "SENSOR_IC" (at 0 0) (layer "F.Fab"))
  )
)"""

        with tempfile.TemporaryDirectory() as tmp_dir:
            hw_dir = os.path.join(tmp_dir, "hardware")
            os.makedirs(hw_dir, exist_ok=True)
            pcb_path = os.path.join(hw_dir, "test_special_fp.kicad_pcb")
            with open(pcb_path, "w", encoding="utf8") as f:
                f.write(pcb_content)
            with open(os.path.join(tmp_dir, "spec.json"), "w", encoding="utf8") as f:
                json.dump({"project_name": "test_special_fp"}, f)

            res = export_jlcpcb_smt_files(tmp_dir, pcb_path)
            assert res.get("success") is True
            assert res.get("components_count") == 2

            cpl_path = res.get("jlc_cpl_path")
            with open(cpl_path, "r", encoding="utf8") as cf:
                reader = list(csv.DictReader(cf))
                d_map = {r["Designator"]: r for r in reader}
                assert "J1" in d_map and "U3" in d_map
                assert d_map["J1"]["Mid X"] == "50.500mm"
                assert d_map["J1"]["Mid Y"] == "-60.250mm"
                assert float(d_map["J1"]["Rotation"]) == 45.0
                assert d_map["U3"]["Mid X"] == "75.123mm"
                assert d_map["U3"]["Mid Y"] == "-85.987mm"

    def test_autorouter_unquoted_footprint_limitation_demonstration(self):
        """Empirical demonstration: autorouter.extract_existing_pcb_placements drops unquoted footprints."""
        sample_pcb = """(kicad_pcb (version 20211014) (generator pcbnew)
  (footprint Package_SO:SOIC-8
    (layer "F.Cu")
    (at 50 60 0)
    (property "Reference" "U1" (at 0 0) (layer "F.SilkS"))
  )
  (footprint "Package_SO:SOIC-8"
    (layer "F.Cu")
    (at 70 80 0)
    (property "Reference" "U2" (at 0 0) (layer "F.SilkS"))
  )
)"""
        with tempfile.NamedTemporaryFile("w", suffix=".kicad_pcb", delete=False) as f:
            f.write(sample_pcb)
            tmp_path = f.name

        try:
            placements = extract_existing_pcb_placements(tmp_path)
            # U2 is quoted and extracted
            assert "U2" in placements, "Quoted footprint U2 should be extracted"
            # U1 is unquoted and dropped due to regex r'\(footprint\s+"[^"]+"'
            is_u1_extracted = "U1" in placements
            # Record empirical result:
            assert not is_u1_extracted, (
                "Empirical proof: autorouter currently drops unquoted footprints like U1"
            )
        finally:
            os.remove(tmp_path)

    def test_drc_engine_unquoted_footprint_limitation_demonstration(self):
        """Empirical demonstration: drc_engine._extract_pcb_elements drops pads of unquoted footprints."""
        sample_pcb = """(kicad_pcb (version 20211014) (generator pcbnew)
  (net 1 "VCC")
  (footprint Package_SO:SOIC-8
    (layer "F.Cu")
    (at 50 60 0)
    (property "Reference" "U1" (at 0 0) (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 1.5 0.6) (net 1 "VCC"))
  )
  (footprint "Package_SO:SOIC-8"
    (layer "F.Cu")
    (at 70 80 0)
    (property "Reference" "U2" (at 0 0) (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 1.5 0.6) (net 1 "VCC"))
  )
)"""
        with tempfile.NamedTemporaryFile("w", suffix=".kicad_pcb", delete=False) as f:
            f.write(sample_pcb)
            tmp_path = f.name

        try:
            elems = _extract_pcb_elements(tmp_path)
            pads = elems.get("pads", [])
            pad_refs = [p.get("ref") for p in pads]
            assert "U2" in pad_refs, "Pads for quoted footprint U2 should be extracted"
            assert "U1" not in pad_refs, (
                "Empirical proof: DRC engine currently drops pads for unquoted footprints like U1"
            )
        finally:
            os.remove(tmp_path)


# ==============================================================================
# Suite 3: Regular User Configuration Lock and Security Access Control
# ==============================================================================
class TestRegularUserConfigurationLockAndAccessControl:
    """Stress-test regular user permissions on config, settings, and agent dispatch endpoints."""

    def test_regular_user_cannot_save_platform_config(self, client: TestClient, regular_user_token: str):
        """Verify non-admin users receive 403 on POST /api/config/save."""
        reg_headers = {"X-Vulcan-Token": regular_user_token}
        orig_settings = load_settings()

        # Regular user attempt to overwrite config
        resp = client.post(
            "/api/config/save",
            json={"llm": {"api_key": "MALICIOUS_KEY_ATTEMPT"}},
            headers=reg_headers
        )
        assert resp.status_code == 403, (
            f"Regular user must be forbidden from saving config, got {resp.status_code}: {resp.text}"
        )
        data = resp.json()
        assert data.get("success") is False
        assert "权限不足" in data.get("error", "")

        # Verify disk settings were NOT modified
        current_settings = load_settings()
        assert current_settings.get("llm", {}).get("api_key") == orig_settings.get("llm", {}).get("api_key")

    def test_regular_user_cannot_save_config_via_trailing_slash_or_params(self, client: TestClient, regular_user_token: str):
        """Verify trailing slash /api/config/save/ or query parameters do not bypass 403 protection."""
        reg_headers = {"X-Vulcan-Token": regular_user_token}

        # Trailing slash with redirect followed
        client_follow = TestClient(app, follow_redirects=True, raise_server_exceptions=False)
        resp_slash = client_follow.post(
            "/api/config/save/",
            json={"llm": {"api_key": "BYPASS_ATTEMPT"}},
            headers=reg_headers
        )
        assert resp_slash.status_code == 403, (
            f"Trailing slash /api/config/save/ must return 403, got {resp_slash.status_code}"
        )

        # Query param appended
        resp_param = client.post(
            "/api/config/save?force=true",
            json={"llm": {"api_key": "BYPASS_ATTEMPT"}},
            headers=reg_headers
        )
        assert resp_param.status_code == 403

    def test_regular_user_cannot_invoke_llm_test_or_admin_routes(self, client: TestClient, regular_user_token: str):
        """Verify non-admin users receive 403 on /api/config/llm/test and /api/admin/*."""
        reg_headers = {"X-Vulcan-Token": regular_user_token}

        # 1. /api/config/llm/test
        r_llm = client.post("/api/config/llm/test", json={}, headers=reg_headers)
        assert r_llm.status_code == 403

        # 2. /api/admin/users
        r_adm = client.get("/api/admin/users", headers=reg_headers)
        assert r_adm.status_code == 403

    def test_unauthenticated_request_rejected_on_config_save(self, client: TestClient):
        """Verify unauthenticated requests to /api/config/save receive 401 Unauthorized."""
        resp = client.post("/api/config/save", json={"workspace": {}})
        assert resp.status_code == 401
        assert resp.json().get("auth_required") is True

    def test_frontend_auth_manager_pane_config_lockdown_logic(self):
        """Verify auth_manager.js locks down #pane-config and hides cloud license badge."""
        auth_js_path = os.path.join(PLATFORM_ROOT, "web", "static", "auth_manager.js")
        with open(auth_js_path, "r", encoding="utf8") as f:
            auth_js = f.read()

        # 1. Disables all inputs in #pane-config
        assert "el.disabled = !isAdmin" in auth_js, (
            "auth_manager.js must disable input elements in pane-config for non-admins"
        )

        # 2. Hides save button
        assert "saveBtn.classList.toggle('hidden', !isAdmin)" in auth_js, (
            "auth_manager.js must hide the save button for non-admins"
        )

        # 3. Readonly lock banner
        assert "pane-config-readonly-banner" in auth_js, (
            "auth_manager.js must inject a readonly lock banner"
        )
        assert "系统与模型配置处于只读状态" in auth_js, (
            "Readonly banner text must explain read-only lock to regular users"
        )

        # 4. Hides legacy cloud mode badge
        assert "header-cloud-mode-badge" in auth_js, (
            "auth_manager.js must hide header-cloud-mode-badge"
        )


# ==============================================================================
# Suite 4: Seed Project Re-baseline and External Modification Alert
# ==============================================================================
class TestSeedProjectBaselineAndIntegrity:
    """Stress-test seed project baseline synchronization and external modification alerts."""

    def test_seed_project_clean_baseline_on_load(self):
        """Verify seed project smart-env-alarm-01 has clean sync state and no external modification."""
        state = get_desktop_kicad_sync_state(SEED_PROJECT_DIR)
        assert state["external_modified"] is False, (
            f"Seed project smart-env-alarm-01 must not report external modification: {state}"
        )
        assert state["sch_modified"] is False
        assert state["pcb_modified"] is False

    def test_seed_project_drc_annular_ring_and_unconnected_zero(self):
        """Verify seed project produces 0 annular width violations and 0 unconnected items."""
        drc_res = run_pure_python_drc(SEED_PCB_PATH)
        violations = drc_res.get("violations", [])
        annular_violations = [v for v in violations if v.get("type") == "annular_width"]
        assert len(annular_violations) == 0, (
            f"Seed project must have 0 annular width violations, found: {annular_violations}"
        )
        assert drc_res.get("violations_count", 0) == 0, (
            f"Seed project must have 0 total violations, found: {violations}"
        )
        assert drc_res.get("unconnected_count", 0) == 0, (
            f"Seed project must have 0 unconnected items, found: {drc_res.get('unconnected', [])}"
        )

    def test_external_modification_detection_and_rebaseline_lifecycle(self):
        """Verify external file modifications trigger alert, and re-baselining restores clean state."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            shutil.copytree(SEED_PROJECT_DIR, tmp_dir, dirs_exist_ok=True)

            # Step 1: Initial baseline
            record_desktop_kicad_sync_baseline(tmp_dir)
            s1 = get_desktop_kicad_sync_state(tmp_dir)
            assert s1["external_modified"] is False

            # Step 2: Simulate external PCB modification (e.g. KiCad desktop save)
            pcb_path = os.path.join(tmp_dir, "hardware", "Smart-Env-Alarm-01.kicad_pcb")
            with open(pcb_path, "a", encoding="utf8") as f:
                f.write("\n;; external edit\n")

            s2 = get_desktop_kicad_sync_state(tmp_dir)
            assert s2["external_modified"] is True, "External PCB modification must trigger alert"
            assert s2["pcb_modified"] is True
            assert s2["sch_modified"] is False

            # Step 3: Simulate external SCH modification
            sch_path = os.path.join(tmp_dir, "hardware", "Smart-Env-Alarm-01.kicad_sch")
            with open(sch_path, "a", encoding="utf8") as f:
                f.write("\n;; external sch edit\n")

            s3 = get_desktop_kicad_sync_state(tmp_dir)
            assert s3["external_modified"] is True
            assert s3["pcb_modified"] is True
            assert s3["sch_modified"] is True

            # Step 4: Re-baseline (user acknowledges or platform saves)
            record_desktop_kicad_sync_baseline(tmp_dir)
            s4 = get_desktop_kicad_sync_state(tmp_dir)
            assert s4["external_modified"] is False, "Re-baselining must clear external modification alert"

    def test_new_user_workspace_auto_establishes_sync_baseline(self):
        """Verify ensure_user_workspace_initialized records baseline so new users see no false alert."""
        username = "m2_challenger_temp_user"
        udir = user_auth.ensure_user_workspace_initialized(username)
        try:
            starter_proj = os.path.join(udir, "smart-env-alarm-01")
            if os.path.isdir(starter_proj):
                s = get_desktop_kicad_sync_state(starter_proj)
                assert s["external_modified"] is False, (
                    f"Newly initialized user workspace must not trigger external modification banner: {s}"
                )
        finally:
            if os.path.exists(udir):
                shutil.rmtree(udir, ignore_errors=True)


# ==============================================================================
# Suite 5: Multi-Architecture Pinouts and Quality Audit Clarification
# ==============================================================================
class TestMultiArchitecturePinoutAndQualityAuditClarification:
    """Stress-test multi-architecture pinout templates and audit mode clarification."""

    def test_architecture_specific_default_pinouts_never_contain_stm32_pins(self):
        """Verify non-STM32 architectures return valid GPIO pinouts without PA0/PA13."""
        architectures = ["ESP32-C3-MINI-1", "esp32-c3", "RP2040", "rp2040", "CH32V003F4P6", "ch32v003"]
        for arch in architectures:
            pinout = get_mcu_default_pinout(arch)
            assert pinout and len(pinout) > 0, f"Architecture {arch} must return default pinout"
            pins = [p.get("pin", "") for p in pinout]

            if "esp32" in arch.lower():
                for p in pins:
                    assert p.startswith("GPIO"), f"ESP32-C3 pin {p} should start with GPIO"
                assert "PA0" not in pins and "PA13" not in pins

            elif "rp2040" in arch.lower():
                for p in pins:
                    assert p.startswith("GP"), f"RP2040 pin {p} should start with GP"
                assert "PA0" not in pins and "PA13" not in pins

            elif "ch32" in arch.lower():
                # CH32V003 uses PA1, PA2, PCx, PDx - never PA0 or PA13
                assert "PA0" not in pins, f"CH32V003 must not use PA0: {pins}"
                assert "PA13" not in pins, f"CH32V003 must not use PA13: {pins}"

    def test_run_full_verification_audit_degraded_modes_and_capping(self):
        """Verify quality audit run_full_verification_audit distinguishes live_toolchain vs static_fallback."""
        audit_res = run_full_verification_audit(
            SEED_PROJECT_DIR,
            active_steps=["s1_pinout", "s2_schematic", "s3_pcb_drc", "s5_fw_gcc"]
        )
        assert audit_res.get("success") is True, f"Audit failed: {audit_res}"
        steps = audit_res.get("steps", [])
        assert len(steps) >= 4, f"Expected at least 4 steps, got {len(steps)}"

        has_kicad = bool(shutil.which("kicad-cli")) or os.path.exists("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
        has_gcc = bool(shutil.which("arm-none-eabi-gcc"))

        step_map = {s["id"]: s for s in steps}
        s3 = step_map.get("s3_pcb_drc", {})
        s5 = step_map.get("s5_fw_gcc", {})

        if not has_kicad:
            assert s3.get("mode") == "static_fallback", "S3 mode must be static_fallback when kicad-cli missing"
            assert s3.get("status") in ("degraded", "skipped", "warn", "fail")

        if not has_gcc:
            assert s5.get("mode") == "static_fallback", "S5 mode must be static_fallback when gcc missing"
            assert s5.get("status") in ("degraded", "skipped", "warn", "fail")


# ==============================================================================
# Suite 6: Remediation Verification for DRC Vias, Selective Audit, and Atomic Save
# ==============================================================================
class TestRemediationVerificationM2Iteration2:
    """Verify bug fixes for DRC single-line via regex, selective audit toolchain penalty, and atomic save_settings."""

    def test_drc_single_line_vias_annular_ring_violations_captured(self):
        """Verify DRC engine captures annular ring violations on single-line KiCad vias (autorouter format)."""
        board_content = """(kicad_pcb (version 20221018) (generator pcbnew)
  (general (thickness 1.6))
  (net 0 "")
  (net 1 "VCC")
  (net 2 "GND")
  (via (at 100 100) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
  (via (at 110 110) (size 0.5) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2))
  (via (at 120 120) (size 0.4) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2))
)"""
        with tempfile.NamedTemporaryFile("w", suffix=".kicad_pcb", delete=False) as f:
            f.write(board_content)
            tmp_path = f.name

        try:
            drc_res = run_pure_python_drc(tmp_path)
            violations = drc_res.get("violations", [])
            annular_violations = [v for v in violations if v.get("type") == "annular_width"]
            # Via 2 (0.5 - 0.3)/2 = 0.10mm < 0.13mm (board constraint)
            # Via 3 (0.4 - 0.3)/2 = 0.05mm < 0.13mm
            assert len(annular_violations) == 2, (
                f"Expected 2 annular ring violations on single-line vias, got: {annular_violations}"
            )
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def test_drc_mixed_single_line_and_multiline_vias_parsed(self):
        """Verify DRC engine captures all vias when single-line and multiline formats are mixed."""
        board_content = """(kicad_pcb (version 20221018) (generator pcbnew)
  (general (thickness 1.6))
  (net 0 "")
  (net 1 "VCC")
  (net 2 "GND")
  (via (at 100 100) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
  (via
    (at 110 110)
    (size 0.5)
    (drill 0.3)
    (layers "F.Cu" "B.Cu")
    (net 2)
  )
  (via (at 120 120) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1) (uuid "v-3"))
)"""
        with tempfile.NamedTemporaryFile("w", suffix=".kicad_pcb", delete=False) as f:
            f.write(board_content)
            tmp_path = f.name

        try:
            drc_res = run_pure_python_drc(tmp_path)
            violations = drc_res.get("violations", [])
            annular_violations = [v for v in violations if v.get("type") == "annular_width"]
            assert len(annular_violations) == 1, (
                f"Expected 1 annular ring violation (multiline via at 110,110), got {len(annular_violations)}"
            )
            assert annular_violations[0]["items"][0]["pos"]["x"] == 110.0
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def test_selective_audit_missing_toolchain_not_required_does_not_penalize(self):
        """Verify selective audit does not cap score or suppress signoff when unselected toolchain is missing."""
        import core.project_manager as pm

        orig_details = pm.get_project_details
        def mock_clean_details(p):
            d = orig_details(p)
            d["hardware"]["drc"] = {"violations_count": 0, "unconnected_count": 0, "violations": [], "unconnected": []}
            return d

        orig_which = shutil.which
        def mock_no_gcc(cmd):
            if "gcc" in cmd:
                return None
            return orig_which(cmd)

        with patch("shutil.which", side_effect=mock_no_gcc), \
             patch("core.project_manager.get_project_details", side_effect=mock_clean_details):
            # Only hardware steps requested, gcc is missing
            res = pm.run_full_verification_audit(
                SEED_PROJECT_DIR,
                active_steps=["s1_pinout", "s2_schematic", "s3_pcb_drc"]
            )

        audit = res["audit"]
        assert audit["signoff_ready"] is True, "Hardware-only audit with kicad should achieve signoff_ready=True"
        assert audit["overall_score"] > 78, f"Overall score should not be capped at 78, got {audit['overall_score']}"

    def test_selective_audit_missing_toolchain_required_does_penalize(self):
        """Verify selective audit caps score and suppresses signoff when selected step toolchain is missing."""
        import core.project_manager as pm

        orig_which = shutil.which
        def mock_no_gcc(cmd):
            if "gcc" in cmd:
                return None
            return orig_which(cmd)

        with patch("shutil.which", side_effect=mock_no_gcc):
            # Firmware step requested, gcc is missing
            res = pm.run_full_verification_audit(
                SEED_PROJECT_DIR,
                active_steps=["s1_pinout", "s5_fw_gcc"]
            )

        audit = res["audit"]
        assert audit["signoff_ready"] is False, "Audit with missing required GCC must set signoff_ready=False"
        assert audit["overall_score"] <= 78, f"Score should be capped at <= 78, got {audit['overall_score']}"

    def test_atomic_save_settings_concurrent_stability(self):
        """Verify save_settings is atomic and robust under multi-threaded concurrency."""
        import concurrent.futures

        orig_settings = load_settings()
        errors = []

        def worker(idx):
            try:
                cfg = load_settings()
                assert isinstance(cfg, dict) and "llm" in cfg, "Read corrupted or empty settings"
                cfg["_atomic_test_worker"] = idx
                save_settings(cfg)
                read_back = load_settings()
                assert "_atomic_test_worker" in read_back
            except Exception as e:
                errors.append(str(e))

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            list(ex.map(worker, range(12)))

        assert len(errors) == 0, f"Concurrent save_settings encountered errors: {errors}"
        save_settings(orig_settings)

