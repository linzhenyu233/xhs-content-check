"""输入源：把"要检测什么"变成 NoteContent 列表。

四个来源，都在这里收口：
1. XhsApiSource    真机：POST /xhs/detail（XHS-Downloader 的 api 模式），顺带下载
2. LocalDbSource   下载器落库的 ExploreData.db（作品文本字段最全）
3. LocalDirSource  本地下载目录（只有文件、没有元数据时的兜底）
4. FixtureSource   fixtures/*.json（离线验证，不联网也能跑通全流程）
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.error
import urllib.request

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import media as media_mod
from .models import MediaItem, NoteContent
from .textutil import split_urls

NOTE_ID_RE = re.compile(r"^[0-9a-f]{16,32}$", re.IGNORECASE)
_TAG_RE = re.compile(r"#([^#\[\]]+)(?:\[话题\])?#")


class SourceError(RuntimeError):
    """输入源出错（下载器没启动、作品拉取失败、文件缺失…）。"""


# --------------------------------------------------------------------------
# 作品字典 -> NoteContent
# --------------------------------------------------------------------------

def _pick(payload: dict, *keys, default=""):
    for key in keys:
        value = payload.get(key)
        if value not in (None, ""):
            return value
    return default


def tags_from(desc: str, raw_tags) -> list:
    tags = [t for t in re.split(r"[\s,]+", str(raw_tags or "").strip()) if t and t.lower() != "nan"]
    if tags:
        return tags
    return [m.group(1).strip() for m in _TAG_RE.finditer(desc or "")]


def note_from_payload(payload: dict, source: str = "") -> NoteContent:
    """兼容中文键（下载器落库格式）与英文键。"""
    if not isinstance(payload, dict):
        raise SourceError("作品数据不是字典: %r" % type(payload))
    note_id = str(_pick(payload, "作品ID", "note_id", "noteId", "id")).strip()
    desc = str(_pick(payload, "作品描述", "desc", "description"))
    kind = str(_pick(payload, "作品类型", "type", "kind", default="未知")).strip()
    note = NoteContent(
        note_id=note_id or "unknown",
        kind=kind or "未知",
        title=str(_pick(payload, "作品标题", "title")),
        desc=desc,
        tags=tags_from(desc, _pick(payload, "作品标签", "tags")),
        author_id=str(_pick(payload, "作者ID", "author_id", "userId")),
        author_name=str(_pick(payload, "作者昵称", "author_name", "nickname")),
        url=str(_pick(payload, "作品链接", "url", "note_url")),
        publish_time=str(_pick(payload, "发布时间", "publish_time", "time")),
        source=source,
    )
    raw_urls = _pick(payload, "下载地址", "下载链接", "download_urls", "images", "media_urls")
    if isinstance(raw_urls, (list, tuple)):
        note.media_urls = [str(u).strip() for u in raw_urls if str(u).strip()]
    else:
        note.media_urls = split_urls(str(raw_urls))
    if not note.url and note.note_id:
        note.url = "https://www.xiaohongshu.com/explore/%s" % note.note_id
    note.raw = payload
    return note


# --------------------------------------------------------------------------
# 1) 真机：XHS-Downloader API
# --------------------------------------------------------------------------

class XhsDownloaderClient:
    """XHS-Downloader 的 api 模式客户端。

    接口只有两个：GET /（跳转 GitHub）、POST /xhs/detail（取作品数据+下载）。
    返回体形如：{"message": "...", "params": {...}, "data": {...作品字段 或 {"message": 跳过原因}}}
    """

    def __init__(self, base: str = "http://127.0.0.1:5556", timeout: int = 180,
                 cookie: str = "", token: str = "", retries: int = 2):
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.cookie = cookie or ""
        # 2.8 起 api 模式要求 Authorization: Bearer <鉴权令牌>（下载器启动日志里打印的那个）
        self.token = str(token or "").strip()
        # 下载器偶发 500（内部 JSONDecodeError）/ 偶发超时，重试一两次大多能成
        self.retries = max(0, int(retries))

    def start_hint(self) -> str:
        return ("下载器 API 没连上（%s）。请先确认下载器在跑：Linux 用 "
                "systemctl status xhs-downloader；Windows 双击 start_web.bat。"
                "地址可通过环境变量 XHS_DOWNLOADER_API 覆盖。" % self.base)

    def ping(self) -> bool:
        try:
            with urllib.request.urlopen(self.base + "/openapi.json", timeout=5) as resp:
                return resp.status == 200
        except Exception:
            return False

    def detail(self, url: str, download: bool = True, skip: bool = False) -> dict:
        # 2.8 把 skip 改名成 check_record（语义相同）；两个都发，新旧版本各认各的
        payload = {"url": url, "download": bool(download),
                   "skip": bool(skip), "check_record": bool(skip)}
        if self.cookie:
            payload["cookie"] = self.cookie
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token

        attempt = 0
        last = ""
        while True:
            attempt += 1
            try:
                request = urllib.request.Request(self.base + "/xhs/detail",
                                                 data=body, headers=headers)
                with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8", "replace")) or {}
            except urllib.error.HTTPError as exc:   # 必须放在 URLError 之前（它是子类）
                if exc.code == 403:
                    raise SourceError(
                        "下载器接口返回 403（鉴权失败）。XHS-Downloader 2.8 起 api 模式要求 "
                        "Authorization: Bearer <鉴权令牌>：令牌在下载器启动日志里"
                        "（journalctl -u xhs-downloader | grep -A2 鉴权令牌，两行拼起来），"
                        "写进 /etc/xhs-compliance.env 的 XHS_DOWNLOADER_TOKEN 后重跑本命令。"
                    ) from exc
                if exc.code < 500:
                    # 4xx 是确定性错误（URL/参数/鉴权），重试没意义
                    raise SourceError("下载器接口返回 HTTP %d %s（%s）"
                                      % (exc.code, exc.reason, self.base)) from exc
                last = ("下载器内部错误（HTTP %d）：多因小红书返回空响应/被风控，"
                        "该条作品本身多半已失效" % exc.code)
            except urllib.error.URLError as exc:
                last = "%s（%s）" % (self.start_hint(), exc)
            except json.JSONDecodeError as exc:
                last = "下载器返回的不是 JSON（%s），通常是内部异常后吐了空响应" % exc
            except Exception as exc:  # noqa: BLE001 - 网络层异常统一转成 SourceError
                raise SourceError("调用下载器接口失败: %r" % exc) from exc

            if attempt > self.retries:
                raise SourceError("%s。已尝试 %d 次仍失败（%s）"
                                  % (last, attempt, self.base))
            time.sleep(min(2 ** (attempt - 1), 5))   # 1s、2s、4s…

    def fetch_note(self, url: str, download: bool = True, skip: bool = False) -> NoteContent:
        result = self.detail(url, download=download, skip=skip)
        message = str(result.get("message") or "")
        data = result.get("data") or {}
        if not isinstance(data, dict) or not data:
            raise SourceError(
                "作品拉取失败：%s（url=%s）。常见原因：① 下载器未配置 Cookie（settings.json 的 "
                "cookie 为空，可在 config/app.yaml 的 downloader.cookie 或环境变量 XHS_COOKIE 里补）；"
                "② 链接里的 xsec_token 已过期，需重新复制分享链接；③ 笔记被删除或仅自己可见。"
                % (message or "返回为空", url))
        if "作品ID" not in data and "note_id" not in data:
            # 例如：{"message": "作品 xxx 存在下载记录，跳过处理"}
            inner = str(data.get("message") or "")
            if "跳过" in inner:
                raise SourceError("已存在下载记录被跳过（skip=true）：%s。"
                                  "需要重新校验请把 skip 设为 False。" % inner)
            raise SourceError("返回数据里没有作品字段：%s / %s" % (message, str(data)[:200]))
        note = note_from_payload(data, source="xhs-api")
        if not note.media_urls:
            note.media_urls = split_urls(str(data.get("下载地址") or ""))
        return note


# --------------------------------------------------------------------------
# 2) 本地落库数据
# --------------------------------------------------------------------------

class LocalDbSource:
    """读下载器的 ExploreData.db（<下载根目录>/ExploreData.db）。"""

    TABLE = "explore_data"

    def __init__(self, db_path):
        self.db_path = Path(db_path)

    def available(self) -> bool:
        return self.db_path.exists()

    def query(self, keyword: str = "", author_id: str = "", note_id: str = "", limit: int = 0) -> list:
        if not self.available():
            raise SourceError("没找到作品数据库：%s" % self.db_path)
        where, params = [], []
        if note_id:
            where.append('"作品ID" = ?')
            params.append(note_id)
        if author_id:
            where.append('"作者ID" = ?')
            params.append(author_id)
        if keyword:
            where.append('("作品描述" LIKE ? OR "作品标题" LIKE ? OR "作品ID" LIKE ?)')
            params.extend(["%%%s%%" % keyword] * 3)
        sql = "SELECT * FROM %s" % self.TABLE
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += ' ORDER BY "采集时间" DESC'
        if limit:
            sql += " LIMIT %d" % int(limit)
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            rows = [dict(row) for row in connection.execute(sql, params)]
        finally:
            connection.close()
        return [note_from_payload(row, source="local-db") for row in rows]


# --------------------------------------------------------------------------
# 3) 本地下载目录（兜底）
# --------------------------------------------------------------------------

class LocalDirSource:
    """按目录名解析：<下载根>/<作者ID>_<昵称>/<作品ID>_<标题>_<描述>/<文件…>。"""

    def __init__(self, root):
        self.root = Path(root)

    def list_notes(self, note_id: str = "", author_id: str = "") -> list:
        if not self.root.exists():
            raise SourceError("下载目录不存在：%s" % self.root)
        notes = []
        for author_dir in sorted(p for p in self.root.iterdir() if p.is_dir()):
            aid, aname = _split_prefix(author_dir.name)
            if author_id and aid != author_id:
                continue
            for note_dir in sorted(p for p in author_dir.iterdir() if p.is_dir()):
                nid, rest = _split_prefix(note_dir.name)
                if note_id and nid != note_id:
                    continue
                notes.append(NoteContent(note_id=nid, author_id=aid, author_name=aname,
                                         kind="未知", desc=rest.replace("_", " "),
                                         source="local-dir"))
        if not notes and (note_id or author_id):
            raise SourceError("本地下载目录里没有匹配的作品（%s）" % (note_id or author_id))
        return notes


def _split_prefix(name: str) -> tuple:
    """把 '<ID>_<其余>' 拆开；没有下划线就当整串是 ID。"""
    if "_" in name:
        head, tail = name.split("_", 1)
        return head, tail
    return name, ""


# --------------------------------------------------------------------------
# 4) 离线样例
# --------------------------------------------------------------------------

class FixtureSource:
    def __init__(self, fixtures_dir):
        self.dir = Path(fixtures_dir)

    def list_files(self) -> list:
        return sorted(self.dir.glob("*.json"))

    def load_file(self, path) -> list:
        path = Path(path)
        if not path.is_absolute():
            path = self.dir / path.name
        if not path.exists():
            raise SourceError("样例文件不存在：%s" % path)
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        items = data if isinstance(data, list) else [data]
        notes = []
        for item in items:
            payload = item.get("note", item) if isinstance(item, dict) else item
            note = note_from_payload(payload, source="fixture:%s" % path.name)
            note.raw["_fixture"] = {
                "file": path.name,
                "expect": item.get("expect", "") if isinstance(item, dict) else "",
                "note": item.get("memo", "") if isinstance(item, dict) else "",
            }
            for position, rel in enumerate(item.get("media") or [], start=1):
                media_path = Path(rel)
                if not media_path.is_absolute():
                    media_path = self.dir / media_path
                kind = "video" if media_path.suffix.lower() in media_mod.VIDEO_EXT else "image"
                note.media.append(MediaItem(kind=kind, path=str(media_path), index=position))
            notes.append(note)
        return notes


# --------------------------------------------------------------------------
# 统一入口
# --------------------------------------------------------------------------

class Loader:
    """按目标类型自动选择输入源。"""

    def __init__(self, cfg, download: bool = True, skip: bool = False):
        self.cfg = cfg
        self.download = download
        self.skip = skip
        self.root = cfg.download_root()
        self.client = XhsDownloaderClient(base=str(cfg.get("downloader.api_base")),
                                          timeout=int(cfg.get("downloader.timeout", 180)),
                                          cookie=cfg.cookie_explicit(),
                                          token=str(cfg.get("downloader.api_token") or ""),
                                          retries=int(cfg.get("downloader.retries", 2)))
        self.db = LocalDbSource(self.root / "ExploreData.db")
        self.local = LocalDirSource(self.root)
        self.fixtures = FixtureSource(cfg.root / "fixtures")
        self.errors = []            # 每个取数失败的目标，不让单条坏数据中断整批
        self.export_meta = {}       # {url: ExportItem}，来自蒲公英导出表
        self.echo = None            # 进度输出回调（批量取数时用）

    def _safe_load(self, target: str) -> tuple:
        """取一条，失败只返回错误文本（供并发调用）。"""
        try:
            return self._load_one(target), ""
        except SourceError as exc:
            return [], str(exc)

    def load(self, targets: list, limit: int = 0, workers: int = 1) -> list:
        self.errors = []
        targets = [str(target).strip() for target in targets]
        pairs = []
        if workers > 1 and len(targets) > 1:
            # 并发取数：每条要等下载器/平台 7~10 秒，串行是批量慢的主因之一
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pairs = list(pool.map(self._safe_load, targets))
        else:
            for index, target in enumerate(targets, start=1):
                if len(targets) > 1 and self.echo and target.startswith(("http://", "https://")):
                    self.echo("取数 [%d/%d] %s" % (index, len(targets), target.split("?")[0]))
                pairs.append(self._safe_load(target))

        notes = []
        for target, (items, error) in zip(targets, pairs):
            if error:
                self.errors.append({"target": target, "error": error})
                continue
            notes.extend(items)
            if limit > 0 and len(notes) >= limit:
                break
        if limit > 0:
            notes = notes[:limit]
        return notes

    def _load_one(self, target: str) -> list:
        if not target:
            return []
        if target.startswith(("http://", "https://")):
            note = self.client.fetch_note(target, download=self.download, skip=self.skip)
            meta = self.export_meta.get(target)
            if meta is not None:
                from .inbox import apply_export_meta      # 延迟导入，避免循环引用
                apply_export_meta(note, meta)
            return [note]
        if target.startswith("fixture:"):
            return self.fixtures.load_file(target.split(":", 1)[1])
        if target in ("local:all", "local:*"):
            # 巡检本地全部已下载作品（按采集时间倒序，配合 --limit 使用）
            return self.db.query()
        path = Path(target)
        if path.suffix.lower() == ".json" and path.exists():
            return self.fixtures.load_file(path)
        if self.db.available():
            rows = self.db.query(note_id=target) or self.db.query(author_id=target)
            if rows:
                return rows
        if NOTE_ID_RE.match(target):
            return self.local.list_notes(note_id=target) or self.local.list_notes(author_id=target)
        raise SourceError("无法识别的检测目标：%s" % target)


def attach_media(note: NoteContent, media_items: list) -> NoteContent:
    """把已定位到的本地文件挂到作品上（顺序：图片按序号，视频单独一类）。"""
    seen = {m.path for m in note.media if m.path}
    for item in media_items:
        if item.path in seen:
            continue
        note.media.append(MediaItem(kind=item.kind, path=item.path, url=item.url,
                                    index=item.index, frame_time=item.frame_time))
        if item.path:
            seen.add(item.path)
    return note
