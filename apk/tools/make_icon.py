"""生成启动图标：深色底 + K 线 + 上升趋势线。

用法（在 apk/ 目录下）：
    python tools/make_icon.py

只在需要改图标时跑；生成的 PNG 已随仓库提交，打包不必重复执行。
"""
import os

from PIL import Image, ImageDraw

BG = (11, 15, 22)
CARD = (19, 25, 36)
LINE = (34, 42, 56)
UP = (255, 92, 92)
DOWN = (53, 196, 106)
ACCENT = (79, 179, 160)

SIZES = {
    "mdpi": 48,
    "hdpi": 72,
    "xhdpi": 96,
    "xxhdpi": 144,
    "xxxhdpi": 192,
}

SCALE = 8  # 超采样倍数，缩回去边缘才不毛


def draw(size: int) -> Image.Image:
    s = size * SCALE
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    pad = s * 0.045
    d.rounded_rectangle([pad, pad, s - pad, s - pad], radius=s * 0.22, fill=CARD,
                        outline=LINE, width=max(1, int(s * 0.01)))

    # 背景网格
    for i in (0.32, 0.5, 0.68, 0.86):
        y = s * i
        d.line([(s * 0.12, y), (s * 0.88, y)], fill=(34, 42, 56, 40),
               width=max(1, int(s * 0.004)))

    body_w = s * 0.092
    wick_w = max(2, int(s * 0.018))

    # (中心 x, 上沿 y, 下沿 y, 最高, 最低, 颜色)
    candles = [
        (0.235, 0.600, 0.760, 0.545, 0.815, DOWN),
        (0.395, 0.500, 0.660, 0.455, 0.720, UP),
        (0.560, 0.415, 0.585, 0.365, 0.650, DOWN),
        (0.720, 0.300, 0.470, 0.250, 0.530, UP),
    ]
    for cx, top, bot, hi, lo, color in candles:
        x = s * cx
        d.line([(x, s * hi), (x, s * lo)], fill=color, width=wick_w)
        d.rounded_rectangle([x - body_w / 2, s * top, x + body_w / 2, s * bot],
                            radius=s * 0.018, fill=color)

    # 趋势线
    pts = [(s * 0.15, s * 0.80), (s * 0.36, s * 0.70), (s * 0.55, s * 0.60),
           (s * 0.72, s * 0.44), (s * 0.86, s * 0.30)]
    d.line(pts, fill=ACCENT, width=max(2, int(s * 0.026)), joint="curve")
    d.ellipse([s * 0.86 - s * 0.035, s * 0.30 - s * 0.035,
               s * 0.86 + s * 0.035, s * 0.30 + s * 0.035], fill=ACCENT)

    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    res = os.path.join(here, "..", "app", "res")
    for dens, size in SIZES.items():
        out_dir = os.path.join(res, "mipmap-" + dens)
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, "ic_launcher.png")
        draw(size).save(path)
        print("wrote", os.path.normpath(path), size)


if __name__ == "__main__":
    main()
