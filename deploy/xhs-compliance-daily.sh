#!/usr/bin/env bash
# 每日巡检：拉取 -> 巡检 -> 推送（等价于 Windows 版 run_daily.bat）
#
# 用法：deploy/xhs-compliance-daily.sh
# 由 xhs-compliance-daily.timer（09:30 / 18:00）或 cron 调用。
#
# 与 run_daily.bat 的差异：
#   - 不再用 netstat 探端口/拉起下载器，下载器由 xhs-downloader.service 常驻
#   - 不再拉起文件服务，由 xhs-compliance-fileserver.service 常驻
#   - 用 flock 防止上一轮没跑完时重复启动

set -uo pipefail

PROJECT_DIR="/opt/xhs-compliance"
VENV_PY="${PROJECT_DIR}/.venv/bin/python"
LOG_DIR="${PROJECT_DIR}/logs"
LOG="${LOG_DIR}/daily_push.log"
ENV_FILE="/etc/xhs-compliance.env"
# 锁文件放在项目内：/var/lock 只有 root 可写，普通账号 xhs 创建会失败
LOCK="${PROJECT_DIR}/state/.daily.lock"

cd "${PROJECT_DIR}" || exit 2
mkdir -p "${LOG_DIR}" inbox reports alarms state

# 集中放 Cookie / AI Key / 下载器地址（可选文件）
if [ -r "${ENV_FILE}" ]; then
    set -a
    # shellcheck disable=SC1090
    . "${ENV_FILE}"
    set +a
fi
export PYTHONUNBUFFERED=1
export PYTHONIOENCODING=utf-8

# 同一时刻只允许一轮（9:30 那轮跑太久时不与 18:00 那轮打架）
exec 9>"${LOCK}"
if command -v flock >/dev/null 2>&1 && ! flock -n 9; then
    echo "[$(date '+%F %T')] [skip] 上一轮仍在运行，本次跳过" >> "${LOG}"
    exit 0
fi

ts() { date '+%F %T'; }

log_line() { echo "[$(ts)] $*" >> "${LOG}"; }

# ---- 前置检查：下载器接口 ----
# 服务本身由 systemd 保活（Restart=always），但“进程在、接口坏”（卡死/鉴权失效）
# systemd 是看不出来的，所以每轮开始前主动探一次，能救就救，救不了就明确记一笔。
API_BASE="${XHS_DOWNLOADER_API:-http://127.0.0.1:5556}"

probe_api() {
    "${VENV_PY}" - "$1" >/dev/null 2>&1 <<'PY'
import sys, urllib.request
url = sys.argv[1].rstrip("/") + "/openapi.json"
try:
    with urllib.request.urlopen(url, timeout=5) as resp:
        sys.exit(0 if resp.status == 200 else 1)
except Exception:
    sys.exit(1)
PY
}

if probe_api "${API_BASE}"; then
    log_line "[pre] 下载器接口正常：${API_BASE}"
else
    log_line "[pre] 下载器接口无响应：${API_BASE}"
    case "${API_BASE}" in
        *127.0.0.1*|*localhost*)
            if systemctl cat xhs-downloader >/dev/null 2>&1; then
                log_line "[pre] 重启 xhs-downloader"
                systemctl restart xhs-downloader
                waited=0
                while [ "${waited}" -lt 30 ]; do
                    sleep 3
                    waited=$((waited + 3))
                    if probe_api "${API_BASE}"; then
                        log_line "[pre] 重启后接口恢复（等待 ${waited}s）"
                        break
                    fi
                done
            else
                log_line "[pre] 没有 xhs-downloader.service，跳过重启"
            fi
            ;;
        *)
            log_line "[pre] 下载器在别的机器上，跳过本地重启"
            ;;
    esac
    if ! probe_api "${API_BASE}"; then
        log_line "[pre] 仍不可用：本轮检测大概率全部失败，请检查下载器与 Cookie"
    fi
fi

run_step() {
    local label="$1"; shift
    log_line "[${label}] 开始：$*"
    "$@" >> "${LOG}" 2>&1
    local code=$?
    log_line "[${label}] 结束，exit=${code}"
    return ${code}
}

log_line "=================================================="
log_line "daily job start"

# [1/3] 拉最近 3 天（蒲公英接口 T+1~T+2 延迟，多拉防漏；已检过的会被账本跳过）
run_step "1/3 fetch" "${VENV_PY}" tools/pgy_fetch.py --days 3

# [2/3] 巡检收件箱里【新增】的笔记
run_step "2/3 scan" "${VENV_PY}" -m xhs_compliance --inbox --quiet

# [3/3] 推送每日汇总（--daily-incremental：一天推两次不重复）
run_step "3/3 push" "${VENV_PY}" -m xhs_compliance --daily-push --daily-incremental

log_line "daily job end"
