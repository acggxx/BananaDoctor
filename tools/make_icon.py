# -*- coding: utf-8 -*-
"""Generate BananaDoctor assets (icon.ico + icon.png). Requires Pillow."""
import os
from PIL import Image, ImageDraw

OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
S = 1024

img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
# teal-green gradient background
for y in range(S):
    t = y / (S - 1)
    r = int(0x55 + (0x12 - 0x55) * t)
    g = int(0xD8 + (0x8E - 0xD8) * t)
    b = int(0xA8 + (0x62 - 0xA8) * t)
    d.line([(0, y), (S, y)], fill=(r, g, b, 255))
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle([20, 20, S - 20, S - 20], radius=225, fill=255)
img.putalpha(mask)
d = ImageDraw.Draw(img)

DARK = (14, 74, 52, 255)
LIGHT = (255, 253, 244, 255)

# TF card silhouette (notched top-left corner)
card = [(250, 250), (690, 250), (790, 350), (790, 800), (250, 800)]
d.polygon(card, fill=LIGHT)
# contacts strip
d.rounded_rectangle([330, 320, 710, 392], radius=24, fill=(36, 156, 108, 255))
for x in (372, 470, 568, 666):
    d.rounded_rectangle([x - 20, 344, x + 20, 446], radius=12, fill=(36, 156, 108, 255))
# medical cross on the card body
cx, cy, arm, thick = 520, 628, 128, 74
d.rounded_rectangle([cx - thick // 2, cy - arm, cx + thick // 2, cy + arm], radius=26, fill=DARK)
d.rounded_rectangle([cx - arm, cy - thick // 2, cx + arm, cy + thick // 2], radius=26, fill=DARK)

sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
img.resize((256, 256), Image.Resampling.LANCZOS).save(
    os.path.join(OUT_DIR, "icon.ico"), format="ICO", sizes=[(s, s) for s, _ in sizes])
img.resize((256, 256), Image.Resampling.LANCZOS).save(os.path.join(OUT_DIR, "icon.png"))
print("written:", OUT_DIR)
