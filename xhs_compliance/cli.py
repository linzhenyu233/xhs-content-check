"""命令行入口：python -m xhs_compliance …"""

from __future__ import annotations

import argparse
import json
import sys

from pathlib import Path

# 允许"直接运行本文件"（双击 / IDE 右键 Run / python xhs_compliance\cli.py）。
if __package__ in (None, ""):  # pragma: no cover - 只在直接执行时生效
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "xhs_compliance"

from . import __version__
from . import ai as ai_mod
from . import inbox, labels
from .config import load_config
from .models import ALERT
from .pipeline import Pipeline, RunOptions
from .rules import RuleSet
from .textutil import setup_console_encoding

EPILOG = """使用示例
--------
  # 0) 【每天就这一条】蒲公英导出文件丢进 inbox\\ 后执行：自动读链接、只检测新增笔记
  python -m xhs_compliance --inbox
  python -m xhs_compliance --inbox --quiet          # 只看汇总
  python -m xhs_compliance --inbox --list-inbox     # 先核对解析出来的链接对不对
  python -m xhs_compliance --inbox "D:\\导出\\某天的表.xlsx"   # 直接指定某个文件

  # 1) 离线自检（不联网，验证规则/视觉/预警链路是否正常）
  python -m xhs_compliance --self-test

  # 2) 跑内置违规样例，看预警长什么样
  python -m xhs_compliance --fixtures

  # 3) 巡检本地已下载内容（不需要下载器在线）
  python -m xhs_compliance --author 69fd9081000000000103f400
  python -m xhs_compliance 6ace49460000000002013f53            # 单个作品ID

  # 4) 真机：调 XHS-Downloader 下载并检测（需要先启动 start_web.bat）
  python -m xhs_compliance "https://www.xiaohongshu.com/explore/<作品ID>?xsec_token=..." --expect diamond

  # 5) 只想看数据不想下载
  python -m xhs_compliance <链接> --no-download

  # 6) 改口径 / 看当前口径
  python -m xhs_compliance --list-rules
  python -m xhs_compliance --fixtures --expect auto

  # 7) 给别的系统用：结果写成 UTF-8 JSON 文件，退出码 0/1/2 可判断有无违规
  python -m xhs_compliance --all-local --json-out result.json --quiet --no-notify

退出码：0=无违规，1=存在 ALERT，2=参数或运行错误（方便挂任务计划/CI）。
"""


