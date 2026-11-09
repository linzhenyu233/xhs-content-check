"""本地模拟大模型服务（OpenAI 兼容），用来在没有 Key 的情况下验证 AI 链路。

    python tools/mock_llm.py            # 监听 127.0.0.1:5599
    python tools/mock_llm.py 5600       # 换端口

然后在配置里把 AI 指向它：

    ai:
      enabled: true
      model: "mock-vl"
      base_url: "http://127.0.0.1:5599/v1"
      api_key: "mock-key"        # 随便填，只为通过 SDK 的鉴权检查

它按"关键词"给一个假答案，只为验证：
请求发出去了吗、返回的 JSON 解析对吗、结论融合（降级/升级）对吗、缓存生效吗。
**不要用它做真实判定**，它比关键词规则还笨。
"""

import json
import sys

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GOLD_WORDS = ("黄金", "足金", "古法金", "金条", "金豆", "克重", "金价",
              "金项链", "金手镯", "金饰", "万足金", "千足金")
DIAMOND_WORDS = ("钻石", "钻戒", "钻饰", "裸钻", "培育钻", "切工", "火彩", "显钻")


def _flatten(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(part.get("text", "")) if isinstance(part, dict) else str(part)
                        for part in content)
    return str(content)


def decide(messages: list) -> dict:
    # 只看 user 消息（system 提示词里自带"黄金/足金"等口径词，会污染判断）
    text = " ".join(_flatten(message.get("content"))
                    for message in (messages or []) if message.get("role") == "user")
    has_image = "image_url" in json.dumps(messages, ensure_ascii=False)
    if has_image:
        return {"categories": ["钻石"], "contains_diamond": True, "contains_gold": False,
                "contains_other": False, "confidence": 0.9, "image_text": "",
                "evidence": "mock：画面是钻石镶嵌首饰"}
    if any(word in text for word in GOLD_WORDS):
        return {"verdict": "alert", "is_diamond_content": False, "contains_forbidden": True,
                "category": "黄金", "confidence": 0.92,
                "reasons": ["mock：文案出现以黄金为主体的表述"], "advice": "建议改稿或下架"}
    if any(word in text for word in DIAMOND_WORDS):
        return {"verdict": "pass", "is_diamond_content": True, "contains_forbidden": False,
                "category": "钻石", "confidence": 0.88,
                "reasons": ["mock：文案在讲钻石类首饰"], "advice": ""}
    return {"verdict": "warn", "is_diamond_content": False, "contains_forbidden": False,
            "category": "未知", "confidence": 0.7,
            "reasons": ["mock：文案看不出品类，建议人工确认"], "advice": "人工看一眼原帖"}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - http.server 的约定
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            payload = {}
        messages = payload.get("messages") or []
        data = decide(messages)
        content = json.dumps(data, ensure_ascii=False)
        body = {
            "id": "mock-completion", "object": "chat.completion", "created": 0,
            "model": payload.get("model", "mock-vl"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        }
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        kind = "图片" if "image_url" in json.dumps(messages, ensure_ascii=False) else "文本"
        print("[mock] %s | model=%s | temp=%s -> %s"
              % (kind, payload.get("model"), payload.get("temperature"),
                 data.get("verdict") or "vision"), flush=True)

    def log_message(self, *args):     # 不刷屏
        return


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5599
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("mock LLM 已启动：http://127.0.0.1:%d/v1  （Ctrl+C 退出）" % port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
