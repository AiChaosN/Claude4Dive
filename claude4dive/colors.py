"""Colours for drawings: common names (English and Chinese) and #RRGGBB.

The common names map to a bright, easy-to-see palette rather than the darker CSS
values (CSS "green" is #008000); any other CSS colour name also works.
"""
from __future__ import annotations

import re

from PIL import ImageColor

PALETTE: dict[str, tuple[int, int, int]] = {
    "red": (235, 64, 52),
    "orange": (217, 119, 87),  # Claude's accent
    "yellow": (255, 204, 0),
    "green": (52, 199, 89),
    "darkgreen": (30, 130, 60),
    "lime": (166, 226, 46),
    "teal": (0, 150, 136),
    "cyan": (50, 200, 230),
    "blue": (10, 132, 255),
    "navy": (20, 50, 130),
    "purple": (175, 82, 222),
    "pink": (255, 55, 145),
    "brown": (150, 100, 60),
    "black": (20, 20, 20),
    "white": (255, 255, 255),
    "gray": (142, 142, 147),
    "grey": (142, 142, 147),
}

_ZH = {
    "红": "red", "红色": "red", "橙": "orange", "橙色": "orange", "橘色": "orange", "黄": "yellow", "黄色": "yellow",
    "绿": "green", "绿色": "green", "深绿": "darkgreen", "深绿色": "darkgreen", "浅绿": "lime", "浅绿色": "lime",
    "青": "cyan", "青色": "cyan", "蓝": "blue", "蓝色": "blue", "深蓝": "navy", "深蓝色": "navy", "紫": "purple",
    "紫色": "purple", "粉": "pink", "粉色": "pink", "粉红": "pink", "粉红色": "pink", "棕": "brown", "棕色": "brown",
    "咖啡色": "brown", "黑": "black", "黑色": "black", "白": "white", "白色": "white", "灰": "gray", "灰色": "gray",
}

_HEX = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")


def parse_color(value) -> tuple[int, int, int]:
    """'green', '绿色', '#34C759', '34c759' or '#3c5' -> (r, g, b). Raises ValueError otherwise."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("a colour must be a name or #RRGGBB")
    v = value.strip()
    key = re.sub(r"[\s_-]", "", v.lower())
    key = _ZH.get(v, key)
    if key in PALETTE:
        return PALETTE[key]
    m = _HEX.match(v)
    if m:
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    try:
        return ImageColor.getrgb(key)[:3]
    except ValueError:
        raise ValueError(f"unknown colour {value!r}; use a common name such as green, or #RRGGBB") from None


def to_hex(rgb) -> str:
    return "#%02X%02X%02X" % tuple(rgb[:3])
