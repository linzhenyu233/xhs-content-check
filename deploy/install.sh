#!/usr/bin/env bash
# =============================================================================
# 小红书内容合规预警 —— 一键部署脚本（Linux）
#
# 适用：Ubuntu 24.04 / 22.04、Debian 12、Rocky/Alma 9
# 做什么：装系统依赖 → 建目录 → 部署检测程序 → 部署下载器 → 写配置
#         → 装 systemd 单元 → 冒烟自检
#
# 运行身份：默认直接用 root，不创建任何账号
#
# 用法（在仓库目录里执行，推荐）：
#     ./deploy/install.sh
#
# 常用参数：
#     --repo-url <url>    没有本地仓库时，先从该地址 clone（私有仓库需先配好凭证）
#     --dir <path>        检测程序安装目录，默认 /opt/xhs-compliance
#     --dl-dir <path>     下载器安装目录，默认 /opt/xhs-downloader
#     --user <name>       改用专用账号运行（会 useradd 建号；不传则用 root）
#     --skip-downloader   不装下载器（方案 B/C：下载器在别的机器上）
#     --with-fileserver   启用 Excel 下载服务（:8099，零鉴权，默认不启用）
#     --no-cleanup        不注册每日清理（默认会注册：下载留 7 天 / 抽帧留 15 天）
#     --no-systemd        只装程序，不注册 systemd 服务
#     --swap <size|no>    交换文件大小，默认 auto（内存 < 3.5G 且无 swap 时建 2G）
#     -y, --yes           全部默认，不交互
#     -h, --help          显示帮助
#
# 幂等：重复执行安全。已存在的 venv / settings.json / 环境变量文件不会被覆盖。
# =============================================================================

set -Eeuo pipefail

APP_DIR="/opt/xhs-compliance"
DL_DIR="/opt/xhs-downloader"
RUN_USER="root"        # 默认直接用 root，不建任何账号；想用专用账号传 --user <name>
REPO_URL=""
SKIP_DOWNLOADER=0
SKIP_SYSTEMD=0
WITH_FILESERVER=0
WITH_CLEANUP=1        # 默认注册每日清理（下载留 7 天 / 抽帧留 15 天）
SWAP_SIZE="auto"
ASSUME_YES=0
TARBALL_URL=""   # 预留：内网可用本地包代替 git

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"

# ---------------------------------------------------------------- 输出helpers
if [ -t 1 ] && [ "${NO_COLOR:-}" = "" ]; then
    C_R=$'\033[31m'; C_G=$'\033[32m'; C_Y=$'\033[33m'; C_B=$'\033[36m'; C_0=$'\033[0m'
else
    C_R=""; C_G=""; C_Y=""; C_B=""; C_0=""
fi

step() { printf '\n%s==> %s%s\n' "${C_B}" "$*" "${C_0}"; }
ok()   { printf '%s  ok  %s%s\n' "${C_G}" "$*" "${C_0}"; }
warn() { printf '%s warn %s%s\n' "${C_Y}" "$*" "${C_0}" >&2; }
die()  { printf '%s fail %s%s\n' "${C_R}" "$*" "${C_0}" >&2; exit 1; }

# 以目标账号执行命令：RUN_USER=root 时直接跑，不建账号也不降权
as_user() {
    if [ "${RUN_USER}" = "root" ]; then
        "$@"
    else
        runuser -u "${RUN_USER}" -- "$@"
    fi
}

trap 'die "第 ${LINENO} 行执行失败：${BASH_COMMAND}"' ERR

usage() {
    awk 'NR>2 { if ($0 ~ /^# =+ *$/) exit; sub(/^# ?/,""); print }' "${BASH_SOURCE[0]}"
    exit 0
}

