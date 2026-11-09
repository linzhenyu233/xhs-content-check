"""数据模型：作品内容、命中证据、媒体判定、检测结论。

所有模型都提供 to_dict()，便于直接落 JSONL / 推送到预警渠道。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

# 三档结论：PASS=通过，WARN=需人工复核，ALERT=违规预警
PASS, WARN, ALERT = "PASS", "WARN", "ALERT"
_LEVEL = {PASS: 0, WARN: 1, ALERT: 2}


def worst(*verdicts: str) -> str:
    """取最严重的一档（用于文本结论与图像结论的融合）。"""
    top = PASS
    for item in verdicts:
        if _LEVEL.get(item, 0) > _LEVEL[top]:
            top = item
    return top


def level(verdict: str) -> int:
    """结论的严重程度：PASS=0 / WARN=1 / ALERT=2。"""
    return _LEVEL.get(verdict, 0)


def step_down(verdict: str) -> str:
    """降一档：ALERT->WARN->PASS。"""
    return {ALERT: WARN, WARN: PASS, PASS: PASS}.get(verdict, PASS)


@dataclass
class MediaItem:
    """一个媒体文件（图片 / 视频，或视频抽帧后的某一帧）。"""

    kind: str = "image"          # image | video | frame
    path: str = ""               # 本地绝对路径，可能为空（只拿到 URL 时）
    url: str = ""                # 平台原始地址
    index: int = 0               # 在该作品内的序号（从 1 开始）
    frame_time: float = 0.0      # kind=frame 时的时间点（秒）

    @property
    def name(self) -> str:
        if self.path:
            return os.path.basename(self.path)
        return f"{self.kind}#{self.index}"

    def to_dict(self) -> dict:
        return {"kind": self.kind, "path": self.path, "url": self.url,
                "index": self.index, "frame_time": self.frame_time, "name": self.name}


@dataclass
class NoteContent:
    """一个作品（笔记）的完整内容。"""

    note_id: str
    kind: str = "未知"                    # 图文 / 视频
    title: str = ""
    desc: str = ""
    tags: list = field(default_factory=list)
    author_id: str = ""
    author_name: str = ""
    url: str = ""
    publish_time: str = ""
    source: str = ""                      # 该条数据来自哪个输入源
    media: list = field(default_factory=list)        # list[MediaItem]
    media_urls: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)          # 原始字典（调试用，不落库）

    def text_fields(self) -> list:
        """[(字段名, 文本)]，只保留非空字段，供规则引擎按权重扫描。"""
        fields = [("title", self.title), ("desc", self.desc)]
        if self.tags:
            fields.append(("tags", " ".join(str(t) for t in self.tags)))
        return [(k, v.strip()) for k, v in fields if v and v.strip()]

    def all_text(self) -> str:
        return "\n".join(text for _, text in self.text_fields())

    def media_names(self) -> list:
        return [m.name for m in self.media if m.path]

    def to_dict(self) -> dict:
        return {
            "note_id": self.note_id, "kind": self.kind, "title": self.title,
            "desc": self.desc, "tags": list(self.tags), "author_id": self.author_id,
            "author_name": self.author_name, "url": self.url,
            "publish_time": self.publish_time, "source": self.source,
            "media": [m.to_dict() for m in self.media],
            "media_urls": list(self.media_urls),
        }


@dataclass
class Hit:
    """一条关键词命中证据。"""

    term: str                       # 命中的词（正则规则取 label）
    group: str                      # positive | forbidden | review | other_category
    field_name: str                 # title | desc | tags | media_name | frame
    weight: float = 1.0
    snippet: str = ""               # 命中处上下文，给人看的

    def to_dict(self) -> dict:
        return {"term": self.term, "group": self.group, "field": self.field_name,
                "weight": self.weight, "snippet": self.snippet}


@dataclass
class MediaVerdict:
    """对单个媒体（或视频某一帧）的判定。"""

    name: str
    kind: str = "image"
    verdict: str = PASS
    backend: str = "heuristic"             # heuristic | llm | off
    labels: list = field(default_factory=list)     # 人类可读标签
    signals: dict = field(default_factory=dict)    # 数值信号（占比、置信度…）
    reason: str = ""
    error: str = ""
    budget_exhausted: bool = False                 # 这张图没看是因为本次额度用尽

    def to_dict(self) -> dict:
        return {"name": self.name, "kind": self.kind, "verdict": self.verdict,
                "backend": self.backend, "labels": list(self.labels),
                "signals": dict(self.signals), "reason": self.reason, "error": self.error,
                "budget_exhausted": self.budget_exhausted}


@dataclass
class CheckResult:
    """一条作品的最终检测结论。"""

    note: NoteContent
    expect: str = ""                       # 期望品类（配置/命令行指定，auto=自动推断）
    category: str = ""                     # 实际用于判定的品类 key
    category_label: str = ""
    inferred: str = ""                     # 文本自动推断出的品类 key
    inferred_scores: dict = field(default_factory=dict)
    verdict: str = PASS
    reasons: list = field(default_factory=list)
    advice: str = ""                                 # 处置建议（来自规则文件）
    copy_hint: str = ""                              # 文案建议（画面没问题但文案需要改）
    ai: dict = field(default_factory=dict)           # AI 复核结论（模型/置信度/理由）
    hits: list = field(default_factory=list)         # list[Hit]
    media: list = field(default_factory=list)        # list[MediaVerdict]
    stats: dict = field(default_factory=dict)
    degraded: list = field(default_factory=list)     # 降级说明（如视频抽帧不可用）
    scanned_at: str = ""

    def to_dict(self) -> dict:
        return {
            "note_id": self.note.note_id, "verdict": self.verdict,
            "expect": self.expect, "category": self.category,
            "category_label": self.category_label, "inferred": self.inferred,
            "reasons": list(self.reasons), "advice": self.advice,
            "copy_hint": self.copy_hint,
            "ai": dict(self.ai),
            "hits": [h.to_dict() for h in self.hits],
            "media": [m.to_dict() for m in self.media], "stats": dict(self.stats),
            "degraded": list(self.degraded), "scanned_at": self.scanned_at,
            "note": self.note.to_dict(),
        }
