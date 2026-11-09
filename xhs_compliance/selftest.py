"""离线自检：把"下载(样例) -> 提取 -> 判定 -> 预警"整条链跑一遍并断言结果。

    python -m xhs_compliance --self-test

不联网、不需要下载器、不需要真实素材，用来验证规则改动没写坏。
"""

from __future__ import annotations

from .config import load_config
from .detect import Detector
from .labels import verdict as cn_verdict
from .models import ALERT, PASS, WARN, MediaItem, NoteContent
from .pipeline import Pipeline, RunOptions
from .rules import RuleSet
from .samples import ensure_samples
from .sources import note_from_payload

# 样例文件 -> (期望结论, 结论里必须出现的关键词)
FIXTURE_CASES = [
    ("note_diamond_ok.json", PASS, ""),
    ("note_gold_violation.json", ALERT, "命中禁止品类词"),
    ("note_mixed_review.json", WARN, "复核"),
    ("note_missing_diamond.json", ALERT, "白名单未达标"),
    ("note_video.json", PASS, ""),
]


def make_note(desc: str, title: str = "", tags=None, kind: str = "图文", media=None) -> NoteContent:
    return NoteContent(note_id="selftest0000000000000001", title=title, desc=desc,
                       tags=list(tags or []), kind=kind, media=list(media or []),
                       source="selftest")


def unit_cases() -> list:
    """(说明, 作品, 期望结论)：纯文本规则用例。"""
    return [
        ("修辞词『黄金比例』不该触发黑名单",
         make_note("钻石吊坠推荐，黄金比例切割更显钻，火彩超强"), PASS),
        ("命中白名单即可通过", make_note("培育钻石裸钻定制，净度VS1，切工3EX"), PASS),
        ("黑名单：钻石帖里出现足金", make_note("钻石戒指 与 足金手镯 一起上新"), ALERT),
        ("18K金是戒托材质，只转人工不判违规", make_note("钻石吊坠，18K金镶嵌更显气质"), WARN),
        ("925银针同理只转人工", make_note("钻石耳钉，925银针防过敏"), WARN),
        ("非珠宝品类：银饰", make_note("培育钻石项链，另赠一条银饰手链"), ALERT),
        ("彩宝/珍珠属于珠宝大类，不判违规",
         make_note("心形红宝石主石，戒臂镶小钻石，另赠珍珠手串"), PASS),
        ("白名单不达标：只谈上新", make_note("夏日上新～今天也要美美哒"), ALERT),
        ("灰名单只提醒不判违规", make_note("一克拉钻戒，铂金材质六爪镶嵌"), WARN),
        ("话题标记里的关键词也算", make_note("#钻石世家[话题]# #培育钻石[话题]# #首饰就要闪闪发光的[话题]#"),
         PASS),
    ]


def vision_cases(samples: dict) -> list:
    cases = []
    if samples.get("gold"):
        media = [MediaItem(kind="image", path=samples["gold"], index=1)]
        cases.append(("视觉启发式：合成金黄图应被标记",
                      make_note("钻石吊坠", media=media), WARN, "gold_ratio"))
    if samples.get("diamond"):
        media = [MediaItem(kind="image", path=samples["diamond"], index=1)]
        cases.append(("视觉启发式：合成钻石图不应误报",
                      make_note("钻石吊坠", media=media), PASS, ""))
    return cases


def _format(ok: bool, name: str, detail: str = "") -> str:
    return "  [%s] %s%s" % ("通过" if ok else "失败", name, ("  <- %s" % detail) if detail and not ok else "")


