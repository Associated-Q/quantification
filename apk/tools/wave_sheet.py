"""把 wave_shots.py 导出的画布拼成逐票对照表（深色底色 + 标题条）。

画布是透明背景的，直接看会白底发灰；这里统一铺成应用里的底色再拼版。

用法：
    python apk/tools/wave_sheet.py --dir logs/wave_audit --page 12
"""
import argparse
import json
import os

from PIL import Image, ImageDraw, ImageFont

BG = (11, 15, 22)
FG = (230, 233, 239)
DIM = (140, 150, 168)
COLS = 3
TILE_W = 720          # 单张缩放后的宽
HEAD = 30


def font(size):
    for name in ("msyh.ttc", "simhei.ttf", "simsun.ttc"):
        try:
            return ImageFont.truetype("C:/Windows/Fonts/" + name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="logs/wave_audit")
    ap.add_argument("--page", type=int, default=12)
    ap.add_argument("--out", default="logs/wave_audit/sheet")
    ap.add_argument("--cols", type=int, default=COLS)
    ap.add_argument("--tile", type=int, default=TILE_W)
    args = ap.parse_args()

    meta_path = os.path.join(args.dir, "meta.json")
    meta = json.load(open(meta_path, encoding="utf-8")) if os.path.exists(meta_path) else {}
    pngs = sorted(f[:-4] for f in os.listdir(args.dir)
                  if f.endswith(".png") and not f.startswith(("sheet", "preview")))
    syms = pngs or sorted(meta)
    f_title = font(15)
    f_tag = font(12)

    cols, tile_w = args.cols, args.tile
    tiles = []
    for sym in syms:
        path = os.path.join(args.dir, sym + ".png")
        if not os.path.exists(path):
            continue
        im = Image.open(path).convert("RGBA")
        h = int(im.height * tile_w / im.width)
        im = im.resize((tile_w, h), Image.LANCZOS)
        base = Image.new("RGB", (tile_w, h + HEAD), BG)
        base.paste(im, (0, HEAD), im)          # 用 alpha 合成到深色底
        tiles.append((sym, base, h + HEAD))

    if not tiles:
        print("没有图片")
        return

    per_page = args.page
    pages = [tiles[i:i + per_page] for i in range(0, len(tiles), per_page)]
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    for pi, page in enumerate(pages, 1):
        rows = (len(page) + cols - 1) // cols
        th = max(t[2] for t in page)
        sheet = Image.new("RGB", (cols * (tile_w + 8) + 8, rows * (th + 8) + 8), (20, 24, 33))
        d = ImageDraw.Draw(sheet)
        for i, (sym, tile, tht) in enumerate(page):
            cx = 8 + (i % cols) * (tile_w + 8)
            cy = 8 + (i // cols) * (th + 8)
            sheet.paste(tile, (cx, cy))
            m = meta.get(sym, {})
            tag = "组%s 放%s" % (m.get("groups", "-"), m.get("relaxed", "-"))
            if m.get("valid"):
                tag = "★ " + (m.get("pattern") or "有效")
            d.text((cx + 8, cy + 7), sym, font=f_title, fill=FG)
            d.text((cx + 110, cy + 9), tag, font=f_tag, fill=(201, 164, 90) if m.get("valid") else DIM)
            fc = (m.get("forecast") or "").split("|")[0].strip()
            if fc:
                d.text((cx + 260, cy + 9), fc[:46], font=f_tag, fill=DIM)
        out = "%s_%02d.png" % (args.out, pi)
        sheet.save(out)
        print(out, sheet.size, len(page), "tiles")
    print("共 %d 张" % len(tiles))


if __name__ == "__main__":
    main()
