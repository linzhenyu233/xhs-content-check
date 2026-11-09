#!/usr/bin/env bash
# =============================================================================
# 服务器体检脚本（只读）
#
# 只做检查：不改配置、不动数据、不打印 Cookie / API Key / webhook 的具体值。
# 用法：
#     cd /opt/xhs-compliance && bash deploy/diagnose.sh
#     cd /opt/xhs-compliance && bash deploy/diagnose.sh > /tmp/report.txt 2>&1
#
# 把输出贴回给我，就能定位绝大多数部署问题。
# =============================================================================

APP_DIR="/opt/xhs-compliance"
DL_DIR="/opt/xhs-downloader"
ENV_FILE="/etc/xhs-compliance.env"

sec() { printf '\n========== %s ==========\n' "$*"; }

# 只打印"是否已设置 + 长度"，绝不打印值
mask() {
    local name="$1" val=""
    val="$(grep -E "^${name}=" "${ENV_FILE}" 2>/dev/null | tail -1 | cut -d= -f2-)"
    val="${val%\"}"; val="${val#\"}"; val="${val%\'}"; val="${val#\'}"
    if [ -z "${val}" ]; then
        printf '  %-28s 未设置\n' "${name}"
    else
        printf '  %-28s 已设置（长度 %d）\n' "${name}" "${#val}"
    fi
}

sec "1. 基本信息"
date
echo "host: $(hostname)  user: $(whoami)  uptime: $(uptime -p 2>/dev/null)"
[ -r /etc/os-release ] && grep -E '^(NAME|VERSION)=' /etc/os-release
echo "kernel: $(uname -r)  arch: $(uname -m)"
timedatectl 2>/dev/null | grep -E 'Time zone|Local time' || echo "timedatectl 不可用"

sec "2. 资源"
free -h
echo
df -h / /opt 2>/dev/null | sort -u
echo
swapon --show 2>/dev/null || echo "无 swap"

sec "3. 运行时"
for c in python3 python3.12 python3.11 ffmpeg git curl rsync; do
    if command -v "${c}" >/dev/null 2>&1; then
        case "${c}" in
            python3*) printf '  %-10s %s\n' "${c}" "$(${c} -V 2>&1 | head -1)";;
            ffmpeg)   printf '  %-10s %s\n' "${c}" "$(ffmpeg -version 2>/dev/null | head -1 | cut -d' ' -f1-3)";;
            *)        printf '  %-10s %s\n' "${c}" "$(${c} --version 2>&1 | head -1)";;
        esac
    else
        printf '  %-10s 缺失\n' "${c}"
    fi
done

sec "4. 目录与 venv"
ls -d "${APP_DIR}" "${DL_DIR}" 2>&1
echo
ls -1 "${APP_DIR}" 2>/dev/null | tr '\n' ' '; echo
echo
for v in "${APP_DIR}/.venv/bin/python" "${DL_DIR}/.venv/bin/python"; do
    if [ -x "${v}" ]; then
        printf '  %s -> %s\n' "${v}" "$(${v} -V 2>&1)"
    else
        printf '  %s 不存在\n' "${v}"
    fi
done
echo
ls -l "${APP_DIR}/config/" 2>/dev/null
echo
ls -l "${DL_DIR}/Volume/settings.json" 2>/dev/null || echo "  settings.json 不存在"

sec "5. Python 依赖（关键包）"
if [ -x "${APP_DIR}/.venv/bin/pip" ]; then
    "${APP_DIR}/.venv/bin/pip" list 2>/dev/null | grep -Ei '^(numpy|pillow|openpyxl|pyyaml|openai|pyyaml) ' || echo "  未装到关键包"
else
    echo "  venv 不存在，跳过"
fi

sec "6. 配置体检（不打印密钥）"
echo "-- app.yaml 里的下载器两项 --"
grep -E '^\s*(api_base|settings_file|download_root|start_bat):' "${APP_DIR}/config/app.yaml" 2>/dev/null || echo "  读不到 app.yaml"

echo "-- /etc/xhs-compliance.env --"
if [ -r "${ENV_FILE}" ]; then
    echo "  文件存在，权限： $(stat -c '%A %U:%G' "${ENV_FILE}" 2>/dev/null)"
    echo "  变量："
    grep -oE '^[A-Z_]+=' "${ENV_FILE}" 2>/dev/null | tr -d '=' | sed 's/^/    /' | sort
    echo "  敏感项（只看是否设置）："
    mask XHS_COOKIE
    mask DASHSCOPE_API_KEY
    mask COMPLIANCE_DINGTALK_WEBHOOK
    mask COMPLIANCE_DINGTALK_SECRET
    echo "  路径项（可打印）："
    grep -E '^(XHS_DOWNLOADER_API|XHS_DOWNLOADER_SETTINGS|XHS_DOWNLOAD_ROOT)=' "${ENV_FILE}" 2>/dev/null | sed 's/^/    /' || echo "    未设置"
else
    echo "  文件不存在"
fi

echo "-- config/local.json --"
if [ -f "${APP_DIR}/config/local.json" ]; then
    "${APP_DIR}/.venv/bin/python" - "${APP_DIR}/config/local.json" <<'PY' 2>/dev/null || echo "  解析失败"
