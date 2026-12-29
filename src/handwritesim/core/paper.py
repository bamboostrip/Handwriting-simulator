"""自定义空白纸张底图（无 Qt 依赖，GUI 与 CLI 可共用）。

按尺寸、DPI、底色、纹路（横线 / 方格 / 竖线 / 点阵）绘制一张 PNG，
作为手写底图使用。生成的图片带内容指纹文件名，同样的设置重复应用只会
命中同一张图，不会堆出重复文件；同时把 DPI 写入 PNG 的 pHYs 元数据，
供导出 PDF 时按真实物理尺寸嵌入（PaperStyle.dpi -> HandwritingParams.background_dpi）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from PIL import Image, ImageDraw

# ----------------------------------------------------------------------
# 预设项：界面下拉直接展开成「名称 + 值」
# ----------------------------------------------------------------------
# 常用纸张尺寸（宽, 高，像素，名义 DPI）：DPI 决定导出 PDF 的物理页面尺寸
PAPER_SIZES: tuple[tuple[str, int, int, float], ...] = (
    ("A4 · 300 DPI（2480×3508）", 2480, 3508, 300.0),
    ("A4 · 200 DPI（1654×2339）", 1654, 2339, 200.0),
    ("A4 · 150 DPI（1240×1754）", 1240, 1754, 150.0),
    ("B5 · 300 DPI（2079×2953）", 2079, 2953, 300.0),
    ("16:9 横版（1920×1080）", 1920, 1080, 96.0),
    ("手机竖版（1080×1920）", 1080, 1920, 96.0),
)

# 底纸颜色
PAPER_COLORS: tuple[tuple[str, str], ...] = (
    ("纯白", "#ffffff"),
    ("米白", "#fdfaf1"),
    ("象牙黄", "#f7f0db"),
    ("牛皮纸", "#e8d3a9"),
    ("浅灰", "#f0f0f0"),
    ("淡绿", "#f2f8ee"),
)

# 纹路样式：值与 PaperStyle.rule 对应
RULE_STYLES: tuple[tuple[str, str], ...] = (
    ("无纹路", "none"),
    ("横线", "line"),
    ("方格", "grid"),
    ("竖线", "vertical"),
    ("点阵", "dot"),
)

# 线条颜色
RULE_COLORS: tuple[tuple[str, str], ...] = (
    ("浅蓝", "#a8c6e0"),
    ("浅灰", "#c4c4c4"),
    ("浅绿", "#b6d7b0"),
    ("浅红", "#e0a8a8"),
    ("深灰", "#8a8a8a"),
)

VALID_RULES = frozenset(value for _name, value in RULE_STYLES)
MIN_DPI = 30.0
MAX_DPI = 1200.0


@dataclass
class PaperStyle:
    """一张自定义纸张的全部绘制参数（尺寸单位为像素）。"""

    width: int = 2480
    height: int = 3508
    dpi: float = 300.0
    color: str = "#ffffff"
    rule: str = "none"
    rule_color: str = "#a8c6e0"
    rule_gap: int = 120
    rule_width: int = 2
    margin: int = 120

    def normalized(self) -> "PaperStyle":
        """把越界值夹到可用区间，避免手输尺寸把内存吃满。"""
        try:
            dpi = float(self.dpi)
        except (TypeError, ValueError):
            dpi = 300.0
        return PaperStyle(
            width=min(max(int(self.width), 200), 20000),
            height=min(max(int(self.height), 200), 20000),
            dpi=round(min(max(dpi, MIN_DPI), MAX_DPI), 2),
            color=_normalize_color(self.color, "#ffffff"),
            rule=self.rule if self.rule in VALID_RULES else "none",
            rule_color=_normalize_color(self.rule_color, "#a8c6e0"),
            rule_gap=min(max(int(self.rule_gap), 20), 2000),
            rule_width=min(max(int(self.rule_width), 0), 20),
            margin=min(max(int(self.margin), 0), 1000),
        )

    def fingerprint(self) -> str:
        """内容指纹：同设置必然同名，便于复用与查重。"""
        payload = json.dumps(asdict(self.normalized()), sort_keys=True)
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]

    def describe(self) -> str:
        """一行摘要（写进背景状态栏，便于用户确认当前用的是什么纸）。"""
        n = self.normalized()
        rule_name = next(
            (name for name, value in RULE_STYLES if value == n.rule), "无纹路"
        )
        return f"空白纸张 {n.width}×{n.height} · {rule_name} · {n.dpi:g} DPI"


def _normalize_color(value: str, fallback: str) -> str:
    """把 ``#RRGGBB`` 规范成小写；非法值退回 fallback。"""
    text = str(value or "").strip()
    if text.startswith("#") and len(text) == 7:
        try:
            int(text[1:], 16)
        except ValueError:
            return fallback
        return text.lower()
    return fallback


