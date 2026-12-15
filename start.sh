#!/usr/bin/env bash
# ==============================================================================
# TurboPCB 前后端一键启动脚本 (start.sh)
# 特性：
#   1. 严格在项目独立 Python 3 虚拟环境 (.venv) 中运行后端（不存在则自动创建并装齐依赖）
#   2. 自动隔离外部终端残留的其他虚拟环境 (VIRTUAL_ENV)，避免串环境报错
#   3. 默认一键同时启动：
#        - 后端云端核心服务 (FastAPI + Uvicorn + WSS，运行于 Python3 .venv -> 127.0.0.1:18960)
#        - 前端独立工作台服务 (React 19 + Vite，支持 API/WSS 代理 -> 127.0.0.1:15160)
#   4. 自动加载根目录 .env 密钥配置（DeepSeek / Kimi / Qwen / Gemini / Opus / 天博 Webhook）
#   5. 纯本地运行前后端，不启动任何 Docker 容器
#
# 用法：
#   ./start.sh              一键启动前后端分离本地服务 (前端 15160 + 后端 18960)
#   ./start.sh --prod       单端口构建托管模式（打包 frontend/dist 并仅由 18960 托管）
#   ./start.sh --reinstall  强制重新同步 Python 3 虚拟环境与前端依赖
#   NO_BROWSER=1 ./start.sh 启动时不自动打开系统浏览器
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
VENV_DIR="${SCRIPT_DIR}/.venv"
VENV_PYTHON="${VENV_DIR}/bin/python"
VENV_PIP="${VENV_DIR}/bin/pip"
REQ_FILE="${SCRIPT_DIR}/requirements.txt"
REQ_STAMP="${VENV_DIR}/.requirements.sha256"
ENV_FILE="${SCRIPT_DIR}/.env"

FRONTEND_DIR="${SCRIPT_DIR}/frontend"
FRONTEND_DIST_INDEX="${FRONTEND_DIR}/dist/index.html"
ADMIN_DIST_HTML="${FRONTEND_DIR}/dist-admin/admin.html"
PID_FILE="${SCRIPT_DIR}/.server.pid"
FE_PID_FILE="${SCRIPT_DIR}/.frontend.pid"
LOG_FILE="${SCRIPT_DIR}/server.log"
FE_LOG_FILE="${SCRIPT_DIR}/frontend.log"

HOST="${TURBOPCB_HOST:-127.0.0.1}"
PORT="${TURBOPCB_BACKEND_PORT:-18960}"
FE_PORT="${TURBOPCB_FRONTEND_PORT:-15160}"
export TURBOPCB_HOST="${HOST}"
export TURBOPCB_BACKEND_PORT="${PORT}"
export TURBOPCB_FRONTEND_PORT="${FE_PORT}"
BACKEND_URL="http://${HOST}:${PORT}"
FRONTEND_URL="http://${HOST}:${FE_PORT}"

# 默认启动前后端双服务；传入 --prod 时改为单端口生产托管
SEPARATE_FRONTEND=1
FORCE_REINSTALL=0
for arg in "$@"; do
    case "${arg}" in
        --prod|--single)
            SEPARATE_FRONTEND=0
            ;;
        --dev|-d)
            SEPARATE_FRONTEND=1
            ;;
        --reinstall)
            FORCE_REINSTALL=1
            ;;
        -h|--help)
            sed -n '2,20p' "$0"
            exit 0
            ;;
    esac
done

GREEN="\033[92m"
CYAN="\033[96m"
YELLOW="\033[93m"
RED="\033[91m"
RESET="\033[0m"

echo -e "\n${CYAN}==============================================================${RESET}"
echo -e "${CYAN}   TurboPCB 通用 PCB 设计平台 — 前后端一键启动 (Python3 venv)   ${RESET}"
echo -e "${CYAN}==============================================================${RESET}"
if [ "${SEPARATE_FRONTEND}" -eq 1 ]; then
    echo -e "  [*] 运行模式: 前后端分离双进程 (后端 ${PORT} [Python3 .venv] + 前端 ${FE_PORT} [Vite])"
else
    echo -e "  [*] 运行模式: 单端口生产托管 (后端 ${PORT} [Python3 .venv] 托管 frontend/dist)"
fi

# 补充常见工具目录（兼容非交互式 Shell / 桌面快捷启动）
for extra_path in \
    "${HOME}/.local/bin" \
    "${HOME}/Library/pnpm" \
    "/opt/homebrew/bin" \
    "/usr/local/bin"; do
    if [ -d "${extra_path}" ] && [[ ":${PATH}:" != *":${extra_path}:"* ]]; then
        export PATH="${extra_path}:${PATH}"
    fi
