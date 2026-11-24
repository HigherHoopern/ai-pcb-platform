#!/usr/bin/env bash
# ==============================================================================
# AI-PCB Platform (Vulcan Studio) 本地一键启动脚本 (start.sh)
# 特性：
#   1. 优先使用项目独立虚拟环境 (.venv)；若不存在则自动新建并安装全部依赖
#   2. 自动隔离外部终端残留的其他项目 VIRTUAL_ENV，彻底杜绝串环境报错
#   3. 自动检查并初始化前端依赖 (frontend/node_modules) 及构建产物 (frontend/dist)
#   4. 纯本地运行前后端，绝不启动任何 Docker 容器
# 用法：
#   ./start.sh          启动前后端一体化本地工作台 (http://127.0.0.1:8989)
#   ./start.sh --dev    同时启动后端 (8989) + 前端 Vite 热更新服务 (5173)
# ==============================================================================

set -euo pipefail

# 获取脚本所在绝对路径
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
VENV_DIR="${SCRIPT_DIR}/.venv"
VENV_PYTHON="${VENV_DIR}/bin/python"
VENV_PIP="${VENV_DIR}/bin/pip"
REQ_FILE="${SCRIPT_DIR}/requirements.txt"
REQ_STAMP="${VENV_DIR}/.requirements.sha256"

FRONTEND_DIR="${SCRIPT_DIR}/frontend"
FRONTEND_DIST_INDEX="${FRONTEND_DIR}/dist/index.html"
PID_FILE="${SCRIPT_DIR}/.server.pid"
FE_PID_FILE="${SCRIPT_DIR}/.frontend.pid"
LOG_FILE="${SCRIPT_DIR}/server.log"
FE_LOG_FILE="${SCRIPT_DIR}/frontend.log"

PORT=8989
FE_PORT=5173
HOST="127.0.0.1"
URL="http://${HOST}:${PORT}"
FE_URL="http://${HOST}:${FE_PORT}"

DEV_MODE=0
FORCE_REINSTALL=0
for arg in "$@"; do
    case "${arg}" in
        --dev|-d)
            DEV_MODE=1
            ;;
        --reinstall)
            FORCE_REINSTALL=1
            ;;
    esac
done

# ANSI 颜色输出
GREEN="\033[92m"
CYAN="\033[96m"
YELLOW="\033[93m"
RED="\033[91m"
RESET="\033[0m"

echo -e "\n${CYAN}======================================================${RESET}"
echo -e "${CYAN}        AI-PCB Platform 本地虚拟环境启动管理器        ${RESET}"
echo -e "${CYAN}======================================================${RESET}"
echo -e "  [*] 运行模式: 纯本地进程（不启动 Docker 容器）"

# 补充常见本地工具路径（兼容 Finder 双击或非交互式 shell）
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

# ------------------------------------------------------------------------------
# 1. 隔离外部其他项目的虚拟环境，准备并激活本项目独立 .venv
# ------------------------------------------------------------------------------
if [ -n "${VIRTUAL_ENV:-}" ] && [ "${VIRTUAL_ENV}" != "${VENV_DIR}" ]; then
    echo -e "  [${YELLOW}! INFO${RESET}] 检测到外部终端激活了其他虚拟环境 (${VIRTUAL_ENV})，已自动隔离并切换至本项目 .venv"
    # 从 PATH 中剥离外部虚拟环境 bin 目录
    EXT_BIN="${VIRTUAL_ENV}/bin"
    PATH=":${PATH}:"
    PATH="${PATH//:${EXT_BIN}:/:}"
    PATH="${PATH#:}"
    PATH="${PATH%:}"
    export PATH
    unset VIRTUAL_ENV
fi

