"""蒲公英笔记数据直连拉取（cookie，无需浏览器、无需 x-s 签名）。

前置：把登录 cookie 放进 state/pgy_cookies.txt
（浏览器 F12 → Network → 筛选 pgy.xiaohongshu.com → 任意 /api/ 请求 → Copy as cURL
 → 取里面的 Cookie 头粘贴保存；cookie 一般 30 天后失效，重来一次即可）

日常用法（默认只拉昨天，直接落到 inbox\\ 给巡检用）：
    python tools/pgy_fetch.py                 # 拉昨天 → inbox\\pgy_notes_YYYYMMDD.xlsx
    python tools/pgy_fetch.py --day 2026-10-28
    python tools/pgy_fetch.py --days 7        # 最近 7 天（含昨天）
    python tools/pgy_fetch.py --all           # 全量历史（4300+ 条，约 2.5 分钟）
    python tools/pgy_fetch.py --out out/x.xlsx

产出：
    inbox/pgy_notes_latest.xlsx     给 python -m xhs_compliance --inbox 用（每次覆盖）
                                    （含「笔记id」「笔记链接」两列，pgy.py 能直接认）
    state/pgy_daily/<区间>.json     每次拉取的原始数据留痕（不覆盖历史）

接口实测（2026-10-29）：
    POST /api/solar/content/note/list  {"pageNum":1,"pageSize":30}
    → {"code":0,"data":{"pageNum","pageSize","total","totalPage","list":[...]}}
    坑：
      · 分页参数必须是 pageNum（page / pageNo 会被静默忽略，永远返回第 1 页）
      · 每页固定 30 条，pageSize 传多少都没用
      · 不支持按日期筛选（dateKey/startDate 等一律无效），只能本地按 notePublishTime 过滤
      · 但列表按发布时间倒序，所以增量拉取翻到更早的日期就能提前停
      · 鉴权只认 cookie，不需要 x-s / x-t
"""

import argparse
import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATE_DIR = ROOT / "state"
INBOX_DIR = ROOT / "inbox"
DAILY_DIR = STATE_DIR / "pgy_daily"
COOKIE_FILE = STATE_DIR / "pgy_cookies.txt"

BASE = "https://pgy.xiaohongshu.com"
API_LIST = "/api/solar/content/note/list"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36 Edg/156.0.0.0")

COLUMNS = [
    ("notePublishTime", "发布时间"),
    ("noteTitle", "笔记标题"),
    ("kolNickName", "博主昵称"),
    ("kolId", "博主ID"),
    ("redId", "小红书号"),
    ("noteId", "笔记id"),
    ("noteType", "笔记类型"),
    ("impNum", "曝光量"),
    ("readNum", "阅读量"),
    ("likeNum", "点赞"),
    ("favNum", "收藏"),
    ("cmtNum", "评论"),
    ("shareNum", "分享"),
    ("followCnt", "涨粉"),
    ("engageNum", "互动量"),
    ("engageRate", "互动率"),
    ("goodViewRate", "阅读时长率"),
    ("avgViewTime", "平均观看时长"),
    ("totalConsume", "总消耗"),
    ("kolFanNum", "博主粉丝数"),
    ("privateByUser", "是否隐藏"),
    ("noteCover", "封面"),
    ("noteId_link", "笔记链接"),
]


def load_cookie() -> str:
    if not COOKIE_FILE.is_file():
        print(f"[错误] 缺少 cookie 文件：{COOKIE_FILE}")
        sys.exit(2)
    ck = COOKIE_FILE.read_text(encoding="utf-8").strip()
    if "web_session" not in ck and "access-token-pgy" not in ck:
        print("[警告] cookie 里没有 web_session / access-token-pgy，可能不完整")
    return ck


def api_post(path: str, payload: dict, cookie: str) -> dict:
    headers = {
        "User-Agent": UA,
        "Referer": "https://pgy.xiaohongshu.com/",
        "Origin": "https://pgy.xiaohongshu.com",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json;charset=UTF-8",
        "Cookie": cookie,
    }
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "ignore"))
        except Exception:
            return {"code": e.code, "msg": f"HTTP {e.code}"}
    except Exception as exc:
        return {"code": -1, "msg": f"{type(exc).__name__}: {exc}"}


