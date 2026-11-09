"""媒体定位与提取：本地文件定位、缺失时兜底下载、视频抽帧。

下载器的落盘结构（folder_mode + author_archive 打开时）：

    <下载根目录>/
        ExploreData.db
        <作者ID>_<作者昵称>/
            <作品ID>_<标题>_<描述>/
                <作品ID>_<标题>_<描述>_1.jpeg
                <作品ID>_<标题>_<描述>_2.jpeg
                <作品ID>_<标题>_<描述>.mp4
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import urllib.request

from pathlib import Path

from .models import MediaItem

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv"}
_TAIL_INDEX = re.compile(r"_(\d+)$")


def _index_of(name: str) -> int:
    match = _TAIL_INDEX.search(Path(name).stem)
    return int(match.group(1)) if match else 0


def locate_local(note_id: str, root, max_items: int = 32) -> list:
    """在下载根目录里找 <作品ID>_* 的媒体文件。"""
    root = Path(root)
    if not root.exists() or not note_id:
        return []
    files = [p for p in root.glob("**/%s_*" % note_id) if p.is_file()]
    images = sorted((p for p in files if p.suffix.lower() in IMAGE_EXT), key=lambda p: (_index_of(p.name), p.name))
    videos = sorted((p for p in files if p.suffix.lower() in VIDEO_EXT), key=lambda p: p.name)
    items = []
    for position, path in enumerate(images[:max_items], start=1):
        items.append(MediaItem(kind="image", path=str(path), index=position))
    for position, path in enumerate(videos, start=1):
        items.append(MediaItem(kind="video", path=str(path), index=position))
    return items


def download_urls(note, cfg) -> list:
    """本地没有文件时，用作品数据里的下载地址自己抓一份（兜底方案）。"""
    if not note.media_urls:
        return []
    base = cfg.ensure_dir("media.media_dir", "reports/media") / str(note.note_id)
    base.mkdir(parents=True, exist_ok=True)
    max_images = int(cfg.get("media.max_images", 9))
    items, image_index = [], 0
    for url in note.media_urls:
        is_video = url.lower().split("?")[0].endswith(".mp4")
        if not is_video and image_index >= max_images:
            continue
        index = 0 if is_video else image_index + 1
        suffix = ".mp4" if is_video else ".jpeg"
        target = base / ("%s_%s%s" % (note.note_id, index or "v", suffix))
        if not target.exists():
            try:
                request = urllib.request.Request(url, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                    "Referer": "https://www.xiaohongshu.com/",
                })
                with urllib.request.urlopen(request, timeout=60) as resp:
                    target.write_bytes(resp.read())
            except Exception:
                continue
        items.append(MediaItem(kind="video" if is_video else "image",
                               path=str(target), url=url, index=index))
        if not is_video:
            image_index += 1
    return items


def collect_for_note(note, cfg, allow_download: bool = True) -> list:
    """定位一个作品的本地媒体；找不到且配置允许时兜底下载。

    allow_download=False 对应命令行 --no-download：只认本地已有文件，
    不再为了分析去抓视频/图片。
    """
    items = locate_local(note.note_id, cfg.download_root(),
                         max_items=int(cfg.get("media.max_images", 9)) + 4)
    if items:
        for item in items:
            if item.kind == "image":
                # URL 顺序与图片序号对应，可回填原始地址
                idx = item.index - 1
                if 0 <= idx < len(note.media_urls):
                    item.url = note.media_urls[idx]
        return items
    if allow_download and cfg.get("media.download_missing", True):
        return download_urls(note, cfg)
    return []


# --------------------------------------------------------------------------
# 视频抽帧
# --------------------------------------------------------------------------

def find_ffmpeg(cfg) -> str:
    """定位 ffmpeg：配置写死的路径优先；路径失效或写 auto 时回落到 PATH 查找。"""
    raw = str(cfg.get("media.ffmpeg", "auto") or "auto").strip()
    if raw in ("off",):                     # 明确关闭
        return ""
    if raw and raw != "auto" and Path(raw).exists():
        return raw
    found = shutil.which("ffmpeg")
    if found:
        return found
    # 兜底：winget 安装的 ffmpeg 不一定进 PATH，扫一下它的包目录
    winget = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if winget.exists():
        for candidate in winget.glob("Gyan.FFmpeg*/**/bin/ffmpeg.exe"):
            if candidate.exists():
                return str(candidate)
    return ""


def extract_frames(video_path, out_dir, cfg) -> tuple:
    """用 ffmpeg 抽帧，返回 (MediaItem 列表, 降级原因)。

    没装 ffmpeg 不算错误：返回空列表 + 原因，由上层记进 degraded 说明。
    """
    ffmpeg = find_ffmpeg(cfg)
    if not ffmpeg:
        return [], "未找到 ffmpeg，视频只能靠标题/描述文本检测（可在 config/app.yaml 的 media.ffmpeg 指定路径）"
    video_path = Path(video_path)
    if not video_path.exists():
        return [], "视频文件不存在：%s" % video_path
    count = int(cfg.get("media.video_frames", 6))
    # 注意括号：Path / str % ... 里 % 的优先级比 / 低，不加括号会先做路径除法再取模
    target_dir = Path(out_dir) / ("%s_frames" % video_path.stem[:60])
    target_dir.mkdir(parents=True, exist_ok=True)
    pattern = str(target_dir / "frame_%02d.jpg")
    command = [ffmpeg, "-y", "-loglevel", "error", "-i", str(video_path),
               "-vf", "fps=1", "-frames:v", str(count), pattern]
    try:
        subprocess.run(command, timeout=180, check=False,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except Exception as exc:  # noqa: BLE001
        return [], "ffmpeg 抽帧失败：%r" % exc
    frames = sorted(target_dir.glob("frame_*.jpg"))
    items = [MediaItem(kind="frame", path=str(p), index=i + 1, frame_time=float(i))
             for i, p in enumerate(frames)]
    if not items:
        return [], "ffmpeg 没有产出任何帧"
    return items, ""
