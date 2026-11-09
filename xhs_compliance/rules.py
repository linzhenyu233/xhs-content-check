"""关键词规则引擎。

设计目标：让运营只改 config/rules.yaml 就能调整口径，代码不用动。
- positive  白名单（本品类应出现的内容）
- forbidden 黑名单（本品类不能出现的内容）
- review    灰名单（命中只提醒人工复核）
- ignore    忽略词（修辞/误伤词，命中直接丢弃）
另外还有一份全局的"其他无关品类"词表，可由 strict_other_category 开关。
"""

from __future__ import annotations

import re

from dataclasses import dataclass, field
from pathlib import Path

from .models import Hit
from .textutil import find_all, normalize, snippet

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


@dataclass
class Term:
    """一个词条：普通关键词或正则。"""

    term: str = ""          # 已归一化的字面词
    regex: str = ""
    label: str = ""
    weight: float = 1.0
    _pattern: object = None

    @classmethod
    def make(cls, item) -> "Term":
        if isinstance(item, str):
            return cls(term=normalize(item), label=item.strip())
        if isinstance(item, dict):
            if item.get("regex"):
                pattern = str(item["regex"])
                return cls(regex=pattern, label=item.get("label") or pattern,
                           weight=float(item.get("weight", 1.0)),
                           _pattern=re.compile(pattern, re.IGNORECASE))
            text = str(item.get("term") or "").strip()
            return cls(term=normalize(text), label=item.get("label") or text,
                       weight=float(item.get("weight", 1.0)))
        return cls()

    def find(self, text: str) -> list:
        """返回 [(start, end, 实际命中文本)]，text 必须是已归一化的。"""
        if self.regex:
            if self._pattern is None:
                self._pattern = re.compile(self.regex, re.IGNORECASE)
            return [(m.start(), m.end(), m.group(0)) for m in self._pattern.finditer(text)]
        if not self.term:
            return []
        return [(pos, pos + len(self.term), self.term) for pos in find_all(text, self.term)]

    @property
    def display(self) -> str:
        return self.label or self.term or self.regex


@dataclass
class Category:
    key: str
    label: str = ""
    positive: list = field(default_factory=list)
    forbidden: list = field(default_factory=list)
    advice: str = ""


def _terms(items) -> list:
    return [Term.make(i) for i in (items or [])]


class RuleSet:
    """一份完整的规则集。"""

    def __init__(self, data: dict, source: str = ""):
        self.source = source
        data = data or {}
        self.version = data.get("version", 1)
        self.strict_other_category = bool(data.get("strict_other_category", True))
        self.other_terms = _terms(data.get("other_category_terms"))
        self.review_terms = _terms(data.get("review_terms"))
        self.ignore_terms = _terms(data.get("ignore_terms"))
        # 免检账号：做黄金业务的门店。这些账号发黄金/足金是本职，不判违规，
        # 也不要求必须出现"钻石"。按"名称包含"匹配（大小写不敏感）。
        self.exempt_accounts = [str(name).strip().lower()
                                for name in (data.get("exempt_accounts") or [])
                                if str(name).strip()]
        self._ignore_set = {t.term for t in self.ignore_terms if t.term}
        self.categories = {}
        for key, raw in (data.get("categories") or {}).items():
            raw = raw or {}
            self.categories[key] = Category(
                key=key,
                label=raw.get("label") or key,
                positive=_terms(raw.get("positive")),
                forbidden=_terms(raw.get("forbidden")),
                advice=raw.get("advice") or "",
            )

    # ---------- 加载 / 概览 ----------

    @classmethod
    def load(cls, path) -> "RuleSet":
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError("规则文件不存在: %s" % path)
        if yaml is None:
            raise RuntimeError("缺少 PyYAML，无法读取 %s（pip install pyyaml）" % path)
        with open(path, "r", encoding="utf-8") as handle:
            return cls(yaml.safe_load(handle) or {}, source=str(path))

    def is_exempt_account(self, author_name: str) -> bool:
        """作者是不是"可以做黄金"的门店账号（按名称包含匹配）。"""
        name = (author_name or "").strip().lower()
        if not name:
            return False
        return any(term in name for term in self.exempt_accounts)

    def category(self, key: str):
        return self.categories.get(key) or Category(key=key, label=key)

    def describe(self) -> list:
        """给 --list-rules 用的可读概览。"""
        lines = []
        for key, cat in self.categories.items():
            lines.append("%-14s %s" % (key, cat.label))
            lines.append("    白名单(%d): %s" % (len(cat.positive),
                                                "、".join(t.display for t in cat.positive[:10])))
            lines.append("    黑名单(%d): %s" % (len(cat.forbidden),
                                                "、".join(t.display for t in cat.forbidden[:10])))
        lines.append("灰名单(%d): %s" % (len(self.review_terms),
                                       "、".join(t.display for t in self.review_terms)))
        lines.append("忽略词(%d): %s" % (len(self.ignore_terms),
                                       "、".join(t.display for t in self.ignore_terms)))
        lines.append("其他无关品类(%d，strict=%s)" % (len(self.other_terms), self.strict_other_category))
        if self.exempt_accounts:
            lines.append("免检账号(%d): %s（这些账号发黄金不判违规，也不要求出现钻石）"
                         % (len(self.exempt_accounts), "、".join(self.exempt_accounts)))
        return lines

    # ---------- 匹配 ----------

    def mask_ignored(self, text: str) -> str:
        """把忽略词涂成等长占位符（修辞词不参与匹配，且不破坏偏移量）。

        例如忽略词含"黄金比例"时，"黄金比例切割"里的"黄金"不会再被黑名单命中。
        """
        for term in self.ignore_terms:
            if term.term and term.term in text:
                text = text.replace(term.term, "\u25a0" * len(term.term))
        return text

    def scan(self, text: str, terms: list, group: str, field_name: str,
             base_weight: float = 1.0) -> list:
        """在一段文本里扫描一组词条，返回 Hit 列表（忽略词已剔除）。"""
        if not text:
            return []
        normalized = self.mask_ignored(normalize(text))
        if not normalized:
            return []
        hits = []
        for term in terms:
            for start, end, matched in term.find(normalized):
                if matched.strip() in self._ignore_set:
                    continue
                hits.append(Hit(term=term.display, group=group, field_name=field_name,
                                weight=round(term.weight * base_weight, 3),
                                snippet=snippet(normalized, start, end)))
        return hits

    def scan_many(self, fields: list, group: str, weights: dict,
                  category=None, default_weight: float = 1.0) -> list:
        """fields = [(字段名, 文本)]，按字段权重逐字段扫描。"""
        terms = self.terms_for(group, category)
        out = []
        for name, text in fields:
            out.extend(self.scan(text, terms, group, name,
                                 weights.get(name, default_weight)))
        return out

    def terms_for(self, group: str, category=None) -> list:
        if group == "positive":
            return list(category.positive) if category else []
        if group == "forbidden":
            terms = list(category.forbidden) if category else []
            if self.strict_other_category:
                terms = terms + self.other_terms
            return terms
        if group == "review":
            return list(self.review_terms)
        return []

    # ---------- 品类推断 ----------

    def infer(self, text: str) -> tuple:
        """按白名单命中权重给各品类打分，返回 (最佳品类 key, 各品类得分)。"""
        normalized = normalize(text)
        scores = {}
        for key, cat in self.categories.items():
            score = 0.0
            for term in cat.positive:
                matched = term.find(normalized)
                if matched:
                    score += term.weight
            scores[key] = round(score, 3)
        best, top = "", 0.0
        for key, score in scores.items():
            if score > top:
                best, top = key, score
        return best, scores
