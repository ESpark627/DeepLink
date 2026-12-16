# -*- coding: utf-8 -*-
"""生成 DeepLink 应用图标 assets/deeplink.ico（深空底 + 霓虹青星轨 + 紫色星点）"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parent / "deeplink.ico"
S = 256
BG = (5, 7, 15, 255)
CYAN = (0, 229, 255, 255)
PURPLE = (124, 77, 255, 255)


def glow(size, color, radius, pos=(0.5, 0.5)):
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = size * pos[0], size * pos[1]
    d.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=color)
    return layer.filter(ImageFilter.GaussianBlur(radius // 2))


img = Image.new("RGBA", (S, S), BG)
d = ImageDraw.Draw(img)

# 霓虹青星轨（4 点星 = DeepLink深度连接）
for i, r in enumerate((S * 0.34, S * 0.17)):
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    w = int(S * (0.30 if i == 0 else 0.34))
    h = int(S * (0.09 if i == 0 else 0.115))
    for ang in range(0, 360, 45):
        a = math.radians(ang)
        cx = S / 2 + r * math.cos(a)
        cy = S / 2 + r * math.sin(a)
        ld.ellipse([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2],
                   fill=CYAN)
    layer = layer.filter(ImageFilter.GaussianBlur(1))
    img.alpha_composite(layer)

# 中心星点
img.alpha_composite(glow(S, CYAN, 12))
d = ImageDraw.Draw(img)
d.ellipse([S / 2 - 7, S / 2 - 7, S / 2 + 7, S / 2 + 7], fill=CYAN)

# 紫色伴星
img.alpha_composite(glow(S, PURPLE, 8, pos=(0.72, 0.28)))
d = ImageDraw.Draw(img)
d.ellipse([S * 0.72 - 5, S * 0.28 - 5, S * 0.72 + 5, S * 0.28 + 5], fill=PURPLE)

img.save(OUT, sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
print("已生成:", OUT)
