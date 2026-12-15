#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 纯前端客户端发行包构建与零源码泄露安全审计流水线

用法:
    python3 scripts/build_client_dist.py [--cloud-url https://api.turbopcb.com]

产物:
    dist-client/
      ├── index.html               (现代 React 19 + TS TurboPCB 工作台，可选注入云端后端基地址)
      ├── assets/                  (Vite 打包压缩后的静态资源)
      └── CLIENT_BUILD_AUDIT.json  (零 Python 核心源码 / 零密钥 / 零知识库泄露安全审计证书)
"""

import os
import sys
import json
import time
import shutil
import argparse
import subprocess

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(ROOT_DIR, "frontend")
FRONTEND_DIST_DIR = os.path.join(FRONTEND_DIR, "dist")
DIST_CLIENT_DIR = os.path.join(ROOT_DIR, "dist-client")


def build_client_distribution(default_cloud_url: str = "", run_vite_build: bool = False) -> dict:
    if run_vite_build or not os.path.isfile(os.path.join(FRONTEND_DIST_DIR, "index.html")):
        pnpm_bin = shutil.which("pnpm") or shutil.which("npm")
        if pnpm_bin and os.path.isdir(FRONTEND_DIR):
            cmd = [pnpm_bin, "run", "build:client"]
            subprocess.run(cmd, cwd=FRONTEND_DIR, check=True)

    if not os.path.isfile(os.path.join(FRONTEND_DIST_DIR, "index.html")):
        raise FileNotFoundError(f"未找到前端打包产物：{FRONTEND_DIST_DIR}/index.html，请先运行 pnpm --dir frontend build")

    if os.path.exists(DIST_CLIENT_DIR):
        shutil.rmtree(DIST_CLIENT_DIR)
    shutil.copytree(FRONTEND_DIST_DIR, DIST_CLIENT_DIR)

    # 注入默认云端 API 基地址（供 Tauri 桌面安装程序直连云端后端）
    index_html_path = os.path.join(DIST_CLIENT_DIR, "index.html")
    with open(index_html_path, "r", encoding="utf8") as f:
        html_txt = f.read()
    if default_cloud_url:
        inject = f'<script>window.TURBOPCB_CLOUD_API_BASE = "{default_cloud_url.rstrip("/")}";</script>\n  </head>'
        html_txt = html_txt.replace("</head>", inject, 1)
        with open(index_html_path, "w", encoding="utf8") as f:
            f.write(html_txt)

    # 自动化安全审计 (Zero-Backend, Zero-Skill, Zero-Secret, Zero-Admin-Portal Audit)
    leaked_py_files = []
    leaked_skill_files = []
    leaked_secrets = []
    leaked_admin_files = []
    processed_count = 0

    for root, _dirs, files in os.walk(DIST_CLIENT_DIR):
        for fname in files:
            processed_count += 1
            full_p = os.path.join(root, fname)
            rel_p = os.path.relpath(full_p, DIST_CLIENT_DIR)
            if fname.endswith((".py", ".pyc", ".pyo", ".pyd", ".so", ".db", ".sqlite")):
                leaked_py_files.append(rel_p)
            if fname in ("SKILL.md", "cheatsheet.md", "patterns.md", "licenses.json", "users.json", "auth_secret.key", ".env"):
                leaked_skill_files.append(rel_p)
            if fname == "admin.html" or "admin-main" in fname:
                leaked_admin_files.append(rel_p)
            if fname.endswith((".html", ".js", ".css", ".json")):
                try:
                    with open(full_p, "r", encoding="utf8", errors="ignore") as f:
                        txt = f.read()
                    if any(tok in txt for tok in ("100.113.144.63", "sk-ant-", "sk-or-v1-")):
                        leaked_secrets.append(rel_p)
                    if any(tok in txt for tok in ("/api/admin/", "AdminConsoleView", "AdminApp")):
                        leaked_admin_files.append(rel_p)
                except Exception:
                    pass

    audit_passed = (
        len(leaked_py_files) == 0
        and len(leaked_skill_files) == 0
        and len(leaked_secrets) == 0
        and len(leaked_admin_files) == 0
    )

    audit_report = {
        "platform": "TurboPCB",
        "build_timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dist_dir": DIST_CLIENT_DIR,
        "default_cloud_url": default_cloud_url or "same-origin / user-configurable",
        "files_count": processed_count,
        "security_audit": {
            "passed": audit_passed,
            "python_or_db_files_count": len(leaked_py_files),
            "skill_or_secret_files_count": len(leaked_skill_files),
            "leaked_secret_tokens_count": len(leaked_secrets),
            "leaked_admin_portal_count": len(leaked_admin_files),
            "leaked_py_files": leaked_py_files,
            "leaked_skill_files": leaked_skill_files,
            "leaked_secrets": leaked_secrets,
            "leaked_admin_files": leaked_admin_files,
        },
    }

    with open(os.path.join(DIST_CLIENT_DIR, "CLIENT_BUILD_AUDIT.json"), "w", encoding="utf8") as f:
        json.dump(audit_report, f, indent=2, ensure_ascii=False)

    return audit_report


def main():
    parser = argparse.ArgumentParser(description="Build TurboPCB standalone client distribution (dist-client/)")
    parser.add_argument("--cloud-url", default="", help="Default TurboPCB Cloud API Base URL to embed")
    parser.add_argument("--build-vite", action="store_true", help="Run frontend Vite build before packaging")
    args = parser.parse_args()

    report = build_client_distribution(default_cloud_url=args.cloud_url, run_vite_build=args.build_vite)
    sec = report["security_audit"]
    print("=" * 72)
    print("📦 TurboPCB 纯前端客户发行包构建与安全审计报告")
    print("=" * 72)
    print(f"📁 输出目录: {report['dist_dir']}")
    print(f"📄 静态资源数: {report['files_count']}")
    print(f"🛡️ 后端源码/数据库残留: {sec['python_or_db_files_count']} (期望: 0)")
    print(f"🛡️ 知识库/密钥文件残留: {sec['skill_or_secret_files_count']} (期望: 0)")
    print(f"🛡️ 敏感密钥/内网地址泄露: {sec['leaked_secret_tokens_count']} (期望: 0)")
    print(f"🛡️ 管理后台代码/接口残留: {sec['leaked_admin_portal_count']} (期望: 0)")
    print(f"✅ 安全审计结论: {'PASSED' if sec['passed'] else 'FAILED'}")
    print("=" * 72)
    if not sec["passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
