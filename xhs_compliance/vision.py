"""视觉分析：判断"图/视频里到底卖的是什么"。

三种后端，按 config/app.yaml 的 vision.backend 切换：

- heuristic（默认）：纯本地色彩统计，Pillow + numpy，零成本零密钥。
  只回答"画面里有没有大面积金黄/暖黄色系"，属于**辅助证据**，默认判 WARN。
- llm：交给多模态大模型（见 ai.py），能真正认品类，还能读图上的字
  （海报上印的"足金999"就是这么抓到的）。AI 不可用时自动退回启发式。
- off：不做视觉分析，只看文本。

设计上把"看起来像什么"与"是否违规"分开：这里只产出 MediaVerdict，
违规定档统一由 detect.py 融合，避免两处各判一套。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import media as media_mod
from .models import ALERT, PASS, WARN, MediaVerdict

try:  # 视觉启发式依赖，缺了会自动降级，不影响文本检测
    import numpy as np
    from PIL import Image
    _HAS_IMAGING = True
except ImportError:  # pragma: no cover
    _HAS_IMAGING = False


def imaging_available() -> bool:
    return _HAS_IMAGING


# --------------------------------------------------------------------------
# 后端 1：本地色彩启发式
# --------------------------------------------------------------------------

def color_stats(path: str) -> dict:
    """统计 HSV 维度的色彩占比（缩到 256px，单图几毫秒）。"""
    with Image.open(path) as raw:
        image = raw.convert("RGB").resize((256, 256))
    arr = np.asarray(image).astype(np.float32) / 255.0
    hi = arr.max(axis=2)
    lo = arr.min(axis=2)
    saturation = np.where(hi > 0, (hi - lo) / np.maximum(hi, 1e-6), 0.0)
    delta = np.maximum(hi - lo, 1e-6)
    red, green, blue = arr[..., 0], arr[..., 1], arr[..., 2]
    hue = np.zeros_like(hi)
    mask = hi == red
    hue[mask] = ((green - blue)[mask] / delta[mask]) % 6
    mask = hi == green
    hue[mask] = ((blue - red)[mask] / delta[mask]) + 2
    mask = hi == blue
    hue[mask] = ((red - green)[mask] / delta[mask]) + 4
    hue *= 60

    vivid = (saturation > 0.25) & (hi > 0.25)
    gold = vivid & (hue >= 28) & (hue <= 68)          # 金黄/暖黄区间
    bright = (hi > 0.82) & (saturation < 0.20)        # 高光冷白（钻石反光常见）
    warm = vivid & ((hue < 28) | (hue > 330))         # 红粉调
    return {
        "gold_ratio": round(float(gold.mean()), 4),
        "bright_ratio": round(float(bright.mean()), 4),
        "warm_ratio": round(float(warm.mean()), 4),
        "vivid_ratio": round(float(vivid.mean()), 4),
        "mean_value": round(float(hi.mean()), 4),
        "mean_hue": round(float(hue[vivid].mean()) if vivid.any() else -1.0, 1),
    }


def heuristic_verdict(path: str, cfg) -> MediaVerdict:
    name = Path(path).name
    if not _HAS_IMAGING:
        return MediaVerdict(name=name, verdict=PASS, backend="off",
                            reason="未安装 Pillow/numpy，跳过视觉分析（pip install pillow numpy）")
    try:
        stats = color_stats(path)
    except Exception as exc:  # noqa: BLE001
        return MediaVerdict(name=name, verdict=PASS, backend="heuristic",
                            error="图片读取失败：%r" % exc, reason="图片无法解析，已跳过")
    threshold = float(cfg.get("vision.gold_ratio_threshold", 0.20))
    ratio = stats["gold_ratio"]
    labels = ["暖黄色系占比 %.1f%%" % (ratio * 100),
              "高光冷白占比 %.1f%%" % (stats["bright_ratio"] * 100)]
    if ratio >= threshold:
        level = ALERT if str(cfg.get("vision.heuristic_strength", "warn")).lower() == "alert" else WARN
        return MediaVerdict(name=name, kind="image", verdict=level, backend="heuristic",
                            labels=labels, signals=stats,
                            reason="画面暖黄/金黄色系占比 %.1f%%（阈值 %.0f%%），疑似黄金类材质，建议人工复核"
                                   % (ratio * 100, threshold * 100))
    return MediaVerdict(name=name, kind="image", verdict=PASS, backend="heuristic",
                        labels=labels, signals=stats,
                        reason="未见大面积黄金色系（暖黄占比 %.1f%%）" % (ratio * 100))


# --------------------------------------------------------------------------
# 后端 2：多模态模型（实现在 ai.py）
# --------------------------------------------------------------------------

def llm_verdict(path: str, client) -> MediaVerdict:
    """用大模型判一张图。client 由调用方传入，保证一次运行共用缓存与额度。"""
    from . import ai as ai_mod

    name = Path(path).name
    result = ai_mod.review_image(client, path)
    if not result.ok:
        return MediaVerdict(name=name, verdict=PASS, backend="llm",
                            error=result.error,
                            budget_exhausted=result.budget_exhausted,
                            reason="大模型不可用（%s），本条视觉结论作废" % result.error)

    data = result.data
    contains_gold = bool(data.get("contains_gold"))
    contains_diamond = bool(data.get("contains_diamond"))
    contains_other = bool(data.get("contains_other"))
    # 老版本提示词没有这个字段：没给就当"有钻石就是珠宝"
    contains_jewelry = bool(data.get("contains_jewelry", contains_diamond))
    confidence = float(data.get("confidence") or 0.0)
    evidence = str(data.get("evidence") or "")[:200]
    image_text = str(data.get("image_text") or "").strip()
    labels = [str(c) for c in (data.get("categories") or [])]
    if image_text and image_text not in ("-", "无"):
        labels.append("图上文字：%s" % image_text[:40])
    signals = {"categories": labels, "contains_diamond": contains_diamond,
               "contains_gold": contains_gold, "contains_other": contains_other,
               "contains_jewelry": contains_jewelry,
               "confidence": confidence, "image_text": image_text}

    # 兜底：模型一边说"商品不是画面主体/没有清晰商品展示/人物特写/宣传图"，
    # 一边把 contains_other 判成 true —— 这类帧没有可判定商品，不能拿来定违规。
    no_subject = ("非画面主体", "无清晰商品", "无商品主体", "人物特写", "人物形象",
                  "宣传图", "店铺环境", "海报")
    if (contains_other or contains_gold) and any(word in (evidence or "") for word in no_subject):
        return MediaVerdict(name=name, verdict=PASS, backend="llm", labels=labels,
                            signals=signals,
                            reason="画面没有可判定的商品主体，本帧不参与定档：%s" % evidence)

    if contains_gold or contains_other:
        what = "黄金" if contains_gold else "其他无关品类"
        # 置信度太低（模型自己都没把握）不能用来定"违规"：
        # 曾出现 0.10 置信度把"亚克力摆件"判成其他品类，直接让整条作品违规。
        min_alert = float(client.cfg.get("vision.min_alert_confidence", 0.5) or 0.5)
        if confidence < min_alert:
            return MediaVerdict(name=name, verdict=WARN, backend="llm", labels=labels,
                                signals=signals,
                                reason="模型疑似判定为%s，但置信度仅 %.2f（低于 %.2f），"
                                       "证据不足，转人工：%s"
                                       % (what, confidence, min_alert, evidence))
        return MediaVerdict(name=name, verdict=ALERT, backend="llm", labels=labels,
                            signals=signals,
                            reason="模型判定为%s（置信度 %.2f）：%s" % (what, confidence, evidence))
    if contains_diamond:
        return MediaVerdict(name=name, verdict=PASS, backend="llm", labels=labels,
                            signals=signals,
                            reason="模型判定为钻石类（置信度 %.2f）：%s" % (confidence, evidence))
    if contains_jewelry:
        # 彩宝/珍珠/玉石等：同属珠宝大类，合规（不再误报"没看到钻石"）
        return MediaVerdict(name=name, verdict=PASS, backend="llm", labels=labels,
                            signals=signals,
                            reason="模型判定为其他珠宝品类（置信度 %.2f，同属珠宝大类）：%s"
                                   % (confidence, evidence))
    # 没看到任何珠宝：分清"画面里确实没商品"和"画面里是别的东西"
    # · 片头/黑屏/人物特写/礼盒 → 没有可判定主体，本帧不参与定档（按通过处理，交给文案）
    # · 亚克力卡套/服装等实物 → 上面会走 contains_other 分支判违规
    if confidence <= 0.2 or "无商品主体" in (evidence or ""):
        return MediaVerdict(name=name, verdict=PASS, backend="llm", labels=labels,
                            signals=signals,
                            reason="画面没有可判定的商品主体，本帧不参与定档：%s" % evidence)
    return MediaVerdict(name=name, verdict=WARN, backend="llm", labels=labels,
                        signals=signals,
                        reason="模型没在画面里看到珠宝类商品（置信度 %.2f）：%s"
                               % (confidence, evidence))


# --------------------------------------------------------------------------
# 统一入口
# --------------------------------------------------------------------------

def analyze(items: list, cfg, positive: list = None, forbidden: list = None,
            ai_client=None) -> tuple:
    """对一个作品的媒体列表做视觉分析。

    返回 (verdicts, degraded)：degraded 是降级说明，会写进检测报告。
    """
    backend = str(cfg.get("vision.backend", "heuristic") or "heuristic").lower()
    verdicts, degraded = [], []
    if backend == "off":
        return verdicts, ["视觉分析已关闭（vision.backend=off），仅做文本检测"]
    if not items:
        return verdicts, []

    client = ai_client
    if backend == "llm":
        from . import ai as ai_mod
        client = client or ai_mod.AIClient(cfg)
        if not client.available:
            degraded.append("AI 未就绪（%s），画面改用本地色彩启发式" % client.status_text())
            backend = "heuristic"
    elif client is not None and client.available:
        degraded.append("AI 已启用，但 vision.backend=heuristic：文案走了 AI，"
                        "画面仍用本地色彩判断（想看画面请把 backend 设成 llm）")

    if backend == "heuristic" and not _HAS_IMAGING:
        degraded.append("未安装 Pillow/numpy，视觉分析降级为关闭（pip install pillow numpy）")
        return verdicts, degraded

    has_video = any(item.kind == "video" for item in items)
    budget_key = "video_max_images" if has_video else "vision_max_images"
    budget = int(getattr(client, budget_key, 4)) if backend == "llm" else 10 ** 6
    failures = 0        # 连续失败计数：用来熔断
    media_dir = cfg.ensure_dir("media.media_dir", "reports/media")
    for item in items:
        targets = []
        if item.kind == "video" and item.path:
            frames, reason = media_mod.extract_frames(item.path, media_dir, cfg)
            if reason:
                degraded.append("%s：%s" % (Path(item.path).name, reason))
            targets = frames
        elif item.path:
            targets = [item]

        if backend == "llm":
            if budget <= 0:
                degraded.append("图片数量超过单篇上限，剩余图片未送模型"
                                "（可调 ai.vision_max_images / ai.video_max_images）")
                targets = []
            elif len(targets) > budget:
                targets = targets[:budget]
            budget -= len(targets)
        if not targets:
            continue

        # 同一篇作品的图/帧并发送模型：单张约 3 秒，串行会很慢
        if backend == "llm":
            if len(targets) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
                    batch = list(pool.map(lambda t: llm_verdict(t.path, client), targets))
            else:
                batch = [llm_verdict(targets[0].path, client)]
        else:
            batch = [heuristic_verdict(target.path, cfg) for target in targets]

        for target, verdict in zip(targets, batch):
            if backend == "llm" and verdict.error:   # 模型失败就退回启发式，别留空白
                exhausted = verdict.budget_exhausted
                if exhausted:
                    # 额度用尽 ≠ 模型故障，不触发熔断、也不误导成"模型不支持图片"
                    degraded.append("本次 AI 调用已达上限（ai.max_calls），这张图没看")
                else:
                    failures += 1
                    degraded.append("画面改走本地识别：%s" % verdict.error)
                fallback = heuristic_verdict(target.path, cfg)
                if exhausted:
                    fallback.budget_exhausted = True
                verdict = fallback
                if failures >= 2 and backend == "llm":
                    # 连挂两张就别再试了：可能模型不支持图片
                    backend = "heuristic"
                    degraded.append("模型连续 %d 次失败，本次剩余图片全部改用本地识别"
                                    "（可能是该模型不支持图片）" % failures)
            elif backend == "llm":
                failures = 0
            if target.kind == "frame":
                verdict.kind = "frame"
                verdict.name = "%s@%.0fs" % (Path(item.path).name, target.frame_time)
            verdicts.append(verdict)
    if not verdicts and items:
        degraded.append("没有可分析的图片（可能只拿到视频地址且本机无 ffmpeg）")
    return verdicts, degraded
