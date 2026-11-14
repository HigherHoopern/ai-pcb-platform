#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Empirical Challenger Verification Test Suite for Milestone M2 (challenger_m2_1).

Empirical verification of commit ac5e634 on branch dev:
1. /api/projects/create for ESP32-C3 and RP2040 (verify default pinouts have no STM32 pins).
2. run_full_verification_audit with missing toolchains (verify mode="static_fallback", status="degraded", score <= 78, signoff_ready=False).
3. /bom returns HTTP 200 with HTML content for authenticated users, 302 for unauthenticated.
4. Smart-Env-Alarm-01 via annular ring >= 0.15mm and 0 annular ring DRC errors.
5. Usability hardening and edge cases (AbortController, canvas ordering, read-only config, pin rules).
"""

import os
import re
import json
import shutil
import hashlib
import tempfile
import pytest
from typing import Dict, Any, List
from unittest.mock import patch
from fastapi.testclient import TestClient

from web.server import app
from core import user_auth, tenant_auth
from core.config_manager import PLATFORM_ROOT, load_settings, save_settings
import core.mcu_database as mcu_db
import core.project_manager as pm
import core.autorouter as ar
from core.drc_engine import run_pure_python_drc

SEED_PROJECT_DIR = os.path.join(PLATFORM_ROOT, "workspaces", "smart-env-alarm-01")
SEED_PCB_PATH = os.path.join(SEED_PROJECT_DIR, "hardware", "Smart-Env-Alarm-01.kicad_pcb")
SEED_SYNC_PATH = os.path.join(SEED_PROJECT_DIR, ".vulcan_kicad_sync.json")


@pytest.fixture
def client() -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True, scope="module")
def cleanup_workspace_pollution():
    orig_settings = load_settings()
    yield
    save_settings(orig_settings)
    ws_dir = os.path.join(PLATFORM_ROOT, "workspaces")
    if os.path.isdir(ws_dir):
        for p in os.listdir(ws_dir):
            if p.startswith("user-project-") or p.startswith("qa-test-") or p.startswith("challenger-test-") or p in ("etc", "root", "challenger-unknown-mcu"):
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
    username = "challenger_m2_1_reguser"
    password = "challenger_password_2026_m2_1"
    users_db = user_auth._load_users_db()
    if username not in users_db:
        user_auth.create_user_account(
            username=username,
            password=password,
            display_name="Challenger M2.1 Regular User",
            role="user"
        )
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.post(
            "/api/auth/login",
            json={"username": username, "password": password}
        )
        assert resp.status_code == 200, f"Regular user login failed: {resp.text}"
        data = resp.json()
        return {
            "username": username,
            "password": password,
            "token": data.get("token"),
            "tenant_id": data.get("tenant_id", "default")
        }


class TestMultiArchitecturePinoutEmpirical:
    """1. Test /api/projects/create for ESP32-C3, RP2040, and other architectures."""

    STM32_PINS = {"PA0", "PA1", "PA2", "PA3", "PA4", "PA5", "PA6", "PA7",
                  "PA8", "PA9", "PA10", "PA11", "PA12", "PA13", "PA14", "PA15",
                  "PB0", "PB1", "PB3", "PB4", "PB5", "PB6", "PB7", "PB8", "PB9",
                  "PC13", "PC14", "PC15", "NRST"}

    def test_mcu_database_default_pinout_helper(self):
        """Verify get_mcu_default_pinout exists and returns architecture-specific pinouts."""
        esp_pins = mcu_db.get_mcu_default_pinout("ESP32-C3")
        assert len(esp_pins) > 0, "ESP32-C3 pinout must not be empty"
        for p in esp_pins:
            assert p["pin"] not in self.STM32_PINS, f"ESP32-C3 contains STM32 pin {p['pin']}"
            assert p["pin"].startswith("GPIO"), f"ESP32-C3 pin {p['pin']} should start with GPIO"

        rp_pins = mcu_db.get_mcu_default_pinout("RP2040")
        assert len(rp_pins) > 0, "RP2040 pinout must not be empty"
        for p in rp_pins:
            assert p["pin"] not in self.STM32_PINS, f"RP2040 contains STM32 pin {p['pin']}"
            assert p["pin"].startswith("GP"), f"RP2040 pin {p['pin']} should start with GP"

    def test_create_project_esp32_c3_via_api(self, client: TestClient, admin_token: str):
        """Verify /api/projects/create with mcu='ESP32-C3' generates pinout without STM32 pins."""
        proj_name = "challenger-test-esp32c3-emp"
        resp = client.post(
            "/api/projects/create",
            json={
                "project_name": proj_name,
                "mcu": "ESP32-C3",
                "auto_scaffold": False
            },
            headers={"X-Vulcan-Token": admin_token}
        )
        assert resp.status_code == 200, f"API create project failed: {resp.text}"
        data = resp.json()
        assert data.get("success") is True, f"Project creation reported failure: {data}"
        proj_dir = data.get("project_dir", "")
        assert os.path.isdir(proj_dir), f"Project dir does not exist: {proj_dir}"

        try:
            pinout_file = os.path.join(proj_dir, "pinout.json")
            assert os.path.isfile(pinout_file), "pinout.json was not created"
            with open(pinout_file, "r", encoding="utf-8") as f:
                pinout = json.load(f)

            pin_names = [p.get("pin") for p in pinout]
            assert len(pin_names) > 0, "pinout.json must not be empty"
            # Explicitly verify no STM32 pins
            for stm_pin in self.STM32_PINS:
                assert stm_pin not in pin_names, f"ESP32-C3 pinout contains STM32 pin {stm_pin}"

            # Verify presence of expected ESP32-C3 pins
            assert "GPIO0" in pin_names or "GPIO1" in pin_names, f"Expected GPIO pins in {pin_names}"
            assert "GPIO20" in pin_names or "GPIO21" in pin_names or "GPIO9" in pin_names

            # Verify spec.json has correct MCU model
            spec_file = os.path.join(proj_dir, "spec.json")
            with open(spec_file, "r", encoding="utf-8") as f:
                spec = json.load(f)
            assert "ESP32" in spec.get("mcu", {}).get("model", ""), f"Spec MCU model mismatch: {spec.get('mcu')}"
        finally:
            if os.path.exists(proj_dir):
                shutil.rmtree(proj_dir, ignore_errors=True)

    def test_create_project_rp2040_via_api(self, client: TestClient, admin_token: str):
        """Verify /api/projects/create with mcu='RP2040' generates pinout without STM32 pins."""
        proj_name = "challenger-test-rp2040-emp"
        resp = client.post(
            "/api/projects/create",
            json={
                "project_name": proj_name,
                "mcu": "RP2040",
                "auto_scaffold": False
            },
            headers={"X-Vulcan-Token": admin_token}
        )
        assert resp.status_code == 200, f"API create project failed: {resp.text}"
        data = resp.json()
        assert data.get("success") is True, f"Project creation reported failure: {data}"
        proj_dir = data.get("project_dir", "")

        try:
            pinout_file = os.path.join(proj_dir, "pinout.json")
            assert os.path.isfile(pinout_file), "pinout.json was not created"
            with open(pinout_file, "r", encoding="utf-8") as f:
                pinout = json.load(f)

            pin_names = [p.get("pin") for p in pinout]
            assert len(pin_names) > 0, "pinout.json must not be empty"
            # Explicitly verify no STM32 pins
            for stm_pin in self.STM32_PINS:
                assert stm_pin not in pin_names, f"RP2040 pinout contains STM32 pin {stm_pin}"

            # Verify presence of expected RP2040 GP pins
            assert any(p.startswith("GP") for p in pin_names), f"Expected GP pins in {pin_names}"
            assert "GP0" in pin_names or "GP1" in pin_names or "GP25" in pin_names
        finally:
            if os.path.exists(proj_dir):
                shutil.rmtree(proj_dir, ignore_errors=True)

    def test_create_project_with_mcu_model_alias(self, client: TestClient, admin_token: str):
        """Verify mcu_model field works interchangeably with mcu."""
        proj_name = "challenger-test-mcu-model-emp"
        resp = client.post(
            "/api/projects/create",
            json={
                "project_name": proj_name,
                "mcu_model": "ESP32-C3-MINI-1",
                "auto_scaffold": False
            },
            headers={"X-Vulcan-Token": admin_token}
        )
        assert resp.status_code == 200
        proj_dir = resp.json().get("project_dir", "")
        try:
            with open(os.path.join(proj_dir, "pinout.json"), "r", encoding="utf-8") as f:
                pins = [p.get("pin") for p in json.load(f)]
            assert "PA0" not in pins
            assert any("GPIO" in p for p in pins)
        finally:
            if os.path.exists(proj_dir):
                shutil.rmtree(proj_dir, ignore_errors=True)

    def test_create_project_preserves_custom_pinout(self, client: TestClient, admin_token: str):
        """Verify explicitly provided pinout takes precedence over default template."""
        custom_pinout = [
            {"pin": "CUSTOM_P1", "net_name": "TEST_NET", "function": "GPIO_Output", "description": "Custom Pin"}
        ]
        proj_name = "challenger-test-custom-pinout-emp"
        resp = client.post(
            "/api/projects/create",
            json={
                "project_name": proj_name,
                "mcu": "ESP32-C3",
                "pinout": custom_pinout,
                "auto_scaffold": False
            },
            headers={"X-Vulcan-Token": admin_token}
        )
        assert resp.status_code == 200
        proj_dir = resp.json().get("project_dir", "")
        try:
            with open(os.path.join(proj_dir, "pinout.json"), "r", encoding="utf-8") as f:
                saved_pins = json.load(f)
            assert len(saved_pins) == 1
            assert saved_pins[0]["pin"] == "CUSTOM_P1"
        finally:
            if os.path.exists(proj_dir):
                shutil.rmtree(proj_dir, ignore_errors=True)

    def test_mcu_specific_pin_rules_adversarial_adc_conflict(self):
        """Stress-test check_mcu_specific_pin_rules for invalid ADC pin assignments on ESP32-C3."""
        # ESP32-C3 ADC pins are GPIO0..GPIO4. GPIO8 is NOT an ADC pin.
        conflicting_pinout = [
            {"pin": "GPIO8", "net_name": "ANALOG_INPUT", "function": "ADC1_CH8"}
        ]
        res = mcu_db.check_mcu_specific_pin_rules(conflicting_pinout, "ESP32-C3")
        assert len(res["errors"]) > 0, "Expected ADC conflict error on GPIO8 for ESP32-C3"
        assert "不支持硬件 ADC" in res["errors"][0]


class TestQualityAuditMissingToolchainsEmpirical:
    """2. Test run_full_verification_audit with missing toolchains."""

    def test_audit_missing_toolchains_static_fallback_and_score_cap(self):
        """When kicad-cli and arm-none-eabi-gcc are missing:
        - mode must be 'static_fallback'
        - status must be 'degraded' (when step would otherwise pass)
        - overall_score must be <= 78
        - signoff_ready must be False
        """
        orig_which = shutil.which
        orig_exists = os.path.exists
        orig_details = pm.get_project_details

        def mock_which(cmd):
            return None

        def custom_exists(path):
            if "kicad-cli" in str(path):
                return False
            return orig_exists(path)

        def mock_clean_drc_details(p):
            d = orig_details(p)
            d["hardware"]["drc"] = {"violations_count": 0, "unconnected_count": 0, "violations": [], "unconnected": []}
            return d

        with patch("shutil.which", side_effect=mock_which), \
             patch("os.path.exists", side_effect=custom_exists), \
             patch("core.project_manager.get_project_details", side_effect=mock_clean_drc_details):
            audit_res = pm.run_full_verification_audit(
                project_dir=SEED_PROJECT_DIR,
                run_live_tools=True
            )

        assert audit_res.get("success") is True, f"Audit execution failed: {audit_res}"
        audit = audit_res.get("audit", {})
        steps = audit.get("steps") or audit_res.get("steps", [])

        # 1. signoff_ready must be False
        assert audit.get("signoff_ready") is False, (
            f"signoff_ready must be False when toolchains are missing, got: {audit.get('signoff_ready')}"
        )

        # 2. overall_score must be <= 78
        overall_score = audit.get("overall_score")
        assert overall_score is not None and overall_score <= 78, (
            f"overall_score must be <= 78 when toolchains are missing, got: {overall_score}"
        )

        # 3. Check step modes and statuses
        step_dict = {st["id"]: st for st in steps}
        assert "s2_schematic" in step_dict
        assert "s3_pcb_drc" in step_dict
        assert "s5_fw_gcc" in step_dict

        s2 = step_dict["s2_schematic"]
        s3 = step_dict["s3_pcb_drc"]
        s5 = step_dict["s5_fw_gcc"]

        assert s2.get("mode") == "static_fallback", f"S2 mode expected 'static_fallback', got: {s2.get('mode')}"
        assert s2.get("status") == "degraded", f"S2 status expected 'degraded', got: {s2.get('status')}"

        assert s3.get("mode") == "static_fallback", f"S3 mode expected 'static_fallback', got: {s3.get('mode')}"
        assert s3.get("status") == "degraded", f"S3 status expected 'degraded', got: {s3.get('status')}"

        assert s5.get("mode") == "static_fallback", f"S5 mode expected 'static_fallback', got: {s5.get('mode')}"
        assert s5.get("status") == "degraded", f"S5 status expected 'degraded', got: {s5.get('status')}"

        # 4. Check step score caps
        assert s2.get("score") <= 80, f"S2 score without toolchain should be <= 80, got {s2.get('score')}"
        assert s3.get("score") <= 75, f"S3 score without toolchain should be <= 75, got {s3.get('score')}"
        assert s5.get("score") <= 70, f"S5 score without toolchain should be <= 70, got {s5.get('score')}"

    def test_audit_missing_kicad_only(self):
        """When kicad-cli is missing but gcc is present, signoff_ready=False and s3 is static_fallback."""
        orig_which = shutil.which
        def mock_which(cmd):
            if "kicad" in cmd:
                return None
            return orig_which(cmd)

        orig_exists = os.path.exists
        def custom_exists(path):
            if "kicad-cli" in str(path):
                return False
            return orig_exists(path)

        orig_details = pm.get_project_details
        def mock_clean_drc_details(p):
            d = orig_details(p)
            d["hardware"]["drc"] = {"violations_count": 0, "unconnected_count": 0, "violations": [], "unconnected": []}
            return d

        with patch("shutil.which", side_effect=mock_which), \
             patch("os.path.exists", side_effect=custom_exists), \
             patch("core.project_manager.get_project_details", side_effect=mock_clean_drc_details):
            audit_res = pm.run_full_verification_audit(project_dir=SEED_PROJECT_DIR)

        audit = audit_res["audit"]
        assert audit["signoff_ready"] is False
        assert audit["overall_score"] <= 78
        step_dict = {st["id"]: st for st in audit["steps"]}
        assert step_dict["s3_pcb_drc"]["mode"] == "static_fallback"
        assert step_dict["s3_pcb_drc"]["status"] == "degraded"

    def test_audit_missing_gcc_only(self):
        """When gcc is missing but kicad is present, signoff_ready=False and s5 is degraded."""
        orig_which = shutil.which
        def mock_which(cmd):
            if "gcc" in cmd:
                return None
            return orig_which(cmd)

        with patch("shutil.which", side_effect=mock_which):
            audit_res = pm.run_full_verification_audit(project_dir=SEED_PROJECT_DIR)

        audit = audit_res["audit"]
        assert audit["signoff_ready"] is False
        assert audit["overall_score"] <= 78
        step_dict = {st["id"]: st for st in audit["steps"]}
        assert step_dict["s5_fw_gcc"]["mode"] == "static_fallback"
        assert step_dict["s5_fw_gcc"]["status"] == "degraded"

    def test_audit_active_steps_filtering(self):
        """Selecting active_steps must mark unselected steps as 'skipped'."""
        audit_res = pm.run_full_verification_audit(
            project_dir=SEED_PROJECT_DIR,
            active_steps=["s1_pinout", "s4_jlc_dfm"]
        )
        steps = audit_res["steps"]
        step_dict = {st["id"]: st for st in steps}
        assert step_dict["s1_pinout"]["status"] != "skipped"
        assert step_dict["s4_jlc_dfm"]["status"] != "skipped"
        assert step_dict["s2_schematic"]["status"] == "skipped"
        assert step_dict["s3_pcb_drc"]["status"] == "skipped"
        assert step_dict["s5_fw_gcc"]["status"] == "skipped"
        assert step_dict["s6_fw_sim"]["status"] == "skipped"

    def test_audit_does_not_mutate_pcb_board(self):
        """Auditing must not modify the .kicad_pcb file on disk (no --save-board mutation)."""
        with open(SEED_PCB_PATH, "rb") as f:
            sha_before = hashlib.sha1(f.read()).hexdigest()

        pm.run_full_verification_audit(project_dir=SEED_PROJECT_DIR, run_live_tools=True)

        with open(SEED_PCB_PATH, "rb") as f:
            sha_after = hashlib.sha1(f.read()).hexdigest()

        assert sha_before == sha_after, (
            f"PCB file was mutated during audit run! SHA before: {sha_before}, SHA after: {sha_after}"
        )


class TestBomRouteEmpirical:
    """3. Test /bom returns HTTP 200 with HTML content."""

    def test_bom_authenticated_x_vulcan_token_returns_200_html(self, client: TestClient, admin_token: str):
        """GET /bom with valid X-Vulcan-Token returns HTTP 200 and HTML content."""
        resp = client.get("/bom", headers={"X-Vulcan-Token": admin_token})
        assert resp.status_code == 200, f"GET /bom failed with {resp.status_code}: {resp.text}"
        assert "text/html" in resp.headers.get("content-type", "").lower()
        html = resp.text.lower()
        assert "<!doctype html>" in html or "<html" in html, f"/bom must return HTML doc: {resp.text[:200]}"
        assert "bom" in html or "table" in html

    def test_bom_authenticated_bearer_token_returns_200_html(self, client: TestClient, admin_token: str):
        """GET /bom with Authorization: Bearer <token> returns HTTP 200."""
        resp = client.get("/bom", headers={"Authorization": f"Bearer {admin_token}"})
        assert resp.status_code == 200
        assert "text/html" in resp.headers.get("content-type", "").lower()

    def test_bom_authenticated_regular_user_returns_200(self, client: TestClient, regular_user: Dict[str, Any]):
        """GET /bom with regular user token returns HTTP 200 (not 403 or 404)."""
        resp = client.get("/bom", headers={"X-Vulcan-Token": regular_user["token"]})
        assert resp.status_code == 200, f"Regular user got {resp.status_code} on /bom: {resp.text}"

    def test_bom_unauthenticated_redirects_to_root(self, client: TestClient):
        """GET /bom without credentials returns 302 redirecting to /."""
        resp = client.get("/bom", follow_redirects=False)
        assert resp.status_code == 302, f"Unauthenticated /bom should redirect (302), got {resp.status_code}"
        assert resp.headers.get("location") == "/"

    def test_bom_head_request_supported(self, client: TestClient, admin_token: str):
        """HEAD /bom returns HTTP 200 without body."""
        resp = client.head("/bom", headers={"X-Vulcan-Token": admin_token})
        assert resp.status_code == 200
        assert "text/html" in resp.headers.get("content-type", "").lower()


class TestSmartEnvAlarmAnnularRingAndDRCEmpirical:
    """4. Test Smart-Env-Alarm-01 via annular ring >= 0.15mm and 0 annular ring DRC errors."""

    def test_seed_pcb_all_vias_annular_ring_ge_015(self):
        """Every via in Smart-Env-Alarm-01.kicad_pcb must satisfy (size - drill) / 2 >= 0.15mm."""
        assert os.path.isfile(SEED_PCB_PATH), f"PCB file not found: {SEED_PCB_PATH}"
        with open(SEED_PCB_PATH, "r", encoding="utf-8") as f:
            content = f.read()

        # Find all via statements: (via ... (size <float>) ... (drill <float>) ...)
        vias = re.findall(r"\(via\b[^)]*\(size\s+([0-9.]+)\)[^)]*\(drill\s+([0-9.]+)\)", content)
        assert len(vias) > 0, "No vias found in seed PCB"

        failing_vias = []
        for idx, (sz_str, dr_str) in enumerate(vias):
            size = float(sz_str)
            drill = float(dr_str)
            annular_ring = (size - drill) / 2.0
            # Allow 0.001mm tolerance for float precision (0.149mm)
            if annular_ring < 0.149:
                failing_vias.append({
                    "index": idx,
                    "size": size,
                    "drill": drill,
                    "annular_ring": annular_ring
                })

        assert len(failing_vias) == 0, (
            f"Found {len(failing_vias)} vias with annular ring < 0.15mm: {failing_vias[:5]}"
        )

    def test_autorouter_default_annular_ring_ge_015(self):
        """Verify autorouter defaults in core/autorouter.py guarantee annular ring >= 0.15mm."""
        # Check source lines or function signature/constants
        import inspect
        src = inspect.getsource(ar)
        assert "via_size_mm: float = 0.6" in src or "via_size_mm=0.6" in src or "0.60" in src
        assert "via_drill_mm: float = 0.3" in src or "via_drill_mm=0.3" in src or "0.30" in src

    def test_seed_pcb_zero_annular_ring_violations(self):
        """Verify drc.json has zero annular ring width violations."""
        drc_json_path = os.path.join(SEED_PROJECT_DIR, "hardware", "out", "drc.json")
        if os.path.isfile(drc_json_path):
            with open(drc_json_path, "r", encoding="utf-8") as f:
                drc_data = json.load(f)
            violations = drc_data.get("violations", [])
            annular_violations = [
                v for v in violations
                if "annular" in v.get("description", "").lower()
                or "ring" in v.get("description", "").lower()
                or "孔环" in v.get("description", "")
            ]
            assert len(annular_violations) == 0, (
                f"Seed PCB has {len(annular_violations)} annular ring violations: {annular_violations}"
            )

    def test_seed_pcb_sync_json_sha1_matches(self):
        """Verify .vulcan_kicad_sync.json records accurate SHA1 matching Smart-Env-Alarm-01.kicad_pcb."""
        assert os.path.isfile(SEED_SYNC_PATH), f"Sync file not found: {SEED_SYNC_PATH}"
        with open(SEED_PCB_PATH, "rb") as f:
            actual_sha = hashlib.sha1(f.read()).hexdigest()[:16]

        with open(SEED_SYNC_PATH, "r", encoding="utf-8") as f:
            sync_info = json.load(f)

        recorded_sha = sync_info.get("pcb", {}).get("sha1")
        assert recorded_sha == actual_sha, (
            f"Sync SHA mismatch: recorded {recorded_sha} != actual {actual_sha} (causes false external mod banner)"
        )


class TestUsabilityHardeningAndEdgeCasesEmpirical:
    """5. Test usability hardening (F17, F18, F21, F25, F27) and adversarial probes."""

    def test_canvas_container_precedes_drc_summary_in_html(self):
        """Verify 4-in-1 canvas occupies top viewport before DRC diagnostics in web/static/index.html."""
        index_html = os.path.join(PLATFORM_ROOT, "web", "static", "index.html")
        with open(index_html, "r", encoding="utf-8") as f:
            html = f.read()

        canvas_pos = html.find('id="rev-canvas-container"')
        drc_drawer_pos = html.find('id="rev-drc-drawer"')
        assert canvas_pos != -1, "rev-canvas-container not found"
        assert drc_drawer_pos != -1, "rev-drc-drawer not found"
        assert canvas_pos < drc_drawer_pos, (
            f"Canvas container (pos {canvas_pos}) must appear BEFORE DRC drawer (pos {drc_drawer_pos})"
        )

    def test_misclick_close_folder_button_separated_from_modal_close(self):
        """Verify #btn-close-active-folder is separated from modal close button."""
        index_html = os.path.join(PLATFORM_ROOT, "web", "static", "index.html")
        with open(index_html, "r", encoding="utf-8") as f:
            html = f.read()

        assert 'id="btn-close-active-folder"' in html
        assert "border-rose" in html or "text-rose" in html, "Close button must have warning danger styling"

    def test_regular_user_config_pane_disabled_in_auth_manager_js(self):
        """Verify auth_manager.js locks and disables configuration inputs for regular users."""
        js_path = os.path.join(PLATFORM_ROOT, "web", "static", "auth_manager.js")
        with open(js_path, "r", encoding="utf-8") as f:
            js = f.read()

        assert "paneConfig.querySelectorAll('input, select, textarea')" in js
        assert "el.disabled = !isAdmin" in js
        assert "saveBtn.classList.toggle('hidden', !isAdmin)" in js
        assert "pane-config-readonly-banner" in js

    def test_copilot_abort_controller_and_stages_in_app_js(self):
        """Verify app.js includes AbortController, signal, and phased progress streaming."""
        js_path = os.path.join(PLATFORM_ROOT, "web", "static", "app.js")
        with open(js_path, "r", encoding="utf-8") as f:
            js = f.read()

        assert "activeCopilotAbortController" in js
        assert "new AbortController()" in js
        assert "signal: window.activeCopilotAbortController.signal" in js
        assert "window.activeCopilotAbortController.abort()" in js
        assert "cancelBtn.onclick" in js
        # Verify phased progress updates
        assert "phases" in js and "phaseIdx" in js and "copilot-phase-text" in js

    def test_create_project_invalid_architecture_fallback(self, client: TestClient, admin_token: str):
        """Adversarial probe: creating a project with unknown/gibberish MCU falls back gracefully."""
        resp = client.post(
            "/api/projects/create",
            json={
                "project_name": "challenger-unknown-mcu",
                "mcu": "QUANTUM-SUPER-MCU-9999",
                "auto_scaffold": False
            },
            headers={"X-Vulcan-Token": admin_token}
        )
        assert resp.status_code == 200, f"Expected graceful fallback, got {resp.status_code}"
        data = resp.json()
        assert data.get("success") is True
        proj_dir = data.get("project_dir", "")
        if os.path.exists(proj_dir):
            shutil.rmtree(proj_dir, ignore_errors=True)