def run(config_path: str = None, rules_path: str = None) -> int:
    live_cfg = load_config(config_path)          # 真实配置，只用来报告 AI 状态
    cfg = load_config(config_path)
    if rules_path:
        cfg.set("rules.file", rules_path)
    cfg.set("detect.expect", "diamond")
    cfg.set("notify.log_dir", "reports/selftest")
    cfg.set("notify.alarm_dir", "alarms/selftest")
    cfg.set("notify.dedup_state", "state/selftest_seen.json")
    cfg.set("notify.console", False)
    # 自检必须可复现：固定关掉 AI、视觉走本地启发式（否则结论会随模型和额度变化）
    cfg.set("ai.enabled", False)
    cfg.set("vision.backend", "heuristic")
    rules = RuleSet.load(cfg.resolve("rules.file"))

    print("=" * 72)
    print("自检 1/3  规则引擎单元用例（品类=%s，规则=%s）" % (cfg.get("detect.expect"), rules.source))
    print("=" * 72)
    text_detector = Detector(cfg, rules, run_vision=False)
    failures = []
    for name, note, expected in unit_cases():
        result = text_detector.check(note)
        ok = result.verdict == expected
        print(_format(ok, name, "期望 %s，实际 %s（%s）"
                      % (expected, result.verdict, "；".join(result.reasons))))
        if not ok:
            failures.append(name)

    # 免检账号：做黄金业务的门店，发足金不算违规
    gold_shop = make_note("999足金古法金手镯，克重计价，今日金价更新")
    gold_shop.author_name = "振金行黄金直销店Linda"
    result = text_detector.check(gold_shop)
    ok = result.verdict == PASS
    print(_format(ok, "黄金门店账号发足金 → 通过",
                  "实际 %s（%s）" % (cn_verdict(result.verdict), "；".join(result.reasons))))
    if not ok:
        failures.append("黄金门店账号发足金")

    auto_cfg = load_config(config_path)
    auto_cfg.set("detect.expect", "auto")
    auto_detector = Detector(auto_cfg, rules, run_vision=False)
    for name, note, expected in [("auto 模式：整帖黄金应跨品类告警",
                                  make_note("足金手镯 999足金 古法金工艺"), ALERT)]:
        result = auto_detector.check(note)
        ok = result.verdict == expected
        print(_format(ok, name, "期望 %s，实际 %s（%s）"
                      % (expected, result.verdict, "；".join(result.reasons))))
        if not ok:
            failures.append(name)

    print()
    print("=" * 72)
    print("自检 2/3  视觉链路（合成样例图）")
    print("=" * 72)
    samples = ensure_samples(cfg.root / "fixtures" / "samples")
    if not samples.get("gold"):
        print("  [跳过] 未安装 Pillow/numpy，无法生成合成样例（文本链路不受影响）")
    vision_detector = Detector(cfg, rules, run_vision=True)
    for name, note, expected, signal in vision_cases(samples):
        result = vision_detector.check(note)
        flagged = [m for m in result.media if m.verdict != PASS]
        ok = result.verdict == expected or (expected == WARN and bool(flagged))
        detail = "媒体结论 %s" % [(m.name, cn_verdict(m.verdict), m.signals.get("gold_ratio"))
                                  for m in result.media]
        print(_format(ok, name, detail))
        if not ok:
            failures.append(name)

    print()
    print("=" * 72)
    print("自检 3/3  端到端（跑内置样例，作品 -> 判定 -> 预警落盘）")
    print("=" * 72)
    options = RunOptions(targets=[], download=True, notify=False, console=False,
                         quiet=True, summary=False)
    options.targets = ["fixture:%s" % name for name, _, _ in FIXTURE_CASES]
    pipeline = Pipeline(cfg, rules, options)
    payload = pipeline.run()
    by_id = {result.note.note_id: result for result in payload["results"]}
    for name, expected, keyword in FIXTURE_CASES:
        note_file = "fixture:" + name
        matched = [r for r in payload["results"] if r.note.source == note_file]
        if not matched:
            print(_format(False, name, "没有产出检测结果"))
            failures.append(name)
            continue
        result = matched[0]
        reasons = "；".join(result.reasons)
        ok = result.verdict == expected and (not keyword or keyword in reasons)
        print(_format(ok, "%s → %s" % (name, cn_verdict(result.verdict)),
                      "期望 %s%s，实际 %s" % (cn_verdict(expected),
                                              ("含『%s』" % keyword) if keyword else "",
                                              reasons)))
        if not ok:
            failures.append(name)
        if name == "note_gold_violation.json":
            flagged = [m for m in result.media if m.verdict != PASS]
            skipped = any("本次不看画面" in r for r in result.reasons)
            print("         该样例的媒体异常数：%d（命中黑名单硬证据时按设计跳过画面）"
                  % len(flagged))
            if not flagged and not skipped:
                failures.append("note_gold_violation.json 既没做画面分析也没说明原因")

    print()
    print("=" * 72)
    print("预警样例（就是推给企业微信/钉钉的那段文字）")
    print("=" * 72)
    violation = next((r for r in payload["results"] if r.verdict == ALERT), None)
    if violation is not None:
        print(pipeline.alerter.render_markdown(violation))

    print()
    # AI 状态只报告，不参与断言：自检固定跑"关键词 + 本地视觉"的确定性路径
    from . import ai as ai_mod
    print("AI 当前配置：%s（自检不调用模型，结论可复现）"
          % ai_mod.AIClient(live_cfg).status_text())
    if failures:
        print("自检结果：失败 %d 项 -> %s" % (len(failures), "，".join(failures)))
        return 1
    print("自检结果：全部通过（规则引擎 / 视觉 / 端到端预警链路）")
    return 0
