"""每日汇总：把当天**全部**检查记录汇成一份表格，一天推一次。

为什么要有它：
- 逐条推送在条数多的时候会刷屏，漏看、看不过来；
- 人真正想看的是"今天一共查了多少、哪几条要处理"。

数据来源（都不新增存储，直接复用现有落盘）：
- ``reports/scan-YYYYMMDD.jsonl``  当天全部记录（含 PASS，每行一条）
- 同一作品当天被重复检测时，只保留**最新**一条，并记下"复检 N 次"

输出：
- ``reports/daily/YYYY-MM-DD.md``  完整版（人读，永远落盘，不依赖推送成功）
- 钉钉 / 企业微信 markdown        表格版（钉钉放代码块里保证对齐，超长自动分片）

稳定性：
- 当天 0 条记录也会生成（"今日无检查记录"），不会因为没数据而报错；
- 推送失败不写"已推送"标记，下次运行可自动重试；
- ``state/daily_sent.json`` 保证同一天只推一次（``--daily-force`` 可重发）；
- 每个渠道最多重试 3 次（间隔 2 秒）。
"""

from __future__ import annotations

import json
import time

from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import labels
from .models import ALERT, PASS, WARN

DAY_FILE_FMT = "%Y%m%d"
DAY_HUMAN_FMT = "%Y-%m-%d"

# Excel 文件名：带业务含义，群里下载下来一眼知道是什么（只写日期很难认）
XLSX_PREFIX = "内容合规预警"

# 钉钉单条 markdown 约 2 万字节上限：每片 30 行足够安全，又能一次看完
ROWS_PER_MESSAGE = 30


# --------------------------------------------------------------------------
# 数据
# --------------------------------------------------------------------------

