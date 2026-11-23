"""检测核心：文本规则 + 视觉结论，融合成一条可解释的判定。

判定逻辑（全部可解释，每条都带证据片段）：

1. 黑名单命中       -> ALERT  本品类不能出现的内容（钻石帖里出现"足金"）
2. 白名单不达标     -> ALERT  没有本品类相关内容（"发钻石却没提钻石"）
3. 跨品类（auto）   -> ALERT  推断出的品类与公司主营品类不符
4. 灰名单/视觉疑似  -> WARN   拿不准，转人工复核
否则               -> PASS

品类分类器是可插拔的：默认 KeywordClassifier（走 rules.yaml 词表），
想换成模型分类只需要实现同样的 classify() 接口。
"""

from __future__ import annotations

from datetime import datetime

from . import ai as ai_mod
from . import labels
from . import vision
from .models import ALERT, PASS, WARN, CheckResult, level, step_down, worst

# 这些词只表示"金饰品类/材质修饰"，不必然等于主营偏离：
# 「黄金戒指」「金戒指」在钻石行业里常用来描述金托钻戒（18K金镶钻），
# 同时命中钻石白名单时应转人工复核（WARN），而不是直接判违规。
WEAK_FORBIDDEN = {
    # 品类/材质词（金镶钻、18K金钻戒里出现很正常）
    "黄金", "金戒指", "金项链", "金手链", "金手镯", "金镯",
    "金链", "金饰", "金耳环", "金吊坠", "金珠", "金托",
    # 工艺/价格/重量词（"古法金""金价涨了""克重 3g" 都是描述，不是卖纯金）
    "金价", "克重", "古法金", "硬金", "3D硬金", "3d硬金",
}

# 字段 -> 默认权重（config 里 detect.text_weights 可覆盖）
DEFAULT_WEIGHTS = {
    "title": 2.0,
    "desc": 1.0,
    "tags": 1.5,
    "media_name": 0.3,      # 文件名通常只是标题的副本，权重压低避免重复计数
}


class KeywordClassifier:
    """默认分类器：用词表给各品类打分，取最高分。"""

    name = "keyword"

    def classify(self, text: str, rules) -> tuple:
        return rules.infer(text)


