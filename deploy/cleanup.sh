#!/usr/bin/env bash
# 清理历史下载原件与抽帧，控制磁盘增长。
#   下载原件（下载器 Volume/Download）：保留 7 天
#   视频抽帧（reports/media/*_frames）：保留 15 天
#
# 用法：
#   ./cleanup.sh                 # 实际删除
#   ./cleanup.sh --dry-run       # 只列出将被删除的目录，不删
#   ./cleanup.sh --download-days 3 --frame-days 7   # 临时改保留天数
#
# 路径可用环境变量覆盖（默认按服务器部署位置）：
#   XHS_DL_DIR     下载器下载目录   默认 /opt/xhs-downloader/Volume/Download
#   XHS_MEDIA_DIR  抽帧目录         默认 /opt/xhs-compliance/reports/media

set -uo pipefail

DL_DIR="${XHS_DL_DIR:-/opt/xhs-downloader/Volume/Download}"
MEDIA_DIR="${XHS_MEDIA_DIR:-/opt/xhs-compliance/reports/media}"
KEEP_DOWNLOAD_DAYS=7
KEEP_FRAME_DAYS=15
DRY_RUN=0

usage() {
    sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run|-n)     DRY_RUN=1; shift ;;
        --download-days)  KEEP_DOWNLOAD_DAYS="${2:?缺参数}"; shift 2 ;;
        --frame-days)     KEEP_FRAME_DAYS="${2:?缺参数}"; shift 2 ;;
        --dl-dir)         DL_DIR="${2:?缺参数}"; shift 2 ;;
        --media-dir)      MEDIA_DIR="${2:?缺参数}"; shift 2 ;;
        -h|--help)        usage; exit 0 ;;
        *)                echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
    esac
done

log() { echo "[cleanup $(date '+%F %T')] $*"; }

# ---------- 安全检查 ----------
for d in "$DL_DIR" "$MEDIA_DIR"; do
    case "$d" in
        ""|"/"|"/root"|"/home"|"/opt")
            echo "拒绝执行：目录参数不安全（$d）" >&2; exit 3 ;;
    esac
done

# ---------- 删除函数 ----------
# $1=目录  $2=天数  $3=说明  $4=一级子目录名匹配（默认全部）
purge_dirs() {
    local dir=$1 days=$2 label=$3 pattern="${4:-*}"
    if [[ ! -d "$dir" ]]; then
        log "$label：目录不存在，跳过（$dir）"
        return 0
    fi

    local before_kb after_kb count=0
    before_kb=$(du -sk "$dir" 2>/dev/null | awk '{print $1}')

    # 一级子目录（每篇作品/每条视频一个目录），按目录修改时间判断
    while IFS= read -r -d '' item; do
        count=$((count + 1))
        if [[ $DRY_RUN -eq 1 ]]; then
            printf '  [dry-run] %s  (%s)\n' "$item" "$(du -sh "$item" 2>/dev/null | awk '{print $1}')"
        else
            rm -rf -- "$item"
        fi
    done < <(find "$dir" -mindepth 1 -maxdepth 1 -type d -name "$pattern" -mtime +"$days" -print0 2>/dev/null)

    after_kb=$(du -sk "$dir" 2>/dev/null | awk '{print $1}')
    local freed_mb=$(( (before_kb - after_kb) / 1024 ))
    log "$label：命中 ${count} 个（保留 ${days} 天），释放 ${freed_mb} MB；当前 $(du -sh "$dir" 2>/dev/null | awk '{print $1}')"
}

log "开始清理（dry-run=${DRY_RUN}）"
log "下载原件 $DL_DIR 保留 ${KEEP_DOWNLOAD_DAYS} 天"
log "视频抽帧 $MEDIA_DIR 保留 ${KEEP_FRAME_DAYS} 天"

purge_dirs "$DL_DIR"    "$KEEP_DOWNLOAD_DAYS" "下载原件" '*'
purge_dirs "$MEDIA_DIR" "$KEEP_FRAME_DAYS"     "视频抽帧" '*_frames'

# 只删 *_frames 命名的目录，reports/media 下其它产物不会被误删。
# 需要同时清理别的目录时，把下面两行取消注释并按需改天数：
# purge_dirs "/opt/xhs-compliance/state/pgy_daily" 90 "每日清单" '*.json'
# find "/opt/xhs-compliance/reports" -name 'scan-*.jsonl' -mtime +90 -delete 2>/dev/null

log "完成"