pick_base_python() {
    local cand
    for cand in \
        "/opt/miniconda3/bin/python3" \
        "/opt/anaconda3/bin/python3" \
        "/opt/homebrew/bin/python3" \
        "/usr/local/bin/python3" \
        "$(command -v python3 2>/dev/null || true)" \
        "/usr/bin/python3"; do
        if [ -n "${cand}" ] && [ -x "${cand}" ]; then
            if "${cand}" -c "import sys; assert sys.version_info >= (3, 9)" >/dev/null 2>&1; then
                echo "${cand}"
                return 0
            fi
        fi
    done
    return 1
}

if [ ! -x "${VENV_PYTHON}" ]; then
    echo -e "  [*] 未检测到本项目虚拟环境 (.venv)，正在新建虚拟环境..."
    BASE_PYTHON="$(pick_base_python || true)"
    if [ -z "${BASE_PYTHON}" ]; then
        echo -e "  [${RED}✗ ERROR${RESET}] 未找到 Python 3.9+ 基础解释器，请先安装 Python！"
        exit 1
    fi
    echo -e "  [*] 使用基础解释器创建独立虚拟环境: ${BASE_PYTHON} -> ${VENV_DIR}"
    "${BASE_PYTHON}" -m venv "${VENV_DIR}"
    echo -e "  [${GREEN}✓ OK${RESET}] 项目独立虚拟环境 (.venv) 创建完成！"
else
    echo -e "  [${GREEN}✓ OK${RESET}] 检测到项目虚拟环境: ${VENV_DIR}"
fi

# 激活项目独立虚拟环境（供前后端脚本与子进程统一继承）
# shellcheck disable=SC1091
source "${VENV_DIR}/bin/activate"
export VIRTUAL_ENV="${VENV_DIR}"

# 校验/安装 Python 依赖（缺核心包、requirements.txt 变更或 --reinstall 时自动安装至本项目 .venv）
calc_req_hash() {
    if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "${REQ_FILE}" | awk '{print $1}'
    elif command -v sha256sum >/dev/null 2>&1; then
        sha256sum "${REQ_FILE}" | awk '{print $1}'
    else
        wc -c < "${REQ_FILE}" | tr -d ' '
    fi
}

NEED_PIP_INSTALL=${FORCE_REINSTALL}
if ! "${VENV_PYTHON}" -c "import fastapi, uvicorn, multipart, httpx, requests, fitz, docx, pandas, openpyxl, PIL, pycparser" >/dev/null 2>&1; then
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
    # 若非强制联网重装，优先尝试从同版本宿主机基础 Python 将依赖独立克隆进 .venv/lib/（仍 100% 隔离，无需漫长下载）
    if [ "${FORCE_REINSTALL}" -eq 0 ] && [ -f "${SCRIPT_DIR}/scripts/bootstrap_venv.py" ]; then
        BASE_PYTHON_CLONE="$(pick_base_python || true)"
        if [ -n "${BASE_PYTHON_CLONE}" ]; then
            echo -e "  [*] 正在将基础依赖独立装入本地虚拟环境 (.venv/lib/)..."
            "${BASE_PYTHON_CLONE}" "${SCRIPT_DIR}/scripts/bootstrap_venv.py" "${VENV_DIR}" "${REQ_FILE}" || true
        fi
    fi

    # 校验 .venv 是否已完全独立满足全部核心依赖；如有缺失（如全新机器），自动通过 uv/pip 联网补全
    if ! "${VENV_PYTHON}" -c "import fastapi, uvicorn, multipart, httpx, requests, fitz, docx, pandas, openpyxl, PIL, pycparser, pytest" >/dev/null 2>&1 || [ "${FORCE_REINSTALL}" -eq 1 ]; then
        echo -e "  [*] 正在项目虚拟环境 (.venv) 中联网安装/补全缺失的 Python 依赖..."
        if ! install_python_deps "https://pypi.tuna.tsinghua.edu.cn/simple"; then
            echo -e "  [${YELLOW}! WARN${RESET}] 清华源安装失败，尝试阿里云镜像源..."
            if ! install_python_deps "https://mirrors.aliyun.com/pypi/simple"; then
                echo -e "  [${YELLOW}! WARN${RESET}] 镜像源安装失败，回退默认 PyPI 源重试..."
                install_python_deps ""
            fi
        fi
    fi
    calc_req_hash > "${REQ_STAMP}"
    echo -e "  [${GREEN}✓ OK${RESET}] Python 独立虚拟环境依赖同步完成！"
