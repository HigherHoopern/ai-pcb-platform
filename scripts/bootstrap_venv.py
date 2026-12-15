#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bootstrap isolated .venv by cloning matching distributions from same-ABI base Python.

Why:
  When creating a strictly isolated local `.venv` (`include-system-site-packages = false`)
  on machines with slow/restricted PyPI connectivity, if the base Python interpreter that
  created `.venv` already has the exact same ABI packages installed, copying only the
  required distributions' RECORD files into `.venv/lib/pythonX.Y/site-packages` produces a
  100% self-contained, isolated `.venv` in ~2 seconds. Any still-missing packages are then
  installed normally by `uv pip` / `pip` in `start.sh`.
"""

import importlib.metadata as im
import os
import re
import shutil
import stat
import sys
import sysconfig


def parse_requirement_names(req_file: str) -> list[str]:
    names: list[str] = []
    if not os.path.isfile(req_file):
        return names
    with open(req_file, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            m = re.match(r"^([A-Za-z0-9_.-]+)(?:\[([^\]]+)\])?", line)
            if m:
                names.append(m.group(1))
                # Include optional extras like uvicorn[standard] if available locally
                if m.group(1).lower() == "uvicorn" and m.group(2):
                    names.extend(["httptools", "python-dotenv", "pyyaml", "uvloop", "watchfiles", "websockets"])
    return names


def resolve_local_distributions(root_names: list[str]) -> dict[str, im.Distribution]:
    seen: dict[str, im.Distribution] = {}
    queue = list(root_names)
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"

    while queue:
        name = queue.pop(0)
        norm = re.sub(r"[-_.]+", "-", name).lower()
        if norm in seen:
            continue
        try:
            dist = im.distribution(name)
        except im.PackageNotFoundError:
            continue
        seen[norm] = dist

        for req in dist.requires or []:
            if ";" in req:
                req_main, marker = req.split(";", 1)
                marker_l = marker.lower()
                if "extra" in marker_l:
                    continue
                if "win32" in marker_l or "cygwin" in marker_l:
                    continue
                if sys.platform == "darwin" and "linux" in marker_l and "darwin" not in marker_l:
                    continue
                if f'python_version < "{py_ver}"' in marker or f"python_version < '{py_ver}'" in marker:
                    continue
                if 'python_version < "3.11"' in marker or "python_version < '3.11'" in marker:
                    continue
            else:
                req_main = req
            m = re.match(r"^([A-Za-z0-9_.-]+)", req_main.strip())
            if m:
                queue.append(m.group(1))

    return seen


def copy_dist_into_venv(dist: im.Distribution, target_site: str, venv_dir: str, venv_python: str) -> int:
    files = list(dist.files or [])
    if not files:
        return 0

    copied = 0
    venv_bin = os.path.join(venv_dir, "bin")
    os.makedirs(venv_bin, exist_ok=True)

    for rel in files:
        src = str(dist.locate_file(rel))
        if not os.path.exists(src) or os.path.isdir(src):
            continue
        rel_str = str(rel).replace("\\", "/")
        # Skip bytecode caches; Python regenerates them cleanly inside .venv
        if "/__pycache__/" in rel_str or rel_str.endswith(".pyc"):
            continue

        if rel_str.startswith("../../bin/") or rel_str.startswith("../../../bin/"):
            script_name = os.path.basename(rel_str)
            dst = os.path.join(venv_bin, script_name)
            try:
                with open(src, "rb") as rf:
                    raw = rf.read()
                if raw.startswith(b"#!") and b"python" in raw.splitlines()[0].lower():
                    lines = raw.splitlines(keepends=True)
                    lines[0] = f"#!{venv_python}\n".encode("utf-8")
                    raw = b"".join(lines)
                with open(dst, "wb") as wf:
                    wf.write(raw)
                st = os.stat(src)
                os.chmod(dst, st.st_mode | stat.S_IXUSR)
                copied += 1
            except Exception:
                pass
            continue

        if rel_str.startswith(".."):
            continue

        dst = os.path.join(target_site, rel_str)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1

    return copied


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: bootstrap_venv.py <venv_dir> <requirements_txt>", file=sys.stderr)
        return 2

    venv_dir = os.path.abspath(sys.argv[1])
    req_file = os.path.abspath(sys.argv[2])
    venv_python = os.path.join(venv_dir, "bin", "python")

    py_dir = f"python{sys.version_info.major}.{sys.version_info.minor}"
    target_site = os.path.join(venv_dir, "lib", py_dir, "site-packages")
    if not os.path.isdir(target_site):
        print(f"[bootstrap_venv] Target site-packages mismatch (expected {target_site}), skipping local clone.")
        return 1

    base_site = sysconfig.get_paths().get("purelib", "")
    if not base_site or os.path.abspath(base_site) == os.path.abspath(target_site):
        return 1

    roots = parse_requirement_names(req_file)
    dists = resolve_local_distributions(roots)
    if not dists:
        return 1

    # 检测 .venv 中已经安装好的分发包，严禁拿宿主机旧包覆盖 .venv 已有新包！
    existing_in_venv: set[str] = set()
    for d_info in im.distributions(path=[target_site]):
        try:
            d_name = d_info.metadata.get("Name") or ""
            if d_name:
                existing_in_venv.add(re.sub(r"[-_.]+", "-", d_name).lower())
        except Exception:
            pass

    total_files = 0
    cloned_pkgs = 0
    for norm_name, dist in dists.items():
        if norm_name in existing_in_venv:
            continue
        total_files += copy_dist_into_venv(dist, target_site, venv_dir, venv_python)
        cloned_pkgs += 1

    print(f"[bootstrap_venv] 已从本机基础环境补充克隆 {cloned_pkgs} 个缺失依赖包（共 {total_files} 个文件）至 {target_site}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
