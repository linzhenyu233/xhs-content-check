"""配置加载。

优先级：环境变量 > config/app.yaml > 代码内默认值。
顺手会自动去读 XHS-Downloader 自己的 settings.json，
这样"下载目录 / Cookie"不用在两处各配一遍。
"""

from __future__ import annotations

import json
import os

from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - 缺 PyYAML 时只支持默认值 + 环境变量
    yaml = None

# 项目根目录：.../自动化检测预警/
ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "rules": {
        "file": "config/rules.yaml",
    },
    "run": {
        # 并发线程数：同时处理几条笔记（1=串行）。AI 调用是网络 IO，开 3~4 明显快
        "workers": 3,
    },
    "inbox": {
        "dir": "inbox",                      # 蒲公英导出的文件丢这里
        "state": "state/inbox_seen.json",    # 已检测过的笔记记账（增量用）
        # 只检测最近 N 天内【发布】的笔记；0=不限（此时"新增"=账本里没检测过的）
        "since_days": 0,
    },
    "downloader": {
        "api_base": "http://127.0.0.1:5556",
        "settings_file": "XHS-Downloader(1)/XHS-Downloader/_internal/Volume/settings.json",
        "download_root": "",        # 留空 = 自动取 settings.json 的 work_path/folder_name
        "cookie": "",               # 留空 = 自动取 settings.json 的 cookie
        # XHS-Downloader 2.8 起 api 模式要求 Bearer 令牌（下载器启动日志里打印的那个）
        # 留空 = 不带 Authorization 头（只适用于 2.8 之前的版本）
        "api_token": "",
        # 下载器偶发 500（内部 JSONDecodeError）或超时，重试次数；0 = 不重试
        "retries": 2,
        "timeout": 180,
        "start_bat": "XHS-Downloader(1)/XHS-Downloader/start_web.bat",
    },
    "media": {
        "download_missing": True,   # 本地没有文件时，用作品里的下载地址自己抓
        "media_dir": "reports/media",
        "max_images": 9,
        "video_frames": 6,
        "ffmpeg": "auto",           # auto | off | ffmpeg 可执行文件路径
    },
    "vision": {
        "backend": "heuristic",     # heuristic | llm | off
        "gold_ratio_threshold": 0.20,
        "heuristic_strength": "warn",   # 色彩启发式命中时判 warn 还是 alert
        "frame_vote": True,             # 视频多帧取多数票，单帧异常不决定整条结论
    },
    "ai": {
        "enabled": False,           # 总开关：配好 Key 后设 true
        "model": "qwen-vl-max",     # 看图用：必须是多模态（名字里带 vl）
        "text_model": "",           # 只看文案用：留空=同 model；填 flash 级更便宜
        "temperature": 0,           # 分类任务建议 0，结论更稳定
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key": "",              # 留空则读 ai.api_key_env 指定的环境变量
        "api_key_env": "DASHSCOPE_API_KEY",
        # hybrid=确定的直接采纳、模糊的交给 AI（默认）；
        # assist=同送审范围但 AI 只能纠偏；decide=连硬证据也送审
        "mode": "hybrid",
        "min_confidence": 0.75,
        # 单次运行最多调用几次。一条视频 ≈ 4 次看图，22 条要 80+，
        # 设太小会导致"后半批没看画面"而误判，默认给足 300。
        "max_calls": 300,
        "timeout": 60,
        "cache": "state/ai_cache.json",
        "vision_max_images": 4,
        "video_max_images": 4,      # 视频抽帧后送几张给模型（比图片多给几张）
        "image_max_side": 672,      # 送模型前缩到多小（越小越快越省 token）
    },
    "detect": {
        "expect": "diamond",        # 公司主营品类：diamond；auto=不预设，按内容自洽检查
        "positive_min_hits": 1,     # 白名单（钻石相关内容）至少命中几个词
        # 画面能定论时（AI 视觉明确看到钻石/黄金），直接按画面定档，不再看文案
        "visual_priority": True,
        # 画面看不出结论时，用画面满足白名单（视频文案含糊的兜底）
        "media_counts_as_positive": True,
        # decide 模式下 AI 判 PASS、但文案里有"足金/黄金"硬词时，至少留 WARN 人工确认
        "hard_evidence_floor": "warn",
        "off_brand_alert": True,    # auto 模式下推断品类与主营品类不符时也预警
        "text_weights": {"title": 2.0, "desc": 1.0, "tags": 1.5, "media_name": 0.3},
    },
    "notify": {
        "console": True,
        "log_dir": "reports",
        "alarm_dir": "alarms",
        "dedup_state": "state/seen.json",
        "dedup": True,              # 同一作品同一结论不重复推送
        "wecom_webhook": "",
        "dingtalk_webhook": "",
        # 钉钉安全设置勾了「加签」才填（SEC 开头）；留空 = 按裸地址发
        "dingtalk_secret": "",
        # daily = 每天推一份表格汇总（默认）；realtime = 旧的逐条推送
        "mode": "daily",
        "daily": {
            "enabled": True,
            "empty_push": True,        # 当天 0 条也推一条"今日无检查记录"
            "rows_per_message": 30,    # 分片：每段最多 30 行（钉钉单条长度限制）
            "list_pass": False,        # false = 群里只列违规/警告，通过项看 Excel
        },
        # 本机只读文件服务：让群消息里能带「下载 Excel」链接（需要 start_file_server.bat 在跑）
        "file_server": {
            "enabled": False,
            "port": 8099,
            "host": "",            # 留空 = 自动取本机内网 IP
        },
        "timeout": 10,
    },
}

