"""文本归一化与证据片段截取。

小红书文案里混着 emoji、话题标记（``#标签[话题]#``）、全角字符，
直接做关键词匹配很容易漏。这里统一成"可匹配文本"。
"""

from __future__ import annotations

import re
import sys
import unicodedata

_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
_TOPIC_MARK = re.compile(r"\[话题\]#?")
_SPACES = re.compile(r"[\s\u3000]+")


def normalize(text: str) -> str:
    """归一化：NFKC 全角转半角 -> 去零宽字符 -> 去话题标记 -> 压空格 -> 小写。

    小写化只为英文/型号词（如 GIA、18K），中文不受影响；
    匹配正则时统一加 re.IGNORECASE。
    """
    if not text:
        return ""
    out = unicodedata.normalize("NFKC", str(text))
    out = _ZERO_WIDTH.sub("", out)
    out = _TOPIC_MARK.sub(" ", out)
    out = out.replace("#", " ")
    out = _SPACES.sub(" ", out)
    return out.strip().lower()


def find_all(text: str, needle: str) -> list:
    """返回 needle 在 text 中所有出现的起始位置。"""
    if not text or not needle:
        return []
    index, found = 0, []
    while True:
        pos = text.find(needle, index)
        if pos < 0:
            return found
        found.append(pos)
        index = pos + len(needle)


def snippet(text: str, start: int, end: int, pad: int = 14) -> str:
    """截取命中词前后的上下文，用于人工复核。"""
    if not text:
        return ""
    left = max(0, start - pad)
    right = min(len(text), end + pad)
    piece = text[left:right].replace("\n", " ").strip()
    return ("…" if left > 0 else "") + piece + ("…" if right < len(text) else "")


def sanitize_for_log(text: str, limit: int = 200) -> str:
    """把控制字符去掉，避免污染日志/JSON。"""
    if not text:
        return ""
    cleaned = "".join(ch for ch in str(text) if ch == "\n" or ch >= " ")
    cleaned = _SPACES.sub(" ", cleaned).strip()
    return cleaned[:limit] + ("…" if len(cleaned) > limit else "")


def split_urls(text: str) -> list:
    """把"空格分隔的下载地址"拆成列表（兼容换行/多空格）。"""
    if not text:
        return []
    return [u for u in re.split(r"[\s,]+", str(text).strip()) if u and u.lower() != "nan"]


def setup_console_encoding() -> None:
    """控制台编码兜底（cli 与菜单共用）。

    - 交互式控制台（中文 Windows 多为 GBK）：保持控制台编码，只把无法编码的字符
      （小红书文案里的 emoji）替换掉，避免 UnicodeEncodeError 直接中断；
    - 输出被重定向（管道/文件/CI）：统一按 UTF-8 写，下游照 UTF-8 读不会乱码。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            if bool(getattr(stream, "isatty", lambda: False)()):
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