def fetch_links(ids: list[str], cookie: str, batch: int = 30) -> dict[str, str]:
    """批量换取带 xsec_token 的笔记链接。

    小红书 explore 页现在必须带 xsec_token 才能打开，自己拼的 /explore/{noteId}
    下载器拉不到（实测：取数失败）。这里用蒲公英自己的接口批量换：
        POST /api/solar/note/status  {"noteIds": [...]}
        -> data[].noteLink = https://www.xiaohongshu.com/explore/{id}?xsec_token=...
    注意返回顺序是乱序的，必须按 noteId 建映射。
    """
    out: dict[str, str] = {}
    for i in range(0, len(ids), batch):
        chunk = ids[i:i + batch]
        obj = api_post("/api/solar/note/status", {"noteIds": chunk}, cookie)
        if obj.get("code") != 0:
            print(f"  [warn] 换链接失败（第 {i // batch + 1} 批）：{obj.get('msg')}")
            continue
        data = obj.get("data")
        rows = data if isinstance(data, list) else (data or {}).get("list") or []
        for row in rows:
            nid = str(row.get("noteId") or "")
            link = str(row.get("noteLink") or "")
            if nid and link.startswith("http"):
                out[nid] = link
        time.sleep(0.15)
    return out


def page_time(item: dict) -> str:
    return str(item.get("notePublishTime") or "")


def fetch(start_day: str | None, end_day: str | None, cookie: str) -> list[dict]:
    """按页拉取。列表是发布时间倒序，遇到整页都早于 start_day 就停。"""
    first = api_post(API_LIST, {"pageNum": 1, "pageSize": 30}, cookie)
    code = first.get("code")
    if code == -100:
        print("[错误] 登录态失效（无登录信息），请重新复制 cookie 到", COOKIE_FILE)
        sys.exit(3)
    if code != 0:
        print(f"[错误] 接口异常：code={code} msg={first.get('msg')}")
        sys.exit(4)

    data = first.get("data") or {}
    total_page = data.get("totalPage") or 1
    print(f"接口共 {data.get('total')} 条 / {total_page} 页；目标区间 "
          f"{start_day or '不限'} ~ {end_day or '不限'}")

    items = list(data.get("list") or [])
    page = 1
    while page < total_page:
        page += 1
        obj = api_post(API_LIST, {"pageNum": page, "pageSize": 30}, cookie)
        if obj.get("code") != 0:
            print(f"  [warn] 第 {page} 页失败：{obj.get('msg')}，停止")
            break
        batch = (obj.get("data") or {}).get("list") or []
        if not batch:
            break
        items.extend(batch)

        # 倒序：本页最晚的一条都早于起始日 → 后面更早，没必要再翻
        if start_day and page_time(batch[0]) and page_time(batch[0])[:10] < start_day:
            print(f"  翻到 {page} 页已早于 {start_day}，提前停止")
            break
        if page % 10 == 0:
            print(f"  {page}/{total_page} 页，累计 {len(items)} 条")
        time.sleep(0.15)

    seen, unique = set(), []
    for it in items:
        nid = it.get("noteId")
        if nid and nid in seen:
            continue
        if nid:
            seen.add(nid)
        unique.append(it)

    if start_day or end_day:
        lo = start_day or "0000-00-00"
        hi = end_day or "9999-99-99"
        unique = [i for i in unique if lo <= page_time(i)[:10] <= hi]
        print(f"按发布时间过滤后 {len(unique)} 条")
    return unique


def to_rows(items: list[dict]) -> list[list]:
    rows = []
    for it in items:
        row = []
        for key, _label in COLUMNS:
            if key == "noteId_link":
                # 优先用换取到的带 token 链接；没有才退回裸链接（裸链接下载器拉不到）
                link = it.get("noteLink") or ""
                if not link:
                    nid = it.get("noteId") or ""
                    link = f"https://www.xiaohongshu.com/explore/{nid}" if nid else ""
                row.append(link)
            else:
                v = it.get(key)
                row.append("" if v is None else v)
        rows.append(row)
    return rows


def write_xlsx(items: list[dict], path: pathlib.Path):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "笔记数据"
    headers = [label for _k, label in COLUMNS]
    ws.append(headers)
    fill = PatternFill("solid", fgColor="E8F1FF")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = fill
    for r in to_rows(items):
        ws.append(r)

    widths = {"发布时间": 20, "笔记标题": 44, "博主昵称": 20, "笔记id": 26,
              "笔记链接": 52, "博主ID": 26, "封面": 40}
    for idx, label in enumerate(headers, start=1):
        ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = widths.get(label, 12)
    ws.freeze_panes = "A2"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        wb.save(path)
        print(f"xlsx 已保存：{path}（{len(items)} 行）")
    except PermissionError:
        # 文件正在 Excel/WPS 里开着，写不进去 —— 另存一份，别让整个任务失败
        alt = path.with_name(f"{path.stem}_{datetime.now():%H%M%S}{path.suffix}")
        wb.save(alt)
        print(f"[警告] {path.name} 被占用（可能在 Excel 里开着），已另存为：{alt.name}")
        print("       巡检会读取 inbox 下所有 xlsx，不影响检测；关掉表格后可手动清理这个临时文件。")