done
if [ -d "${HOME}/.nvm/versions/node" ]; then
    LATEST_NVM_BIN="$(ls -d "${HOME}"/.nvm/versions/node/*/bin 2>/dev/null | sort -V | tail -n 1 || true)"
    if [ -n "${LATEST_NVM_BIN}" ] && [[ ":${PATH}:" != *":${LATEST_NVM_BIN}:"* ]]; then
        export PATH="${LATEST_NVM_BIN}:${PATH}"
    fi
fi

# 加载根目录 .env 环境变量（若存在）
if [ -f "${ENV_FILE}" ]; then
    set -a
    # shellcheck disable=SC1090
    source "${ENV_FILE}" 2>/dev/null || true
    set +a
    echo -e "  [${GREEN}✓ OK${RESET}] 已加载环境配置文件: .env"
fi

# ------------------------------------------------------------------------------
# 1. 隔离外部虚拟环境并准备/激活本项目独立 Python 3 虚拟环境 (.venv)
# ------------------------------------------------------------------------------
if [ -n "${VIRTUAL_ENV:-}" ] && [ "${VIRTUAL_ENV}" != "${VENV_DIR}" ]; then
    echo -e "  [${YELLOW}! INFO${RESET}] 检测到外部虚拟环境 (${VIRTUAL_ENV})，已隔离并切换至本项目 .venv"
    EXT_BIN="${VIRTUAL_ENV}/bin"
    PATH=":${PATH}:"
    PATH="${PATH//:${EXT_BIN}:/:}"
    PATH="${PATH#:}"
    PATH="${PATH%:}"
    export PATH
    unset VIRTUAL_ENV
fi

pick_base_python3() {
    local cand
    for cand in \
        "/opt/miniconda3/bin/python3" \
        "/opt/anaconda3/bin/python3" \
        "/opt/homebrew/bin/python3" \
        "/usr/local/bin/python3" \
        "$(command -v python3 2>/dev/null || true)" \
        "/usr/bin/python3"; do
        if [ -n "${cand}" ] && [ -x "${cand}" ]; then
            if "${cand}" -c "import sys; assert sys.version_info >= (3, 10)" >/dev/null 2>&1; then
                echo "${cand}"
                return 0
            fi
        fi
    done
    return 1
}

if [ ! -x "${VENV_PYTHON}" ]; then
    echo -e "  [*] 未检测到项目 Python 3 虚拟环境 (.venv)，正在创建..."
    BASE_PYTHON="$(pick_base_python3 || true)"
    if [ -z "${BASE_PYTHON}" ]; then
        echo -e "  [${RED}✗ ERROR${RESET}] 未找到 Python 3.10+ 解释器，请先安装 Python 3！"
        exit 1
    fi
    echo -e "  [*] 创建虚拟环境: ${BASE_PYTHON} -m venv ${VENV_DIR}"
    "${BASE_PYTHON}" -m venv "${VENV_DIR}"
    echo -e "  [${GREEN}✓ OK${RESET}] Python 3 独立虚拟环境 (.venv) 创建完成"
else
    VENV_PY_VER="$("${VENV_PYTHON}" --version 2>&1 || true)"
    echo -e "  [${GREEN}✓ OK${RESET}] 已定位项目 Python 3 虚拟环境: ${VENV_DIR} (${VENV_PY_VER})"
fi

# 激活项目独立 Python 3 虚拟环境
# shellcheck disable=SC1091
source "${VENV_DIR}/bin/activate"
export VIRTUAL_ENV="${VENV_DIR}"

calc_req_hash() {
    if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "${REQ_FILE}" | awk '{print $1}'
    elif command -v sha256sum >/dev/null 2>&1; then
        sha256sum "${REQ_FILE}" | awk '{print $1}'
    else
        wc -c < "${REQ_FILE}" | tr -d ' '
    fi
}

python_deps_ready() {
    "${VENV_PYTHON}" - "${REQ_FILE}" >/dev/null 2>&1 <<'PYDEPS'
import sys
from importlib.metadata import version
from packaging.requirements import Requirement

import fastapi, uvicorn, websockets, multipart, httpx, requests, fitz, docx, pandas, openpyxl, PIL, pycparser, sqlite3

with open(sys.argv[1], encoding="utf-8") as requirements:
    for line in requirements:
        entry = line.partition("#")[0].strip()
        if entry:
            req = Requirement(entry)
            if (not req.marker or req.marker.evaluate()) and version(req.name) not in req.specifier:
                sys.exit(1)
PYDEPS
}

