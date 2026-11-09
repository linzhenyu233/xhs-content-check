"""预警输出：控制台 / 日志文件 / 企业微信机器人 / 钉钉机器人。

- reports/scan-YYYYMMDD.jsonl   全量留痕（每条作品一行，含 PASS）
- alarms/alarm-YYYYMMDD.jsonl   只记 WARN/ALERT
- alarms/alarm-YYYYMMDD.md      人读版告警，可直接贴群里
- webhook                       企业微信 / 钉钉 markdown 消息（配了地址才推）
去重：同一作品同一结论只推一次（state/seen.json 记账），避免每次巡检都刷屏。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.parse
import urllib.request

from datetime import datetime
from pathlib import Path

from . import labels
from .models import ALERT, PASS, WARN

_COLORS = {ALERT: "\033[41;97m", WARN: "\033[43;30m", PASS: "\033[42;30m"}
_RESET = "\033[0m"


def _supports_color() -> bool:
    """Windows 老控制台不一定认 ANSI，默认关掉；需要上色设 FORCE_COLOR=1。"""
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    if os.name == "nt":
        return False
    return bool(getattr(sys.stdout, "isatty", lambda: False)())


class Alerter:
    def __init__(self, cfg, notify: bool = True, console: bool = None):
        self.cfg = cfg
        self.notify = notify
        self.console = bool(cfg.get("notify.console", True)) if console is None else console
        self.log_dir = cfg.ensure_dir("notify.log_dir", "reports")
        self.alarm_dir = cfg.ensure_dir("notify.alarm_dir", "alarms")
        self.wecom_webhook = str(cfg.get("notify.wecom_webhook") or "").strip()
        self.dingtalk_webhook = str(cfg.get("notify.dingtalk_webhook") or "").strip()
        # 钉钉「安全设置」勾了加签才填（SEC 开头）；留空 = 按裸地址发送
        self.dingtalk_secret = str(cfg.get("notify.dingtalk_secret") or "").strip()
        # daily = 只在每日汇总里推一次（默认，避免逐条刷屏）；realtime = 旧的逐条推送
        self.mode = str(cfg.get("notify.mode", "daily") or "daily").strip().lower()
        self.timeout = int(cfg.get("notify.timeout", 10))
        self.dedup = bool(cfg.get("notify.dedup", True))
        # console_mode=all 每条都打印；flagged 只打印 WARN/ALERT（批量巡检时更清爽）
        self.console_mode = str(cfg.get("notify.console_mode", "all") or "all").lower()
        self.state_path = cfg.resolve("notify.dedup_state", "state/seen.json")
        self._state = self._load_state()
        self._color = _supports_color()
        self.sent_channels = {}

    # ---------- 状态 ----------

    def _load_state(self) -> dict:
        try:
            with open(self.state_path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def flush_state(self) -> None:
        if not self.dedup:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as handle:
            json.dump(self._state, handle, ensure_ascii=False, indent=2)

    # ---------- 文案 ----------

    @staticmethod
    def _title_line(result) -> str:
        note = result.note
        label = note.title.strip() or (note.desc.strip().splitlines()[0] if note.desc.strip() else note.note_id)
        return label[:60]

    def render_console(self, result) -> str:
        note = result.note
        head = "【内容合规预警】%s" % labels.verdict(result.verdict)
        lines = [
            "=" * 72,
            head,
            "作品  : %s  (%s)" % (self._title_line(result), note.note_id),
            "作者  : %s / %s" % (note.author_name or "-", note.author_id or "-"),
            "类型  : %s   发布时间: %s" % (note.kind, note.publish_time or "-"),
            "链接  : %s" % (note.url or "-"),
            "判定  : 期望品类=%s  实际判定=%s  自动推断=%s"
            % (labels.category(result.expect),
               result.category_label or labels.category(result.category or "-"),
               labels.category(result.inferred) if result.inferred else "-"),
        ]
        if result.reasons:
            lines.append("原因  :")
            lines.extend("        - %s" % r for r in result.reasons)
        if result.hits:
            lines.append("证据  :")
            for hit in result.hits[:8]:
                lines.append("        [%s] %s @%s  权重%.2f  %s"
                             % (labels.hit_group(hit.group), hit.term,
                                labels.field(hit.field_name), hit.weight, hit.snippet))
        if result.media:
            flagged = [m for m in result.media if m.verdict != PASS]
            lines.append("媒体  : 共 %d 项，异常 %d 项" % (len(result.media), len(flagged)))
            for verdict in flagged[:5]:
                lines.append("        [%s] %s -> %s"
                             % (labels.verdict(verdict.verdict), verdict.name, verdict.reason))
        if result.ai:
            label = "AI 主判" if result.ai.get("authority") == "decide" else "AI 复核"
            lines.append("%s: %s 判为 %s，置信度 %.2f%s"
                         % (label, result.ai.get("model") or "-",
                            labels.verdict(result.ai.get("verdict") or "-"),
                            float(result.ai.get("confidence") or 0),
                            "（已采纳）" if result.ai.get("decided") else "（未采纳）"))
            before = result.ai.get("keyword_verdict")
            if before and before != result.ai.get("level"):
                lines.append("      关键词初判 %s → 最终 %s"
                             % (labels.verdict(before), labels.verdict(result.ai.get("level"))))
        if result.advice:
            lines.append("建议  : %s" % result.advice)
        if result.copy_hint:
            lines.append("文案  : %s" % result.copy_hint)
        for item in result.degraded:
            lines.append("提示  : %s" % item)
        lines.append("=" * 72)
        text = "\n".join(lines)
        if self._color:
            return "%s%s%s" % (_COLORS.get(result.verdict, ""), text, _RESET)
        return text

    def render_markdown(self, result) -> str:
        note = result.note
        hits = "、".join("%s（%s）" % (h.term, labels.field(h.field_name))
                         for h in result.hits[:6]) or "-"
        lines = [
            "### 内容合规预警 · %s" % labels.verdict(result.verdict),
            "> 作品：%s" % self._title_line(result),
            "> 作者：%s" % (note.author_name or note.author_id or "-"),
            "> 类型：%s ｜ 判定品类：%s"
            % (note.kind, result.category_label or labels.category(result.category or "-")),
            "> 链接：%s" % (note.url or "-"),
            "",
            "**原因**",
        ]
        lines.extend("- %s" % r for r in (result.reasons or ["-"]))
        lines.extend(["", "**命中证据**：%s" % hits])
        flagged = [m for m in result.media if m.verdict != PASS]
        if flagged:
            lines.append("**媒体异常**：%s" % "；".join(
                "%s（%s）" % (m.name, labels.verdict(m.verdict)) for m in flagged[:5]))
        if result.advice:
            lines.extend(["", "**处置建议**：%s" % result.advice])
        return "\n".join(lines)

    # ---------- 发送 ----------

    def _post_json(self, url: str, payload: dict) -> tuple:
        """POST JSON，返回 (是否成功, 说明)。

        关键点：**HTTP 200 不等于发送成功**。钉钉在关键词不匹配（310000）、
        加签不匹配（310000 sign not match）、IP 不在白名单时都会返回 HTTP 200
        + errcode!=0 的 JSON，所以必须解析响应体里的 errcode 才算真发出去。
        """
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                text = resp.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            return False, repr(exc)
        try:
            data = json.loads(text)
        except Exception:
            return True, text[:200]           # 不是 JSON（如网关返回的纯文本）就按成功算
        if not isinstance(data, dict):
            return True, text[:200]
        code = data.get("errcode", data.get("code"))
        if code in (0, "0", None):
            return True, "ok"
        reason = data.get("errmsg") or data.get("message") or ""
        return False, "errcode=%s %s" % (code, reason)

    def _dingtalk_url(self) -> str:
        """钉钉加签：在 webhook 后追加 timestamp + sign。

        机器人「安全设置」勾了「加签」时，不带这两个参数会被钉钉拒收
        （errcode 310000 / sign not match）。签名算法（官方）：
        string_to_sign = "{毫秒时间戳}\\n{SEC 开头的 secret}"
        sign = urlencode(base64(HMAC-SHA256(key=secret, msg=string_to_sign)))
        """
        if not self.dingtalk_secret:
            return self.dingtalk_webhook
        timestamp = str(int(time.time() * 1000))
        string_to_sign = "%s\n%s" % (timestamp, self.dingtalk_secret)
        digest = hmac.new(self.dingtalk_secret.encode("utf-8"),
                          string_to_sign.encode("utf-8"), hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(digest))
        joiner = "&" if "?" in self.dingtalk_webhook else "?"
        return "%s%stimestamp=%s&sign=%s" % (self.dingtalk_webhook, joiner, timestamp, sign)

    def send_markdown(self, title: str, text: str) -> list:
        """把一整段 markdown 发到所有已配置渠道（每日汇总用，不做逐条去重）。"""
        channels = []
        if self.wecom_webhook:
            ok, message = self._post_json(self.wecom_webhook,
                                          {"msgtype": "markdown",
                                           "markdown": {"content": text}})
            channels.append("企业微信%s" % ("✓" if ok else "✗%s" % message))
        if self.dingtalk_webhook:
            ok, message = self._post_json(self._dingtalk_url(),
                                          {"msgtype": "markdown",
                                           "markdown": {"title": title, "text": text}})
            channels.append("钉钉%s" % ("✓" if ok else "✗%s" % message))
        return channels

    def _push_webhooks(self, result) -> list:
        channels = []
        if self.mode == "daily":
            # 每日汇总模式：单条不推，只在每天固定时间推一份表格（daily.py）
            return channels
        wait = result.verdict
        if self.wecom_webhook:
            ok, message = self._post_json(self.wecom_webhook,
                                          {"msgtype": "markdown",
                                           "markdown": {"content": self.render_markdown(result)}})
            channels.append("企业微信%s" % ("✓" if ok else "✗%s" % message))
        if self.dingtalk_webhook:
            ok, message = self._post_json(self._dingtalk_url(),
                                          {"msgtype": "markdown",
                                           "markdown": {"title": "内容合规预警 %s"
                                                                 % labels.verdict(wait),
                                                        "text": self.render_markdown(result)}})
            channels.append("钉钉%s" % ("✓" if ok else "✗%s" % message))
        return channels

    def emit(self, result) -> dict:
        """落盘 + 按需推送，返回本次动作概要。"""
        day = datetime.now().strftime("%Y%m%d")
        scanned = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 日志里同时写英文原值（程序读）和中文结论（人打开 jsonl 也能看懂）
        record = {**result.to_dict(), "scanned_at": scanned, "verdict": result.verdict}
        record["verdict_cn"] = labels.verdict(result.verdict)
        for item in record.get("media") or []:
            item["verdict_cn"] = labels.verdict(item.get("verdict"))

        if self.console and (self.console_mode == "all" or result.verdict != PASS):
            print(self.render_console(result), flush=True)

        with open(self.log_dir / ("scan-%s.jsonl" % day), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

        if result.verdict == PASS:
            return {"channels": [], "suppressed": False}

        key = "%s|%s" % (result.note.note_id, result.verdict)
        suppressed = self.dedup and key in self._state
        if suppressed:
            return {"channels": [], "suppressed": True}

        with open(self.alarm_dir / ("alarm-%s.jsonl" % day), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        with open(self.alarm_dir / ("alarm-%s.md" % day), "a", encoding="utf-8") as handle:
            handle.write("\n<!-- %s -->\n%s\n" % (scanned, self.render_markdown(result)))

        channels = []
        if self.notify:
            channels = self._push_webhooks(result)
        # 推送失败（✗）就不记账：否则这条永远不会再推，群里就永远缺这条预警
        failed = [c for c in channels if "✗" in c]
        if self.dedup and not failed:
            self._state[key] = scanned
        self.sent_channels[key] = channels
        return {"channels": channels, "suppressed": False}

    def summary_lines(self, counts: dict, elapsed: float) -> list:
        return [
            "-" * 72,
            "扫描完成：共 %d 条 ｜ 违规 %d ｜ 警告 %d ｜ 通过 %d ｜ 耗时 %.1fs"
            % (sum(counts.values()), counts.get(ALERT, 0), counts.get(WARN, 0),
               counts.get(PASS, 0), elapsed),
            "日志：%s" % (self.log_dir / ("scan-%s.jsonl" % datetime.now().strftime("%Y%m%d"))),
        ]