def _fix_console_encoding() -> None:
    """编码兜底（实现见 textutil.setup_console_encoding，菜单也复用同一套）。"""
    setup_console_encoding()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m xhs_compliance",
        description="小红书内容合规检测预警（简易验证版）：下载 -> 提取 -> 判定 -> 预警",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=EPILOG)
    parser.add_argument("targets", nargs="*",
                        help="检测目标：笔记链接 / 作品ID / 作者ID / fixture:xxx.json / 本地 json 路径")
    parser.add_argument("--inbox", nargs="?", const="", metavar="PATH",
                        help="读蒲公英导出文件并检测【新增】笔记；不带路径=inbox 目录，"
                             "也可直接给 xlsx/csv/txt/json 文件或目录（日常一条命令就是它）")
    parser.add_argument("--list-inbox", action="store_true",
                        help="只解析导出文件并列出笔记清单，不执行检测（用来核对解析对不对）")
    parser.add_argument("--recheck", action="store_true",
                        help="忽略收件箱账本，把文件里的笔记全部重新检测一遍")
    parser.add_argument("--since-days", type=int, default=None, metavar="N",
                        help="只检测最近 N 天内【发布】的笔记（0=不限，默认取配置 "
                             "inbox.since_days）。注意：不加这个参数时\"新增\"指的是"
                             "\"账本里没检测过\"，与发布日期无关")
    parser.add_argument("--from-file", help="从文件批量读目标（每行一个链接/ID，# 开头为注释）")
    parser.add_argument("--author", help="巡检该作者在本地已下载的全部作品（作者ID）")
    parser.add_argument("--all-local", action="store_true",
                        help="巡检本地已下载的全部作品（读 ExploreData.db，不联网）")
    parser.add_argument("--fixtures", action="store_true", help="跑 fixtures/ 下全部离线样例")
    parser.add_argument("--expect", choices=["diamond", "gold", "colored_gem", "auto"],
                        help="期望的主营品类；auto=不预设，按内容自洽检查并抓跨品类")
    parser.add_argument("--no-download", action="store_true", help="只取作品数据，不下载媒体")
    parser.add_argument("--skip", action="store_true", help="跳过硬链接已有下载记录的作品")
    parser.add_argument("--no-vision", action="store_true", help="跳过视觉分析，只做文本检测")
    parser.add_argument("--workers", type=int, metavar="N",
                        help="并发处理几条笔记（默认取配置 run.workers，1=串行）")
    parser.add_argument("--ai-check", action="store_true",
                        help="检查 AI 模型能不能用（文字 + 图片各打一次，不检测内容）")
    parser.add_argument("--ai-usage", action="store_true",
                        help="查看 AI 累计用量与免费额度剩余（读 state/ai_usage.json）")
    parser.add_argument("--no-ai", action="store_true",
                        help="本次完全不碰 AI（关键词 + 本地视觉，画面也走启发式）")
    parser.add_argument("--ai-mode", choices=["assist", "decide"],
                        help="临时覆盖 ai.mode：assist=只复核争议结论，decide=AI 直接定档")
    parser.add_argument("--ai-model", metavar="MODEL",
                        help="临时指定 AI 模型（做模型对比用：同一批数据换模型跑，不改配置）")
    parser.add_argument("--no-notify", action="store_true", help="不推企业微信/钉钉（仍写日志与告警文件）")
    parser.add_argument("--quiet", action="store_true", help="不打印逐条详情，只打汇总")
    parser.add_argument("--limit", type=int, default=0, help="最多检测多少条")
    parser.add_argument("--config", help="配置文件路径（默认 config/app.yaml）")
    parser.add_argument("--rules", help="规则文件路径（默认 config/rules.yaml）")
    parser.add_argument("--list-rules", action="store_true", help="打印当前生效的关键词规则")
    parser.add_argument("--menu", action="store_true",
                        help="打开控制台菜单（不用记命令，点数字即可）")
    parser.add_argument("--daily-report", action="store_true",
                        help="生成当天的检查汇总表格（全部记录，含通过），只打印不推送")
    parser.add_argument("--daily-push", action="store_true",
                        help="生成并推送每日汇总（定时任务用这一条）")
    parser.add_argument("--daily-date", metavar="DATE",
                        help="汇总日期：2026-10-26 或 20261026，默认今天")
    parser.add_argument("--daily-force", action="store_true",
                        help="当天已经推送过也强制重发")
    parser.add_argument("--daily-incremental", action="store_true",
                        help="只推上次推送之后新增的记录（一天推两次且不重复）")
    parser.add_argument("--self-test", action="store_true", help="离线自检，不联网")
    parser.add_argument("--json", action="store_true", help="把结果以 JSON 打到 stdout")
    parser.add_argument("--json-out", help="把结果 JSON 以 UTF-8 写到该文件"
                                          "（比 PowerShell 的 > 重定向可靠，后者会写成 UTF-16）")
    parser.add_argument("--version", action="version", version="xhs_compliance %s" % __version__)
    return parser


def _read_targets(path: str) -> list:
    with open(path, "r", encoding="utf-8") as handle:
        return [line.strip() for line in handle
                if line.strip() and not line.strip().startswith("#")]


