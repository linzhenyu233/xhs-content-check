"""蒲公英导出文件解析：从"笔记批量数据"里抠出笔记链接。

蒲公英导出的 xlsx 结构（实测 213 列）：

    第 1 行：分组表头  数据更新日期 | 博主基础信息 | 笔记基础信息 | 订单基础信息 | …（合并单元格）
    第 2 行：还是分组表头（同样的文字）
    第 3 行：真正的列名  博主昵称 | 博主主页链接 | 粉丝量 | … | 笔记标题 | 笔记链接 | 笔记类型 | …
    第 4 行起：数据

所以**不能**按"第一行是表头"读，必须按列名找表头行。
另外"笔记链接"单元格的值可能带超链接（hyperlink.target），有的行是纯文本，两边都要认。

除了 xlsx，也兼容 csv / txt(纯链接清单) / json，方便把别的渠道的链接一起喂进来。
"""

from __future__ import annotations

import csv
import json
import re
import warnings

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

SUFFIXES = {".xlsx", ".xlsm", ".csv", ".txt", ".json"}
_URL_RE = re.compile(r"https?://[^\s\"'<>，,；;）)]+")
_NOTE_ID_RE = re.compile(r"/(?:explore|discovery/item)/([0-9a-fA-F]{16,32})")
_DATE_RE = re.compile(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})")

# 列名 -> 字段（按优先级排列，命中第一个非空值就用它）
COLUMNS = {
    "note_url": ("笔记链接", "作品链接", "笔记url", "笔记URL", "链接", "url", "note_url", "笔记地址"),
    "note_id": ("笔记id", "笔记ID", "作品id", "作品ID", "note_id", "noteId"),
    "title": ("笔记标题", "作品标题", "标题", "title"),
    "author": ("博主昵称", "博主名称", "作者昵称", "达人昵称", "作者", "author"),
    "author_url": ("博主主页链接", "主页链接", "作者主页链接", "author_url"),
    "note_type": ("笔记类型", "作品类型", "类型", "note_type"),
    "publish_date": ("笔记发布日期", "发布日期", "发布时间", "publish_date"),
    "tags": ("内容标签", "笔记标签", "标签", "tags"),
    "spu": ("spu名称", "SPU名称", "商品名称", "spu"),
    "brand": ("报备品牌", "品牌", "brand"),
    "campaign": ("合作名称", "订单名称", "campaign"),
}

_PLACEHOLDERS = {"-", "--", "—", "/", "无", "nan", "none", "null", "NaN"}


def parse_date(text) -> date:
    """从"2026-10-13" / "2026/10/13" / "2026-10-13_20:30:27" 里取日期，取不到返回 None。"""
    match = _DATE_RE.search(str(text or ""))
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


@dataclass
class ExportItem:
    """导出文件里的一行 = 一条待检测笔记。"""

    url: str
    note_id: str = ""
    title: str = ""
    author: str = ""
    author_url: str = ""
    note_type: str = ""
    publish_date: str = ""
    tags: str = ""
    spu: str = ""
    brand: str = ""
    campaign: str = ""
    file: str = ""
    row: int = 0

    def publish_day(self):
        """笔记发布日期（date 对象），解析不了返回 None。"""
        return parse_date(self.publish_date)

    def to_dict(self) -> dict:
        return {"url": self.url, "note_id": self.note_id, "title": self.title,
                "author": self.author, "note_type": self.note_type,
                "publish_date": self.publish_date, "tags": self.tags,
                "spu": self.spu, "brand": self.brand, "campaign": self.campaign,
                "file": self.file, "row": self.row}


def note_id_from_url(url: str) -> str:
    match = _NOTE_ID_RE.search(url or "")
    return match.group(1) if match else ""


def extract_urls(text: str) -> list:
    """从一段文字里抓链接（小红书分享文案整段粘贴也能用）。"""
    return _URL_RE.findall(text or "")