def render_paper(style: PaperStyle) -> Image.Image:
    """按参数绘制一张纸张图片（RGB）。"""
    s = style.normalized()
    image = Image.new("RGB", (s.width, s.height), s.color)
    if s.rule == "none":
        return image

    draw = ImageDraw.Draw(image)
    left, top = s.margin, s.margin
    right, bottom = s.width - s.margin, s.height - s.margin
    if right <= left or bottom <= top:
        return image
    width = max(1, s.rule_width)
    gap = max(1, s.rule_gap)

    if s.rule in ("line", "grid"):
        y = top + gap
        while y < bottom:
            draw.line([(left, y), (right, y)], fill=s.rule_color, width=width)
            y += gap
    if s.rule in ("vertical", "grid"):
        x = left + gap
        while x < right:
            draw.line([(x, top), (x, bottom)], fill=s.rule_color, width=width)
            x += gap
    if s.rule == "dot":
        radius = max(1, width)
        y = top + gap
        while y < bottom:
            x = left + gap
            while x < right:
                draw.ellipse(
                    [(x - radius, y - radius), (x + radius, y + radius)],
                    fill=s.rule_color,
                )
                x += gap
            y += gap

    return image


def write_paper(style: PaperStyle, out_dir: str | Path) -> Path:
    """把纸张写到目录并返回路径；已存在同参数文件时直接复用。

    PNG 同时写入 pHYs DPI 元数据，直接打印该图片时物理尺寸也正确。
    """
    s = style.normalized()
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    rule = s.rule if s.rule != "none" else "plain"
    path = target_dir / f"paper_{s.width}x{s.height}_{s.dpi:g}dpi_{rule}_{s.fingerprint()}.png"
    if path.is_file():
        return path
    render_paper(s).save(path, format="PNG", dpi=(s.dpi, s.dpi), optimize=True)
    return path


_PAPER_RULE_TOKENS = frozenset({"plain", "line", "grid", "vertical", "dot"})
_HEX_DIGITS = frozenset("0123456789abcdef")


def _generated_paper_dpi_from_name(name: str) -> float | None:
    """从 :func:`write_paper` 生成的文件名解析 DPI；不符合命名规则返回 None。

    命名规则：``paper_<宽>x<高>_<dpi>dpi_<纹路>_<12位指纹>.png``。
    文件名内嵌原始 DPI，避免 PNG pHYs 用整数「像素/米」存储带来的舍入误差
    （30 DPI 读回约 29.9974，72 DPI 读回约 72.008 等）。
    """
    parts = Path(name).stem.split("_")
    if len(parts) != 5 or parts[0] != "paper":
        return None
    dims = parts[1].split("x")
    if len(dims) != 2 or not all(part.isdigit() for part in dims):
        return None
    width, height = int(dims[0]), int(dims[1])
    if not (200 <= width <= 20000 and 200 <= height <= 20000):
        return None
    token = parts[2]
    if not token.endswith("dpi"):
        return None
    try:
        dpi = float(token[:-3])
    except ValueError:
        return None
    if not (MIN_DPI <= dpi <= MAX_DPI):
        return None
    if parts[3] not in _PAPER_RULE_TOKENS:
        return None
    fingerprint = parts[4].lower()
    if len(fingerprint) != 12 or any(ch not in _HEX_DIGITS for ch in fingerprint):
        return None
    return round(dpi, 2)


def paper_dpi_from_path(path: str | Path, fallback: float = 300.0) -> float:
    """读取由 :func:`write_paper` 生成的纸张 PNG 的 DPI，其余图片返回 fallback。

    只认「自定义纸张 / papers 目录下、文件名符合生成规则」的纸张，避免把用户普通
    背景图或命名相近的图片误当成生成纸张；文件不存在或读取失败同样安全回退。
    """
    candidate = Path(path)
    if candidate.parent.name not in ("自定义纸张", "papers") or not candidate.is_file():
        return fallback
    dpi = _generated_paper_dpi_from_name(candidate.name)
    return dpi if dpi is not None else fallback


def with_size(style: PaperStyle, width: int, height: int) -> PaperStyle:
    """便捷构造：替换尺寸（界面「自定义尺寸」用）。"""
    return replace(style, width=int(width), height=int(height))