def normalize_day(day: str = "") -> str:
    """接受 2026-10-26 / 20261026 / 空（今天），统一返回 2026-10-26。"""
    text = str(day or "").strip()
    if not text:
        return datetime.now().strftime(DAY_HUMAN_FMT)
    for fmt in (DAY_HUMAN_FMT, DAY_FILE_FMT, "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).strftime(DAY_HUMAN_FMT)
        except ValueError:
            continue
    raise ValueError("日期格式不对：%s（要 2026-10-26 或 20261026）" % text)


def scan_path(cfg, human_day: str) -> Path:
    root = cfg.resolve("notify.log_dir", "reports")
    return Path(root) / ("scan-%s.jsonl" % human_day.replace("-", ""))


def load_records(cfg, human_day: str) -> list:
    """读当天全部记录；坏行跳过，不影响其余数据。"""
    path = scan_path(cfg, human_day)
    if not path.exists():
        return []
    records = []
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except Exception:  # noqa: BLE001 - 写坏的一行不该让整份日报失败
                continue
            if isinstance(item, dict):
                records.append(item)
    return records


def merge_latest(records: list) -> list:
    """同一作品当天可能被检测多次：只留最新一条，并记上复检次数。

    这样表格里不会出现同一个作品好几行（否则"全部记录"会变成噪音）。
    """
    latest = {}
    counts = {}
    for record in records:
        note_id = str(record.get("note_id") or "")
        if not note_id:
            continue
        counts[note_id] = counts.get(note_id, 0) + 1
        old = latest.get(note_id)
        stamp = str(record.get("scanned_at") or "")
        if old is None or stamp >= str(old.get("scanned_at") or ""):
            latest[note_id] = record
    merged = []
    for note_id, record in latest.items():
        item = dict(record)
        item["_rescans"] = counts[note_id]
        merged.append(item)
    # 违规/警告排前面，其余按检测时间
    order = {ALERT: 0, WARN: 1, PASS: 2}
    merged.sort(key=lambda r: (order.get(str(r.get("verdict")), 9),
                               str(r.get("scanned_at") or "")))
    return merged


def summarize(records: list) -> dict:
    counts = {PASS: 0, WARN: 0, ALERT: 0}
    for record in records:
        verdict = str(record.get("verdict") or PASS)
        counts[verdict] = counts.get(verdict, 0) + 1
    return {
        "total": len(records),
        "pass": counts.get(PASS, 0),
        "warn": counts.get(WARN, 0),
        "alert": counts.get(ALERT, 0),
    }


def violation_type(record: dict) -> str:
    """一句话说明"为什么被判违规/警告"，给表格最后一列用。"""
    if str(record.get("verdict") or PASS) == PASS:
        return "-"
    parts = []
    hits = record.get("hits") or []
    forbidden = [str(h.get("term") or "") for h in hits if h.get("group") == "forbidden"]
    others = [str(h.get("term") or "") for h in hits if h.get("group") == "other_category"]
    reviews = [str(h.get("term") or "") for h in hits if h.get("group") == "review"]
    if forbidden:
        parts.append("黄金类词：%s" % "、".join(forbidden[:3]))
    if others:
        parts.append("非珠宝品类：%s" % "、".join(others[:3]))
    reasons = "；".join(str(x) for x in (record.get("reasons") or []))
    if "白名单未达标" in reasons:
        parts.append("未见钻石/珠宝相关内容")
    media_bad = [m for m in (record.get("media") or [])
                 if str(m.get("verdict") or PASS) != PASS]
    if media_bad:
        # 用模型给的原话归纳，别把 signals 里的 JSON 直接塞进表格
        reason = str(media_bad[0].get("reason") or "")
        if "其他无关品类" in reason:
            what = "其他无关品类"
        elif "黄金" in reason:
            what = "黄金"
        elif "没在画面里看到" in reason:
            what = "画面未识别出珠宝"
        else:
            what = "疑似禁止品类"
        parts.append("画面：%s" % what)
    if reviews:
        parts.append("待复核材质词：%s" % "、".join(reviews[:3]))
    if not parts and record.get("ai"):
        parts.append("AI 综合判定")
    return "；".join(parts)[:40] or "-"


def row_of(record: dict) -> dict:
    note = record.get("note") or {}
    return {
        "note_id": str(record.get("note_id") or ""),
        "url": str(note.get("url") or "").strip(),
        "title": str(note.get("title") or "").strip() or "(无标题)",
        "author": str(note.get("author_name") or "").strip() or "-",
        "kind": str(note.get("kind") or "").strip() or "-",
        "publish_time": str(note.get("publish_time") or "").strip().replace("_", " ") or "-",
        "verdict": str(record.get("verdict") or PASS),
        "verdict_cn": labels.verdict(record.get("verdict")),
        "type": violation_type(record),
        "rescans": int(record.get("_rescans") or 1),
        "scanned_at": str(record.get("scanned_at") or ""),
    }


# --------------------------------------------------------------------------
# 表格渲染（中文按 2 个字符宽算，钉钉代码块里才能对齐）
# --------------------------------------------------------------------------

def _width(text: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def _fit(text: str, width: int) -> str:
    out, used = [], 0
    for ch in str(text):
        char_w = 2 if ord(ch) > 127 else 1
        if used + char_w > width:
            break
        out.append(ch)
        used += char_w
    return "".join(out) + " " * (width - used)


def _header(summary: dict, human_day: str, part: int = 1, total_parts: int = 1,
            download: tuple = None) -> list:
    # 标题里保留「内容合规预警」：钉钉若用「自定义关键词」模式，
    # 关键词通常设成「预警」或「合规」，日报标题必须命中，否则整条发不出去。
    title = "### 内容合规预警 · 每日汇总 · %s" % human_day
    if total_parts > 1:
        title += "（%d/%d）" % (part, total_parts)
    if summary["total"] == 0:
        head = "> 今日没有检查记录（巡检未运行，或导出文件里没有新增作品）"
    else:
        # 只用一个引用行：钉钉 markdown 里连续两行引用会并成一行，看着很挤
        head = "> 共检查 %d 条 ｜ 违规 %d ｜ 警告 %d ｜ 通过 %d" % (
            summary["total"], summary["alert"], summary["warn"], summary["pass"])
        if summary["alert"]:
            head += "（违规 %d 条，请当天处理）" % summary["alert"]
        elif not summary["warn"]:
            head += "（全部通过）"
    lines = [title, head, ""]
    # 下载链接放**顶部**：28 条记录之后的位置基本没人会滚到底
    if download and part == 1:
        name, url = download
        lines.extend(["> [%s（点击下载）](%s)" % (name, url), ""])
    return lines


_MARK = {ALERT: "【违规】", WARN: "【警告】", PASS: "【通过】"}
_GROUP = [(ALERT, "违规", "，请当天处理"), (WARN, "警告", ""), (PASS, "通过", "")]


def _body(rows: list) -> list:
    """按状态分组罗列，每条一行并带作者。

    两个钉钉特有的坑（2026-10-26 实测）：
    1. 等宽表格在手机端会折行错位 → 不用表格；
    2. **单个换行不生效**，相邻的行会被合并成一大段（列表全粘在一起）→
       每条之间必须空一行，否则格式全乱。
    序号用列表项自带编号，不再手写数字（手写数字会被当成普通文本合并）。
    """
    if not rows:
        return ["今日无记录。"]
    lines = []
    for verdict, label, note in _GROUP:
        subset = [row for row in rows if row["verdict"] == verdict]
        if not subset:
            continue
        lines.append("**%s（%d 条%s）**" % (label, len(subset), note))
        lines.append("")
        for row in subset:
            text = "- %s %s（%s）" % (_MARK.get(verdict, ""), row["title"][:26],
                                     row["author"][:20])
            if row["type"] and row["type"] != "-":
                text += " — %s" % row["type"]
            lines.append(text)
            lines.append("")        # 空行：钉钉里靠它才能换行
    return lines


def render_parts(cfg, human_day: str, records: list,
                 per_message: int = ROWS_PER_MESSAGE, download: tuple = None) -> list:
    """按条数分片，返回若干段 markdown（钉钉一次发一段，保证长日报不被截断）。

    默认**不罗列通过的条目**（明细看 Excel）：28 条通过记录堆在群里没人看，
    只保留违规/警告——那才是需要人处理的。需要全列时把
    ``notify.daily.list_pass`` 设为 true。
    """
    summary = summarize(records)
    list_pass = bool(cfg.get("notify.daily.list_pass", False))
    rows = [row_of(record) for record in records]
    if not list_pass:
        rows = [row for row in rows if row["verdict"] != PASS]
    per_message = max(1, int(per_message or ROWS_PER_MESSAGE))
    chunks = [rows[i:i + per_message] for i in range(0, len(rows), per_message)] or [[]]
    total_parts = len(chunks)
    parts = []
    for part_no, chunk in enumerate(chunks, start=1):
        lines = _header(summary, human_day, part_no, total_parts, download)
        if not records:
            lines.append("今日没有检查记录。")
        elif not rows:
            lines.append("今日 **%d 条全部通过**，无需处理。" % summary["total"])
        else:
            lines.extend(_body(chunk))
            if not list_pass and summary["pass"]:
                lines.extend(["", "> 其余 %d 条通过，完整明细见 Excel。"
                              % summary["pass"]])
        parts.append("\n".join(lines))
    return parts


def render_full(cfg, human_day: str, records: list) -> str:
    """完整版（落盘用）：统计 + 明细，不分片。"""
    summary = summarize(records)
    lines = _header(summary, human_day)
    rows = [row_of(record) for record in records]
    lines.extend(_body(rows))
    if summary["total"]:
        lines.extend(["", "明细：%s" % scan_path(cfg, human_day)])
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 落盘 / 推送
# --------------------------------------------------------------------------

def daily_dir(cfg) -> Path:
    path = Path(cfg.ensure_dir("notify.log_dir", "reports")) / "daily"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_file(cfg, human_day: str, text: str) -> Path:
    path = daily_dir(cfg) / ("%s.md" % human_day)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text + "\n")
    return path


def write_xlsx(cfg, human_day: str, records: list) -> Path:
    """生成 Excel 版（可筛选、可发给运营留档）。

    说明：钉钉**自定义机器人（webhook）不能发文件**，本项目也不再实现自动发文件
    （2026-10-26 曾因 to_all_user 误发全公司），需要时手动把这个文件发出去。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    summary = summarize(records)
    rows = [row_of(record) for record in records]
    wb = Workbook()
    ws = wb.active
    ws.title = "检查记录"
    ws.append(["序号", "状态", "违规类型 / 原因", "类型", "作品标题", "作者",
               "发布时间", "作品链接", "检测时间"])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="305496")
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for index, row in enumerate(rows, start=1):
        ws.append([index, row["verdict_cn"], row["type"], row["kind"], row["title"],
                   row["author"], row["publish_time"], row["url"] or row["note_id"],
                   row["scanned_at"]])
        # 作品链接做成可点超链接：人工复查时一键打开原帖
        cell = ws.cell(row=index + 1, column=8)
        if row["url"]:
            cell.hyperlink = row["url"]
            cell.style = "Hyperlink"
    for col, width in zip("ABCDEFGHI", [6, 8, 40, 8, 34, 20, 20, 55, 20]):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = "A1:I%d" % (len(rows) + 1)
    fills = {ALERT: PatternFill("solid", fgColor="FFC7CE"),
             WARN: PatternFill("solid", fgColor="FFEB9C")}
    for index, row in enumerate(rows, start=2):
        fill = fills.get(row["verdict"])
        if fill:
            for cell in ws[index]:
                cell.fill = fill
    sheet = wb.create_sheet("汇总")
    for item in (["日期", human_day], ["共检查", summary["total"]],
                 ["违规", summary["alert"]], ["警告", summary["warn"]],
                 ["通过", summary["pass"]]):
        sheet.append(item)
    sheet.column_dimensions["A"].width = 12
    sheet.column_dimensions["B"].width = 16

    path = daily_dir(cfg) / ("%s_%s.xlsx" % (XLSX_PREFIX, human_day))
    wb.save(path)
    return path


def excel_url(cfg, filename: str) -> str:
    """生成 Excel 的下载链接（本机只读服务）。

    需要 `notify.file_server.enabled=true` 且 `start_file_server.bat` 正在运行；
    否则返回空串，消息里退化为“本机文件路径”提示。
    """
    if not bool(cfg.get("notify.file_server.enabled", False)):
        return ""
    from .fileserver import local_ip
    host = str(cfg.get("notify.file_server.host") or "").strip() or local_ip()
    port = int(cfg.get("notify.file_server.port", 8099))
    # 文件名含中文，必须 percent-encode，否则钉钉/浏览器可能把链接截断
    return "http://%s:%d/%s" % (host, port, quote(filename))


def _state_path(cfg) -> Path:
    return Path(cfg.resolve("notify.log_dir", "reports")).parent / "state" / "daily_sent.json"


def load_state(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_state(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
    except Exception:  # noqa: BLE001
        pass


def push(cfg, day: str = "", force: bool = False, dry: bool = False,
         retries: int = 3, echo=None, incremental: bool = False) -> dict:
    """生成并推送当日汇总。

    返回：{day, records, summary, parts, channels, skipped, error, file}
    skipped=True 表示跳过（今天已推过 / 增量模式下没有新记录）。

    incremental=True 时只推「上次推送之后新增」的记录，用于一天推两次而不重复：
    上次推送时间取 state/daily_sent.json 里当天的 pushed_at，记录时间取 scan 记录的
    scanned_at。当天首次推送（没有 pushed_at）时自动退化成全量。
    """
    say = echo or (lambda text: None)
    human_day = normalize_day(day)
    state_path = _state_path(cfg)
    state = load_state(state_path)

    all_records = merge_latest(load_records(cfg, human_day))
    since = ""
    if incremental:
        prev = state.get(human_day) or {}
        since = str(prev.get("pushed_at") or "")

    records = all_records
    if since:
        records = [r for r in all_records
                   if str(r.get("scanned_at") or "") > since]
        say("增量模式：只推 %s 之后新增的记录（全天 %d 条，本次 %d 条）"
            % (since, len(all_records), len(records)))

    summary = summarize(records)

    # 0 条记录：仍生成文件，但不强行推（配置可打开）
    empty_push = bool(cfg.get("notify.daily.empty_push", True))
    # 先生成 Excel：下载链接要放在消息**顶部**，得先知道文件名
    # 注意用全量 all_records 生成，保证下载到的表格始终是当天的完整数据
    xlsx, xlsx_error = None, ""
    try:
        xlsx = write_xlsx(cfg, human_day, all_records)
    except Exception as exc:  # noqa: BLE001 - 被 Excel 占用等不该拖垮日报
        xlsx_error = "Excel 生成失败（文件可能正在被打开，关掉后重跑）：%s" % exc
    download = None
    if xlsx:
        link = excel_url(cfg, xlsx.name)
        if link:
            download = (xlsx.name, link)

    parts = render_parts(cfg, human_day, records,
                         int(cfg.get("notify.daily.rows_per_message", ROWS_PER_MESSAGE)),
                         download=download)
    # 落盘的 md 也写全量，别让增量推送把上午那份完整记录覆盖掉
    full = render_full(cfg, human_day, all_records)
    path = write_file(cfg, human_day, full)
    result = {"day": human_day, "records": len(records),
              "total_records": len(all_records), "summary": summary, "since": since,
              "parts": len(parts), "channels": [], "skipped": False,
              "error": "", "file": str(path),
              "xlsx": str(xlsx) if xlsx else "", "xlsx_error": xlsx_error,
              "download": download[1] if download else ""}

    if dry:
        result["preview"] = parts
        return result

    if incremental:
        if not records:
            result["skipped"] = True
            result["channels"] = ["增量模式：%s 之后没有新增记录" % (since or "上次推送")]
            return result
    elif not force and human_day in state:
        result["skipped"] = True
        result["channels"] = ["今天已经推送过（--daily-force 可重发）"]
        return result
    if summary["total"] == 0 and not empty_push:
        result["skipped"] = True
        result["channels"] = ["今天没有检查记录，按配置不推送"]
        return result

    from .alert import Alerter
    alerter = Alerter(cfg, notify=True, console=False)
    if not (alerter.dingtalk_webhook or alerter.wecom_webhook):
        result["error"] = "没有配置钉钉/企业微信 Webhook，只生成了文件"
        return result

    channels = []
    failed = False
    for index, text in enumerate(parts, start=1):
        title = "内容合规预警 每日汇总 %s" % human_day
        if since:
            title += "（新增 %d 条）" % len(records)
        if len(parts) > 1:
            title += "（%d/%d）" % (index, len(parts))
        sent, ok = _send_with_retry(alerter, title, text, retries)
        channels.extend(sent)
        failed = failed or not ok

    result["channels"] = channels

    if failed:
        result["error"] = "部分消息发送失败，未记录为已推送（下次运行会重试）"
        return result

    state[human_day] = {"pushed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "records": len(records), "total_records": len(all_records),
                        "incremental": bool(since), "parts": len(parts),
                        "channels": channels}
    save_state(state_path, state)
    say("日报已推送：%s（%d 条记录，%d 段）" % (human_day, len(records), len(parts)))
    return result


def _send_with_retry(alerter, title: str, text: str, retries: int = 3) -> tuple:
    """每个渠道最多试 retries 次；返回 (渠道结果列表, 是否全部成功)。"""
    last = []
    for attempt in range(max(1, retries)):
        last = alerter.send_markdown(title, text)
        if last and all("✗" not in item for item in last):
            return last, True
        if attempt + 1 < retries:
            time.sleep(2)
    return last, bool(last) and all("✗" not in item for item in last)