def load_seen_ids() -> set[str]:
    """读巡检账本 state/inbox_seen.json 里已检测过的 noteId。

    注意：账本按 noteId 记，不看发布日期 —— 同一篇笔记不管出现在哪天的窗口里，
    只要检测过就不会再检。所以拉 3 天窗口不会导致重复检测、重复预警。
    """
    p = STATE_DIR / "inbox_seen.json"
    if not p.is_file():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return set()
    notes = data.get("notes") if isinstance(data, dict) else None
    return set(notes.keys()) if isinstance(notes, dict) else set()


def prune_old(keep_days: int):
    """删掉 inbox 里自己生成的、超过 keep_days 天的 pgy_notes_*.xlsx，避免文件夹无限膨胀。

    文件名形如 pgy_notes_20261028.xlsx / pgy_notes_20261026-20261028.xlsx，取起始日期判断。
    """
    if keep_days <= 0:
        return
    cutoff = date.today() - timedelta(days=keep_days)
    removed = 0
    for f in INBOX_DIR.glob("pgy_notes_*.xlsx"):
        m = re.match(r"pgy_notes_(\d{8})", f.stem)
        if not m:
            continue
        try:
            d = datetime.strptime(m.group(1), "%Y%m%d").date()
        except ValueError:
            continue
        if d < cutoff:
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
    if removed:
        print(f"已清理 {removed} 个超过 {keep_days} 天的 inbox 文件")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", help="只拉某一天，如 2026-10-28（默认=昨天）")
    ap.add_argument("--days", type=int, help="拉最近 N 天（含昨天）")
    ap.add_argument("--all", action="store_true", help="拉全量历史")
    ap.add_argument("--out", help="xlsx 输出路径（默认 inbox/pgy_notes_YYYYMMDD.xlsx）")
    ap.add_argument("--no-xlsx", action="store_true", help="不生成 xlsx")
    ap.add_argument("--keep-seen", action="store_true",
                    help="不剔除已检测过的笔记（默认剔除；补跑/复盘时才用）")
    ap.add_argument("--prune-days", type=int, default=30,
                    help="inbox 里 pgy_notes_*.xlsx 保留天数，0=不清理（默认 30）")
    args = ap.parse_args()

    yesterday = date.today() - timedelta(days=1)

    if args.all:
        start_day = end_day = None
        tag = "all"
        label = "全量"
    elif args.days:
        start_day = (date.today() - timedelta(days=args.days)).isoformat()
        end_day = yesterday.isoformat()
        tag = f"{start_day.replace('-', '')}-{end_day.replace('-', '')}"
        label = f"最近 {args.days} 天"
    else:
        start_day = end_day = (args.day or yesterday.isoformat())
        try:
            datetime.strptime(start_day, "%Y-%m-%d")
        except ValueError:
            print(f"[错误] 日期格式应为 YYYY-MM-DD：{start_day}")
            sys.exit(2)
        tag = start_day.replace("-", "")
        label = start_day

    cookie = load_cookie()
    t0 = time.time()
    items = fetch(start_day, end_day, cookie)

    # 换带 xsec_token 的真实链接（自己拼的 /explore/{id} 下载器拉不到）
    ids = [str(i.get("noteId") or "") for i in items if i.get("noteId")]
    links = fetch_links(ids, cookie) if ids else {}
    for it in items:
        link = links.get(str(it.get("noteId") or ""))
        if link:
            it["noteLink"] = link
    print(f"已换取 {len(links)}/{len(ids)} 条带 xsec_token 的链接")
    if ids and len(links) < len(ids):
        print("  [warn] 有笔记没换到链接，巡检时这些会取数失败")

    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    json_path = DAILY_DIR / f"{tag}.json"
    json_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"json 已保存：{json_path}")

    # 剔除账本里已检测过的笔记：窗口是滚动的（最近 N 天），必然夹带前几天已检过的
    seen = set() if args.keep_seen else load_seen_ids()
    fresh = [i for i in items if str(i.get("noteId") or "") not in seen]
    skipped = len(items) - len(fresh)
    if skipped:
        print(f"其中 {skipped} 条此前已检测过（账本 state/inbox_seen.json），不写入表格")

    if not args.no_xlsx:
        if not fresh:
            print("本次没有新笔记需要检测，不覆盖 inbox 表格")
        else:
            # 固定文件名覆盖：窗口是滚动的，每天新建一个只会让 inbox 堆满重复内容
            xlsx = pathlib.Path(args.out) if args.out else INBOX_DIR / "pgy_notes_latest.xlsx"
            write_xlsx(fresh, xlsx)
            print("\n下一步：python -m xhs_compliance --inbox")
            prune_old(args.prune_days)

    print(f"完成（{label}），耗时 {time.time() - t0:.1f}s，共 {len(items)} 条")
    if items:
        print(f"发布时间范围：{min(map(page_time, items))} ~ {max(map(page_time, items))}")


if __name__ == "__main__":
    main()