# ---------------------------------------------------------------- 参数解析
while [ $# -gt 0 ]; do
    case "$1" in
        --repo-url)       REPO_URL="${2:-}"; shift 2 ;;
        --dir)            APP_DIR="${2:-}"; shift 2 ;;
        --dl-dir)         DL_DIR="${2:-}"; shift 2 ;;
        --user)           RUN_USER="${2:-}"; shift 2 ;;
        --swap)           SWAP_SIZE="${2:-auto}"; shift 2 ;;
        --skip-downloader) SKIP_DOWNLOADER=1; shift ;;
        --with-fileserver) WITH_FILESERVER=1; shift ;;
        --no-cleanup)     WITH_CLEANUP=0; shift ;;
        --no-systemd)     SKIP_SYSTEMD=1; shift ;;
        -y|--yes)         ASSUME_YES=1; shift ;;
        -h|--help)        usage ;;
        *)                die "未知参数：$1（--help 看用法）" ;;
    esac
done

[ "$(id -u)" -eq 0 ] || die "请用 root 执行：sudo $0 $*"

# ---------------------------------------------------------------- 系统检测
step "检测系统环境"

OS_ID=""; OS_VER=""
if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    OS_ID="${ID:-unknown}"; OS_VER="${VERSION_ID:-}"
fi

case "${OS_ID}" in
    ubuntu|debian|linuxmint|pop) PKG="apt" ;;
    rocky|almalinux|centos|fedora|rhel|ol) PKG="dnf" ;;
    *) PKG="" ;;
esac

[ -n "${PKG}" ] || die "不支持的发行版：${OS_ID}（本脚本只处理 apt/dnf 系；Alpine 等 musl 系统不建议部署）"

ARCH="$(uname -m)"
MEM_MB="$(awk '/MemTotal/{printf "%d", $2/1024}' /proc/meminfo)"
ok "系统：${OS_ID} ${OS_VER} / ${ARCH} / 内存 ${MEM_MB} MB"

case "${ARCH}" in
    x86_64|aarch64) : ;;
    *) warn "架构 ${ARCH} 不是 x86_64/aarch64，依赖可能没有预编译轮子" ;;
esac
[ "${MEM_MB}" -ge 1800 ] || warn "内存仅 ${MEM_MB} MB，建议 2G 以上；并发配置见 config/app.yaml 的 run.workers"

# ---------------------------------------------------------------- 解释器
py_ver_code() {  # 输出 310 / 312 这种
    "$1" -c 'import sys;print("%d%02d" % sys.version_info[:2])' 2>/dev/null || echo 0
}

pick_python() {   # $1=最低版本码，如 310
    local need="$1" c code
    for c in python3.13 python3.12 python3.11 python3.10 python3; do
        if ! command -v "${c}" >/dev/null 2>&1; then
            continue
        fi
        code="$(py_ver_code "${c}")"
        if [ "${code}" -ge "${need}" ]; then
            echo "${c}"
            return 0
        fi
    done
    return 1
}

step "安装系统依赖（${PKG}）"

if [ "${PKG}" = "apt" ]; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq python3 python3-venv python3-pip ffmpeg git curl rsync ca-certificates >/dev/null
else
    dnf install -y -q epel-release >/dev/null 2>&1 || warn "epel-release 安装失败，ffmpeg 可能装不上"
    dnf install -y -q python3 python3-pip ffmpeg git curl rsync ca-certificates >/dev/null
fi
ok "依赖就绪（ffmpeg：$(ffmpeg -version 2>/dev/null | head -1 | cut -d' ' -f1-3 || echo '缺失')）"

APP_PY="$(pick_python 310)" || die "找不到 Python >= 3.10"
ok "检测程序将使用：${APP_PY}（$(py_ver_code "${APP_PY}" | sed 's/^\([0-9]\)\([0-9][0-9]\)$/\1.\2/')）"

if [ "${SKIP_DOWNLOADER}" -eq 0 ]; then
    if DL_PY="$(pick_python 312)"; then
        ok "下载器将使用：${DL_PY}（需 >= 3.12）"
    else
        DL_PY=""
        warn "没有 Python >= 3.12，下载器装不了。二选一："
        warn "  Ubuntu 22.04 / Debian 12："
        warn "    apt install -y software-properties-common"
        warn "    add-apt-repository -y ppa:deadsnakes/ppa && apt update"
        warn "    apt install -y python3.12 python3.12-venv"
        warn "  Rocky/Alma 9：dnf install -y python3.12 python3.12-pip"
        warn "  或加 --skip-downloader，把下载器放在别的机器上（方案 B）"
        [ "${ASSUME_YES}" -eq 1 ] || die "请先补装 3.12 后重跑"
        SKIP_DOWNLOADER=1
    fi
