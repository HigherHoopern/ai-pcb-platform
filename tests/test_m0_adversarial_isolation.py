#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Adversarial stress test suite for Milestone M0: Git Engineering Structure & Environment Isolation.

Created by Challenger 2 to empirically verify:
- Deeply nested files in workspaces/tenants/, workspaces/users/, .sim_build/, *.lck, *.pyc, .agents/
- Untracked secrets and real filesystem creation vs git status --ignored / git check-ignore
- Remote isolation from xterai_lzx and git remote config
- Clean branch switching and commit integrity
"""

import os
import shutil
import subprocess
import pytest

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestM0AdversarialStress:
    """Empirical adversarial stress testing of M0 isolation boundaries."""

    def test_nested_workspaces_tenants_isolation(self):
        """Stress-test workspaces/tenants/ with deep nesting, unicode, spaces, and hidden files."""
        paths = [
            "workspaces/tenants/t1/project1/src/main.c",
            "workspaces/tenants/t1/.hidden_token",
            "workspaces/tenants/tenant with spaces/test.txt",
            "workspaces/tenants/中文租户/项目A/main.kicad_pcb",
            "workspaces/tenants/deep/a/b/c/d/e/file.dat",
        ]
        created = []
        try:
            for rel in paths:
                full = os.path.join(PLATFORM_ROOT, rel)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "w", encoding="utf-8") as f:
                    f.write("ADVERSARIAL_TENANT_DATA")
                created.append(full)

                # 1. git check-ignore must return code 0
                res = subprocess.run(["git", "check-ignore", rel], cwd=PLATFORM_ROOT, capture_output=True, text=True)
                assert res.returncode == 0, f"Path {rel} must be ignored by .gitignore"

            # 2. git status --porcelain must NOT show any of these files as untracked (??)
            status_res = subprocess.run(["git", "status", "--porcelain"], cwd=PLATFORM_ROOT, capture_output=True, text=True)
            for rel in paths:
                assert rel not in status_res.stdout, f"Path {rel} leaked into git status:\n{status_res.stdout}"

            # 3. git add must be rejected
            for rel in paths:
                add_res = subprocess.run(["git", "add", rel], cwd=PLATFORM_ROOT, capture_output=True, text=True)
                assert add_res.returncode != 0, f"git add on {rel} should have failed due to .gitignore"

        finally:
            for p in created:
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            for d in ["workspaces/tenants/t1", "workspaces/tenants/tenant with spaces", "workspaces/tenants/中文租户", "workspaces/tenants/deep"]:
                full_d = os.path.join(PLATFORM_ROOT, d)
                if os.path.isdir(full_d):
                    shutil.rmtree(full_d, ignore_errors=True)

    def test_nested_workspaces_users_isolation(self):
        """Stress-test workspaces/users/ with deep nesting, unicode, and secret files."""
        paths = [
            "workspaces/users/alice/proj/hardware/board.kicad_pcb",
            "workspaces/users/alice/.secret_token",
            "workspaces/users/user 123/file.txt",
            "workspaces/users/张三/工程1/file.txt",
            "workspaces/users/deep/level1/level2/level3/output.log",
        ]
        created = []
        try:
            for rel in paths:
                full = os.path.join(PLATFORM_ROOT, rel)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "w", encoding="utf-8") as f:
                    f.write("ADVERSARIAL_USER_DATA")
                created.append(full)

                res = subprocess.run(["git", "check-ignore", rel], cwd=PLATFORM_ROOT, capture_output=True, text=True)
                assert res.returncode == 0, f"Path {rel} must be ignored by .gitignore"

            status_res = subprocess.run(["git", "status", "--porcelain"], cwd=PLATFORM_ROOT, capture_output=True, text=True)
            for rel in paths:
                assert rel not in status_res.stdout, f"Path {rel} leaked into git status:\n{status_res.stdout}"

        finally:
            for p in created:
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            for d in ["workspaces/users/alice", "workspaces/users/user 123", "workspaces/users/张三", "workspaces/users/deep"]:
                full_d = os.path.join(PLATFORM_ROOT, d)
                if os.path.isdir(full_d):
                    shutil.rmtree(full_d, ignore_errors=True)

    def test_sim_build_isolation_at_all_depths(self):
        """Verify .sim_build/ directory is ignored at root and arbitrary depths."""
        paths = [
            ".sim_build/output.log",
            "workspaces/smart-env-alarm-01/.sim_build/sim_test.out",
            "deep/arbitrary/subpath/.sim_build/cache.bin",
        ]
        for rel in paths:
            res = subprocess.run(["git", "check-ignore", "-v", rel], cwd=PLATFORM_ROOT, capture_output=True, text=True)
            assert res.returncode == 0, f"Path {rel} should match .sim_build rule: {res.stderr}"

    def test_kicad_locks_isolation_at_all_depths(self):
        """Verify *.lck, *.kicad_prl, *~*.kicad_* are ignored at arbitrary depths."""
        paths = [
            "root_lock.lck",
            "hardware/nested_lock.lck",
            "workspaces/smart-env-alarm-01/hardware/deep.lck",
            "a/b/c/d/test.lck",
            "test_design.kicad_prl",
            "hardware/test_design.kicad_prl",
            "hardware/~Smart-Env-Alarm-01.kicad_pro.lck",
        ]
        for rel in paths:
            res = subprocess.run(["git", "check-ignore", "-v", rel], cwd=PLATFORM_ROOT, capture_output=True, text=True)
            assert res.returncode == 0, f"KiCad lock/cache {rel} must be ignored by .gitignore"

    def test_pyc_and_bytecode_isolation(self):
        """Verify *.pyc, *.pyo, *.pyd, and __pycache__ are ignored globally."""
        paths = [
            "root.pyc",
            "core/module.pyc",
            "core/__pycache__/module.cpython-312.pyc",
            "deep/nested/pkg/test.pyc",
            "core/test.pyo",
            "core/test.pyd",
            "core/test$py.class",
        ]
        for rel in paths:
            res = subprocess.run(["git", "check-ignore", "-v", rel], cwd=PLATFORM_ROOT, capture_output=True, text=True)
            assert res.returncode == 0, f"Bytecode {rel} must be ignored by .gitignore"

    def test_agents_coordination_metadata_isolation(self):
        """Verify .agents/ directory is strictly ignored at root and inside subpaths."""
        paths = [
            ".agents/test.txt",
            ".agents/teamwork/teamwork_challenger_m0_2/handoff.md",
            ".agents/subpath/metadata.json",
        ]
        for rel in paths:
            res = subprocess.run(["git", "check-ignore", "-v", rel], cwd=PLATFORM_ROOT, capture_output=True, text=True)
            assert res.returncode == 0, f"Agent path {rel} must be ignored by .gitignore"

    def test_secrets_and_user_credentials_isolation(self):
        """Verify critical secrets and dynamic state are strictly ignored and untracked."""
        # Check that they are ignored
        secret_paths = [
            "config/auth_secret.key",
            "config/users.json",
            "config/user_state/admin.json",
            "config/user_state/nested/token.json",
            "secret.key",
            "keys/my_secret.key",
            ".env",
            ".env.production",
        ]
        for rel in secret_paths:
            res = subprocess.run(["git", "check-ignore", "-v", rel], cwd=PLATFORM_ROOT, capture_output=True, text=True)
            assert res.returncode == 0, f"Secret {rel} must be ignored by .gitignore"

        # Check that existing secrets are NOT tracked by git
        ls_res = subprocess.run(
            ["git", "ls-files", "config/auth_secret.key", "config/users.json", "config/user_state"],
            cwd=PLATFORM_ROOT,
            capture_output=True,
            text=True
        )
        assert ls_res.stdout.strip() == "", f"Secrets must NOT be tracked by git: {ls_res.stdout}"

    def test_remote_isolation_from_xterai_lzx(self):
        """Verify absolute isolation from remote host xterai_lzx."""
        # 1. git remote -v must not contain xterai_lzx
        remotes = subprocess.run(["git", "remote", "-v"], cwd=PLATFORM_ROOT, capture_output=True, text=True)
        assert "xterai_lzx" not in remotes.stdout

        # 2. .git/config must not contain xterai_lzx
        with open(os.path.join(PLATFORM_ROOT, ".git", "config"), "r", encoding="utf-8") as f:
            git_config = f.read()
        assert "xterai_lzx" not in git_config

        # 3. No active push hooks
        hooks_dir = os.path.join(PLATFORM_ROOT, ".git", "hooks")
        for f in os.listdir(hooks_dir):
            if not f.endswith(".sample"):
                # any active hook must not reference xterai
                with open(os.path.join(hooks_dir, f), "r", encoding="utf-8", errors="ignore") as hf:
                    assert "xterai" not in hf.read()

    def test_clean_branch_switching_and_baseline_integrity(self):
        """Verify main is pristine at 2ef1f1a, dev has atomic commit 577bee4, and switching is clean."""
        # main hash
        main_rev = subprocess.run(["git", "rev-parse", "main"], cwd=PLATFORM_ROOT, capture_output=True, text=True)
        assert main_rev.stdout.strip() == "2ef1f1adfa03703a0a9702d205b207f01e4d9a7e"

        # origin/main hash
        origin_rev = subprocess.run(["git", "rev-parse", "origin/main"], cwd=PLATFORM_ROOT, capture_output=True, text=True)
        assert origin_rev.stdout.strip() == "2ef1f1adfa03703a0a9702d205b207f01e4d9a7e"

        # dev commit 577bee4
        dev_rev = subprocess.run(["git", "rev-parse", "dev"], cwd=PLATFORM_ROOT, capture_output=True, text=True)
        assert dev_rev.stdout.strip().startswith("577bee4")

        # Checkout main and return to dev cleanly
        c1 = subprocess.run(["git", "checkout", "main"], cwd=PLATFORM_ROOT, capture_output=True, text=True)
        assert c1.returncode == 0, f"Checkout main failed: {c1.stderr}"
        c2 = subprocess.run(["git", "checkout", "dev"], cwd=PLATFORM_ROOT, capture_output=True, text=True)
        assert c2.returncode == 0, f"Checkout dev failed: {c2.stderr}"
