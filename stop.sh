#!/usr/bin/env bash
# ==============================================================================
# AI-PCB Platform 停止脚本 (stop.sh)
# 用于安全停止在后台运行的本地后端 (8989) 与可选前端热更新服务 (5173)
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PID_FILE="${SCRIPT_DIR}/.server.pid"
FE_PID_FILE="${SCRIPT_DIR}/.frontend.pid"
PORT=8989
FE_PORT=5173

GREEN="\033[92m"
CYAN="\033[96m"
YELLOW="\033[93m"
RESET="\033[0m"

echo -e "\n${CYAN}======================================================${RESET}"
echo -e "${CYAN}             AI-PCB Platform 停止管理器               ${RESET}"
echo -e "${CYAN}======================================================${RESET}"

stopped=0

stop_by_pid_file() {
    local pfile="$1"
    local label="$2"
    if [ -f "${pfile}" ]; then
        local pid
        pid="$(cat "${pfile}" 2>/dev/null || true)"
        if [ -n "${pid}" ] && ps -p "${pid}" >/dev/null 2>&1; then
            echo -e "  [*] 正在停止${label} (PID: ${pid})..."
            kill "${pid}" 2>/dev/null || true
            for _ in {1..10}; do
                if ! ps -p "${pid}" >/dev/null 2>&1; then
                    break
                fi
                sleep 0.3
            done
            if ps -p "${pid}" >/dev/null 2>&1; then
                echo -e "  [${YELLOW}! WARN${RESET}] ${label}未响应，正在强制终止..."
                kill -9 "${pid}" 2>/dev/null || true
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
    pids="$(lsof -ti:"${port}" 2>/dev/null || true)"
    if [ -n "${pids}" ]; then
        for p in ${pids}; do
            echo -e "  [*] 清理占用端口 ${port} 的${label}残留进程 (PID: ${p})..."
            kill -9 "${p}" 2>/dev/null || true
            stopped=1
        done
    fi
}

stop_by_pid_file "${PID_FILE}" "后端服务"
stop_by_port "${PORT}" "后端服务"
stop_by_pid_file "${FE_PID_FILE}" "前端开发服务"
stop_by_port "${FE_PORT}" "前端开发服务"

if [ "${stopped}" -eq 1 ]; then
    echo -e "  [${GREEN}✓ SUCCESS${RESET}] AI-PCB Platform 本地服务已安全停止！"
else
    echo -e "  [${YELLOW}! INFO${RESET}] 未检测到正在运行的 AI-PCB Platform 服务。"
fi

echo -e "${CYAN}======================================================${RESET}\n"