import json, sys
d = json.load(open(sys.argv[1], encoding='utf-8-sig'))
ai = d.get('ai') or {}
nt = d.get('notify') or {}
print("  存在，顶层字段:", ", ".join(sorted(d)))
print("  ai.enabled     =", ai.get('enabled'))
print("  ai.model       =", ai.get('model'))
print("  ai.mode        =", ai.get('mode'))
print("  ai.api_key     =", "已设置" if ai.get('api_key') else "未设置")
print("  vision.backend =", (d.get('vision') or {}).get('backend'))
print("  dingtalk       =", "已设置" if nt.get('dingtalk_webhook') else "未设置")
print("  wecom          =", "已设置" if nt.get('wecom_webhook') else "未设置")
print("  file_server    =", (nt.get('file_server') or {}).get('enabled'))
PY
else
    echo "  不存在（AI / 钉钉配置会退回 app.yaml 的默认值）"
fi

echo "-- 下载器 settings.json（只看关键项）--"
if [ -f "${DL_DIR}/Volume/settings.json" ]; then
    "${APP_DIR}/.venv/bin/python" - "${DL_DIR}/Volume/settings.json" <<'PY' 2>/dev/null || echo "  解析失败"
import json, sys
d = json.load(open(sys.argv[1], encoding='utf-8-sig'))
ck = str(d.get('cookie') or '')
print("  work_path   =", d.get('work_path'))
print("  folder_name =", d.get('folder_name'))
print("  cookie      =", ("已设置（长度 %d）" % len(ck)) if ck else "空")
print("  record_data =", d.get('record_data'))
PY
else
    echo "  不存在"
fi

echo "-- 下载根目录是否真有文件 --"
ROOT_DIR="$(grep -E '^XHS_DOWNLOAD_ROOT=' "${ENV_FILE}" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '\"')"
[ -n "${ROOT_DIR}" ] || ROOT_DIR="${DL_DIR}/Volume/Download"
if [ -d "${ROOT_DIR}" ]; then
    echo "  ${ROOT_DIR} 存在，一级目录数： $(find "${ROOT_DIR}" -maxdepth 1 -mindepth 1 -type d 2>/dev/null | wc -l)"
else
    echo "  ${ROOT_DIR} 不存在 ← 媒体定位会全部失败"
fi

sec "7. systemd"
for u in xhs-downloader xhs-compliance-daily.timer xhs-compliance-daily.service xhs-compliance-fileserver; do
    printf '  %-32s enabled=%s active=%s\n' "${u}" \
        "$(systemctl is-enabled "${u}" 2>/dev/null || echo -)" \
        "$(systemctl is-active "${u}" 2>/dev/null || echo -)"
done
echo
systemctl list-timers --all 2>/dev/null | grep -i xhs || echo "  没有 xhs 相关 timer"
echo
echo "-- 失败的服务 --"
systemctl --failed --no-pager --no-legend 2>/dev/null || echo "  (查询失败)"

sec "8. 端口与接口"
ss -lntp 2>/dev/null | grep -E ':(5556|8099)\b' || echo "  5556 / 8099 均未监听"
echo
printf '  downloader /openapi.json -> %s\n' "$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:5556/openapi.json 2>/dev/null)"

sec "9. 最近日志（尾巴）"
echo "-- logs/daily_push.log（末 25 行）--"
tail -n 25 "${APP_DIR}/logs/daily_push.log" 2>/dev/null || echo "  无此文件"
echo
echo "-- journalctl xhs-downloader（末 15 行）--"
journalctl -u xhs-downloader -n 15 --no-pager 2>/dev/null || echo "  读不到"
echo
echo "-- journalctl xhs-compliance-daily（末 15 行）--"
journalctl -u xhs-compliance-daily.service -n 15 --no-pager 2>/dev/null || echo "  读不到"

sec "10. 数据规模"
for d in reports alarms state inbox logs; do
    printf '  %-10s %s\n' "${d}" "$(du -sh "${APP_DIR}/${d}" 2>/dev/null | cut -f1)"
done
echo
echo "  今日报告行数： $(wc -l < "${APP_DIR}/reports/scan-$(date +%Y%m%d).jsonl" 2>/dev/null || echo 0)"
echo "  今日告警行数： $(wc -l < "${APP_DIR}/alarms/alarm-$(date +%Y%m%d).jsonl" 2>/dev/null || echo 0)"
echo "  账本："
for f in seen.json inbox_seen.json daily_sent.json; do
    [ -f "${APP_DIR}/state/${f}" ] && printf '    %-16s %s\n' "${f}" "$(du -h "${APP_DIR}/state/${f}" | cut -f1)"
done

sec "11. 冒烟"
cd "${APP_DIR}" 2>/dev/null || { echo "  进不去 ${APP_DIR}"; exit 0; }
if [ -f "${ENV_FILE}" ]; then
    set -a; . "${ENV_FILE}"; set +a
    echo "  已加载 ${ENV_FILE}"
fi
echo "-- version --"
"${APP_DIR}/.venv/bin/python" -m xhs_compliance --version 2>&1 | head -3
echo "-- self-test（末 5 行）--"
"${APP_DIR}/.venv/bin/python" -m xhs_compliance --self-test 2>&1 | tail -5

sec "体检结束"
echo "把以上输出整段贴回即可。"