NEED_PIP_INSTALL=${FORCE_REINSTALL}
if ! python_deps_ready; then
    NEED_PIP_INSTALL=1
fi
if [ -f "${REQ_FILE}" ]; then
    CUR_REQ_HASH="$(calc_req_hash)"
    OLD_REQ_HASH="$(cat "${REQ_STAMP}" 2>/dev/null || true)"
    if [ "${CUR_REQ_HASH}" != "${OLD_REQ_HASH}" ]; then
        NEED_PIP_INSTALL=1
    fi
fi

install_python_deps() {
    local idx_url="$1"
    if command -v uv >/dev/null 2>&1; then
        if [ -n "${idx_url}" ]; then
            env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u all_proxy -u ALL_PROXY \
                UV_HTTP_TIMEOUT=300 uv pip install --python "${VENV_PYTHON}" -r "${REQ_FILE}" --index-url "${idx_url}"
        else
            UV_HTTP_TIMEOUT=300 uv pip install --python "${VENV_PYTHON}" -r "${REQ_FILE}"
        fi
    else
        if [ -n "${idx_url}" ]; then
            env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u all_proxy -u ALL_PROXY \
                "${VENV_PIP}" install --disable-pip-version-check --timeout 180 -r "${REQ_FILE}" -i "${idx_url}"
        else
            "${VENV_PIP}" install --disable-pip-version-check --timeout 180 -r "${REQ_FILE}"
        fi
    fi
}

if [ "${NEED_PIP_INSTALL}" -eq 1 ] && [ -f "${REQ_FILE}" ]; then
    if [ "${FORCE_REINSTALL}" -eq 0 ] && [ -f "${SCRIPT_DIR}/scripts/bootstrap_venv.py" ]; then
        BASE_PYTHON_CLONE="$(pick_base_python3 || true)"
        if [ -n "${BASE_PYTHON_CLONE}" ]; then
            echo -e "  [*] 正在快速克隆宿主机基础依赖至项目 .venv..."
            "${BASE_PYTHON_CLONE}" "${SCRIPT_DIR}/scripts/bootstrap_venv.py" "${VENV_DIR}" "${REQ_FILE}" || true
        fi
    fi

    if ! python_deps_ready || [ "${FORCE_REINSTALL}" -eq 1 ]; then
        echo -e "  [*] 正在项目虚拟环境 (.venv) 中安装/更新 Python 依赖..."
        if ! install_python_deps "https://pypi.tuna.tsinghua.edu.cn/simple"; then
            echo -e "  [${YELLOW}! WARN${RESET}] 清华源失败，切换阿里云镜像源..."
            if ! install_python_deps "https://mirrors.aliyun.com/pypi/simple"; then
                echo -e "  [${YELLOW}! WARN${RESET}] 镜像源失败，回退官方 PyPI..."
                install_python_deps ""
            fi
        fi
    fi
    calc_req_hash > "${REQ_STAMP}"
    echo -e "  [${GREEN}✓ OK${RESET}] Python 3 虚拟环境依赖同步完成"
else
    [ -f "${REQ_FILE}" ] && calc_req_hash > "${REQ_STAMP}"
    echo -e "  [${GREEN}✓ OK${RESET}] Python 3 虚拟环境依赖已全部就绪"
fi

# ------------------------------------------------------------------------------
# 2. 检查前端 Node 环境与依赖 (frontend/node_modules)
# ------------------------------------------------------------------------------
PKG_MGR=""
if command -v pnpm >/dev/null 2>&1; then
    PKG_MGR="pnpm"
elif command -v npm >/dev/null 2>&1; then
    PKG_MGR="npm"
fi

