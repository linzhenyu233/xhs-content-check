"""模型可用性探测：你的账号到底能用哪些模型、哪些能读图。

用法（Key 只从环境变量读，不落日志）::

    $env:DASHSCOPE_API_KEY = "sk-xxxx"
    python tools/probe_models.py
    python tools/probe_models.py qwen-vl-max qwen3.8-omni-flash   # 指定要测的模型

会做三件事：
1. 列出接口返回的模型清单（如果服务端支持 /models）；
2. 逐个发一句"回复 ok"，看是否鉴权通过 / 有额度；
3. 对能用的模型再发一张图，看它到底接不接受图片输入。
"""

import os
import sys

from pathlib import Path

BASE = os.environ.get("COMPLIANCE_AI_BASE", "https://dashscope.aliyuncs.com/compatible-mode/v1")
DEFAULT_CANDIDATES = [
    "qwen3.8-omni-flash",
    "qwen3.8-flash",
    "qwen3.8-27b",
    "deepseek-v4.1-flash",
    "glm-5.3",
    "kimi-k3",
    "qwen-vl-max",
    "qwen-vl-plus",
    "qwen3-vl-plus",
]
IMAGE = Path(__file__).resolve().parent.parent / "fixtures" / "samples" / "gold_synthetic.png"


def _brief(text: str, limit: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text[:limit] + ("…" if len(text) > limit else "")


def main() -> int:
    key = (os.environ.get("DASHSCOPE_API_KEY") or "").strip()
    if not key:
        print("请先设置环境变量 DASHSCOPE_API_KEY")
        return 2
    try:
        from openai import OpenAI
    except ImportError:
        print("缺少 openai SDK：pip install openai")
        return 2

    client = OpenAI(api_key=key, base_url=BASE, timeout=30)
    print("接口：%s" % BASE)
    print("Key ：%s***%s（%d 位）" % (key[:5], key[-4:], len(key)))
    print("=" * 78)

    # 1) 模型清单
    try:
        ids = [m.id for m in client.models.list().data]
        print("服务端模型清单（%d 个）：%s" % (len(ids), ", ".join(ids[:30]) or "-"))
    except Exception as exc:  # noqa: BLE001
        print("服务端不支持 /models 列表：%s" % _brief(exc, 80))
    print("-" * 78)

    candidates = sys.argv[1:] or DEFAULT_CANDIDATES
    rows = []
    for model in candidates:
        text_state, image_state, note = "✗", "-", ""
        try:
            response = client.chat.completions.create(
                model=model, temperature=0,
                messages=[{"role": "user", "content": "回复 ok"}])
            content = response.choices[0].message.content or ""
            text_state = "✓ (%s)" % _brief(content, 12) or "✓"
        except Exception as exc:  # noqa: BLE001
            note = _brief(exc, 70)

        if text_state.startswith("✓") and IMAGE.exists():
            try:
                import base64
                data_url = "data:image/png;base64," + base64.b64encode(IMAGE.read_bytes()).decode()
                response = client.chat.completions.create(
                    model=model, temperature=0,
                    messages=[{"role": "user", "content": [
                        {"type": "text", "text": "这张图里是什么品类？一句话。"},
                        {"type": "image_url", "image_url": {"url": data_url}}]}])
                image_state = "✓ " + _brief(response.choices[0].message.content, 30)
            except Exception as exc:  # noqa: BLE001
                image_state = "✗ " + _brief(exc, 40)
        rows.append((model, text_state, image_state, note))

    print("%-24s %-14s %-34s %s" % ("模型", "文本", "图片", "备注"))
    print("-" * 78)
    for model, text_state, image_state, note in rows:
        print("%-24s %-14s %-34s %s" % (model, text_state, image_state, note))
    print("-" * 78)
    usable = [row[0] for row in rows if row[1].startswith("✓") and row[2].startswith("✓")]
    text_only = [row[0] for row in rows if row[1].startswith("✓") and not row[2].startswith("✓")]
    if usable:
        print("能看图的模型：%s" % ", ".join(usable))
    if text_only:
        print("只能看文字的模型：%s" % ", ".join(text_only))
    if not usable and text_only:
        print("\n建议：视觉用启发式（免费），文本用 %s" % text_only[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