def _clean(value) -> str:
    """单元格值归一化：None/占位符 -> ''，浮点整数去掉 .0。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if not text or text.lower() in _PLACEHOLDERS:
        return ""
    return text


def _header_map(values) -> dict:
    """把一行表头映射成 {字段: 列下标}；不像表头就返回 {}。"""
    normalized = [_clean(v).lower() for v in values]
    mapping = {}
    for name in normalized:
        if not name:
            continue
        for key, aliases in COLUMNS.items():
            if key in mapping:
                continue
            if name in (alias.lower() for alias in aliases):
                mapping[key] = normalized.index(name)
    # 至少要认出"链接"或"笔记id"，否则认为是分组表头/标题行
    if "note_url" not in mapping and "note_id" not in mapping:
        return {}
    return mapping


def _cell_text(values, mapping, key) -> str:
    index = mapping.get(key)
    if index is None or index >= len(values):
        return ""
    return _clean(values[index])


def _build_item(values, mapping, hyperlinks=None, file_name: str = "", row: int = 0):
    url = _cell_text(values, mapping, "note_url")
    if not url and hyperlinks:
        index = mapping.get("note_url")
        url = _clean(hyperlinks.get(index)) if index is not None else ""
    note_id = _cell_text(values, mapping, "note_id")
    if not note_id:
        note_id = note_id_from_url(url)
    if not url and note_id:
        # 没有链接但有 id：拼一个兜底地址（可能缺 xsec_token，取数失败会明确报出来）
        url = "https://www.xiaohongshu.com/explore/%s" % note_id
    if not url:
        return None
    if not note_id:
        note_id = note_id_from_url(url)
    return ExportItem(
        url=url, note_id=note_id,
        title=_cell_text(values, mapping, "title"),
        author=_cell_text(values, mapping, "author"),
        author_url=_cell_text(values, mapping, "author_url"),
        note_type=_cell_text(values, mapping, "note_type"),
        publish_date=_cell_text(values, mapping, "publish_date"),
        tags=_cell_text(values, mapping, "tags"),
        spu=_cell_text(values, mapping, "spu"),
        brand=_cell_text(values, mapping, "brand"),
        campaign=_cell_text(values, mapping, "campaign"),
        file=file_name, row=row,
    )


# --------------------------------------------------------------------------
# 各格式解析
# --------------------------------------------------------------------------

def _parse_xlsx(path: Path) -> list:
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise RuntimeError("缺少 openpyxl，无法读 %s（pip install openpyxl）" % path.name)
    with warnings.catch_warnings():
        # 蒲公英导出的表没有默认样式，openpyxl 会刷 UserWarning，对使用者像报错，屏蔽掉
        warnings.simplefilter("ignore")
        workbook = load_workbook(str(path), read_only=True, data_only=True)
    items = []
    try:
        for sheet in workbook.worksheets:
            mapping, scanned = {}, 0
            for row_index, cells in enumerate(sheet.iter_rows(values_only=False), start=1):
                values = [cell.value for cell in cells]
                if not mapping:
                    scanned += 1
                    mapping = _header_map(values)
                    if not mapping and scanned >= 5:
                        break           # 前 5 行都没有表头，这个 sheet 不是数据表
                    continue
                hyperlinks = {}
                url_index = mapping.get("note_url")
                if url_index is not None and url_index < len(cells):
                    target = getattr(cells[url_index], "hyperlink", None)
                    if target is not None:
                        hyperlinks[url_index] = target.target
                item = _build_item(values, mapping, hyperlinks, path.name, row_index)
                if item:
                    items.append(item)
    finally:
        workbook.close()
    return items


def _read_text(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def _parse_csv(path: Path) -> list:
    text = _read_text(path)
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
    except Exception:
        dialect = csv.excel
    rows = list(csv.reader(text.splitlines(), dialect))
    mapping, items = {}, []
    for row_index, values in enumerate(rows, start=1):
        if not mapping:
            mapping = _header_map(values)
            if not mapping and row_index >= 5:
                break
            continue
        item = _build_item(values, mapping, None, path.name, row_index)
        if item:
            items.append(item)
    if not items:                      # 不是表结构，退化成"整文件抓链接"
        return _parse_text(path)
    return items


def _parse_text(path: Path) -> list:
    items = []
    for row_index, line in enumerate(_read_text(path).splitlines(), start=1):
        if line.strip().startswith("#"):
            continue
        for url in _URL_RE.findall(line):
            note_id = note_id_from_url(url)
            items.append(ExportItem(url=url, note_id=note_id, file=path.name,
                                    row=row_index, title=line.strip()[:60]))
    return items


def _parse_json(path: Path) -> list:
    data = json.loads(_read_text(path))
    if isinstance(data, dict):
        for key in ("notes", "data", "items", "list"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        return []
    items = []
    for row_index, row in enumerate(data, start=1):
        if isinstance(row, str):
            for url in _URL_RE.findall(row):
                items.append(ExportItem(url=url, note_id=note_id_from_url(url),
                                        file=path.name, row=row_index))
            continue
        if not isinstance(row, dict):
            continue
        values = list(row.values())
        mapping = {}
        for index, key in enumerate(row.keys()):
            name = _clean(key).lower()
            for field_key, aliases in COLUMNS.items():
                if field_key not in mapping and name in (a.lower() for a in aliases):
                    mapping[field_key] = index
        item = _build_item(values, mapping, None, path.name, row_index)
        if item:
            items.append(item)
    return items


PARSERS = {
    ".xlsx": _parse_xlsx,
    ".xlsm": _parse_xlsx,
    ".csv": _parse_csv,
    ".txt": _parse_text,
    ".json": _parse_json,
}


def parse_file(path) -> list:
    """解析单个导出文件，返回 ExportItem 列表（未去重）。"""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError("导出文件不存在：%s" % path)
    if path.suffix.lower() == ".xls":
        raise RuntimeError("%s 是旧版 .xls，请在 Excel/WPS 里另存为 .xlsx 或 .csv 后再放进来" % path.name)
    parser = PARSERS.get(path.suffix.lower())
    if parser is None:
        raise RuntimeError("不支持的导出格式：%s（支持 %s）"
                           % (path.suffix, "、".join(sorted(SUFFIXES))))
    return parser(path)


def item_key(item) -> str:
    """去重/记账用的键：优先笔记 id，退化成去掉 query 的链接。"""
    return item.note_id or item.url.split("?")[0]


def dedupe(items: list) -> list:
    """同一篇笔记在多个文件里出现时只留第一条。"""
    seen, out = set(), []
    for item in items:
        key = item_key(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def find_files(path) -> list:
    """传目录就返回目录下所有支持的导出文件（按修改时间从旧到新），传文件就返回它自己。

    会跳过 Excel 打开文件时生成的临时锁文件（``~$xxx.xlsx``）和隐藏文件，
    否则用户一边开着表格一边跑命令就会撞上 Permission denied。
    """
    path = Path(path)
    if path.is_file():
        return [path]
    if not path.exists():
        return []
    files = [p for p in path.iterdir()
             if p.is_file()
             and p.suffix.lower() in SUFFIXES
             and not p.name.startswith(("~$", "."))]
    return sorted(files, key=lambda p: p.stat().st_mtime)