if [ -d "${FRONTEND_DIR}" ] && [ -f "${FRONTEND_DIR}/package.json" ]; then
    if [ -z "${PKG_MGR}" ]; then
        if [ "${SEPARATE_FRONTEND}" -eq 1 ]; then
            echo -e "  [${YELLOW}! WARN${RESET}] 未检测到 pnpm/npm，自动切换为后端 ${PORT} 托管已构建前端模式"
            SEPARATE_FRONTEND=0
        fi
    else
        if [ ! -d "${FRONTEND_DIR}/node_modules" ] || [ "${FORCE_REINSTALL}" -eq 1 ]; then
            echo -e "  [*] 正在使用 ${PKG_MGR} 安装前端依赖 (frontend/node_modules)..."
            (
                cd "${FRONTEND_DIR}"
                npm_config_registry=https://registry.npmmirror.com "${PKG_MGR}" install
            )
            echo -e "  [${GREEN}✓ OK${RESET}] 前端依赖安装完成"
        fi

        # 单端口 --prod 模式或尚无 dist/dist-admin 产物时，自动打包供后端端口直出
        NEED_FE_BUILD=0
        if [ ! -f "${FRONTEND_DIST_INDEX}" ] || [ ! -f "${ADMIN_DIST_HTML}" ]; then
            NEED_FE_BUILD=1
        elif [ "${SEPARATE_FRONTEND}" -eq 0 ] && [ -d "${FRONTEND_DIR}/src" ]; then
            if find "${FRONTEND_DIR}/src" -type f -newer "${FRONTEND_DIST_INDEX}" 2>/dev/null | grep -q .; then
                NEED_FE_BUILD=1
            fi
        fi
        if [ "${NEED_FE_BUILD}" -eq 1 ]; then
            echo -e "  [*] 正在构建前端静态产物 (frontend/dist)..."
            (
                cd "${FRONTEND_DIR}"
                "${PKG_MGR}" run build
            )
            echo -e "  [${GREEN}✓ OK${RESET}] 前端构建完成"
        fi
    fi
fi

# ------------------------------------------------------------------------------
# 3. 启动 TurboPCB 后端服务（严格在 Python 3 .venv 中运行）
# ------------------------------------------------------------------------------
backend_running=0
PID=""
if [ -f "${PID_FILE}" ]; then
    PID="$(cat "${PID_FILE}" 2>/dev/null || true)"
    if [ -n "${PID}" ] && ps -p "${PID}" >/dev/null 2>&1; then
        backend_running=1
    fi
fi
PORT_PID="$(lsof -tiTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
if [ -n "${PORT_PID}" ]; then
    backend_running=1
    PID="${PORT_PID}"
fi

spawn_detached() {
    local workdir="$1"
    local logfile="$2"
    local pidfile="$3"
    shift 3
    "${VENV_PYTHON}" -c '
import os, sys, subprocess
workdir, logfile, pidfile = sys.argv[1], sys.argv[2], sys.argv[3]
cmd = sys.argv[4:]
with open(logfile, "wb") as lf:
    proc = subprocess.Popen(
        cmd,
        cwd=workdir,
        stdin=subprocess.DEVNULL,
        stdout=lf,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
        env=os.environ.copy(),
    )
with open(pidfile, "w", encoding="utf8") as pf:
    pf.write(str(proc.pid))
' "${workdir}" "${logfile}" "${pidfile}" "$@"
}

if [ "${backend_running}" -eq 1 ]; then
    echo -e "  [${YELLOW}! INFO${RESET}] TurboPCB 后端已在运行中 (PID: ${PID}, 端口: ${PORT})"
else
    echo -e "  [*] 正在 Python 3 虚拟环境中启动后端服务 (${HOST}:${PORT})..."
    spawn_detached "${SCRIPT_DIR}" "${LOG_FILE}" "${PID_FILE}" \
        "${VENV_PYTHON}" -m uvicorn web.server:app \
        --host "${HOST}" \
        --port "${PORT}" \
        --app-dir "${SCRIPT_DIR}"
    SERVER_PID="$(cat "${PID_FILE}" 2>/dev/null || true)"

    started=0
    for _ in $(seq 1 40); do
        if curl --noproxy '*' -fsS "${BACKEND_URL}/api/health" >/dev/null 2>&1; then
            started=1
            break
        fi
        if ! ps -p "${SERVER_PID}" >/dev/null 2>&1; then
            break
        fi
        sleep 0.5
    done

    if [ "${started}" -eq 1 ]; then
        echo -e "  [${GREEN}✓ SUCCESS${RESET}] TurboPCB 后端启动成功 (PID: ${SERVER_PID}, .venv Python)"
    else
        echo -e "  [${RED}✗ ERROR${RESET}] 后端服务启动失败，最近日志 (${LOG_FILE})："
        tail -n 30 "${LOG_FILE}" || true
        rm -f "${PID_FILE}"
        exit 1
    fi
fi

