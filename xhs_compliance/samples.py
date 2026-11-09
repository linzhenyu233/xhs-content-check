"""生成合成样例图片。

离线自检不能依赖真实素材（版权 + 体积），这里用 Pillow 现画两张：
- gold_synthetic.png    大面积金黄暖色 -> 走"疑似黄金"分支
- diamond_synthetic.png 深色底 + 冷白高光 -> 走"未见黄金"分支

只在跑 --self-test / --fixtures 且样例缺失时生成，图很小（几十 KB）。
"""

from __future__ import annotations

from pathlib import Path

try:
    import numpy as np
    from PIL import Image
    _OK = True
except ImportError:  # pragma: no cover
    _OK = False


def _noise(shape, amount: int = 12):
    rng = np.random.default_rng(20261015)
    return rng.integers(-amount, amount, size=shape).astype(np.int16)


def _save(path: Path, array) -> str:
    array = np.clip(array, 0, 255).astype("uint8")
    Image.fromarray(array, "RGB").save(path)
    return str(path)


def ensure_samples(target_dir) -> dict:
    """生成/复用两张样例图，返回 {"gold": path, "diamond": path}。"""
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    gold_path = target / "gold_synthetic.png"
    diamond_path = target / "diamond_synthetic.png"
    if gold_path.exists() and diamond_path.exists():
        return {"gold": str(gold_path), "diamond": str(diamond_path)}
    if not _OK:
        return {"gold": "", "diamond": ""}

    size = 384
    # 金黄：R≈G>B，饱和度拉高，模拟金饰主体
    base = np.zeros((size, size, 3), dtype=np.int16)
    ramp = np.linspace(-25, 25, size).reshape(1, size)
    base[..., 0] = 214 + ramp
    base[..., 1] = 172 + ramp
    base[..., 2] = 58 + ramp * 0.5
    base += _noise((size, size, 3), 10)
    _save(gold_path, base)

    # 钻石感：深灰底 + 几处冷白高光
    canvas = np.full((size, size, 3), 38, dtype=np.int16)
    canvas += _noise((size, size, 3), 6)
    ys, xs = np.mgrid[0:size, 0:size]
    for cx, cy, radius in ((120, 130, 70), (240, 200, 55), (170, 290, 45)):
        mask = ((xs - cx) ** 2 + (ys - cy) ** 2) <= radius ** 2
        canvas[mask] = 235 + _noise((int(mask.sum()), 3), 8)
    _save(diamond_path, canvas)
    return {"gold": str(gold_path), "diamond": str(diamond_path)}