else
    [ -f "${REQ_FILE}" ] && calc_req_hash > "${REQ_STAMP}"
    echo -e "  [${GREEN}✓ OK${RESET}] Python 独立虚拟环境核心依赖已全部就绪"
fi

# ------------------------------------------------------------------------------
# 2. 检查前端本地独立环境 (frontend/node_modules 与 frontend/dist)
# ------------------------------------------------------------------------------
PKG_MGR=""
if command -v pnpm >/dev/null 2>&1; then
    PKG_MGR="pnpm"
elif command -v npm >/dev/null 2>&1; then
    PKG_MGR="npm"
fi

if [ -d "${FRONTEND_DIR}" ] && [ -f "${FRONTEND_DIR}/package.json" ]; then
    NEED_FE_BUILD=0
    if [ ! -f "${FRONTEND_DIST_INDEX}" ]; then
        NEED_FE_BUILD=1
    elif [ -d "${FRONTEND_DIR}/src" ]; then
        # 若 frontend/src 下有比 dist/index.html 更新的文件，自动增量重新打包
        if find "${FRONTEND_DIR}/src" -type f -newer "${FRONTEND_DIST_INDEX}" 2>/dev/null | grep -q .; then
            NEED_FE_BUILD=1
        fi
    fi

    if [ "${DEV_MODE}" -eq 1 ] || [ "${NEED_FE_BUILD}" -eq 1 ]; then
        if [ -z "${PKG_MGR}" ]; then
            if [ ! -f "${FRONTEND_DIST_INDEX}" ]; then
                echo -e "  [${YELLOW}! WARN${RESET}] 未检测到 pnpm/npm，前端将自动回退旧版内置静态界面"
            fi
        else
            if [ ! -d "${FRONTEND_DIR}/node_modules" ]; then
                echo -e "  [*] 未检测到前端依赖环境 (frontend/node_modules)，正在使用 ${PKG_MGR} 初始化..."
                (
                    cd "${FRONTEND_DIR}"
                    npm_config_registry=https://registry.npmmirror.com "${PKG_MGR}" install
                )
            fi
            if [ "${NEED_FE_BUILD}" -eq 1 ]; then
                echo -e "  [*] 正在构建最新 React/TypeScript 前端产物 (frontend/dist)..."
                (
                    cd "${FRONTEND_DIR}"
                    "${PKG_MGR}" run build
                )
                echo -e "  [${GREEN}✓ OK${RESET}] 前端构建完成！"
            fi
        fi
    else
        echo -e "  [${GREEN}✓ OK${RESET}] 前端构建产物 (frontend/dist) 已是最新"
    fi
fi

# ------------------------------------------------------------------------------
# 3. 启动后端服务（严格运行在项目 .venv 虚拟环境中）
# ------------------------------------------------------------------------------
backend_running=0
if [ -f "${PID_FILE}" ]; then
    PID="$(cat "${PID_FILE}" 2>/dev/null || true)"
    if [ -n "${PID}" ] && ps -p "${PID}" >/dev/null 2>&1; then
        backend_running=1
    fi
fi

PORT_PID="$(lsof -ti:${PORT} 2>/dev/null | head -n 1 || true)"
if [ -n "${PORT_PID}" ]; then
    backend_running=1
    PID="${PORT_PID}"
fi

if [ "${backend_running}" -eq 1 ]; then
    echo -e "  [${YELLOW}! INFO${RESET}] 后端服务已在运行中 (PID: ${PID})"
