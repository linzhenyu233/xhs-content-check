"""AI 复核客户端（OpenAI 兼容接口）。

关键词规则能保证"不漏硬证据"，但有两个天生短板：
1. 文案没提品类词（视频常见："看看我今天的收获"）→ 白名单未达标，误报；
2. 规避写法 / 谐音 / 图上的字（"足金999"印在海报上）→ 关键词抓不到。

所以这里接一层大模型做**复核**，只在"有争议"的时候调用，用来：
- 判画面：钻石 / 黄金 / 其他无关品类（顺带读图上的文字，等于免费 OCR）；
- 判语义：这段文案到底在卖什么，"提到金"和"卖黄金"要分清；
- 给出人话理由和处置建议。

三家都能用（都是 OpenAI 兼容协议，改 base_url + model 即可）：
- 通义千问：https://dashscope.aliyuncs.com/compatible-mode/v1 + qwen-vl-max
- 豆包/方舟：https://ark.cn-beijing.volces.com/api/v3 + 你开通的 endpoint id
- 本地 Ollama：http://127.0.0.1:11434/v1 + qwen2.5vl 等

设计要点：
- **省钱**：只复核"待定"结论（白名单未达标 / 灰名单 / 视觉疑似），明确命中黑名单的不问；
- **有上限**：单次运行最多 ai.max_calls 次，超了就跳过；
- **有缓存**：同样的问题第二次直接读 state/ai_cache.json，不重复计费；
- **能降级**：没配 Key、超时、返回不合法，全部退回关键词结论，流程不中断。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import threading
import time

from dataclasses import dataclass, field
from pathlib import Path

_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


@dataclass
class AIResult:
    """一次模型调用的结果。ok=False 时结构体里只会填 error。"""

    ok: bool = False
    data: dict = field(default_factory=dict)
    model: str = ""
    error: str = ""
    cached: bool = False
    budget_exhausted: bool = False      # 是"本次额度用尽"，不是模型故障
    prompt_tokens: int = 0
    completion_tokens: int = 0


def load_usage(path) -> dict:
    """读累计用量台账（不存在就返回空结构）。"""
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def usage_report(cfg) -> list:
    """生成"AI 用量 / 剩余额度"的报告行（中文，给人看）。"""
    client = AIClient(cfg)
    used = load_usage(client.usage_path)
    days = used.get("days") or {}
    quota = client.quota_tokens or 1000000
    total_prompt = sum(int(d.get("prompt") or 0) for d in days.values())
    total_completion = sum(int(d.get("completion") or 0) for d in days.values())
    total_calls = sum(int(d.get("calls") or 0) for d in days.values())
    total = total_prompt + total_completion
    lines = ["AI 用量（按免费额度 %s tokens 估算）" % format(quota, ","),
             "-" * 62,
             "%-12s %8s %12s %12s" % ("日期", "调用", "输入token", "输出token")]
    for day in sorted(days)[-7:]:
        item = days[day]
        lines.append("%-12s %8d %12s %12s"
                     % (day, int(item.get("calls") or 0),
                        format(int(item.get("prompt") or 0), ","),
                        format(int(item.get("completion") or 0), ",")))
    lines.append("-" * 62)
    lines.append("累计：%d 次调用 ｜ %s tokens（输入 %s + 输出 %s）"
                 % (total_calls, format(total, ","), format(total_prompt, ","),
                    format(total_completion, ",")))
    if quota > 0:
        left = max(0, quota - total)
        lines.append("剩余：约 %s tokens（已用 %.1f%%）"
                     % (format(left, ","), min(100.0, total * 100.0 / quota)))
    if not days:
        lines.append("（还没有记录；跑一次带 AI 的检测后这里就会有数字）")
    lines.append("")
    lines.append("注意：ai.max_calls（单次运行调用次数上限）和免费 token 额度是两回事。")
    lines.append("      max_calls 只是一次运行最多问几次模型，跟 100 万 tokens 无关。")
    return lines


class AIClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self.model = str(cfg.get("ai.model", "") or "")            # 看图用（多模态）
        # 只做文本复核的模型：默认跟 model 一样；填个便宜的纯文本模型能省不少钱
        self.text_model = str(cfg.get("ai.text_model", "") or "") or self.model
        self.temperature = float(cfg.get("ai.temperature", 0) or 0)
        self.base_url = str(cfg.get("ai.base_url", "") or "") or None
        self.timeout = float(cfg.get("ai.timeout", 60) or 60)
        self.mode = str(cfg.get("ai.mode", "assist") or "assist").lower()
        self.min_confidence = float(cfg.get("ai.min_confidence", 0.75) or 0.75)
        self.max_calls = int(cfg.get("ai.max_calls", 60) or 0)
        self.vision_max_images = int(cfg.get("ai.vision_max_images", 4) or 4)
        # 视频抽帧后帧数更多，默认多送几张（2 张很难代表一条 20 秒的视频）
        self.video_max_images = int(cfg.get("ai.video_max_images", 4) or 4)
        # 送模型前把图缩到多小（越小越快越省 token；判断珠宝 672 足够）
        self.image_max_side = int(cfg.get("ai.image_max_side", 672) or 672)
        self._lock = threading.Lock()       # 并发调用时保护缓存与计数
        self.enabled = bool(cfg.get("ai.enabled", False))
        self.api_key = self._resolve_key()
        self.cache_path = cfg.resolve("ai.cache", "state/ai_cache.json")
        self.usage_path = cfg.resolve("ai.usage_file", "state/ai_usage.json")
        self.quota_tokens = int(cfg.get("ai.quota_tokens", 1000000) or 1000000)
        self._cache = self._load_cache()
        self.calls = 0
        self._reserved = 0          # 已占用的调用额度（并发下用锁保护，避免超额）
        self.cache_hits = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        # 已经写进用量台账的部分（记增量，重复 flush 不会重复计）
        self._rec_calls = 0
        self._rec_prompt = 0
        self._rec_completion = 0

    def _resolve_key(self) -> str:
        key = str(self.cfg.get("ai.api_key", "") or "").strip()
        if key:
            return key
        env_name = str(self.cfg.get("ai.api_key_env", "DASHSCOPE_API_KEY") or "").strip()
        return (os.environ.get(env_name, "") or "").strip() if env_name else ""

    # ------------------------------------------------------------------
    # 可用性
    # ------------------------------------------------------------------

    @property
    def available(self) -> bool:
        return bool(self.enabled and self.api_key and self.model)

    def status_text(self) -> str:
        if not self.enabled:
            return "未启用（ai.enabled=false）"
        if not self.api_key:
            env_name = self.cfg.get("ai.api_key_env", "DASHSCOPE_API_KEY")
            return "未配置 Key（设环境变量 %s）" % env_name
        from .labels import mode as mode_cn
        return "已就绪 · %s · %s" % (self.model, mode_cn(self.mode))

    def _reserve(self) -> bool:
        """原子地占一个调用额度；额度用完返回 False（并发下也不会超额）。"""
        with self._lock:
            if self.max_calls and self._reserved >= self.max_calls:
                return False
            self._reserved += 1
            return True

    def budget_left(self) -> int:
        return max(0, self.max_calls - self._reserved)

    # ------------------------------------------------------------------
    # 缓存
    # ------------------------------------------------------------------

    def _load_cache(self) -> dict:
        try:
            with open(self.cache_path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def flush_cache(self) -> None:
        if self._cache:
            try:
                Path(self.cache_path).parent.mkdir(parents=True, exist_ok=True)
                with open(self.cache_path, "w", encoding="utf-8") as handle:
                    json.dump(self._cache, handle, ensure_ascii=False, indent=2)
            except Exception:
                pass
        self.flush_usage()

    def flush_usage(self) -> None:
        """把本次新增的 token 消耗累加到 state/ai_usage.json（用来算"100 万还剩多少"）。

        只记**增量**：中途 flush 过也不会重复计入，计数器本身不清零（汇总还要用）。
        """
        d_calls = self.calls - self._rec_calls
        d_prompt = self.prompt_tokens - self._rec_prompt
        d_completion = self.completion_tokens - self._rec_completion
        if d_calls <= 0 and d_prompt <= 0 and d_completion <= 0:
            return
        used = load_usage(self.usage_path)
        day = time.strftime("%Y-%m-%d")
        bucket = used.setdefault("days", {}).setdefault(
            day, {"calls": 0, "prompt": 0, "completion": 0, "models": {}})
        bucket["calls"] = int(bucket.get("calls") or 0) + d_calls
        bucket["prompt"] = int(bucket.get("prompt") or 0) + d_prompt
        bucket["completion"] = int(bucket.get("completion") or 0) + d_completion
        models = bucket.setdefault("models", {})
        models[self.model] = models.get(self.model, 0) + d_calls
        try:
            Path(self.usage_path).parent.mkdir(parents=True, exist_ok=True)
            with open(self.usage_path, "w", encoding="utf-8") as handle:
                json.dump(used, handle, ensure_ascii=False, indent=2)
        except Exception:
            return
        self._rec_calls = self.calls
        self._rec_prompt = self.prompt_tokens
        self._rec_completion = self.completion_tokens

    @staticmethod
    def _digest(payload) -> str:
        blob = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()

    # ------------------------------------------------------------------
    # 调用
    # ------------------------------------------------------------------

    def chat_json(self, messages: list, image_path: str = "", tag: str = "",
                  model: str = "", _retry: bool = False) -> AIResult:
        """调一次模型，返回解析后的 JSON。失败不抛异常。

        model 不传就用 ai.model（多模态）；文本复核会传 ai.text_model。
        """
        if not self.available:
            return AIResult(error="AI 未启用或缺少 Key")

        target_model = model or self.model
        fingerprint = ""
        if image_path:
            try:
                fingerprint = hashlib.md5(Path(image_path).read_bytes()).hexdigest()
            except Exception:
                fingerprint = str(image_path)
            messages = _with_image(messages, image_path, self.image_max_side)
        key = self._digest({"model": target_model, "messages": messages,
                            "img": fingerprint, "tag": tag})
        with self._lock:
            if key in self._cache:
                self.cache_hits += 1
                return AIResult(ok=True, data=self._cache[key], model=target_model, cached=True)

        if not self._reserve():
            return AIResult(error="已达本次运行的 AI 调用上限（ai.max_calls=%d）" % self.max_calls,
                            budget_exhausted=True)

        try:
            from openai import OpenAI
        except ImportError:
            return AIResult(error="未安装 openai SDK（pip install openai）")

        try:
            client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout)
            response = client.chat.completions.create(model=target_model, messages=messages,
                                                      temperature=self.temperature)
            with self._lock:
                self.calls += 1
            content = response.choices[0].message.content or ""
            data = _parse_json(content)
            if data is None and not _retry:
                # 模型偶尔会先讲一段话再给 JSON：催一次，只要求输出 JSON
                with self._lock:
                    self.calls += 1
                retry_messages = list(messages) + [
                    {"role": "assistant", "content": content[:400]},
                    {"role": "user", "content": "上一条不是合法 JSON。请只输出一行 JSON，"
                                                "不要任何解释、不要代码块。"},
                ]
                response = client.chat.completions.create(
                    model=target_model, messages=retry_messages,
                    temperature=self.temperature)
                content = response.choices[0].message.content or ""
                data = _parse_json(content)
            if data is None:
                return AIResult(error="模型返回的不是 JSON：%s" % content[:120],
                                model=target_model)
            usage = getattr(response, "usage", None)
            result = AIResult(ok=True, data=data, model=target_model,
                              prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                              completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0))
            with self._lock:
                self.prompt_tokens += result.prompt_tokens
                self.completion_tokens += result.completion_tokens
                self._cache[key] = data
            return result
        except Exception as exc:  # noqa: BLE001 - 网络/配额/鉴权问题一律降级
            return AIResult(error="%s" % exc, model=target_model)


def _parse_json(content: str):
    if not content:
        return None
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except Exception:
        match = _JSON_BLOCK.search(text)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
            return data if isinstance(data, dict) else None
        except Exception:
            return None


def _image_data_url(path: str, max_side: int = 768) -> str:
    from PIL import Image

    with Image.open(path) as raw:
        image = raw.convert("RGB")
        image.thumbnail((max_side, max_side))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _with_image(messages: list, image_path: str, max_side: int = 768) -> list:
    """把图片塞进最后一条 user 消息（OpenAI 多模态格式）。"""
    try:
        data_url = _image_data_url(image_path, max_side)
    except Exception:
        return messages
    out = []
    for message in messages:
        if message.get("role") == "user" and isinstance(message.get("content"), str):
            out.append({"role": "user", "content": [
                {"type": "text", "text": message["content"]},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]})
        else:
            out.append(message)
    return out


# ----------------------------------------------------------------------
# 提示词
# ----------------------------------------------------------------------

TEXT_SYSTEM = (
    "你是珠宝品牌【钻石世家】的内容合规审核员。公司主营钻石 / 培育钻石，"
    "**同时经营彩宝等珠宝品类**。\n"
    "判断目标：这条小红书笔记是不是在推与主营口径冲突的内容（黄金为主体的金饰、或非珠宝品类）。\n"
    "口径要求：\n"
    "1) 出现「黄金/足金/千足金/古法金/金条/金豆/克重/金价/金手镯/金项链/金饰」等"
    "以黄金为主体的表述，即违规；\n"
    "2) 只提到「18K金 / 925银 / 铂金 / 锆石 / 莫桑石」这类**镶钻戒托、耳针材质**，"
    "不算违规（这是钻石首饰的正常描述）；\n"
    "3) 彩宝类（红宝石/蓝宝石/祖母绿/碧玺/彩宝）、珍珠、翡翠、和田玉、"
    "**水晶（白水晶/紫水晶/粉晶/发晶/月光石/石榴石/玛瑙）、手串/串珠、文玩、琥珀蜜蜡**"
    "都属于珠宝大类，算相关，不违规；\n"
    "3.1) **白阿塞（白色锆石/立方氧化锆）、锆石、莫桑石**是钻石的替代/仿真材质，"
    "属珠宝饰品，**同样不违规**——不要因为「不是真钻石」就判违规；\n"
    "4) 只有银饰、合金、硅胶、服装、美妆等**非珠宝品类**才算「其他无关品类」，判违规；\n"
    "5) **粉钻、彩钻、黄钻、红钻等彩色钻石属于钻石**——不要因为颜色是粉色/黄色就判成"
    "「粉色宝石/粉晶/摩根石」；\n"
    "6) 文案里没有出现「钻石」字样，但内容明显是在介绍钻石类首饰（比如讲切工、火彩、"
    "钻戒款式、钻石世家品牌活动），算合规；\n"
    "7) 完全看不出在卖什么，只判 warn（转人工），不要判 alert；\n"
    "8) 文案主体是钻石、只是**材质性提到黄金**（如「搭配黄金」「黄金戒托」「18K金」），"
    "或者标题写「黄金婚戒」但正文明确是钻戒（六爪/主钻/方钻/克拉/火彩）时："
    "判 **pass**（最多给一条改标题建议），**不要判 warn 或 alert**"
    "（卖的是钻饰，不是卖黄金）。\n"
    "**重要**：下面给的「关键词初判」只是机械匹配的结果，经常误判（例如把「金色戒托」"
    "当成卖黄金、把「粉钻」当成粉色宝石）。你要结合标题、正文、话题、画面综合判断，"
    "**可以推翻关键词的结论**，并在 reasons 里说明为什么。\n"
    "只输出一行 JSON，不要任何解释，格式：\n"
    '{"verdict":"pass|warn|alert","is_diamond_content":true|false,'
    '"contains_forbidden":true|false,"category":"钻石|黄金|彩宝|其他|未知",'
    '"confidence":0.0-1.0,"reasons":["一句话"],"advice":"一句话处置建议"}'
)

VISION_SYSTEM = (
    "你是珠宝品牌【钻石世家】的画面审核员。只根据图片判断画面里的**主体商品**属于什么品类，"
    "并把图上出现的文字（例如「足金999」「克重」「钻石世家」）读出来作为依据。\n"
    "口径（按顺序判断）：\n"
    "1) 主体是钻石镶嵌首饰（主石为钻石/裸钻/钻戒，含**粉钻、彩钻、黄钻**等彩色钻石，"
    "能看到钻石与火彩）→ 钻石类。"
    "**即使戒托、链身是金色/18K金/玫瑰金，也仍然算钻石类，contains_gold 必须是 false**"
    "（金只作为镶嵌材质，不算卖黄金）；\n"
    "2) 只有当**主体商品本身**是黄金（金条、金砖、古法金手镯、金项链、以克重计价的金饰，"
    "没有钻石主石）时才 contains_gold=true；\n"
    "2.1) **不要只凭颜色判黄金**：金色 / 玫瑰金 / 双色金只说明金属颜色，"
    "**不能作为 contains_gold 的依据**。只有满足下面任一条才 contains_gold=true："
    "① 画面出现「足金 / 999 / 千足金 / 克重 / 金价 / 古法金」等文字；② 主体是金条 / 金砖 / 金豆形态。"
    "**其他所有金色首饰（素金戒指、素圈、项链、手链，包括无主石的 K金/玫瑰金款）"
    "一律 contains_jewelry=true、contains_gold=false**——这是珠宝首饰，不是卖黄金。"
    "拿不准时宁可 contains_gold=false、confidence≤0.4，也不要猜成黄金；\n"
    "3) 彩宝、红宝石、蓝宝石、祖母绿、珍珠、翡翠、玉石等**珠宝大类算相关**："
    "如实写进 categories，contains_jewelry=true，但 contains_other=false；\n"
    "4) **首饰形态的商品一律算珠宝**：戒指/对戒/项链/耳饰/手链/吊坠/手镯等，即使**没有主石**、"
    "是**素圈/光面/双色金属**，材质是银/合金/K金，也属于珠宝首饰 → contains_jewelry=true、"
    "contains_other=false（材质只说明首饰用的是什么金属，不代表「非珠宝品类」）；\n"
    "4.1) 只有画面主体**明显不是首饰**（服装、美妆、食品、数码、玩具、硅胶手环等）"
    "才 contains_other=true、contains_jewelry=false；\n"
    "5) **画面里没有商品主体**时（片头/片尾、纯 Logo 或纯文字页、黑屏、人物面部或半身特写、"
    "模特佩戴图但看不清具体款式、店铺环境/展位照片、礼盒/包装盒/手提袋、装饰背景板等），"
    "**都不是「其他品类」**：所有 contains_* 都填 false，confidence 填 0.0-0.2，"
    "evidence 写明「无商品主体，无法判断品类」。**即使画面里出现了人物或环境，只要商品不是"
    "画面主体，就属于这一类，绝不能判 contains_other=true**。\n"
    "5.1) 但**如果画面主体是一眼能认出的具体商品**——哪怕是文创周边、亚克力卡套/卡牌、"
    "摆件、服装、美妆、食品——要如实判 contains_other=true、contains_jewelry=false，"
    "并给出**较高置信度（0.7 以上）**；「无商品主体」只用于真的没有商品（片头/人物特写/礼盒）。\n"
    "evidence 里请明确写出「主体商品是什么、主石是什么」。\n"
    "只输出一行 JSON：\n"
    '{"categories":["钻石"],"contains_diamond":true,"contains_gold":false,'
    '"contains_other":false,"contains_jewelry":true,'
    '"confidence":0.0-1.0,"image_text":"图上文字","evidence":"一句话依据"}'
)


def _text_messages(note, category, keyword_summary: str,
                   keyword_verdict: str = "", media_summary: str = "") -> list:
    pgy = (note.raw or {}).get("pgy") or {}
    body = [
        "【作品类型】%s" % (note.kind or "未知"),
        "【标题】%s" % (note.title or "-"),
        "【正文】%s" % (note.desc or "-"),
        "【话题】%s" % (" ".join(str(t) for t in note.tags) or "-"),
        "【作者】%s" % (note.author_name or "-"),
        "【报备品牌】%s" % (pgy.get("brand") or "-"),
        "【SPU】%s" % (pgy.get("spu") or "-"),
        "【关键词初判】%s" % (keyword_summary or "无命中"),
    ]
    if keyword_verdict:
        body.append("【关键词给出的结论】%s（仅供参考，可推翻）" % keyword_verdict)
    if media_summary:
        body.append("【画面判定】%s" % media_summary)
    return [
        {"role": "system", "content": TEXT_SYSTEM},
        {"role": "user", "content": "\n".join(body) + "\n\n请按口径输出 JSON。"},
    ]


def review_text(client: AIClient, note, category, keyword_summary: str,
                keyword_verdict: str = "", media_summary: str = "") -> AIResult:
    """让模型判断"这条笔记到底在卖什么、是否违规"。

    走 ai.text_model（默认同 ai.model）：纯文本分类用便宜模型就够。
    关键词初判和画面判定都作为**证据**交给它，由它做最终判断。
    """
    return client.chat_json(
        _text_messages(note, category, keyword_summary, keyword_verdict, media_summary),
        tag="text", model=client.text_model)


def review_image(client: AIClient, image_path: str) -> AIResult:
    messages = [{"role": "system", "content": VISION_SYSTEM},
                {"role": "user", "content": "请判断这张图属于什么品类。"}]
    return client.chat_json(messages, image_path=image_path, tag="image")


def health_check(cfg, sample_image: str = "") -> list:
    """一条命令自检模型通不通：先问文字，再问图片。返回 [(项目, 是否通过, 说明)]。"""
    client = AIClient(cfg)
    rows = [("配置", client.available, client.status_text())]
    if not client.available:
        return rows

    text_result = client.chat_json(
        [{"role": "user", "content": '只输出 JSON：{"ok":true}'}],
        tag="health-text", model=client.text_model)
    rows.append(("文字", text_result.ok,
                 "正常（%s）" % (text_result.model or "-") if text_result.ok
                 else "失败：%s" % text_result.error[:120]))

    if sample_image:
        image_result = review_image(client, sample_image)
        if image_result.ok:
            data = image_result.data
            rows.append(("图片", True, "正常，判定：%s（%s）"
                         % (",".join(str(c) for c in (data.get("categories") or [])) or "-",
                            str(data.get("evidence") or "")[:60])))
        else:
            rows.append(("图片", False, "失败：%s" % image_result.error[:120]))
    client.flush_cache()
    return rows
