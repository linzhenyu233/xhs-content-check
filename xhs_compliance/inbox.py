"""收件箱：把蒲公英导出文件变成"待检测清单"（增量）。

日常流程：

    蒲公英后台导出 xlsx  ->  丢进 inbox\\  ->  跑一次命令

一次执行里做四件事：
1. 解析 inbox（或指定文件）里所有能认的导出文件；
2. 按笔记 id 去重（同一篇在多个文件里出现只算一次）；
3. 已经检测过的跳过（账本 state/inbox_seen.json），只跑新增的；
4. 把导出表里的标题/博主/日期/报备品牌等信息补给作品（平台返回为空时兜底）。

失败（下载器没开、token 过期、笔记删了）的笔记**不记账**，下次自动重试；
想强制全部重跑用 ``--recheck``。
"""

from __future__ import annotations

import json
import re

from datetime import date, datetime, timedelta
from pathlib import Path

from . import pgy
from .pgy import ExportItem

_PROFILE_RE = re.compile(r"/user/profile/([0-9a-zA-Z]+)")
_TAG_SPLIT = re.compile(r"[,\uFF0C\u3001;；\s]+")


# --------------------------------------------------------------------------
# 账本
# --------------------------------------------------------------------------

def load_state(state_path) -> dict:
    try:
        with open(state_path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(state_path, state: dict) -> None:
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)


def mark_processed(state_path, keys, file_names=None, keep: int = 5000) -> dict:
    """把已完成的笔记记进账本（只保留最近 keep 条，避免无限增长）。"""
    state = load_state(state_path)
    notes = state.setdefault("notes", {})
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for key in keys:
        if key:
            notes[str(key)] = stamp
    if len(notes) > keep:                       # 老记录先淘汰（按时间戳排序）
        for key in sorted(notes, key=lambda k: notes[k])[:len(notes) - keep]:
            notes.pop(key, None)
    if file_names:
        files = state.setdefault("files", {})
        for name in file_names:
            files[name] = stamp
    save_state(state_path, state)
    return state


# --------------------------------------------------------------------------
# 采集
# --------------------------------------------------------------------------

def filter_by_days(items: list, since_days: int = 0) -> tuple:
    """按"发布日期"过滤，返回 (保留条目, 被过滤掉条数)。

    since_days <= 0 表示不过滤。日期解析不出来的条目**保留**（宁可多查，不漏检）。
    """
    if not since_days or since_days <= 0:
        return list(items), 0
    cutoff = date.today() - timedelta(days=int(since_days))
    kept, dropped = [], 0
    for item in items:
        day = item.publish_day()
        if day is None or day >= cutoff:
            kept.append(item)
        else:
            dropped += 1
    return kept, dropped


def date_range(items: list) -> tuple:
    """返回 (最早发布日期, 最晚发布日期) 的字符串，没有日期则空串。"""
    days = [item.publish_day() for item in items]
    days = [d for d in days if d]
    if not days:
        return "", ""
    return str(min(days)), str(max(days))


def _today_start() -> float:
    return datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def pick_batch(source, state_path, recheck: bool = False) -> tuple:
    """挑出"这次要处理"的导出文件，返回 (待处理文件, 被跳过的旧文件)。

    规则（不需要人做选择）：
    - 正常情况：只处理**比上次批次更新**的文件（mtime 更大的）；
    - 第一次跑（还没有批次记录）：只处理**今天放进来的**文件；
      今天一个都没有，就只处理最新那一份；
    - recheck=True：全部文件都重新处理。
    """
    files = pgy.find_files(source)
    if not files:
        raise FileNotFoundError(
            "在 %s 里没找到可解析的导出文件（支持 %s）"
            % (source, "、".join(sorted(pgy.SUFFIXES))))
    if recheck:
        return files, []

    last = float((load_state(state_path).get("last_batch") or {}).get("mtime") or 0)
    if last > 0:
        fresh = [p for p in files if p.stat().st_mtime > last]
    else:
        fresh = [p for p in files if p.stat().st_mtime >= _today_start()]
        if not fresh:                      # 今天没放新表，就只取最新那一份
            fresh = files[-1:]
    keep = {str(p) for p in fresh}
    return fresh, [p for p in files if str(p) not in keep]