fi

# ---------------------------------------------------------------- swap
if [ "${SWAP_SIZE}" != "no" ] && [ "${SWAP_SIZE}" != "0" ]; then
    SWAP_TOTAL_MB="$(awk '/SwapTotal/{printf "%d", $2/1024}' /proc/meminfo)"
    if [ "${SWAP_TOTAL_MB}" -lt 256 ] && [ "${MEM_MB}" -lt 3600 ]; then
        size="${SWAP_SIZE}"; [ "${size}" = "auto" ] && size="2G"
        step "创建 ${size} 交换文件（防并发峰值 OOM）"
        if [ ! -f /swapfile ]; then
            fallocate -l "${size}" /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
            chmod 600 /swapfile
            mkswap /swapfile >/dev/null
            swapon /swapfile
            grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
            ok "swap 已启用：$(free -h | awk '/Swap/{print $2}')"
        else
            warn "/swapfile 已存在但未启用，跳过（手工检查 /etc/fstab）"
        fi
    else
        ok "swap 已满足（${SWAP_TOTAL_MB} MB），跳过"
    fi
fi

# ---------------------------------------------------------------- 账号/目录
step "准备运行身份与目录"

if [ "${RUN_USER}" = "root" ]; then
    ok "直接以 root 运行，不创建任何账号（想用专用账号：--user <name>）"
elif ! id -u "${RUN_USER}" >/dev/null 2>&1; then
    useradd -m -s /bin/bash "${RUN_USER}"
    ok "已创建账号 ${RUN_USER}"
else
    ok "账号 ${RUN_USER} 已存在"
fi

mkdir -p "${APP_DIR}"
if [ "${SKIP_DOWNLOADER}" -eq 0 ]; then
    mkdir -p "${DL_DIR}"
fi

# ---------------------------------------------------------------- 检测程序
step "部署检测程序到 ${APP_DIR}"

if [ "${REPO_ROOT}" != "${APP_DIR}" ]; then
    if [ -d "${REPO_ROOT}/xhs_compliance" ]; then
        if [ -n "$(ls -A "${APP_DIR}" 2>/dev/null || true)" ] && [ ! -d "${APP_DIR}/xhs_compliance" ]; then
            die "${APP_DIR} 非空且不是本项目目录，请换 --dir 或手工清理"
        fi
        rsync -a \
            --exclude 'reports' --exclude 'alarms' --exclude 'state' --exclude 'logs' \
            --exclude 'out' --exclude 'inbox/*' --exclude '.venv' --exclude '__pycache__' \
            --exclude 'config/local.json' \
            "${REPO_ROOT}/" "${APP_DIR}/"
        ok "已从 ${REPO_ROOT} 同步代码"
    elif [ -n "${REPO_URL}" ]; then
        git clone --depth 1 "${REPO_URL}" "${APP_DIR}"
        ok "已 clone ${REPO_URL}"
    else
        die "${APP_DIR} 里没有代码。请先 clone 到该目录，或用 --repo-url 指定仓库地址"
    fi
else
    ok "脚本就在目标目录内，跳过复制"
fi

cd "${APP_DIR}"
mkdir -p inbox reports alarms state logs
[ -f inbox/.gitkeep ] || touch inbox/.gitkeep
chown -R "${RUN_USER}:${RUN_USER}" "${APP_DIR}"

if [ ! -x "${APP_DIR}/.venv/bin/python" ]; then
    as_user "${APP_PY}" -m venv "${APP_DIR}/.venv"
    ok "已创建 venv（${APP_PY}）"
else
    ok "venv 已存在，复用"
fi

as_user "${APP_DIR}/.venv/bin/python" -m pip install -q --upgrade pip
as_user "${APP_DIR}/.venv/bin/python" -m pip install -q -r "${APP_DIR}/requirements.txt"
ok "Python 依赖已安装"

