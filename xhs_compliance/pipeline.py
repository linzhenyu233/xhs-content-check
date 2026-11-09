"""编排：下载 -> 内容提取（图文/视频帧） -> 判定 -> 预警输出。

一个作品的处理链：

    Loader 取作品数据（真机 / 本地库 / 本地目录 / 样例）
        -> media.collect_for_note  定位本地图片视频，缺失时兜底下载
        -> vision.extract_frames   视频抽帧（无 ffmpeg 时降级，只算文本）
        -> detect.Detector.check   文本规则 + 视觉结论融合
        -> alert.Alerter.emit      控制台 / 日志 / 企业微信 / 钉钉
"""

from __future__ import annotations

import time

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import labels, media
from .alert import Alerter
from .detect import Detector
from .models import PASS, NoteContent
from .rules import RuleSet
from .sources import Loader, SourceError, attach_media


@dataclass
class RunOptions:
    targets: list = field(default_factory=list)
    expect: str = ""            # 覆盖 config 里的 detect.expect（diamond/gold/auto）
    download: bool = True
    skip: bool = False
    notify: bool = True
    console: bool = True
    vision: bool = True
    ai: bool = True             # 是否允许 AI 复核（还要 config 里 ai.enabled=true）
    limit: int = 0
    workers: int = 0            # 并发线程数，0=取配置 run.workers
    quiet: bool = False         # 不打逐条进度
    summary: bool = True        # 打结尾汇总
    export_meta: dict = field(default_factory=dict)   # {url: ExportItem}，来自蒲公英导出表
    on_result: object = None    # 每检测完一条就回调一次（用于"逐条记账"，中断也不丢）