else
    echo -e "  [*] 正在使用项目虚拟环境 (.venv) 启动后端服务 (端口: ${PORT})..."
    nohup "${VENV_PYTHON}" "${SCRIPT_DIR}/web/server.py" > "${LOG_FILE}" 2>&1 &
    SERVER_PID=$!
    echo "${SERVER_PID}" > "${PID_FILE}"

    max_retries=30
    count=0
    started=0
    while [ ${count} -lt ${max_retries} ]; do
        if curl --noproxy '*' -fsS "${URL}/api/auth/me" >/dev/null 2>&1; then
            started=1
            break
        fi
        if ! ps -p "${SERVER_PID}" >/dev/null 2>&1; then
            break
        fi
        sleep 0.5
        count=$((count + 1))
    done

    if [ "${started}" -eq 1 ]; then
        echo -e "  [${GREEN}✓ SUCCESS${RESET}] 后端服务启动成功 (PID: ${SERVER_PID})"
    else
        echo -e "  [${RED}✗ ERROR${RESET}] 后端服务启动失败，请检查日志: ${LOG_FILE}"
        tail -n 25 "${LOG_FILE}" || true
        exit 1
    fi
fi

# ------------------------------------------------------------------------------
# 4. 可选：--dev 模式下同步启动前端 Vite 热更新开发服务器
# ------------------------------------------------------------------------------
OPEN_URL="${URL}"
if [ "${DEV_MODE}" -eq 1 ] && [ -n "${PKG_MGR}" ] && [ -d "${FRONTEND_DIR}" ]; then
    fe_running=0
    FE_PORT_PID="$(lsof -ti:${FE_PORT} 2>/dev/null | head -n 1 || true)"
    if [ -n "${FE_PORT_PID}" ]; then
        fe_running=1
        echo -e "  [${YELLOW}! INFO${RESET}] 前端开发服务器已在运行中 (PID: ${FE_PORT_PID})"
    fi

    if [ "${fe_running}" -eq 0 ]; then
        echo -e "  [*] 正在启动前端 Vite 热更新服务 (端口: ${FE_PORT})..."
        (
            cd "${FRONTEND_DIR}"
            nohup "${PKG_MGR}" run dev -- --host "${HOST}" --port "${FE_PORT}" > "${FE_LOG_FILE}" 2>&1 &
            echo $! > "${FE_PID_FILE}"
        )
        sleep 1.5
        echo -e "  [${GREEN}✓ SUCCESS${RESET}] 前端热更新服务已启动: ${CYAN}${FE_URL}${RESET}"
    fi
    OPEN_URL="${FE_URL}"
fi

echo -e "  [${GREEN}✓ READY${RESET}]   Python 虚拟环境: ${VENV_PYTHON}"
echo -e "  [${GREEN}✓ READY${RESET}]   前后端工作台地址: ${CYAN}${URL}${RESET}"
if [ "${DEV_MODE}" -eq 1 ]; then
    echo -e "  [${GREEN}✓ READY${RESET}]   前端热更新地址:   ${CYAN}${FE_URL}${RESET}"
fi
echo -e "  [${GREEN}✓ READY${RESET}]   后端运行日志:     ${LOG_FILE}"
echo -e "\n  [💡 提示] 停止服务请执行: ${YELLOW}./stop.sh${RESET}"
echo -e "  [💡 提示] 如需前端热更新开发模式请执行: ${YELLOW}./start.sh --dev${RESET}"

# 自动在浏览器中打开工作台（设置 NO_BROWSER=1 可跳过）
if [ "${NO_BROWSER:-0}" != "1" ]; then
    if command -v open >/dev/null 2>&1; then
        open "${OPEN_URL}"
    elif command -v xdg-open >/dev/null 2>&1; then
        xdg-open "${OPEN_URL}" >/dev/null 2>&1 || true
    fi
fi

echo -e "${CYAN}======================================================${RESET}\n"
