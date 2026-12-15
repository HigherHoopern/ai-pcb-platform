#!/usr/bin/env bash
# ==============================================================================
# TurboPCB 前后端一键停止脚本 (stop.sh)
# 安全优雅停止：
#   1. 后端 Python 3 虚拟环境服务 (.server.pid / 默认端口 18960)
#   2. 前端 Vite 工作台服务 (.frontend.pid / 默认端口 15160)
#   3. 自动清理子进程与残留 PID 文件，并校验端口完全释放
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PID_FILE="${SCRIPT_DIR}/.server.pid"
FE_PID_FILE="${SCRIPT_DIR}/.frontend.pid"
PORT="${TURBOPCB_BACKEND_PORT:-18960}"
FE_PORT="${TURBOPCB_FRONTEND_PORT:-15160}"

GREEN="\033[92m"
CYAN="\033[96m"
YELLOW="\033[93m"
RED="\033[91m"
RESET="\033[0m"

echo -e "\n${CYAN}==============================================================${RESET}"
echo -e "${CYAN}         TurboPCB 通用 PCB 设计平台 — 前后端停止管理器        ${RESET}"
echo -e "${CYAN}==============================================================${RESET}"

stopped=0

kill_tree() {
    local root_pid="$1"
    local sig="$2"
    local children
    children="$(pgrep -P "${root_pid}" 2>/dev/null || true)"
    for child in ${children}; do
        kill_tree "${child}" "${sig}"
    done
    # 若该进程为独立会话组长 (start_new_session)，优先按进程组终止
    kill "-${sig}" -- "-${root_pid}" 2>/dev/null || true
    kill "-${sig}" "${root_pid}" 2>/dev/null || true
}

stop_by_pid_file() {
    local pfile="$1"
    local label="$2"
    if [ -f "${pfile}" ]; then
        local pid
        pid="$(cat "${pfile}" 2>/dev/null || true)"
        if [ -n "${pid}" ] && ps -p "${pid}" >/dev/null 2>&1; then
            echo -e "  [*] 正在优雅停止${label} (PID: ${pid})..."
            kill_tree "${pid}" TERM
            for _ in $(seq 1 15); do
                if ! ps -p "${pid}" >/dev/null 2>&1; then
                    break
                fi
                sleep 0.2
            done
            if ps -p "${pid}" >/dev/null 2>&1; then
                echo -e "  [${YELLOW}! WARN${RESET}] ${label}未及时退出，执行强制终止 (SIGKILL)..."
                kill_tree "${pid}" KILL
            fi
            stopped=1
        fi
        rm -f "${pfile}"
    fi
}

stop_by_port() {
    local port="$1"
    local label="$2"
    local pids
    pids="$(lsof -tiTCP:"${port}" -sTCP:LISTEN 2>/dev/null || true)"
    if [ -n "${pids}" ]; then
        for p in ${pids}; do
            echo -e "  [*] 清理占用端口 ${port} 的${label}进程 (PID: ${p})..."
            kill_tree "${p}" TERM
            sleep 0.3
            if ps -p "${p}" >/dev/null 2>&1; then
                kill_tree "${p}" KILL
            fi
            stopped=1
        done
    fi
}

stop_by_pid_file "${FE_PID_FILE}" "前端服务 (Vite)"
stop_by_port "${FE_PORT}" "前端服务"
stop_by_pid_file "${PID_FILE}" "后端服务 (Python3 .venv)"
stop_by_port "${PORT}" "后端服务"

# 二次确认端口均已彻底释放
left_be="$(lsof -tiTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null || true)"
left_fe="$(lsof -tiTCP:"${FE_PORT}" -sTCP:LISTEN 2>/dev/null || true)"

if [ -n "${left_be}" ] || [ -n "${left_fe}" ]; then
    echo -e "  [${RED}✗ WARN${RESET}] 仍有端口被占用 (后端 ${PORT}: ${left_be:-无}, 前端 ${FE_PORT}: ${left_fe:-无})"
    exit 1
fi

if [ "${stopped}" -eq 1 ]; then
    echo -e "  [${GREEN}✓ SUCCESS${RESET}] TurboPCB 前后端服务已全部安全停止，端口 ${PORT} / ${FE_PORT} 已释放！"
else
    echo -e "  [${YELLOW}! INFO${RESET}] 未检测到正在运行的 TurboPCB 前后端服务。"
fi

echo -e "${CYAN}==============================================================${RESET}\n"