class Pipeline:
    def __init__(self, cfg, rules, options: RunOptions = None, echo=None):
        self.cfg = cfg
        self.rules = rules
        self.options = options or RunOptions()
        self.echo = echo or (lambda text: print(text, flush=True))
        if self.options.expect:
            self.cfg.set("detect.expect", self.options.expect)
        self.loader = Loader(cfg, download=self.options.download, skip=self.options.skip)
        self.loader.echo = self.echo
        self.loader.export_meta = dict(self.options.export_meta)
        self.detector = Detector(cfg, rules, run_vision=self.options.vision,
                                 run_ai=self.options.ai)
        self.alerter = Alerter(cfg, notify=self.options.notify, console=self.options.console)

    # ---------- 单条 ----------

    def prepare(self, note: NoteContent) -> NoteContent:
        """补齐媒体：样例自带媒体就用自带的，否则去本地目录找。"""
        if note.media:
            return note
        try:
            items = media.collect_for_note(note, self.cfg, allow_download=self.options.download)
        except Exception as exc:  # noqa: BLE001 - 媒体拿不到不该中断检测
            if not self.options.quiet:
                self.echo("[warn] 媒体定位失败：%r" % exc)
            return note
        # 有下载地址却一张都没拿到：以前是静默跳过，导致整条只能按文案判定
        # （"复古黄金婚戒"就是这么被误判的），这里明确提示出来。
        if not items and note.media_urls and not self.options.quiet:
            self.echo("[warn] %s 的 %d 个媒体地址都没下载成功，本条只能按文案判定"
                      "（画面证据缺失）" % (note.note_id, len(note.media_urls)))
        return attach_media(note, items)

    def check_one(self, note: NoteContent):
        note = self.prepare(note)
        return self.detector.check(note)

    # ---------- 全流程 ----------

    def _analyze(self, note: NoteContent) -> tuple:
        """取数补媒体 + 判定，返回 (结果, 计时)。可并发调用（不写文件、不打屏）。"""
        t0 = time.time()
        note = self.prepare(note)
        t1 = time.time()
        result = self.detector.check(note)
        return result, {"取数": round(t1 - t0, 1), "判定": round(time.time() - t1, 1)}

    def run(self) -> dict:
        started = time.time()
        workers = max(1, int(self.options.workers or self.cfg.get("run.workers", 1) or 1))
        notes = self.loader.load(self.options.targets, limit=self.options.limit,
                                 workers=workers)
        results, errors = [], list(self.loader.errors)
        pushed, suppressed = [], 0
        for failure in self.loader.errors:
            self.echo("[取数失败] %s -> %s" % (failure["target"], failure["error"]))

        if workers > 1 and len(notes) > 1:
            # 并发跑"取数+判定"，但落盘/推送/记账仍按顺序单线程做，避免文件写冲突
            if not self.options.quiet:
                self.echo("并发处理中（%d 线程，共 %d 条）…" % (workers, len(notes)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [(note, pool.submit(self._analyze, note)) for note in notes]
                for note, future in futures:
                    try:
                        result, timing = future.result()
                    except Exception as exc:  # noqa: BLE001 - 单条失败不影响整体
                        errors.append({"note_id": note.note_id, "error": repr(exc)})
                        self.echo("[error] %s 检测失败：%r" % (note.note_id, exc))
                        continue
                    result.stats["timing"] = timing
                    results.append(result)
            for result in results:
                info = self.alerter.emit(result)
                pushed.extend(info.get("channels") or [])
                suppressed += 1 if info.get("suppressed") else 0
                if callable(self.options.on_result):
                    try:
                        self.options.on_result(result)
                    except Exception as exc:  # noqa: BLE001
                        self.echo("[warn] 结果回调失败：%r" % exc)
        else:
            for note in notes:
                try:
                    if not self.options.quiet:
                        self.echo("→ 检测 %s（%s）媒体 %d 项"
                                  % (note.note_id, labels.source(note.source), len(note.media)))
                    result, timing = self._analyze(note)
                    result.stats["timing"] = timing
                except Exception as exc:  # noqa: BLE001 - 单条失败不影响整体
                    errors.append({"note_id": note.note_id, "error": repr(exc)})
                    if not self.options.quiet:
                        self.echo("[error] %s 检测失败：%r" % (note.note_id, exc))
                    continue
                info = self.alerter.emit(result)
                pushed.extend(info.get("channels") or [])
                suppressed += 1 if info.get("suppressed") else 0
                results.append(result)
                if callable(self.options.on_result):
                    try:
                        self.options.on_result(result)
                    except Exception as exc:  # noqa: BLE001 - 记账失败不该中断检测
                        self.echo("[warn] 结果回调失败：%r" % exc)

        self.alerter.flush_state()
        ai_client = getattr(self.detector, "ai", None)
        if ai_client is not None:
            ai_client.flush_cache()
            if ai_client.calls or ai_client.cache_hits:
                self.echo("AI 使用：调用 %d 次 ｜ 命中缓存 %d 次 ｜ 约 %d tokens"
                          % (ai_client.calls, ai_client.cache_hits,
                             ai_client.prompt_tokens + ai_client.completion_tokens))
        counts = {PASS: 0, "WARN": 0, "ALERT": 0}
        for result in results:
            counts[result.verdict] = counts.get(result.verdict, 0) + 1
        elapsed = time.time() - started
        payload = {"results": results, "errors": errors, "counts": counts, "elapsed": elapsed}
        if self.options.summary:
            for line in self.alerter.summary_lines(counts, elapsed):
                self.echo(line)
            hints = [r for r in results if r.copy_hint]
            if hints:
                self.echo("文案建议修改：%d 条（结论仍为通过，只是文案与实际商品不符）" % len(hints))
                for result in hints[:10]:
                    self.echo("  - %s  %s  %s"
                              % (result.note.note_id, (result.note.author_name or "-")[:12],
                                 result.copy_hint[:80]))
                if len(hints) > 10:
                    self.echo("  …… 其余 %d 条略（明细见日志的 copy_hint 字段）" % (len(hints) - 10))
            if errors:
                self.echo("有 %d 条检测失败（详见上面日志）" % len(errors))
            if pushed:
                self.echo("推送结果：%s" % "、".join(pushed))
            if suppressed:
                self.echo("（%d 条命中去重账本，本次没有重复推送）" % suppressed)
        return payload


def build(cfg, options: RunOptions):
    """按配置装载规则并构建流水线。"""
    rules_path = cfg.resolve("rules.file", "config/rules.yaml")
    rules = RuleSet.load(rules_path)
    return Pipeline(cfg, rules, options)