# 环境变量 -> 配置路径
ENV_MAP = {
    "XHS_DOWNLOADER_API": "downloader.api_base",
    # 下载器自己的 settings.json 路径：Linux 上不再是 XHS-Downloader(1)/...
    "XHS_DOWNLOADER_SETTINGS": "downloader.settings_file",
    # 2.8 起 api 模式的 Bearer 令牌
    "XHS_DOWNLOADER_TOKEN": "downloader.api_token",
    "XHS_DOWNLOADER_RETRIES": "downloader.retries",
    "XHS_DOWNLOAD_ROOT": "downloader.download_root",
    "XHS_COOKIE": "downloader.cookie",
    "COMPLIANCE_EXPECT": "detect.expect",
    "COMPLIANCE_VISION_BACKEND": "vision.backend",
    "COMPLIANCE_WECOM_WEBHOOK": "notify.wecom_webhook",
    "COMPLIANCE_DINGTALK_WEBHOOK": "notify.dingtalk_webhook",
    "COMPLIANCE_DINGTALK_SECRET": "notify.dingtalk_secret",
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        elif value is not None:
            out[key] = value
    return out


class Config:
    """点号取值的配置对象：cfg.get("vision.llm.model")。"""

    def __init__(self, data: dict, root: Path = ROOT, source: str = ""):
        self.data = data
        self.root = Path(root)
        self.source = source

    def get(self, dotted: str, default=None):
        node = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return default if node is None else node

    def set(self, dotted: str, value) -> None:
        parts = dotted.split(".")
        node = self.data
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value

    def resolve(self, dotted: str, default: str = "") -> Path:
        """把配置里的相对路径解析到项目根目录下。"""
        raw = str(self.get(dotted, default) or default)
        path = Path(raw)
        return path if path.is_absolute() else (self.root / path)

    def ensure_dir(self, dotted: str, default: str = "") -> Path:
        path = self.resolve(dotted, default)
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ---------- 下载器相关信息 ----------

    def downloader_settings(self) -> dict:
        """读 XHS-Downloader 的 settings.json（读不到就返回空）。"""
        path = self.resolve("downloader.settings_file")
        try:
            # 下载器写出来的 settings.json 带 UTF-8 BOM，必须用 utf-8-sig
            with open(path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def download_root(self) -> Path:
        explicit = str(self.get("downloader.download_root") or "").strip()
        if explicit:
            return Path(explicit)
        settings = self.downloader_settings()
        work_path = str(settings.get("work_path") or "").strip()
        folder = str(settings.get("folder_name") or "").strip()
        if work_path:
            return Path(work_path) / folder if folder else Path(work_path)
        return self.root / "downloads"

    def cookie(self) -> str:
        cookie = str(self.get("downloader.cookie") or "").strip()
        if cookie:
            return cookie
        return str(self.downloader_settings().get("cookie") or "").strip()

    def cookie_explicit(self) -> str:
        """只取显式配置（app.yaml 的 downloader.cookie 或环境变量 XHS_COOKIE）。

        不回退 settings.json：下载器自己就读那份配置，若再把同一串 Cookie 通过
        请求体传一遍，下载器会用它覆盖自身会话，实测直接返回
        "获取小红书作品数据失败"（fields=0）。
        """
        return str(self.get("downloader.cookie") or "").strip()


LOCAL_FILE = "config/local.json"


def _set_dotted(target: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    node = target
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def load_config(path: str = None) -> Config:
    """加载配置：默认 config/app.yaml，再叠加 config/local.json（菜单里改的设置）。"""
    config_path = Path(path) if path else (ROOT / "config" / "app.yaml")
    data = {}
    if config_path.exists():
        if yaml is None:
            print("[config] 未安装 PyYAML，忽略 %s（将使用默认值）" % config_path)
        else:
            with open(config_path, "r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle) or {}
    merged = _deep_merge(DEFAULTS, data)

    local_path = ROOT / LOCAL_FILE
    if local_path.exists():
        try:
            with open(local_path, "r", encoding="utf-8-sig") as handle:
                merged = _deep_merge(merged, json.load(handle) or {})
        except Exception:
            pass            # local.json 写坏了不该让程序起不来

    for env_key, dotted in ENV_MAP.items():
        if os.environ.get(env_key):
            _set_dotted(merged, dotted, os.environ[env_key])
    return Config(merged, ROOT, source=str(config_path))


def save_local(updates: dict) -> Path:
    """把菜单里改的设置写进 config/local.json（覆盖 app.yaml，且不破坏其中的注释）。"""
    path = ROOT / LOCAL_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle) or {}
        except Exception:
            data = {}
    for dotted, value in updates.items():
        _set_dotted(data, dotted, value)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    return path