class Detector:
    def __init__(self, cfg, rules, classifier=None, run_vision: bool = True,
                 run_ai: bool = True):
        self.cfg = cfg
        self.rules = rules
        self.classifier = classifier or KeywordClassifier()
        self.run_vision = run_vision
        self.run_ai = run_ai
        self.ai = ai_mod.AIClient(cfg)          # 没配 Key 时 available=False，自然不参与
        self.weights = dict(DEFAULT_WEIGHTS)
        self.weights.update(cfg.get("detect.text_weights", {}) or {})
        self.min_positive = int(cfg.get("detect.positive_min_hits", 1))
        self.off_brand_alert = bool(cfg.get("detect.off_brand_alert", True))

    # ---------- 工具 ----------

    @staticmethod
    def _dedupe(hits: list) -> list:
        """同一(组,词)只留权重最高的一条，避免标题+文件名重复计数。"""
        best = {}
        for hit in hits:
            key = (hit.group, hit.term)
            if key not in best or hit.weight > best[key].weight:
                best[key] = hit
        return sorted(best.values(), key=lambda h: -h.weight)

    def _scan_inputs(self, note) -> tuple:
        """参与文本扫描的 (字段列表, 权重表)。"""
        text_fields = note.text_fields()
        fields = list(text_fields)
        weights = dict(self.weights)
        names = note.media_names()
        if names:
            fields.append(("media_name", " ".join(names)))
            if not text_fields:
                # 正文/标题都空（本地目录兜底场景）：文件名是唯一文本线索，提到最高权重
                weights["media_name"] = max(weights.get("media_name", 0.3), 1.0)
        return fields, weights

    # ---------- 主流程 ----------

    def check(self, note) -> CheckResult:
        expect = str(self.cfg.get("detect.expect", "diamond") or "diamond").strip()
        auto = expect in ("", "auto")
        fields, weights = self._scan_inputs(note)
        inferred, scores = self.classifier.classify(note.all_text(), self.rules)
        category_key = inferred if auto else expect
        category = self.rules.category(category_key)

        result = CheckResult(note=note, expect=expect, category=category_key,
                             category_label=category.label, inferred=inferred,
                             inferred_scores=scores, advice="",
                             scanned_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

        positive_hits = self._dedupe(self.rules.scan_many(fields, "positive", weights, category))
        forbidden_hits = self._dedupe(self.rules.scan_many(fields, "forbidden", weights, category))
        review_hits = self._dedupe(self.rules.scan_many(fields, "review", weights, category))
        result.hits = forbidden_hits + positive_hits + review_hits
        distinct_positive = {h.term for h in positive_hits}

        # 0) 免检账号：做黄金业务的门店（发黄金是本职）
        exempt = self.rules.is_exempt_account(note.author_name)
        if exempt:
            result.stats["exempt_account"] = True
            result.reasons.append("该账号是免检账号（本身经营非主营品类，如黄金/水晶），"
                                  "发自家商品属本职，不做品类违规判定")

        levels = [PASS]

        # 1) 黑名单：命中即违规（免检账号除外）
        if forbidden_hits and not exempt:
            from .labels import field as field_cn
            detail = "、".join("%s（%s）" % (h.term, field_cn(h.field_name))
                              for h in forbidden_hits[:5])
            # 只命中「黄金/金戒指」这类材质词、同时文案里明确有钻石相关表述：
            # 「金托钻戒」「18K金镶钻」本来就是金+钻的组合产品，不是真卖黄金。
            # 这种情况转人工（有画面证据时会更早走"画面优先"直接 PASS）。
            strong = [h for h in forbidden_hits if h.term not in WEAK_FORBIDDEN]
            if not strong and len(distinct_positive) >= self.min_positive:
                levels.append(WARN)
                result.reasons.append(
                    "只命中「%s」这类材质/工艺词，同时又有%s相关表述，"
                    "疑似金镶钻组合品类，转人工确认"
                    % (detail, category.label))
                result.advice = ("文案里的「金」是材质描述（金托/金镶钻）；"
                                 "若实物确为金镶钻，可补一句「18K金镶钻」把材质说清楚，"
                                 "避免被平台当作纯黄金内容。")
            else:
                levels.append(ALERT)
                result.reasons.append("命中禁止品类词：%s" % detail)
                result.advice = category.advice
        elif forbidden_hits:
            detail = "、".join(h.term for h in forbidden_hits[:5])
            result.reasons.append("命中黄金类词（%s），但该账号允许发黄金，不作违规处理" % detail)

        # 2) 视觉（放在白名单前面：画面里"看到钻石"同样是内容证据）
        media_positive = 0
        # 关键词命中黑名单（"足金""黄金"）时是否跳过看画面：默认看。
        # 免检账号（黄金门店）已承担主要省额；普通账号命中黑名单仍要看画面，
        # 因为存在"标题写黄金、实际是金托钻戒"的翻案场景（如 6ad08061 白云机场钻戒）。
        skip_vision = bool(forbidden_hits) and bool(
            self.cfg.get("detect.skip_vision_on_forbidden", False))
        if exempt:
            skip_vision = True          # 黄金门店发黄金，看画面也没有意义
        if skip_vision:
            result.reasons.append("本次不看画面（省 AI 调用）")
        if self.run_vision and note.media and not skip_vision:
            verdicts, degraded = vision.analyze(
                note.media, self.cfg,
                positive=[t.display for t in category.positive],
                forbidden=[t.display for t in category.forbidden],
                ai_client=self.ai)
            verdicts = self._vote_frames(verdicts, result)
            result.media = verdicts
            result.degraded.extend(degraded)
            media_positive = self._media_positive_count(verdicts)
            bad = [v for v in verdicts if v.verdict != PASS]
            for verdict in bad[:5]:
                levels.append(verdict.verdict)
            if bad:
                result.reasons.append("视觉：%s" % "；".join(
                    "%s → %s" % (v.name, v.reason or v.verdict) for v in bad[:3]))
            if media_positive:
                result.reasons.append("画面确认：%d 张图/帧判定为%s（AI 视觉）"
                                      % (media_positive, category.label))
            if not result.advice and any(v.verdict == ALERT for v in verdicts):
                result.advice = ("画面疑似出现禁止品类，建议人工核对原图后决定是否下架。"
                                 if not category.advice else category.advice)

            # 2.5) 画面优先：发小红书就是给别人看画面的，画面能定论就以画面为准。
            # 采用**按票数定档**，不做"一张图否决全场"：一条作品常有多张图
            # （主图 / 细节图 / 模特穿搭 / 包装盒），单张判错不该推翻整条作品。
            if bool(self.cfg.get("detect.visual_priority", True)):
                alert_n = len([v for v in verdicts if v.verdict == ALERT])
                pass_n = media_positive
                visual = None
                if alert_n > pass_n:
                    visual = ALERT
                elif pass_n > alert_n:
                    visual = PASS
                elif alert_n and pass_n:
                    # 票数打平：既有钻石/珠宝帧，也有禁止品类帧 → 证据冲突，转人工
                    visual = WARN
                if visual is not None:
                    result.verdict = visual
                    if visual == ALERT:
                        result.reasons.append(
                            "按画面定档：%d 张判定为禁止品类、%d 张判定为%s，禁止品类占多数"
                            "（文案不参与定档）" % (alert_n, pass_n, category.label))
                        result.advice = category.advice or "画面出现禁止品类，建议核对原图后处理。"
                    elif visual == PASS:
                        result.reasons.append("按画面定档：画面确认是%s，判为通过（文案不作定档依据）"
                                              % category.label)
                        result.advice = ""
                        strong_words = [h for h in forbidden_hits if h.term not in WEAK_FORBIDDEN]
                        if strong_words:
                            words = "、".join(h.term for h in strong_words[:4])
                            result.copy_hint = (
                                "画面确认是%s，但文案出现「%s」等与画面不符的表述，"
                                "建议修改文案后再发布（不影响本次合规结论）"
                                % (category.label, words))
                            result.reasons.append("文案建议：" + result.copy_hint)
                            result.advice = "结论通过（画面为准）；文案与画面不一致，建议改稿后再发布。"
                        elif forbidden_hits:
                            # 只命中「黄金/金戒指」这类材质词：金镶钻本来就是金+钻的组合，
                            # 文案和画面一致，不该建议改稿
                            words = "、".join(h.term for h in forbidden_hits[:4])
                            result.reasons.append(
                                "文案提到「%s」，属于材质/工艺描述，与画面中的%s一致，无需改稿"
                                % (words, category.label))
                    else:
                        result.reasons.append(
                            "画面证据冲突：%d 张判定为禁止品类、%d 张判定为%s，"
                            "单张图片不足以定论，转人工核对" % (alert_n, pass_n, category.label))
                        result.advice = ("画面里既有%s也有疑似禁止品类，建议人工核对原图后再决定"
                                         "（不影响文案结论）。" % category.label)
                    result.stats = {
                        "positive_hits": len(distinct_positive),
                        "forbidden_hits": len(forbidden_hits),
                        "review_hits": len(review_hits),
                        "media_total": len(note.media),
                        "media_flagged": len([v for v in result.media if v.verdict != PASS]),
                        "classifier": self.classifier.name,
                        "ai_used": False,
                        "visual_decided": True,
                        "exempt_account": exempt,
                    }
                    return result

        # 3) 白名单：文案或画面，任一方体现本品类即算达标
        satisfied = len(distinct_positive) >= self.min_positive
        by_media = (not satisfied and media_positive > 0
                    and bool(self.cfg.get("detect.media_counts_as_positive", True)))
        if by_media:
            result.reasons.append("白名单由画面满足：文案没提品类词，但画面里有 %d 张判定为%s，"
                                  "按达标处理" % (media_positive, category.label))
        if not satisfied and not by_media and not exempt:
            if not fields:
                # 连标题/正文/话题都拿不到（取数被限流、作品被删、数据不全）：
                # 这是"没法判"，不是"违规"，判 ALERT 会变成误报噪音
                levels.append(WARN)
                result.reasons.append("作品没有可判定的文本（标题/正文/话题均为空），"
                                      "可能是数据不全，建议人工核对原帖")
            else:
                levels.append(ALERT)
                result.reasons.append("白名单未达标：%s相关内容只命中 %d 个词（要求 >= %d）"
                                      % (category.label, len(distinct_positive), self.min_positive))
                if not result.advice:
                    result.advice = ("作品里看不到%s相关信息，疑似发错品类或漏写关键信息，"
                                     "建议核对后再发布。" % category.label)

        # 4) 跨品类（仅 auto 模式）
        if auto:
            if not inferred:
                levels.append(WARN)
                result.reasons.append("无法从文本判定品类（白名单全未命中），请人工确认")
            elif self.off_brand_alert and inferred != str(self.cfg.get("detect.expect", "diamond")):
                main = self.rules.category(str(self.cfg.get("detect.expect", "diamond")))
                levels.append(ALERT)
                result.reasons.append("本品类经判定为「%s」，不属于公司主营品类「%s」"
                                      % (self.rules.category(inferred).label, main.label))
                if not result.advice:
                    result.advice = self.rules.category(inferred).advice

        # 5) 灰名单（免检账号的材质词如 18K金 属正常描述，不提示）
        if review_hits and not exempt:
            levels.append(WARN)
            result.reasons.append("命中待复核词：%s"
                                  % "、".join(h.term for h in review_hits[:5]))

        # 5.5) 本次 AI 额度用尽、画面没看完：这时判"违规"不可靠，最多给"警告"
        budget_hit = any(getattr(v, "budget_exhausted", False) for v in result.media)
        if budget_hit and not forbidden_hits and level(worst(*levels)) >= level(ALERT):
            levels.clear()
            levels.append(WARN)
            result.reasons.append("本次 AI 调用已达上限（ai.max_calls），有图片/视频帧没送模型，"
                                  "证据不足，降为「警告」转人工（调大 ai.max_calls 或分两批跑）")
            result.stats["ai_budget_exhausted"] = True

        # 6) AI 复核：只对"有争议"的结论调用，硬证据（命中黑名单）不浪费 token
        if self.run_ai and self.ai.available and not exempt:
            self._ai_review(result, category, levels)

        result.verdict = worst(*levels)
        result.stats = {
            "positive_hits": len(distinct_positive),
            "forbidden_hits": len(forbidden_hits),
            "review_hits": len(review_hits),
            "media_total": len(note.media),
            "media_flagged": len([v for v in result.media if v.verdict != PASS]),
            "classifier": self.classifier.name,
            "ai_used": bool(result.ai),
            "exempt_account": exempt,
        }
        if not result.advice and result.verdict != PASS:
            result.advice = "建议人工复核该作品内容与所售品类是否一致。"
        # 结论通过、但文案里有与品类冲突的黑名单词 → 给一条"改文案"的建议（不影响结论）。
        # 灰名单词（18K金/925银/锆石等）是钻石首饰的正常描述，不算"口径不符"，不提示；
        # 免检账号发黄金是本职，更不需要改稿。
        strong_words = [h for h in forbidden_hits if h.term not in WEAK_FORBIDDEN]
        if (result.verdict == PASS and not result.copy_hint and not exempt
                and strong_words):
            words = "、".join(h.term for h in strong_words[:4])
            result.copy_hint = ("内容判定为%s，但文案出现「%s」等与主营口径不符的表述，"
                                "建议修改文案后再发布（不影响本次合规结论）"
                                % (category.label, words))
            result.reasons.append("文案建议：" + result.copy_hint)
            result.advice = "结论通过；文案与画面不一致，建议改稿后再发布。"
        return result

    # ---------- 画面证据 ----------

    @staticmethod
    def _media_positive_count(verdicts: list) -> int:
        """多少张图/帧被模型确认是"本品类"（只有 AI 视觉才算，本地色彩统计不算）。"""
        count = 0
        for verdict in verdicts:
            if verdict.verdict != PASS or verdict.backend != "llm":
                continue
            signals = verdict.signals or {}
            if signals.get("contains_diamond") or signals.get("contains_jewelry"):
                count += 1
        return count

    def _vote_frames(self, verdicts: list, result) -> list:
        """视频多帧取多数票：片头、手部特写这类单帧不该决定整条作品的结论。"""
        if not bool(self.cfg.get("vision.frame_vote", True)):
            return verdicts
        frames = [v for v in verdicts if v.kind == "frame"]
        if len(frames) < 3:
            return verdicts
        counts = {}
        for verdict in frames:
            counts[verdict.verdict] = counts.get(verdict.verdict, 0) + 1
        winner = max(counts, key=lambda key: counts[key])
        if counts[winner] * 2 <= len(frames):      # 没有过半多数，不做投票
            return verdicts
        dissent = [v for v in frames if v.verdict != winner]
        if not dissent:
            return verdicts
        for verdict in dissent:
            original = verdict.verdict
            original_reason = (verdict.reason or "")[:70]
            verdict.verdict = winner
            verdict.reason = "该帧原判 %s（%s）；%d/%d 帧判定为 %s，按多数帧处理" % (
                labels.verdict(original), original_reason,
                counts[winner], len(frames), labels.verdict(winner))
        result.reasons.append("视频帧投票：%d/%d 帧判定为 %s，%d 帧异常已按多数处理"
                              % (counts[winner], len(frames), labels.verdict(winner),
                                 len(dissent)))
        return verdicts

    # ---------- AI 复核 ----------

    @staticmethod
    def _media_summary(result) -> str:
        """把视觉结论压缩成一句话，作为证据交给文本模型一起判断。"""
        verdicts = result.media or []
        if not verdicts:
            return "无（没有可分析的图片/视频帧）"
        good = len([v for v in verdicts if v.verdict == PASS])
        parts = ["%d/%d 张通过" % (good, len(verdicts))]
        for verdict in [v for v in verdicts if v.verdict != PASS][:3]:
            parts.append("%s：%s" % (verdict.kind, (verdict.reason or "")[:60]))
        return "；".join(parts)

    def _ai_review(self, result, category, levels: list) -> None:
        """决定"哪些结论不用问 AI、问了的结论 AI 有多算数"。

        三种模式：

        - ``hybrid``（默认）：**确定的不问，模糊的交给 AI**
          · 关键词能确定合规（只有正向命中、画面无异常）→ 直接用 PASS，不花钱；
          · 关键词能确定违规（命中黑名单硬证据）→ 直接 ALERT，不用模型复核；
          · 其余（白名单未达标 / 灰名单 / 画面异常 / 文本不足）→ 交 AI，**AI 说了算**。
        - ``assist``：和 hybrid 一样的送审范围，但 AI 只能纠偏（降一档 / 升到转人工）。
        - ``decide``：连硬证据也送审，AI 可以双向推翻（最激进、最费）。
        """
        current = worst(*levels)
        mode = self.ai.mode
        has_forbidden = any(hit.group == "forbidden" for hit in result.hits)
        # 「黄金」是泛词（黄金婚戒/搭配黄金/黄金戒托），只有强词（足金/克重/金条…）
        # 才值得在 AI 判通过后仍保留一档人工确认
        has_strong_forbidden = any(hit.group == "forbidden" and hit.term != "黄金"
                                   for hit in result.hits)
        review_hard = mode == "decide"          # 只有 decide 才把硬证据也送审
        ai_authority = mode in ("decide", "hybrid")

        # ① 确定合规：只有正向命中，且画面没有异常 → 不必问模型
        positive_only = all(hit.group == "positive" for hit in result.hits)
        media_bad = any(v.verdict != PASS for v in result.media)
        if current == PASS and positive_only and not media_bad:
            return

        if not result.hits and current == PASS and not media_bad:
            return                          # 没命中也没争议，不值得花钱
        # ② 确定违规：命中黑名单硬证据，hybrid/assist 直接采纳关键词结论
        if current == ALERT and has_forbidden and not review_hard:
            return

        summary = "；".join("%s(%s)" % (hit.term, hit.field_name)
                            for hit in result.hits[:6]) or "无命中"
        review = ai_mod.review_text(self.ai, result.note, category, summary,
                                    keyword_verdict=current,
                                    media_summary=self._media_summary(result))
        if not review.ok:
            result.degraded.append("AI 不可用：%s（已退回关键词结论）" % review.error)
            return

        data = review.data
        confidence = float(data.get("confidence") or 0.0)
        raw = str(data.get("verdict") or "").strip().upper()
        ai_verdict = {"PASS": PASS, "WARN": WARN, "ALERT": ALERT}.get(raw, "")
        reasons = [str(item)[:120] for item in (data.get("reasons") or [])][:3]
        advice = str(data.get("advice") or "").strip()[:160]
        result.ai = {
            "model": review.model, "mode": self.ai.mode, "authority": self.ai.mode,
            "confidence": confidence, "verdict": ai_verdict or raw,
            "cached": review.cached, "reasons": reasons,
            "category": str(data.get("category") or ""), "decided": False,
            "keyword_verdict": current,
        }
        if not ai_verdict:
            result.degraded.append("AI 返回的 verdict 不合法：%r" % raw)
            return
        if confidence < self.ai.min_confidence:
            if ai_authority:
                # AI 主判模式下"没把握"≠"关键词说了算"：降为人工复核，不判违规
                fallback = WARN if level(current) > level(WARN) else current
                result.ai["decided"] = True
                result.ai["level"] = fallback
                result.reasons.append("AI 置信度仅 %.2f（低于 %.2f），不下违规结论，"
                                      "转人工确认：%s"
                                      % (confidence, self.ai.min_confidence,
                                         "；".join(reasons) or "无说明"))
                if fallback != current:
                    result.reasons.append("结论由 %s 改为 %s（AI 主判：证据不足）"
                                          % (labels.verdict(current), labels.verdict(fallback)))
                    levels.clear()
                    levels.append(fallback)
            else:
                result.reasons.append("AI 复核置信度仅 %.2f（低于 %.2f），不采纳，保持关键词结论：%s"
                                      % (confidence, self.ai.min_confidence,
                                         "；".join(reasons) or "无说明"))
            return

        if ai_authority:
            new_level = ai_verdict
            floor = str(self.cfg.get("detect.hard_evidence_floor", "warn")).lower()
            if new_level == PASS and has_strong_forbidden and floor != "off":
                # AI 说合规，但文案里确实躺着"足金/黄金"这种硬词：留一档人工看一眼
                new_level = WARN
                result.reasons.append("AI 判为合规，但文案出现硬性禁止词，保留一档人工确认"
                                      "（detect.hard_evidence_floor=off 可关闭）")
        elif level(ai_verdict) < level(current):
            new_level = step_down(current)          # assist：只降一档
        elif level(ai_verdict) > level(current):
            new_level = WARN                        # assist：最多升到"转人工"
        else:
            new_level = current

        result.ai["decided"] = True
        result.ai["level"] = new_level
        from .labels import mode as mode_cn, verdict as verdict_cn
        result.reasons.append("AI 判定（%s，%s，置信度 %.2f）→ %s：%s"
                              % (mode_cn(self.ai.mode), review.model, confidence,
                                 verdict_cn(new_level),
                                 "；".join(reasons) or "无说明"))
        if advice and not result.advice:
            result.advice = advice
        if new_level != current:
            result.reasons.append("结论由 %s 改为 %s（%s）"
                                  % (labels.verdict(current), labels.verdict(new_level),
                                     "AI 主判" if ai_authority else "AI 复核"))
            levels.clear()
            levels.append(new_level)