def mark_batch(state_path, path) -> None:
    """一批全部检测成功后才推进"批次水位"；有失败就不推进，下次还会重来。"""
    if not path:
        return
    target = Path(path)
    try:
        mtime = target.stat().st_mtime
    except OSError:
        mtime = 0.0
    state = load_state(state_path)
    state["last_batch"] = {"file": target.name, "mtime": mtime,
                           "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    save_state(state_path, state)


def collect(source, state_path, recheck: bool = False, echo=None,
            since_days: int = 0) -> tuple:
    """解析"本次批次"的导出文件，返回 (待检测条目, 统计信息)。

    口径（两层过滤，都不需要人选择）：
    1. 只看**新放进来的表**（pick_batch），旧表整份跳过；
    2. 表里再按账本去掉已检测过的笔记。
    since_days 是可选的额外日期窗口（命令行 --since-days），默认关。
    """
    say = echo or (lambda text: None)
    files, old_files = pick_batch(source, state_path, recheck)
    for path in old_files:
        say("跳过旧表 %s（不是这次新放进来的表）" % path.name)

    state = {} if recheck else load_state(state_path)
    done = set((state.get("notes") or {}).keys())

    parsed_all, rows_total, failed = [], 0, 0
    for path in files:
        try:
            items = pgy.parse_file(path)
        except Exception as exc:  # noqa: BLE001 - 单个坏文件不该中断
            failed += 1
            say("[跳过] %s 解析失败：%s" % (path.name, exc))
            continue
        rows_total += len(items)
        unique = pgy.dedupe(items)
        say("导出文件 %s：%d 行 -> %d 条唯一笔记" % (path.name, len(items), len(unique)))
        parsed_all.extend(unique)

    merged = pgy.dedupe(parsed_all)
    merged, dropped = filter_by_days(merged, since_days)
    new_items = [item for item in merged if pgy.item_key(item) not in done]
    day_min, day_max = date_range(merged)
    stats = {
        "files": len(files), "failed_files": failed,
        "rows": rows_total, "unique": len(merged),
        "new": len(new_items), "skipped": len(merged) - len(new_items),
        "since_days": int(since_days or 0), "dropped_by_date": dropped,
        "date_min": day_min, "date_max": day_max,
        "names": [p.name for p in files],
        "kept_files": [p.name for p in files],
        "skipped_files": [p.name for p in old_files],
        "all_files": len(files) + len(old_files),
        "newest": str(files[-1]) if files else "",
    }
    return new_items, stats


def describe(items: list, limit: int = 0) -> list:
    """给 --list-inbox 用的清单文本。"""
    lines = []
    for index, item in enumerate(items[:limit] if limit else items, start=1):
        lines.append("%3d. %-26s %-4s %-14s %-11s %s"
                     % (index, item.note_id or "-", item.note_type or "-",
                        (item.author or "-")[:12], item.publish_date or "-",
                        (item.title or "-")[:28]))
    return lines


# --------------------------------------------------------------------------
# 导出表信息 -> 作品
# --------------------------------------------------------------------------

def apply_export_meta(note, item: ExportItem) -> None:
    """用导出表里的字段补作品信息（只在平台数据为空时兜底）。"""
    if not note.title and item.title:
        note.title = item.title
    if not note.desc and item.title:
        note.desc = item.title          # 连正文都拿不到时，至少让标题参与判定
    if not note.author_name and item.author:
        note.author_name = item.author
    if not note.author_id and item.author_url:
        match = _PROFILE_RE.search(item.author_url)
        if match:
            note.author_id = match.group(1)
    if not note.publish_time and item.publish_date:
        note.publish_time = item.publish_date
    if not note.kind or note.kind == "未知":
        if item.note_type:
            note.kind = item.note_type
    for extra in (item.tags, item.spu):
        for tag in _TAG_SPLIT.split(extra or ""):
            tag = tag.strip()
            if tag and tag not in ("-", "—") and tag not in note.tags:
                note.tags.append(tag)
    note.raw["pgy"] = item.to_dict()