# ------------------------------------------------------------------------------
# 4. 启动 TurboPCB 独立前端服务 (Vite + React 19, 默认端口 15160)
# ------------------------------------------------------------------------------
OPEN_URL="${BACKEND_URL}"
if [ "${SEPARATE_FRONTEND}" -eq 1 ] && [ -n "${PKG_MGR}" ] && [ -d "${FRONTEND_DIR}" ]; then
    fe_running=0
    FE_PID=""
    if [ -f "${FE_PID_FILE}" ]; then
        FE_PID="$(cat "${FE_PID_FILE}" 2>/dev/null || true)"
        if [ -n "${FE_PID}" ] && ps -p "${FE_PID}" >/dev/null 2>&1; then
            fe_running=1
        fi
    fi
    FE_PORT_PID="$(lsof -tiTCP:"${FE_PORT}" -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
    if [ -n "${FE_PORT_PID}" ]; then
        fe_running=1
        FE_PID="${FE_PORT_PID}"
    fi

    if [ "${fe_running}" -eq 1 ]; then
        echo -e "  [${YELLOW}! INFO${RESET}] TurboPCB 前端已在运行中 (PID: ${FE_PID}, 端口: ${FE_PORT})"
    else
        echo -e "  [*] 正在启动前端工作台服务 (${HOST}:${FE_PORT})..."
        VITE_BIN="${FRONTEND_DIR}/node_modules/.bin/vite"
        if [ -x "${VITE_BIN}" ]; then
            spawn_detached "${FRONTEND_DIR}" "${FE_LOG_FILE}" "${FE_PID_FILE}" \
                "${VITE_BIN}" --host "${HOST}" --port "${FE_PORT}" --strictPort
        elif [ "${PKG_MGR}" = "pnpm" ]; then
            spawn_detached "${FRONTEND_DIR}" "${FE_LOG_FILE}" "${FE_PID_FILE}" \
                pnpm exec vite --host "${HOST}" --port "${FE_PORT}" --strictPort
        else
            spawn_detached "${FRONTEND_DIR}" "${FE_LOG_FILE}" "${FE_PID_FILE}" \
                npm run dev -- --host "${HOST}" --port "${FE_PORT}" --strictPort
        fi
        FE_PID="$(cat "${FE_PID_FILE}" 2>/dev/null || true)"

        fe_started=0
        for _ in $(seq 1 30); do
            if curl --noproxy '*' -fsS "${FRONTEND_URL}" >/dev/null 2>&1; then
                fe_started=1
                break
            fi
            if [ -n "${FE_PID}" ] && ! ps -p "${FE_PID}" >/dev/null 2>&1; then
                break
            fi
            sleep 0.5
        done

        if [ "${fe_started}" -eq 1 ]; then
            echo -e "  [${GREEN}✓ SUCCESS${RESET}] TurboPCB 前端启动成功 (PID: ${FE_PID})"
        else
            echo -e "  [${RED}✗ ERROR${RESET}] 前端服务启动失败，最近日志 (${FE_LOG_FILE})："
            tail -n 30 "${FE_LOG_FILE}" || true
            rm -f "${FE_PID_FILE}"
            exit 1
        fi
    fi
    OPEN_URL="${FRONTEND_URL}"
fi

echo -e "\n  [${GREEN}✓ READY${RESET}]   Python 3 虚拟环境: ${VENV_PYTHON}"
if [ "${SEPARATE_FRONTEND}" -eq 1 ]; then
    echo -e "  [${GREEN}✓ READY${RESET}]   前端工作台地址:    ${CYAN}${FRONTEND_URL}${RESET} (推荐访问)"
    echo -e "  [${GREEN}✓ READY${RESET}]   独立管理后台:      ${CYAN}${FRONTEND_URL}/admin${RESET} (云端直出: ${BACKEND_URL}/admin)"
    echo -e "  [${GREEN}✓ READY${RESET}]   后端 API / WSS:    ${CYAN}${BACKEND_URL}${RESET} (${BACKEND_URL}/api/health)"
    echo -e "  [${GREEN}✓ READY${RESET}]   前端运行日志:      ${FE_LOG_FILE}"
else
    echo -e "  [${GREEN}✓ READY${RESET}]   一体化工作台地址:  ${CYAN}${BACKEND_URL}${RESET}"
    echo -e "  [${GREEN}✓ READY${RESET}]   独立管理后台:      ${CYAN}${BACKEND_URL}/admin${RESET}"
fi
echo -e "  [${GREEN}✓ READY${RESET}]   后端运行日志:      ${LOG_FILE}"
echo -e "\n  [💡 停止服务] ${YELLOW}./stop.sh${RESET}"
echo -e "  [💡 单端口模式] ${YELLOW}./start.sh --prod${RESET}"

if [ "${NO_BROWSER:-0}" != "1" ]; then
    if command -v open >/dev/null 2>&1; then
        open "${OPEN_URL}"
    elif command -v xdg-open >/dev/null 2>&1; then
        xdg-open "${OPEN_URL}" >/dev/null 2>&1 || true
    fi
fi

echo -e "${CYAN}==============================================================${RESET}\n"
