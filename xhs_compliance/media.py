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


def _ffprobe_of(ffmpeg: str) -> str:
    """找 ffmpeg 同目录的 ffprobe（用于取视频时长），找不到返回空串。"""
    candidate = Path(ffmpeg).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
    if candidate.exists():
        return str(candidate)
    return shutil.which("ffprobe") or ""


def _video_duration(probe: str, video_path: Path) -> float:
    """返回视频总秒数；拿不到就返回 0（调用方走兜底逻辑）。"""
    if not probe:
        return 0.0
    try:
        out = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(video_path)],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        return float(out)
    except Exception:  # noqa: BLE001 - 拿不到时长不是错误，退回老办法
        return 0.0


def _frame_points(duration: float, count: int) -> list:
    """把时长均分成 count 段，取每段中点。

    不再固定抽 0/1/2/3 秒：短视频常把商品放在中后段，
    只抽开头容易把"片头包装/卡牌/花絮"当成商品，误判成"其他无关品类"。
    """
    if duration <= 0 or count <= 0:
        return []
    step = duration / float(count)
    return [round(step * (i + 0.5), 2) for i in range(count)]


def extract_frames(video_path, out_dir, cfg) -> tuple:
    """用 ffmpeg 抽帧，返回 (MediaItem 列表, 降级原因)。

    优先按视频总时长均匀取帧；取不到时长（无 ffprobe / 文件损坏）时
    退回"从头每秒一帧"。没装 ffmpeg 不算错误：返回空列表 + 原因。
    """
    ffmpeg = find_ffmpeg(cfg)
    if not ffmpeg:
        return [], "未找到 ffmpeg，视频只能靠标题/描述文本检测（可在 config/app.yaml 的 media.ffmpeg 指定路径）"
    video_path = Path(video_path)
    if not video_path.exists():
        return [], "视频文件不存在：%s" % video_path
    count = max(1, int(cfg.get("media.video_frames", 6)))
    # 注意括号：Path / str % ... 里 % 的优先级比 / 低，不加括号会先做路径除法再取模
    target_dir = Path(out_dir) / ("%s_frames" % video_path.stem[:60])
    target_dir.mkdir(parents=True, exist_ok=True)
    for stale in target_dir.glob("frame_*.jpg"):
        try:
            stale.unlink()
        except OSError:
            pass

    points = _frame_points(_video_duration(_ffprobe_of(ffmpeg), video_path), count)
    if points:
        items = []
        for index, seconds in enumerate(points, start=1):
            target = target_dir / ("frame_%02d.jpg" % index)
            command = [ffmpeg, "-y", "-loglevel", "error", "-ss", "%.2f" % seconds,
                       "-i", str(video_path), "-frames:v", "1", "-q:v", "3", str(target)]
            try:
                subprocess.run(command, timeout=120, check=False,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except Exception as exc:  # noqa: BLE001
                return [], "ffmpeg 抽帧失败：%r" % exc
            if target.exists() and target.stat().st_size > 0:
                items.append(MediaItem(kind="frame", path=str(target),
                                       index=index, frame_time=seconds))
        if items:
            return items, ""

    # 兜底：拿不到时长时按每秒一帧（老行为），保证功能不退化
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
