"""控制台菜单：不用记命令，点数字就行。

    python -m xhs_compliance.menu        # 或双击 run_menu.bat

菜单项和命令行一一对应，只是把参数变成了问答：

    1 每日巡检      = --inbox
    2 预览链接      = --inbox --list-inbox
    3 检查单条笔记  = <链接>
    4 本地巡检      = --all-local
    5 今日汇总      = 当天全部检查记录（表格，可一键推送）
    6 当前规则      = --list-rules
    7 程序自检      = --self-test
    8 打开文件夹    = 资源管理器
    9 设置          = 写进 config/local.json（不改 app.yaml 的注释）

纯标准库实现，不额外装依赖；窗口大小建议 100x30 以上。
"""

from __future__ import annotations

import json
import os
import sys
import time

from datetime import datetime, timedelta
from pathlib import Path

# 允许"直接运行本文件"（双击 / PyCharm 右键 Run / python xhs_compliance\menu.py）：
# 相对导入需要包上下文，这里把项目根目录挂到 sys.path 并补上 __package__。
if __package__ in (None, ""):  # pragma: no cover - 只在直接执行时生效
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "xhs_compliance"

from . import __version__, ai as ai_mod, inbox, labels, pgy, selftest
from .config import load_config, save_local
from .models import ALERT, PASS, WARN
from .pipeline import Pipeline, RunOptions
from .rules import RuleSet
from .sources import XhsDownloaderClient
from .textutil import setup_console_encoding

BAR = "=" * 64
THIN = "-" * 64
CATEGORY_CHOICES = [("1", "diamond", "钻石 / 培育钻石（公司主营，默认）"),
                    ("2", "auto", "自动判断品类并抓跨品类"),
                    ("3", "gold", "对照：黄金 / 足金"),
                    ("4", "colored_gem", "对照：彩宝 / 翡翠玉石")]
VISION_CHOICES = [("1", "heuristic", "本地色彩启发式（默认，免费）"),
                  ("2", "llm", "多模态大模型（更准，需要 Key）"),
                  ("3", "off", "不做视觉，只看文字")]


