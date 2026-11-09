"""界面文案映射：内部用英文枚举/配置值，显示给人看的一律翻成中文。

日志（scan-*.jsonl / alarm-*.jsonl）仍写原值，方便程序读和统计；
控制台、markdown 告警、菜单这些"给人看"的地方走这里。
"""

from .models import ALERT, PASS, WARN

VERDICT_CN = {PASS: "通过", WARN: "警告", ALERT: "违规"}
MODE_CN = {"hybrid": "混合模式", "assist": "纠偏模式", "decide": "主判模式"}
BACKEND_CN = {"llm": "AI 看图", "heuristic": "本地识别", "off": "关闭"}
CATEGORY_CN = {"diamond": "钻石 / 培育钻石", "gold": "黄金 / 足金",
               "colored_gem": "彩宝 / 玉石", "auto": "自动判断"}


def verdict(value) -> str:
    """PASS/WARN/ALERT -> 通过/警告/违规。"""
    return VERDICT_CN.get(str(value).upper(), str(value))


def mode(value) -> str:
    """hybrid/assist/decide -> 混合模式/纠偏模式/主判模式。"""
    return MODE_CN.get(str(value).lower(), str(value))


def mode_desc(value) -> str:
    """一句话解释当前模式在干什么。"""
    return {
        "hybrid": "混合模式：确定的直接采纳，模糊的交给 AI",
        "assist": "纠偏模式：关键词判案，AI 只能纠偏",
        "decide": "主判模式：连硬证据也送 AI，可双向推翻",
    }.get(str(value).lower(), str(value))


def backend(value) -> str:
    """llm/heuristic/off -> AI 看图/本地识别/关闭。"""
    return BACKEND_CN.get(str(value).lower(), str(value))


def category(value) -> str:
    """diamond/gold/colored_gem/auto -> 中文品类名。"""
    return CATEGORY_CN.get(str(value).lower(), str(value))


HIT_GROUP_CN = {"positive": "白名单", "forbidden": "黑名单",
                "review": "灰名单", "other_category": "其他品类"}
FIELD_CN = {"title": "标题", "desc": "正文", "tags": "话题",
            "media_name": "文件名", "nickname": "昵称"}


def hit_group(value) -> str:
    """positive/forbidden/review -> 白名单/黑名单/灰名单。"""
    return HIT_GROUP_CN.get(str(value).lower(), str(value))


def field(value) -> str:
    """title/desc/tags/media_name -> 标题/正文/话题/文件名。"""
    return FIELD_CN.get(str(value).lower(), str(value))


def source(value) -> str:
    """取数来源：fixture:xxx / local-db / xhs-api -> 中文说明。"""
    text = str(value or "-")
    if text.startswith("fixture:"):
        return "离线样例 %s" % text.split(":", 1)[1]
    return {"local-db": "本地已下载", "xhs-api": "下载器接口",
            "local-dir": "本地目录"}.get(text, text)