# ---------------------------------------------------------------- 下载器
if [ "${SKIP_DOWNLOADER}" -eq 0 ]; then
    step "部署下载器到 ${DL_DIR}"

    if [ ! -f "${DL_DIR}/main.py" ]; then
        if [ -n "$(ls -A "${DL_DIR}" 2>/dev/null || true)" ]; then
            die "${DL_DIR} 非空且没有 main.py，请清理或换 --dl-dir"
        fi
        git clone --depth 1 https://github.com/JoeanAmier/XHS-Downloader.git "${DL_DIR}" \
            || { warn "GitHub 拉取失败，改用镜像"; git clone --depth 1 https://gitcode.com/gh_mirrors/xh/XHS-Downloader.git "${DL_DIR}"; }
        ok "已 clone 下载器源码"
    else
        ok "下载器源码已存在，复用"
    fi

    chown -R "${RUN_USER}:${RUN_USER}" "${DL_DIR}"

    if [ ! -x "${DL_DIR}/.venv/bin/python" ]; then
        as_user "${DL_PY}" -m venv "${DL_DIR}/.venv"
        as_user "${DL_DIR}/.venv/bin/python" -m pip install -q --upgrade pip
        as_user "${DL_DIR}/.venv/bin/python" -m pip install -q -r "${DL_DIR}/requirements.txt"
        ok "下载器依赖已安装（${DL_PY}）"
    else
        ok "下载器 venv 已存在，复用"
    fi

    # 只写最小必要字段，其余交给下载器自己补默认值
    SETTINGS="${DL_DIR}/Volume/settings.json"
    if [ ! -f "${SETTINGS}" ]; then
        mkdir -p "${DL_DIR}/Volume/Download"
        cat > "${SETTINGS}" <<JSON
{
    "work_path": "${DL_DIR}/Volume",
    "folder_name": "Download",
    "cookie": "",
    "record_data": true,
    "folder_mode": true,
    "image_download": true,
    "video_download": true,
    "timeout": 10,
    "max_retry": 5
}
JSON
        chown -R "${RUN_USER}:${RUN_USER}" "${DL_DIR}/Volume"
        ok "已生成 ${SETTINGS}（cookie 留空，默认读 /etc/xhs-compliance.env 的 XHS_COOKIE）"
    else
        ok "settings.json 已存在，未改动"
    fi
fi

# ---------------------------------------------------------------- 环境变量文件
step "准备 /etc/xhs-compliance.env"

ENV_FILE="/etc/xhs-compliance.env"
if [ ! -f "${ENV_FILE}" ]; then
    if [ -f "${APP_DIR}/deploy/xhs-compliance.env.example" ]; then
        cp "${APP_DIR}/deploy/xhs-compliance.env.example" "${ENV_FILE}"
    else
        printf 'TZ=Asia/Shanghai\nXHS_DOWNLOADER_API=http://127.0.0.1:5556\n' > "${ENV_FILE}"
    fi

    # 把本机实际路径写进去：settings_file 的默认值还是 Windows 那套目录，Linux 上读不到
    #（读不到不会报错，只是 cookie/下载目录全拿不到，排查起来很费劲）
    # 顺手生成 API 鉴权令牌：XHS-Downloader 2.8 起缺这个 header 一律 403
    if [ "${SKIP_DOWNLOADER}" -eq 0 ]; then
        dl_token=""
        if [ -x "${DL_DIR}/.venv/bin/python" ]; then
            dl_token="$(cd "${DL_DIR}" && ./.venv/bin/python -c \
                'from source.module.auth import generate_auth_token as g; print(g())' 2>/dev/null || true)"
        fi
        {
            echo ''
            echo '# ---- install.sh 自动填充（本机实际路径 / 鉴权令牌，覆盖 app.yaml）----'
            echo "XHS_DOWNLOADER_SETTINGS=${DL_DIR}/Volume/settings.json"
            echo "XHS_DOWNLOAD_ROOT=${DL_DIR}/Volume/Download"
        } >> "${ENV_FILE}"
        if [ -n "${dl_token}" ]; then
            echo "XHS_DOWNLOADER_TOKEN=${dl_token}" >> "${ENV_FILE}"
            ok "已写入下载器 API 鉴权令牌"
        else
            warn "没能自动生成鉴权令牌（旧版下载器不需要；2.8+ 需手工填 XHS_DOWNLOADER_TOKEN）"
        fi
    fi

    chown "root:${RUN_USER}" "${ENV_FILE}"
    chmod 600 "${ENV_FILE}"
    ok "已创建 ${ENV_FILE}（chmod 600），请填入 XHS_COOKIE / DASHSCOPE_API_KEY"
else
    ok "${ENV_FILE} 已存在，未改动"
fi

# ---------------------------------------------------------------- systemd
if [ "${SKIP_SYSTEMD}" -eq 0 ]; then
    step "注册 systemd 服务"

    command -v systemctl >/dev/null 2>&1 || die "没有 systemctl；容器环境请用 --no-systemd 后自行用 cron 管理"

    install_unit() {   # $1=源文件
        local src="$1" name dst
        name="$(basename "${src}")"
        dst="/etc/systemd/system/${name}"
        sed -e "s#/opt/xhs-compliance#${APP_DIR}#g" \
            -e "s#/opt/xhs-downloader#${DL_DIR}#g" \
            "${src}" > "${dst}"
        # 单元里 User/Group 默认是注释掉的（= root 运行）；指定了账号才放开
        if [ "${RUN_USER}" != "root" ]; then
            sed -i -e "s/^#User=.*/User=${RUN_USER}/" -e "s/^#Group=.*/Group=${RUN_USER}/" "${dst}"
        fi
        chmod 644 "${dst}"
        ok "安装 ${name}"
    }

    if [ "${SKIP_DOWNLOADER}" -eq 0 ] && [ -f "${APP_DIR}/deploy/xhs-downloader.service" ]; then
        install_unit "${APP_DIR}/deploy/xhs-downloader.service"
    fi
    for f in xhs-compliance-daily.service xhs-compliance-daily.timer xhs-compliance-fileserver.service; do
        if [ -f "${APP_DIR}/deploy/${f}" ]; then
            install_unit "${APP_DIR}/deploy/${f}"
        fi
    done

    chmod +x "${APP_DIR}/deploy/xhs-compliance-daily.sh" 2>/dev/null || true
    chown "${RUN_USER}:${RUN_USER}" "${APP_DIR}/deploy/xhs-compliance-daily.sh" 2>/dev/null || true

    systemctl daemon-reload

    if [ "${SKIP_DOWNLOADER}" -eq 0 ]; then
        systemctl enable --now xhs-downloader >/dev/null 2>&1 || warn "xhs-downloader 启动失败，看 journalctl -u xhs-downloader -n 50"
        sleep 3
        systemctl is-active --quiet xhs-downloader && ok "xhs-downloader 运行中" || warn "xhs-downloader 未运行"
    fi

    if systemctl enable --now xhs-compliance-daily.timer >/dev/null 2>&1; then
        ok "每日任务已启用（09:30 / 18:00）"
    else
        warn "每日任务启用失败，检查 /etc/systemd/system/xhs-compliance-daily.timer"
    fi

    if [ "${WITH_FILESERVER}" -eq 1 ]; then
        # 启用前先把公网 IP 写进 local.json：host 留空时程序取的是内网 IP，公网打不开
        public_ip=""
        if command -v curl >/dev/null 2>&1; then
            public_ip="$(curl -s --max-time 3 \
                http://metadata.tencentyun.com/latest/meta-data/public-ipv4 2>/dev/null || true)"
        fi
        if [ -n "${public_ip}" ] && [ -f "${APP_DIR}/config/local.json" ]; then
            if "${APP_DIR}/.venv/bin/python" - "${APP_DIR}/config/local.json" "${public_ip}" <<'PY'
import json, sys
path, ip = sys.argv[1], sys.argv[2].strip()
data = json.load(open(path, encoding='utf-8-sig'))
fs = data.setdefault('notify', {}).setdefault('file_server', {})
fs['enabled'] = True
if not str(fs.get('host') or '').strip():
    fs['host'] = ip
json.dump(data, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print('file_server.host =', fs.get('host'))
PY
            then
                ok "已把公网 IP 写入 local.json 的 file_server.host（${public_ip}）"
            else
                warn "写 local.json 失败，请手工把 notify.file_server.host 设成公网 IP"
            fi
        else
            warn "取不到公网 IP（非腾讯云或 metadata 不可达）"
            warn "  请手工把 config/local.json 的 notify.file_server.host 设成服务器公网 IP"
            warn "  否则消息里的链接是内网地址（如 http://10.1.0.4:8099/...），外网打不开"
        fi
        if systemctl enable --now xhs-compliance-fileserver >/dev/null 2>&1; then
            ok "文件服务已启用（:8099，零鉴权）"
        else
            warn "文件服务启用失败，检查 xhs-compliance-fileserver.service"
        fi
        warn "还要在云控制台的防火墙放行 8099（建议只放行公司出口 IP，别 0.0.0.0/0）"
    else
        # 不启用时检查配置有没有把链接打开：开着就会在消息里生成一个打不开的死链
        fs_enabled=""
        if [ -f "${APP_DIR}/config/local.json" ] && [ -x "${APP_DIR}/.venv/bin/python" ]; then
            fs_enabled="$("${APP_DIR}/.venv/bin/python" -c \
                "import json;d=json.load(open('${APP_DIR}/config/local.json',encoding='utf-8-sig'));print((d.get('notify') or {}).get('file_server',{}).get('enabled'))" \
                2>/dev/null || true)"
        fi
        if [ "${fs_enabled}" = "True" ]; then
            warn "config/local.json 里 notify.file_server.enabled=true，但文件服务没启用"
            warn "  → 推送消息里的「下载 Excel」链接会是死链（形如 http://<内网IP>:8099/...）"
            warn "  二选一："
            warn "    a) 不要链接：把 local.json 的 file_server.enabled 改成 false"
            warn "    b) 要链接：重跑 ./deploy/install.sh --with-fileserver，并用防火墙放行 8099"
        else
            ok "文件服务未启用（配置里也是关的，推送消息不会带下载链接）"
        fi
    fi
fi

# ---------------------------------------------------------------- 定时清理
if [ "${WITH_CLEANUP}" -eq 1 ]; then
    step "注册定时清理（下载原件留 7 天 / 抽帧留 15 天）"

    CLEAN_SH="${APP_DIR}/deploy/cleanup.sh"
    if [ -f "${CLEAN_SH}" ]; then
        chmod +x "${CLEAN_SH}"
        chown "${RUN_USER}:${RUN_USER}" "${CLEAN_SH}" 2>/dev/null || true
        mkdir -p "${APP_DIR}/logs"

        if command -v crontab >/dev/null 2>&1; then
            CRON_LINE="10 3 * * * XHS_DL_DIR='${DL_DIR}/Volume/Download' XHS_MEDIA_DIR='${APP_DIR}/reports/media' '${CLEAN_SH}' >> '${APP_DIR}/logs/cleanup.log' 2>&1"

            if [ "${RUN_USER}" = "root" ]; then
                cron_list="$(crontab -l 2>/dev/null || true)"
                cron_load() { crontab -; }
            else
                cron_list="$(crontab -u "${RUN_USER}" -l 2>/dev/null || true)"
                cron_load() { crontab -u "${RUN_USER}" -; }
            fi

            if printf '%s\n' "${cron_list}" | grep -Fq "${CLEAN_SH}"; then
                ok "清理任务已存在，跳过（要改时间用 crontab -e）"
            else
                {
                    if [ -n "${cron_list}" ]; then printf '%s\n' "${cron_list}"; fi
                    printf '%s\n' "${CRON_LINE}"
                } | cron_load
                ok "已注册每天 03:10 清理 → ${APP_DIR}/logs/cleanup.log"
            fi

            if command -v systemctl >/dev/null 2>&1 && ! systemctl is-active --quiet cron 2>/dev/null; then
                warn "cron 服务没在运行，清理不会真的执行：systemctl enable --now cron"
            fi
        else
            warn "系统没有 crontab（Ubuntu/Debian：apt install -y cron），清理未注册"
            warn "  手工跑一次：XHS_DL_DIR='${DL_DIR}/Volume/Download' XHS_MEDIA_DIR='${APP_DIR}/reports/media' ${CLEAN_SH}"
        fi
    else
        warn "找不到 ${CLEAN_SH}，跳过定时清理"
    fi
else
    ok "已跳过定时清理（--no-cleanup）"
fi

# ---------------------------------------------------------------- 冒烟自检
step "冒烟自检"

if as_user "${APP_DIR}/.venv/bin/python" -m xhs_compliance --self-test >/tmp/xhs-selftest.log 2>&1; then
    ok "离线自检通过（--self-test）"
else
    warn "离线自检失败，日志见 /tmp/xhs-selftest.log（通常是缺 fixtures/ 或依赖没装全）"
fi

if [ "${SKIP_DOWNLOADER}" -eq 0 ]; then
    code="$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5556/openapi.json || true)"
    if [ "${code}" = "200" ]; then
        ok "下载器接口可用（http://127.0.0.1:5556）"
    else
        warn "下载器接口返回 ${code:-无响应}，查 journalctl -u xhs-downloader -n 50"
    fi
fi

# ---------------------------------------------------------------- 收尾清单
step "部署完成，还需要手工做这几步"

cat <<EOF

  1) 填凭证（缺了会静默降级，不报错）
       ${ENV_FILE}
         XHS_COOKIE=            ← 小红书登录态（F12 复制）
         DASHSCOPE_API_KEY=     ← 开 AI 复核才需要
       或者放进 ${DL_DIR}/Volume/settings.json 的 cookie 字段

  2) 从 Windows 机器补两个文件（仓库里故意没有）
       config/local.json      ← AI Key / 钉钉 webhook / vision.backend
       state/pgy_cookies.txt  ← 蒲公英登录态（约 30 天过期）

       在 Windows 上执行：
         scp config/local.json     ${RUN_USER}@<服务器IP>:${APP_DIR}/config/
         scp state/pgy_cookies.txt ${RUN_USER}@<服务器IP>:${APP_DIR}/state/

  3) 下载根目录已写进 ${ENV_FILE}
       XHS_DOWNLOADER_SETTINGS=${DL_DIR}/Volume/settings.json
       XHS_DOWNLOAD_ROOT=${DL_DIR}/Volume/Download
       改过 settings.json 里的 work_path 的话，记得同步这两行，再 systemctl restart xhs-downloader

  4) 验证（按顺序；先加载环境变量，否则会退回 app.yaml 的 Windows 默认路径）
       cd ${APP_DIR} && . .venv/bin/activate
       set -a; . ${ENV_FILE}; set +a
       python -m xhs_compliance --list-rules
       python -m xhs_compliance "<一条真实笔记链接>"
       python -m xhs_compliance --inbox --list-inbox

  5) 时区确认（报告文件名和定时触发都按本地时区）
       timedatectl set-timezone Asia/Shanghai

  6) 磁盘清理（已自动注册，每天 03:10）
       策略：下载原件留 7 天、抽帧留 15 天
       crontab -l | grep cleanup                ← 确认是否已注册
       ${APP_DIR}/deploy/cleanup.sh --dry-run    ← 手动看会删哪些
       tail -20 ${APP_DIR}/logs/cleanup.log      ← 执行记录
       不想自动清理：重跑部署时加 --no-cleanup

  常用命令：
       ${APP_DIR}/deploy/cleanup.sh --dry-run   # 磁盘占用排查
       systemctl status xhs-downloader --no-pager
       systemctl list-timers xhs-compliance-daily.timer
       systemctl start xhs-compliance-daily.service
       tail -f ${APP_DIR}/logs/daily_push.log

  运行身份：${RUN_USER}
       所有产物（reports/ state/ 下载素材）属主都是 ${RUN_USER}。
       以后想改成专用账号，先 chown -R <账号> ${APP_DIR} ${DL_DIR}，再改单元里的 User/Group。

EOF

ok "全部步骤结束"
