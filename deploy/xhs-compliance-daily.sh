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