class ConsoleMenu:
    def __init__(self, config_path: str = None):
        self.config_path = config_path
        self.cfg = load_config(config_path)
        self.rules = RuleSet.load(self.cfg.resolve("rules.file"))
        self._stats = None
        self._ai_key = None
        self._ai_text = ""
        self.quit = False

    def ai_usage_text(self) -> str:
        """首页显示一行 AI 用量（读 state/ai_usage.json）。"""
        try:
            used = ai_mod.load_usage(self.cfg.resolve("ai.usage_file", "state/ai_usage.json"))
            days = used.get("days") or {}
            if not days:
                return ""
            total = sum(int(d.get("prompt") or 0) + int(d.get("completion") or 0)
                        for d in days.values())
            calls = sum(int(d.get("calls") or 0) for d in days.values())
            quota = int(self.cfg.get("ai.quota_tokens", 1000000) or 1000000)
            percent = (total * 100.0 / quota) if quota else 0
            return ("累计 %s 次调用 · %s tokens · 已用 %.1f%%（额度 %s）"
                    % (calls, format(total, ","), percent, format(quota, ",")))
        except Exception:
            return ""

    def ai_status(self) -> str:
        """AI 状态（带缓存，避免每次重画界面都去读缓存文件）。"""
        key = (bool(self.cfg.get("ai.enabled")), str(self.cfg.get("ai.mode")),
               bool(self.cfg.get("ai.api_key")), str(self.cfg.get("ai.model")))
        if self._ai_key != key:
            self._ai_text = ai_mod.AIClient(self.cfg).status_text()
            self._ai_key = key
        return self._ai_text

    # ------------------------------------------------------------------
    # 基础输出
    # ------------------------------------------------------------------

    @staticmethod
    def clear() -> None:
        os.system("cls" if os.name == "nt" else "clear")

    @staticmethod
    def say(text: str = "") -> None:
        print(text, flush=True)

    def pause(self, hint: str = "按回车返回菜单…") -> None:
        try:
            input("\n" + hint)
        except (EOFError, KeyboardInterrupt):
            self.quit = True

    @staticmethod
    def _clean(text: str) -> str:
        """去掉 BOM / 零宽字符 / 首尾空白。

        真实场景：从微信/表格复制链接时经常带不可见字符，
        管道重定向时 PowerShell 也可能塞 BOM，不清掉会导致"选项匹配不上"。
        """
        if not text:
            return ""
        for junk in ("\ufeff", "\u200b", "\u200c", "\u200d", "\u2060"):
            text = text.replace(junk, "")
        return text.strip()

    def ask(self, prompt: str, default: str = "") -> str:
        try:
            raw = self._clean(input(prompt))
        except EOFError:
            # 从 IDE 的 Run 窗口 / 管道 / 已关闭的输入流运行时，input() 会直接 EOF，
            # 以前表现成"执行完自己退了"，什么都没提示，很难排查。
            self.say("\n[提示] 输入流已关闭（当前窗口不支持交互输入）。")
            self.say("       请关掉本窗口，双击项目根目录的 run_menu.bat 使用菜单。")
            self.quit = True
            return ""
        except KeyboardInterrupt:
            self.quit = True
            return ""
        return raw or default

    def confirm(self, prompt: str, default: bool = True) -> bool:
        raw = self.ask("%s [%s] " % (prompt, "Y/n" if default else "y/N"), "")
        if self.quit:
            return False
        if not raw:
            return default
        return raw.lower() in ("y", "yes", "是", "1", "ok")

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------

    def inbox_dir(self) -> Path:
        return self.cfg.resolve("inbox.dir", "inbox")

    def inbox_state_path(self) -> Path:
        return self.cfg.resolve("inbox.state", "state/inbox_seen.json")

    def inbox_stats(self, refresh: bool = False) -> dict:
        if self._stats is not None and not refresh:
            return self._stats
        try:
            _, stats = inbox.collect(self.inbox_dir(), self.inbox_state_path(), recheck=False,
                                     since_days=int(self.cfg.get("inbox.since_days", 0) or 0))
            self._stats = stats
        except Exception as exc:  # noqa: BLE001
            self._stats = {"files": 0, "unique": 0, "new": 0, "rows": 0,
                           "skipped": 0, "error": str(exc)}
        return self._stats

    def ledger_counts(self) -> tuple:
        box = inbox.load_state(self.inbox_state_path())
        seen = inbox.load_state(self.cfg.resolve("notify.dedup_state", "state/seen.json"))
        return len(box.get("notes") or {}), len(seen or {})

    def today_counts(self) -> tuple:
        day = datetime.now().strftime("%Y%m%d")
        return (self._count_lines(self.cfg.resolve("notify.log_dir", "reports")
                                  / ("scan-%s.jsonl" % day)),
                self._count_lines(self.cfg.resolve("notify.alarm_dir", "alarms")
                                  / ("alarm-%s.jsonl" % day)))

    @staticmethod
    def _count_lines(path) -> int:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                return sum(1 for line in handle if line.strip())
        except Exception:
            return 0

    def downloader_client(self) -> XhsDownloaderClient:
        return XhsDownloaderClient(base=str(self.cfg.get("downloader.api_base")),
                                   timeout=4, cookie=self.cfg.cookie_explicit(),
                                   token=str(self.cfg.get("downloader.api_token") or ""))

    def downloader_online(self) -> bool:
        return self.downloader_client().ping()

    def ensure_downloader(self) -> bool:
        """真机取数前确认下载器在跑；不在就问一句并帮忙启动。"""
        if self.downloader_online():
            return True
        self.say("\n[提示] 下载器（XHS-Downloader）没在运行，取不到新笔记。")
        if not self.confirm("现在启动它？（会弹出一个黑窗口，检测期间别关）", True):
            return False
        bat = self.cfg.resolve("downloader.start_bat")
        try:
            os.startfile(str(bat))
        except Exception as exc:  # noqa: BLE001
            self.say("[错误] 自动启动失败：%r" % exc)
            self.say("请手动双击：%s" % bat)
            return False
        self.say("启动中，请稍候…")
        for _ in range(20):
            time.sleep(1.5)
            if self.downloader_online():
                self.say("[OK] 下载器已就绪。")
                return True
        self.say("[警告] 等了 30 秒还没起来，请看一下那个黑窗口有没有报错。")
        return False

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------

    def render(self) -> None:
        self.clear()
        stats = self.inbox_stats()
        done, pushed = self.ledger_counts()
        scanned, alarms = self.today_counts()
        online = self.downloader_online()
        category = self.rules.category(str(self.cfg.get("detect.expect", "diamond")))

        self.say(BAR)
        self.say("        小红书内容合规检测预警 · 控制台    v%s" % __version__)
        self.say(BAR)
        self.say(" 收件箱  %s" % self.inbox_dir())
        if stats.get("error"):
            self.say("         [读出失败] %s" % stats["error"])
        else:
            self.say("         共 %d 个文件 · 本批次 %d 个 · 待检测 %d 条"
                     % (stats.get("all_files", 0), stats.get("files", 0), stats.get("new", 0)))
        self.say(" 下载器  %s  %s"
                 % ("[运行中]" if online else "[未启动]", self.cfg.get("downloader.api_base")))
        self.say(" 规则    %s（白名单 %d · 黑名单 %d）"
                 % (category.label, len(category.positive), len(category.forbidden)))
        self.say(" AI      %s" % self.ai_status())
        usage = self.ai_usage_text()
        if usage:
            self.say(" 用量    %s" % usage)
        self.say(" 账本    已检测 %d 条 · 已推送 %d 条 ｜ 今日扫描 %d 条 · 预警 %d 条"
                 % (done, pushed, scanned, alarms))
        self.say(THIN)
        self.say("  1  每日巡检（读蒲公英导出，只查新增）      <- 每天点这个")
        self.say("  2  预览导出文件里的链接（不检测）")
        self.say("  3  检查单条笔记（粘贴链接）")
        self.say("  4  巡检本地已下载内容")
        self.say("  5  今日汇总（全部记录，可推送）")
        self.say("  6  查看当前规则")
        self.say("  7  程序自检")
        self.say("  8  打开常用文件夹")
        self.say("  9  设置")
        self.say("  0  退出")
        self.say(THIN)

    # ------------------------------------------------------------------
    # 1. 每日巡检
    # ------------------------------------------------------------------

    def action_daily(self) -> None:
        self.clear()
        self.say(BAR)
        self.say(" 1. 每日巡检：读蒲公英导出，只检测新增笔记")
        self.say(BAR)
        if not self.ensure_downloader():
            self.pause()
            return
        try:
            items, stats = inbox.collect(self.inbox_dir(), self.inbox_state_path(),
                                         recheck=False, echo=self.say)
        except Exception as exc:  # noqa: BLE001
            self.say("[错误] 读取收件箱失败：%s" % exc)
            self.pause()
            return

        self.say("")
        if stats["kept_files"]:
            self.say("本次批次：%s" % "、".join(stats["kept_files"]))
        if stats["skipped_files"]:
            self.say("已跳过旧表：%s" % "、".join(stats["skipped_files"]))
        self.say("本批 %d 行 ｜ %d 条唯一笔记 ｜ 没检测过 %d ｜ 已检测跳过 %d"
                 % (stats["rows"], stats["unique"], stats["new"], stats["skipped"]))
        if stats.get("date_min"):
            self.say("发布日期：%s ~ %s" % (stats["date_min"], stats["date_max"]))
        if not items:
            self.say("\n今天没有新的笔记需要检测。")
            self._stats = None
            self.pause()
            return

        self.say("")
        self.say("本次检测 %d 条，预计约 %d 分钟（每条 7~10 秒，含下载图片），现在开始…"
                 % (len(items), max(1, round(len(items) * 8 / 60))))
        for line in inbox.describe(items, limit=5):
            self.say(line)
        if len(items) > 5:
            self.say("      …… 其余 %d 条略" % (len(items) - 5))
        self.say("")

        def mark(result):
            # 逐条记账：中途中断也不会让已检测的笔记下次重跑
            inbox.mark_processed(self.inbox_state_path(), [result.note.note_id], stats["names"])

        options = RunOptions(
            targets=[item.url for item in items],
            export_meta={item.url: item for item in items},
            download=True, notify=True, console=True, quiet=False, summary=True,
            on_result=mark)
        # 批量时只打印预警块，PASS 的明细留在日志里，避免刷屏
        self.cfg.set("notify.console_mode", "flagged")
        try:
            payload = Pipeline(self.cfg, self.rules, options, echo=self.say).run()
        except Exception as exc:  # noqa: BLE001
            self.say("[错误] 运行失败：%r" % exc)
            self.pause()
            return
        finally:
            self.cfg.set("notify.console_mode", "all")

        checked = [result.note.note_id for result in payload["results"]]
        inbox.mark_processed(self.inbox_state_path(), checked, stats["names"])
        failed = len(payload["errors"])
        if not failed:
            # 整批成功才推进批次水位：下次不会再把这份表当成新表
            inbox.mark_batch(self.inbox_state_path(), stats["newest"])
        self._stats = None
        self.say("")
        if failed:
            self.say("本次检测 %d 条，失败 %d 条。有失败时这份表下次还会重来，只补没查过的。"
                     % (len(checked), failed))
        else:
            self.say("本次检测 %d 条，全部完成。明天导出新表丢进 inbox 再点 1 即可。"
                     % len(checked))
        if payload["counts"].get(ALERT):
            self.say("有 %d 条违规预警，详见 5 号菜单 / alarms 目录。" % payload["counts"][ALERT])
        self.pause()

    # ------------------------------------------------------------------
    # 2. 预览链接
    # ------------------------------------------------------------------

    def action_preview(self) -> None:
        self.clear()
        self.say(BAR)
        self.say(" 2. 预览导出文件里的链接（不检测，用来核对解析对不对）")
        self.say(BAR)
        try:
            items, stats = inbox.collect(self.inbox_dir(), self.inbox_state_path(),
                                         recheck=True, echo=self.say)
        except Exception as exc:  # noqa: BLE001
            self.say("[错误] 读取收件箱失败：%s" % exc)
            self.pause()
            return
        self.say("")
        if not items:
            self.say("没解析到任何链接。检查 inbox 里是否有蒲公英导出的 xlsx。")
        else:
            for line in inbox.describe(items):
                self.say(line)
            self.say("")
            self.say("合计 %d 条（%d 个文件）。" % (len(items), stats["files"]))
        self.pause()

    # ------------------------------------------------------------------
    # 3. 单条笔记
    # ------------------------------------------------------------------

    def action_single(self) -> None:
        self.clear()
        self.say(BAR)
        self.say(" 3. 检查单条笔记")
        self.say(BAR)
        self.say("把小红书笔记链接贴进来；整段分享文案也行（会自动提取链接）。")
        raw = self.ask("\n链接：")
        if self.quit or not raw:
            return
        urls = pgy.extract_urls(raw)
        if not urls and raw.lower().startswith("http"):
            urls = [raw]
        if not urls:
            self.say("[错误] 没识别出链接，请重新复制一次分享链接。")
            self.pause()
            return
        url = urls[0]
        self.say("\n目标：%s" % url.split("?")[0])
        if not self.ensure_downloader():
            self.pause()
            return
        options = RunOptions(targets=[url], download=True, notify=True,
                             console=True, quiet=False, summary=True)
        self.say("")
        payload = Pipeline(self.cfg, self.rules, options, echo=self.say).run()
        self.say("")
        if payload["errors"]:
            self.say("取数失败，见上面的原因。")
        elif payload["results"]:
            result = payload["results"][0]
            self.say("结论：%s" % result.verdict)
        self.pause()

    # ------------------------------------------------------------------
    # 4. 本地巡检
    # ------------------------------------------------------------------

    def action_local(self) -> None:
        self.clear()
        self.say(BAR)
        self.say(" 4. 巡检本地已下载内容（不联网，不需要下载器）")
        self.say(BAR)
        self.say("")
        options = RunOptions(targets=["local:all"], download=False, notify=True,
                             console=True, quiet=False, summary=True)
        self.cfg.set("notify.console_mode", "flagged")
        try:
            payload = Pipeline(self.cfg, self.rules, options, echo=self.say).run()
        finally:
            self.cfg.set("notify.console_mode", "all")
        if not payload["results"] and not payload["errors"]:
            self.say("\n本地还没有已下载的作品。")
        self.pause()

    # ------------------------------------------------------------------
    # 5. 今日汇总（当天全部记录）
    # ------------------------------------------------------------------

    def action_alarms(self) -> None:
        self.clear()
        self.say(BAR)
        self.say(" 5. 今日汇总（当天全部检查记录，可直接推送）")
        self.say(BAR)
        from . import daily
        day = daily.normalize_day("")
        records = daily.merge_latest(daily.load_records(self.cfg, day))
        summary = daily.summarize(records)
        self.say("")
        self.say("日期：%s" % day)
        self.say("共 %d 条 ｜ 违规 %d ｜ 警告 %d ｜ 通过 %d"
                 % (summary["total"], summary["alert"],
                    summary["warn"], summary["pass"]))
        if not records:
            self.say("\n今天还没有检查记录（先跑 1 号菜单做巡检）。")
            self.pause()
            return
        self.say("")
        self.say("%-4s %-5s %-34s %s" % ("序号", "状态", "作品", "违规类型 / 原因"))
        self.say(THIN)
        for index, record in enumerate(records, start=1):
            row = daily.row_of(record)
            self.say("%-4s %-5s %-34s %s"
                     % (index, row["verdict_cn"], row["title"][:16], row["type"][:40]))
        self.say("")
        self.say("完整表格：%s" % (daily.daily_dir(self.cfg) / ("%s.md" % day)))
        if self.confirm("现在把这份汇总推送到钉钉/企业微信？", False):
            result = daily.push(self.cfg, day, force=True, echo=self.say)
            self.say("推送：%s" % ("、".join(result.get("channels") or []) or "未发送"))
            if result.get("error"):
                self.say("[warn] %s" % result["error"])
        self.pause()

    # ------------------------------------------------------------------
    # 6. 规则 / 7. 自检
    # ------------------------------------------------------------------

    def action_rules(self) -> None:
        self.clear()
        self.say(BAR)
        self.say(" 6. 当前生效的关键词规则")
        self.say(BAR)
        self.say("规则文件：%s" % self.rules.source)
        self.say("改完保存即生效（下次运行），不用重启。")
        self.say("")
        for line in self.rules.describe():
            self.say(line)
        self.pause()

    def action_selftest(self) -> None:
        self.clear()
        code = selftest.run(self.config_path)
        if code == 0:
            self.say("\n自检通过。")
        else:
            self.say("\n自检有失败项，请把上面的输出发给技术同学。")
        self.pause()

    # ------------------------------------------------------------------
    # 8. 打开文件夹
    # ------------------------------------------------------------------

    def action_open(self) -> None:
        while not self.quit:
            self.clear()
            self.say(BAR)
            self.say(" 8. 打开常用文件夹")
            self.say(BAR)
            self.say("  1  收件箱（蒲公英导出文件丢这里）")
            self.say("  2  今日报告 reports")
            self.say("  3  今日预警 alarms")
            self.say("  4  配置文件 config")
            self.say("  5  项目根目录")
            self.say("  0  返回")
            self.say(THIN)
            choice = self.ask("请选择：")
            if self.quit or choice in ("0", ""):
                return
            day = datetime.now().strftime("%Y%m%d")
            targets = {
                "1": self.inbox_dir(),
                "2": self.cfg.resolve("notify.log_dir", "reports"),
                "3": self.cfg.resolve("notify.alarm_dir", "alarms"),
                "4": self.cfg.root / "config",
                "5": self.cfg.root,
            }
            path = targets.get(choice)
            if path is None:
                continue
            if choice == "3":
                markdown = path / ("alarm-%s.md" % day)
                if markdown.exists():
                    path = markdown
            if not Path(path).suffix:              # 目录：不存在就先建出来
                Path(path).mkdir(parents=True, exist_ok=True)
            try:
                os.startfile(str(path))
            except Exception as exc:  # noqa: BLE001
                self.say("[错误] 打不开 %s：%r" % (path, exc))
                self.pause()

    # ------------------------------------------------------------------
    # 9. 设置
    # ------------------------------------------------------------------

    def action_settings(self) -> None:
        while not self.quit:
            self.clear()
            category = labels.category(self.cfg.get("detect.expect"))
            vision = labels.backend(self.cfg.get("vision.backend"))
            wecom = "已配置" if self.cfg.get("notify.wecom_webhook") else "未配置"
            ding = "已配置" if self.cfg.get("notify.dingtalk_webhook") else "未配置"
            if self.cfg.get("notify.dingtalk_webhook") and self.cfg.get("notify.dingtalk_secret"):
                ding += "（加签）"
            console_mode = "只显示预警" if str(self.cfg.get("notify.console_mode")) == "flagged" else "全部显示"
            self.say(BAR)
            self.say(" 9. 设置（保存到 config/local.json，不会改动 app.yaml 的注释）")
            self.say(BAR)
            self.say("  1  期望品类           当前：%s" % category)
            self.say("  2  视觉识别           当前：%s" % vision)
            self.say("  3  企业微信机器人     当前：%s" % wecom)
            self.say("  4  钉钉机器人         当前：%s" % ding)
            self.say("  5  批量时的屏幕输出   当前：%s" % console_mode)
            self.say("  6  AI 复核（大模型看图/看文案）  当前：%s"
                     % ("已启用" if self.cfg.get("ai.enabled") else "未启用"))
            self.say("  7  清空收件箱账本（下次把所有笔记重新检测一遍）")
            self.say("  8  清空预警去重账本（允许同一条重复推送）")
            self.say("  0  返回")
            self.say(THIN)
            choice = self.ask("请选择：")
            if self.quit or choice in ("0", ""):
                return
            if choice == "1":
                self._pick("期望品类", CATEGORY_CHOICES, "detect.expect")
            elif choice == "2":
                self._pick("视觉识别", VISION_CHOICES, "vision.backend")
            elif choice == "3":
                self._set_webhook("notify.wecom_webhook", "企业微信机器人 Webhook 地址")
            elif choice == "4":
                self._set_webhook("notify.dingtalk_webhook", "钉钉机器人 Webhook 地址")
                self._set_webhook("notify.dingtalk_secret",
                                  "钉钉机器人「加签」Secret（SEC 开头；安全设置没勾加签就留空）",
                                  prompt="Secret：")
            elif choice == "5":
                current = str(self.cfg.get("notify.console_mode"))
                new = "all" if current == "flagged" else "flagged"
                save_local({"notify.console_mode": new})
                self.cfg = load_config(self.config_path)
                self.say("已改为：%s" % ("只显示预警" if new == "flagged" else "全部显示"))
                time.sleep(0.8)
            elif choice == "6":
                self._settings_ai()
            elif choice == "7":
                if self.confirm("清空后下次会把导出文件里所有笔记重跑一遍，确定？", False):
                    inbox.save_state(self.inbox_state_path(), {})
                    self._stats = None
                    self.say("已清空收件箱账本。")
                    time.sleep(1)
            elif choice == "8":
                if self.confirm("清空后同一条违规会重新推送，确定？", False):
                    path = self.cfg.resolve("notify.dedup_state", "state/seen.json")
                    inbox.save_state(path, {})
                    self.say("已清空预警去重账本。")
                    time.sleep(1)

    def _pick(self, title: str, choices: list, dotted: str) -> None:
        self.say("")
        for key, value, label in choices:
            self.say("  %s  %s" % (key, label))
        choice = self.ask("\n选择 %s：" % title)
        mapping = {key: value for key, value, _ in choices}
        if choice not in mapping:
            self.say("没有这个选项。")
            time.sleep(0.8)
            return
        save_local({dotted: mapping[choice]})
        self.cfg = load_config(self.config_path)
        self.say("已保存：%s = %s" % (dotted, mapping[choice]))
        time.sleep(0.8)

    def _set_webhook(self, dotted: str, title: str, prompt: str = "地址：") -> None:
        self.say("")
        self.say("粘贴%s（留空=清空该渠道）：" % title)
        value = self.ask(prompt)
        if self.quit:
            return
        save_local({dotted: value.strip()})
        self.cfg = load_config(self.config_path)
        self.say("已保存。" if value.strip() else "已清空该渠道。")
        time.sleep(0.8)

    def _settings_ai(self) -> None:
        while not self.quit:
            self.clear()
            self.say(BAR)
            self.say(" 设置 · AI 复核")
            self.say(BAR)
            self.say(" 当前：%s" % self.ai_status())
            self.say("")
            self.say(" AI 只做“复核”：关键词是硬规则，AI 负责把拿不准的改判、")
            self.say(" 并看画面和图上文字。没配 Key 时一切照旧，不会报错。")
            self.say("")
            self.say("  1  %s AI" % ("关闭" if self.cfg.get("ai.enabled") else "开启"))
            self.say("  2  切换模式（当前 %s）"
                     % labels.mode(self.cfg.get("ai.mode")))
            self.say("  3  填写 API Key（当前%s）"
                     % ("已配置" if self.cfg.get("ai.api_key") else "未配置"))
            self.say("  4  看图模型（当前 %s）" % (self.cfg.get("ai.model") or "-"))
            self.say("  5  文案模型（当前 %s）" % (self.cfg.get("ai.text_model") or "跟看图模型一样"))
            self.say("  6  接口地址（当前 %s）" % self.cfg.get("ai.base_url"))
            self.say("  7  清空 AI 缓存（清空后同样的图会重新计费）")
            self.say("  0  返回")
            self.say(THIN)
            choice = self.ask("请选择：")
            if self.quit or choice in ("0", ""):
                return
            if choice == "1":
                new = not bool(self.cfg.get("ai.enabled"))
                save_local({"ai.enabled": new})
                self.cfg = load_config(self.config_path)
                self.say("AI 已%s。" % ("开启" if new else "关闭"))
                if new and not (self.cfg.get("ai.api_key")):
                    self.say("提示：还没填 Key，实际不会调用。可在这里选 3 填写，"
                             "或设环境变量 %s。" % self.cfg.get("ai.api_key_env"))
                time.sleep(1.4)
            elif choice == "2":
                order = ["hybrid", "assist", "decide"]
                current_mode = str(self.cfg.get("ai.mode"))
                try:
                    new = order[(order.index(current_mode) + 1) % len(order)]
                except ValueError:
                    new = "hybrid"
                save_local({"ai.mode": new})
                self.cfg = load_config(self.config_path)
                tips = {
                    "hybrid": "确定的直接采纳，模糊的交给 AI（推荐）",
                    "assist": "同样的送审范围，但 AI 只能纠偏",
                    "decide": "连硬证据也送审，AI 可双向推翻",
                }
                self.say("模式已切到「%s」：%s" % (labels.mode(new), tips[new]))
                time.sleep(1.2)
            elif choice == "3":
                key = self.ask("粘贴 API Key（留空=清除）：")
                if self.quit:
                    return
                save_local({"ai.api_key": key.strip()})
                self.cfg = load_config(self.config_path)
                self.say("已保存。" if key.strip() else "已清除 Key。")
                time.sleep(0.9)
            elif choice == "4":
                value = self.ask("看图模型名（必须是视觉模型，名字里带 vl）：")
                if self.quit:
                    return
                save_local({"ai.model": value.strip()})
                self.cfg = load_config(self.config_path)
                self.say("已保存。")
                time.sleep(0.9)
            elif choice == "5":
                value = self.ask("文案模型名（留空=跟看图模型一样；填 flash 级更便宜）：")
                if self.quit:
                    return
                save_local({"ai.text_model": value.strip()})
                self.cfg = load_config(self.config_path)
                self.say("已保存：" + (value.strip() or "跟看图模型一样"))
                time.sleep(0.9)
            elif choice == "6":
                value = self.ask("接口地址（OpenAI 兼容 base_url）：")
                if self.quit:
                    return
                save_local({"ai.base_url": value.strip()})
                self.cfg = load_config(self.config_path)
                self.say("已保存。")
                time.sleep(0.9)
            elif choice == "7":
                inbox.save_state(self.cfg.resolve("ai.cache", "state/ai_cache.json"), {})
                self._ai_key = None
                self.say("AI 缓存已清空。")
                time.sleep(1)

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    def run(self) -> int:
        actions = {
            "1": self.action_daily,
            "2": self.action_preview,
            "3": self.action_single,
            "4": self.action_local,
            "5": self.action_alarms,
            "6": self.action_rules,
            "7": self.action_selftest,
            "8": self.action_open,
            "9": self.action_settings,
        }
        while not self.quit:
            self.render()
            choice = self.ask("请选择 [0-9]：")
            if self.quit or choice in ("", "0", "q", "Q", "exit", "quit"):
                break
            action = actions.get(choice)
            if action is None:
                continue
            try:
                action()
            except KeyboardInterrupt:
                self.quit = True
            except Exception as exc:  # noqa: BLE001 - 菜单不该因为单次操作崩掉
                self.say("\n[错误] %r" % exc)
                self.pause()
        self.clear()
        self.say("已退出。")
        return 0


def run(config_path: str = None) -> int:
    setup_console_encoding()
    menu = ConsoleMenu(config_path)
    try:
        return menu.run()
    except (EOFError, KeyboardInterrupt):
        return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run())