def main(argv=None) -> int:
    _fix_console_encoding()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.menu:
        from .menu import run as run_menu
        return run_menu(args.config)

    if args.self_test:
        from . import selftest
        return selftest.run(args.config, args.rules)

    if args.ai_usage:
        for line in ai_mod.usage_report(load_config(args.config)):
            print(line)
        return 0

    if args.ai_check:
        check_cfg = load_config(args.config)
        if args.ai_mode:
            check_cfg.set("ai.mode", args.ai_mode)
        sample = ""
        for name in ("gold_synthetic.png", "diamond_synthetic.png"):
            candidate = check_cfg.root / "fixtures" / "samples" / name
            if candidate.exists():
                sample = str(candidate)
                break
        print("AI 连通性检查（会真实调用一次文字 + 一次图片）")
        print("-" * 60)
        ok_all = True
        for item, ok, detail in ai_mod.health_check(check_cfg, sample):
            ok_all = ok_all and ok
            print("%s %-4s %s" % ("[正常]" if ok else "[失败]", item, detail))
        print("-" * 60)
        print("结论：%s" % ("模型可用" if ok_all else "模型不可用，按上面提示处理"))
        return 0 if ok_all else 2

    cfg = load_config(args.config)
    if args.rules:
        cfg.set("rules.file", args.rules)
    if args.expect:
        cfg.set("detect.expect", args.expect)
    if args.ai_mode:
        cfg.set("ai.mode", args.ai_mode)
    if args.ai_model:
        cfg.set("ai.model", args.ai_model)
        cfg.set("ai.text_model", "")         # 对比时统一走这一个模型，口径才一致
    if args.no_ai:
        cfg.set("vision.backend", "heuristic")   # --no-ai 就是彻底不碰 AI

    # ---------- 每日汇总（生成表格 / 推送，不跑检测）----------
    if args.daily_report or args.daily_push:
        from . import daily
        try:
            result = daily.push(cfg, args.daily_date or "",
                                force=args.daily_force, dry=args.daily_report,
                                incremental=args.daily_incremental)
        except Exception as exc:  # noqa: BLE001
            print("[error] 生成每日汇总失败：%s" % exc)
            return 2
        summary = result.get("summary") or {}
        print("日期：%s" % result.get("day"))
        print("记录：%d 条 ｜ 违规 %d ｜ 警告 %d ｜ 通过 %d"
              % (result.get("records", 0), summary.get("alert", 0),
                 summary.get("warn", 0), summary.get("pass", 0)))
        if args.daily_report:
            for part in result.get("preview") or []:
                print("")
                print(part)
        else:
            print("推送：%s" % ("、".join(result.get("channels") or []) or "未发送"))
        if result.get("xlsx_error"):
            print("[warn] %s" % result["xlsx_error"])
        if result.get("error"):
            print("[warn] %s" % result["error"])
        print("文件：%s" % result.get("file"))
        if result.get("xlsx"):
            print("表格：%s" % result["xlsx"])
        if result.get("download"):
            print("下载：%s" % result["download"])
        return 1 if result.get("error") else 0

    try:
        rules = RuleSet.load(cfg.resolve("rules.file"))
    except Exception as exc:  # noqa: BLE001
        print("[error] 规则加载失败：%s" % exc)
        return 2

    if args.list_rules:
        print("规则文件：%s" % rules.source)
        for line in rules.describe():
            print(line)
        return 0

    def echo(text: str) -> None:
        # --json 时把人类可读信息赶到 stderr，保证 stdout 只有纯 JSON
        print(text, file=sys.stderr if args.json else sys.stdout, flush=True)

    targets = list(args.targets)
    if args.author:
        targets.append(args.author)
    if args.all_local:
        targets.append("local:all")
    if args.from_file:
        try:
            targets.extend(_read_targets(args.from_file))
        except Exception as exc:  # noqa: BLE001
            print("[error] 读取目标文件失败：%s" % exc)
            return 2
    if args.fixtures:
        targets.extend("fixture:%s" % path.name
                       for path in sorted((cfg.root / "fixtures").glob("*.json")))

    # ---------- 蒲公英导出（收件箱）：自动读链接，不用手工整理 ----------
    export_meta, inbox_names, inbox_state_path = {}, [], None
    if args.inbox is not None or args.list_inbox:
        source = Path(args.inbox) if args.inbox else cfg.resolve("inbox.dir", "inbox")
        inbox_state_path = cfg.resolve("inbox.state", "state/inbox_seen.json")
        if not source.exists() and not source.suffix:
            source.mkdir(parents=True, exist_ok=True)
            echo("已创建收件箱目录：%s（把蒲公英导出的 xlsx 放进去）" % source)
        since_days = (args.since_days if args.since_days is not None
                      else int(cfg.get("inbox.since_days", 0) or 0))
        try:
            inbox_items, stats = inbox.collect(source, inbox_state_path,
                                               recheck=args.recheck or args.list_inbox,
                                               echo=echo, since_days=since_days)
        except Exception as exc:  # noqa: BLE001
            echo("[error] 收件箱读取失败：%s" % exc)
            return 2
        echo("收件箱：%s ｜ 共 %d 个文件 ｜ 本批次 %d 个 ｜ %d 行 ｜ %d 条唯一笔记 ｜ "
             "新增 %d ｜ 已检测跳过 %d"
             % (source, stats.get("all_files", stats["files"]), stats["files"],
                stats["rows"], stats["unique"], stats["new"], stats["skipped"]))
        if stats.get("date_min"):
            echo("发布日期：%s ~ %s" % (stats["date_min"], stats["date_max"]))
        if stats.get("since_days"):
            echo("日期过滤：只查最近 %d 天内发布的，过滤掉 %d 条旧笔记"
                 % (stats["since_days"], stats["dropped_by_date"]))
        if args.list_inbox:
            for line in inbox.describe(inbox_items, limit=args.limit):
                echo(line)
            return 0
        if not inbox_items:
            echo("没有新增笔记，本次不执行检测。")
            return 0
        targets.extend(item.url for item in inbox_items)
        export_meta = {item.url: item for item in inbox_items}
        inbox_names = stats["names"]

    if not targets:
        parser.error("至少给一个检测目标（也可以用 --inbox / --fixtures / --self-test）")
    if args.limit > 0 and len(targets) > args.limit:
        # 提前截断，横幅和「取数 [i/n]」的数字才与实际执行条数一致
        targets = targets[:args.limit]

    main_category = rules.category(str(cfg.get("detect.expect", "diamond")))
    echo("小红书内容合规预警 v%s" % __version__)
    echo("规则  ：%s（%s：白名单 %d / 黑名单 %d）"
         % (rules.source, main_category.label, len(main_category.positive),
            len(main_category.forbidden)))
    echo("下载器：%s（下载目录 %s）" % (cfg.get("downloader.api_base"), cfg.download_root()))
    ai_status = (ai_mod.AIClient(cfg).status_text()
                 if not args.no_ai else "本次不使用（--no-ai）")
    echo("检测  ：期望品类=%s ｜ 画面识别=%s ｜ AI=%s ｜ 目标 %d 个"
         % (labels.category(cfg.get("detect.expect")),
            labels.backend(cfg.get("vision.backend")), ai_status, len(targets)))
    echo("-" * 72)

    on_result = None
    if inbox_state_path is not None:
        # 每检测完一条就记账：中途 Ctrl+C / 关窗口，已检测的也不会白跑
        def on_result(result):
            inbox.mark_processed(inbox_state_path, [result.note.note_id], inbox_names)

    options = RunOptions(
        targets=targets,
        expect=args.expect or "",
        download=not args.no_download,
        skip=args.skip,
        notify=not args.no_notify,
        console=not args.quiet and bool(cfg.get("notify.console", True)),
        vision=not args.no_vision,
        ai=not args.no_ai,
        limit=args.limit,
        quiet=args.quiet,
        summary=not args.json,
        export_meta=export_meta,
        on_result=on_result,
        workers=args.workers or 0,
    )
    try:
        payload = Pipeline(cfg, rules, options, echo=echo).run()
    except Exception as exc:  # noqa: BLE001
        echo("[error] 运行失败：%r" % exc)
        return 2

    results = payload["results"]
    if inbox_state_path is not None:
        checked = [r.note.note_id for r in results]
        inbox.mark_processed(inbox_state_path, checked, inbox_names)
        if not payload["errors"]:
            # 整批成功才推进批次水位；有失败就让这份表下次继续（只补没查过的）
            inbox.mark_batch(inbox_state_path, stats.get("newest"))
        echo("收件箱账本：已记录 %d 条；取数失败的不会记账，下次自动重试" % len(checked))
    if args.json or args.json_out:
        body = json.dumps({"counts": payload["counts"], "errors": payload["errors"],
                           "results": [r.to_dict() for r in results]},
                          ensure_ascii=False, indent=2)
        if args.json:
            print(body)
        if args.json_out:
            target = Path(args.json_out)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
            echo("结果 JSON 已写入：%s" % target)

    alerts = [r for r in results if r.verdict == ALERT]
    if alerts:
        echo("需要处理的违规作品：")
        for result in alerts:
            echo("  - %s  %s  %s" % (result.note.note_id,
                                     result.note.author_name or "-",
                                     "；".join(result.reasons)[:120]))
        return 1
    echo("未发现违规作品。")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
