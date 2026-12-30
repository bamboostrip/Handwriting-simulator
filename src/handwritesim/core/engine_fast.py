"""高性能手写渲染引擎。

针对 handright 逐像素纯 Python 循环的性能瓶颈，用 numpy + scipy 重写：

1. 排版：保留 PIL 的 C 层 ImageDraw.text 逐字绘制（本就快，非瓶颈）。
2. 连通区域提取：用 scipy.ndimage.label（C 实现）替代原 Python DFS，
   一次得到所有笔画的像素标签。
3. 笔画扰动：对每个笔画用 numpy 向量化坐标变换（旋转 + 平移），
   替代逐像素 Python 循环，最后一次性写回画布。

不依赖 handright，接口与 HandwritingEngine 兼容。
"""

from __future__ import annotations

import copy
import math
import os
import random
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterator, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

from .export import save_pages
from .grid import GridLayout, GridMetrics, grid_metrics, is_closing_punct
from .ink import apply_and_blend as _ink_apply_and_blend, effect_seed as _ink_effect_seed
from .ink import InkLayer, as_coverage, blend_alpha_at as _ink_blend_at, over_coverage
from .models import HandwritingParams, Paragraph, TextRegion, TextRun, HandwritingRole, parse_color
from .paths import resolve_sdt_pack_path
from .sdt import SdtStore, open_for_params as _open_sdt_for_params

try:
    from .system_fonts import family_to_file as _family_to_file
except Exception:  # 导入失败时降级为空实现
    def _family_to_file(family: str):  # type: ignore
        return None

# 4-连通邻域结构
_CONNECTIVITY = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=bool)

# ---------------------------------------------------------------------------
# 掩码模式：antialias 开启时字形按 8 位覆盖率（"L"）栅格化，关闭时回到 1-bit
# 二值掩码（"1"）。两条路径产出的页面掩码统一为 uint8：二值路径为 0/255，
# 与旧输出逐像素一致；覆盖率路径的边缘为 1..254，经 ink.blend_alpha_at 与底色混合。
# SDT 轨迹的覆盖层随模式选 dtype：开启时 uint8（胶囊按 1px 盒式滤波写覆盖率），
# 关闭时 bool（硬边判定），由 sdt.draw_capsule 按 mask.dtype 分流。
# ---------------------------------------------------------------------------
def _mask_mode(params: HandwritingParams) -> str:
    return "L" if getattr(params, "antialias", True) else "1"


def _ink_value(params: HandwritingParams) -> int:
    """页掩码上"完全覆盖"的像素值："L" 模式为 255，"1" 模式为 1。"""
    return 255 if _mask_mode(params) == "L" else 1


def _fill_for(draw: ImageDraw.ImageDraw) -> int:
    """按目标图像模式取"实心"填充值；删除线等直接 draw 出来的图元用。"""
    return 255 if getattr(draw, "mode", "1") == "L" else 1


def _mask_u8(image: Image.Image) -> np.ndarray:
    """PIL 页掩码 → 可写 uint8 覆盖率数组（"1" 模式的 1 放大为 255）。"""
    arr = np.asarray(image)
    if arr.dtype == np.bool_:
        return arr.astype(np.uint8) * 255
    if arr.dtype != np.uint8:
        return arr.astype(np.uint8)
    return arr.copy()


def _merge_sdt(mask: np.ndarray, sdt_overlay: np.ndarray | None) -> np.ndarray:
    """把 SDT 覆盖层并入 uint8 掩码（就地修改并返回）。

    bool 覆盖层（抗锯齿关闭）按完全覆盖计入；uint8 覆盖层（开启）按覆盖率取最大值。
    """
    if sdt_overlay is None or not sdt_overlay.any():
        return mask
    if sdt_overlay.dtype == np.bool_:
        mask[sdt_overlay] = 255
    else:
        np.maximum(mask, sdt_overlay, out=mask)
    return mask


def _sdt_layer(params: HandwritingParams, shape: tuple[int, int]) -> np.ndarray:
    """SDT 轨迹的覆盖层：抗锯齿开启时为 uint8（胶囊按 1px 盒式滤波写覆盖率），否则为 bool 硬边。"""
    return np.zeros(shape, dtype=np.uint8 if _mask_mode(params) == "L" else bool)


def _stamp_max(dst: np.ndarray, ys: np.ndarray, xs: np.ndarray, values: np.ndarray) -> None:
    """把一组 (坐标, 覆盖率) 写进稠密层，重复位置取最大值。

    先按值稳定排序再花式赋值：numpy 对重复下标"最后写入者胜出"，升序后最后
    写入的恰是最大覆盖率，结果与像素顺序无关；比 ``np.maximum.at`` 快一个量级。
    """
    if ys.size == 0:
        return
    if ys.dtype != np.int64:
        ys = ys.astype(np.int64)
        xs = xs.astype(np.int64)
    order = np.argsort(values, kind="stable")
    dst[ys[order], xs[order]] = values[order]


def _stroke_labels(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """笔画连通域标签：按实心像素（覆盖率 ≥128）判定连通，半透明边缘归入相邻笔画。

    抗锯齿掩码的淡边（1..127）会把原本分离的笔画（甚至相邻字）连成一个连通域；
    直接对 ``mask > 0`` 做 ``ndimage.label`` 会让整字只得到一个扰动参数，笔画扰动
    退化成整字刚性平移。这里先对实心像素取标签（与旧 1-bit 掩码的连通性一致），
    再把边缘像素沿 4 邻域传播归到所属笔画；与任何实心像素都不连通的极淡笔画
    单独成笔，仍会参与扰动。
    """
    cov = as_coverage(mask)
    fg = cov > 0
    if not fg.any():
        return np.zeros(cov.shape, dtype=np.int32), 0
    solid = cov >= 128
    if not solid.any():
        return ndimage.label(fg, structure=_CONNECTIVITY)
    labels, n = ndimage.label(solid, structure=_CONNECTIVITY)
    pending = fg & (labels == 0)
    # 抗锯齿边缘只有 1~2 像素厚，几次邻域传播即可归位；只遍历待定像素（而非
    # 整页 grey_dilation），上限防病态输入拖慢整页。
    height, width = labels.shape
    for _ in range(8):
        py, px = np.nonzero(pending)
        if py.size == 0:
            break
        best = np.zeros(py.size, dtype=labels.dtype)
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny = py + dy
            nx = px + dx
            ok = (ny >= 0) & (ny < height) & (nx >= 0) & (nx < width)
            vals = np.zeros(py.size, dtype=labels.dtype)
            vals[ok] = labels[ny[ok], nx[ok]]
            np.maximum(best, vals, out=best)
        newly = best > 0
        if not newly.any():
            break
        labels[py[newly], px[newly]] = best[newly]
        pending[py[newly], px[newly]] = False
    if pending.any():
        extra, m = ndimage.label(pending, structure=_CONNECTIVITY)
        labels[pending] = extra[pending] + n
        n += int(m)
    return labels, int(n)


# 多页预览底图缓存：同一背景（路径+修改时间+大小）+ 目标尺寸跨页复用。
_BG_CACHE_ENABLED = True
_BG_CACHE_LIMIT = 8

# 错字候选常用汉字表（与 Rust 版 layout.rs 一致）
_COMMON_CHINESE_CHARS = (
    "的一是在了不和有大这主中人国为以我分们行"
    "产作本经发社工己等均部样出名家理"
    "学对里后小多下心然事资力么得之"
    "都平因起只没生量建长现前性那系"
    "各进最及外治与公向情老正路解"
    "问反政化无其期高强使教定重特立"
    "体代通度意见指表命战民保机关党"
    "议写论设合名同由接收改新想打放"
    "儿加用及那此实决求美品书"
    "要法务制清"
    "楚确认真各委局厅所"
)


# ---------------------------------------------------------------------------
# 排版
# ---------------------------------------------------------------------------
def _char_offset(
    offset_cache: dict[tuple[int, int], int],
    size: int,
    ch: str,
    font: ImageFont.FreeTypeFont,
) -> int:
    """取字符横向宽度，按 (字号, 字符) 缓存免去重复 getbbox。"""
    key = (size, ch)
    cached = offset_cache.get(key)
    if cached is not None:
        return cached
    offset = font.getbbox(ch)[2] - font.getbbox(ch)[0]
    offset_cache[key] = offset
    return offset


def _wrong_char(ch: str, rand: random.Random) -> str:
    """生成一个与原字符不同的错字（与 Rust 版 get_wrong_char 一致）。

    汉字从常用字表随机取；ASCII 大写/小写/数字各自随机异字；
    其他字符（标点等）原样保留（仍会画删除线）。
    """
    if "A" <= ch <= "Z":
        wrong = ch
        while wrong == ch:
            wrong = chr(ord("A") + rand.randrange(26))
        return wrong
    if "a" <= ch <= "z":
        wrong = ch
        while wrong == ch:
            wrong = chr(ord("a") + rand.randrange(26))
        return wrong
    if "0" <= ch <= "9":
        wrong = ch
        while wrong == ch:
            wrong = chr(ord("0") + rand.randrange(10))
        return wrong
    if "\u4e00" <= ch <= "\u9fa5":
        wrong = ch
        while wrong == ch:
            wrong = _COMMON_CHINESE_CHARS[rand.randrange(len(_COMMON_CHINESE_CHARS))]
        return wrong
    return ch


def _is_sdt_han(ch: str) -> bool:
    """SDT 实验后端只替换手写汉字（CJK 统一表意文字）。"""
    return len(ch) == 1 and ("\u3400" <= ch <= "\u4dbf" or "\u4e00" <= ch <= "\u9fff")


def _sdt_try_draw(
    sdt: SdtStore | None,
    ch: str,
    x: float,
    y: float,
    font: ImageFont.FreeTypeFont,
    overlay: np.ndarray | None,
    *,
    printed: bool = False,
) -> bool:
    """命中自定义 SDT 轨迹时画进 overlay 并返回 True；否则返回 False 走字体。"""
    if printed or sdt is None or overlay is None:
        return False
    if not _is_sdt_han(ch) or not sdt.contains(ch):
        return False
    try:
        bbox = font.getbbox(ch)
    except Exception:
        return False
    left = float(round(x)) + float(bbox[0])
    top = float(round(y)) + float(bbox[1])
    bw = float(bbox[2] - bbox[0])
    bh = float(bbox[3] - bbox[1])
    if bw <= 0.0 or bh <= 0.0:
        return False
    try:
        return bool(
            sdt.rasterize_char(ch, overlay, left, top, bw, bh, float(font.size))
        )
    except Exception:
        return False


def _bezier_strike(draw: ImageDraw.ImageDraw, rng: random.Random, x0: float, y0: float,
                   x1: float, y1: float, thickness: int, waviness: float) -> None:
    """画一条带随机弧度的二次贝塞尔删除线段（与 Rust 版 draw_bezier_line 一致）。

    控制点取中点沿法线偏移 waviness，5 段折线一次 draw.line 绘制（C 层执行）。
    """
    mx = (x0 + x1) / 2.0
    my = (y0 + y1) / 2.0
    dx = x1 - x0
    dy = y1 - y0
    length = max(math.hypot(dx, dy), 1.0)
    nx = -dy / length
    ny = dx / length
    offset = 0.0 if waviness <= 0.0 else rng.uniform(-waviness, waviness)
    cx = mx + nx * offset
    cy = my + ny * offset
    points = [(x0, y0)]
    for step in range(1, 6):
        t = step / 5.0
        mt = 1.0 - t
        points.append((mt * mt * x0 + 2.0 * mt * t * cx + t * t * x1,
                       mt * mt * y0 + 2.0 * mt * t * cy + t * t * y1))
    # ImageDraw.line 本身不做抗锯齿：删除线在 "L" 掩码上仍是 255 的硬边线条
    draw.line(points, fill=_fill_for(draw), width=thickness)


def _draw_strikeout(draw: ImageDraw.ImageDraw, rng: random.Random, x: float, y_top: float,
                    size: int, wrong_advance: int, angle: float, style: str, ascent: int) -> None:
    """对错字字符绘制删除线（与 Rust 版 draw_miswrite 一致）。

    y_top 为该字符的行顶坐标；angle 为删除线倾角（rad）；粗细/弧度参数
    直接移植 Rust 的调参结果：厚度 max(size*0.035, 1.5)、波动 size*0.08。
    """
    mid_x = x + wrong_advance / 2.0
    mid_y = y_top + ascent * 0.45
    ct = math.cos(angle)
    st = math.sin(angle)
    half_w = wrong_advance * 0.55
    half_h = size * 0.4
    thickness = max(round(size * 0.035), 2)
    waviness = size * 0.08
    if style in ("line", "double_line"):
        rx = half_w * ct
        ry = half_w * st
        _bezier_strike(draw, rng, mid_x - rx, mid_y - ry, mid_x + rx, mid_y + ry, thickness, waviness)
        if style == "double_line":
            offset_y = size * 0.1
            _bezier_strike(draw, rng, mid_x - rx, mid_y - ry - offset_y,
                           mid_x + rx, mid_y + ry - offset_y, thickness, waviness)
            _bezier_strike(draw, rng, mid_x - rx, mid_y - ry + offset_y,
                           mid_x + rx, mid_y + ry + offset_y, thickness, waviness)
    elif style == "slash":
        _bezier_strike(draw, rng, mid_x + half_w * 0.7, mid_y - half_h,
                       mid_x - half_w * 0.7, mid_y + half_h, thickness, waviness)
    else:  # cross
        _bezier_strike(draw, rng, mid_x - half_w * 0.7, mid_y - half_h,
                       mid_x + half_w * 0.7, mid_y + half_h, thickness, waviness)
        _bezier_strike(draw, rng, mid_x + half_w * 0.7, mid_y - half_h,
                       mid_x - half_w * 0.7, mid_y + half_h, thickness, waviness)


# 参照字“十”（横竖各一）用于测量笔画粗细；(字体路径, 字号) -> 笔画宽度
_STROKE_PROBE_CHAR = "十"
_stroke_width_cache: dict[tuple[str, int], float] = {}


def _stroke_width(font: ImageFont.FreeTypeFont) -> float:
    """测量字体在 font.size 下的笔画宽度（像素），按 (字体标识, 字号) 缓存。

    直接用已加载的字体对象渲染探针字符，避免按路径重开字体文件：
    Windows 上非 ASCII 路径的字体由 PIL 以字节加载，font_variant 生成的
    变体字体 .path 是已消费的 BytesIO，重开会读到空内容报 cannot open resource。
    用距离变换取笔画中轴像素到背景距离的两倍（90 分位数抗边缘杂点）。
    """
    size = font.size
    path = font.path
    if isinstance(path, (str, bytes, os.PathLike)):
        cache_key = (path, size)
    elif hasattr(path, "getvalue"):
        cache_key = (path.getvalue(), size)
    else:
        cache_key = (id(font), size)
    cached = _stroke_width_cache.get(cache_key)
    if cached is not None:
        return cached
    probe_size = size * 2
    img = Image.new("1", (probe_size, probe_size), 0)
    ImageDraw.Draw(img).text((size // 2, size // 2), _STROKE_PROBE_CHAR, fill=1, font=font)
    arr = np.asarray(img, dtype=bool)
    if not arr.any():
        width = max(size * 0.035, 1.5)
    else:
        dist = ndimage.distance_transform_edt(arr)
        width = 2.0 * float(np.percentile(dist[arr], 90))
    _stroke_width_cache[cache_key] = width
    return width


def _paste_thickened_char(draw: ImageDraw.ImageDraw, x: float, y: float, text: str,
                          small_font: ImageFont.FreeTypeFont,
                          full_font: ImageFont.FreeTypeFont) -> None:
    """按原字号笔画粗细绘制小字重写（模拟同一支笔）。

    小字号字形的笔画随字号等比变细，先把小字画到临时画布，
    再按（原笔画 - 小字笔画）/2 的半径膨胀补齐后贴回。

    目标为 "L" 掩码（抗锯齿）时临时画布同样用 "L"，膨胀改用灰度膨胀保留
    边缘覆盖率，``draw.bitmap`` 会按覆盖率混合贴回；目标为 "1" 时保持原
    二值路径，输出与旧版逐像素一致。
    """
    radius = (_stroke_width(full_font) - _stroke_width(small_font)) / 2.0
    antialias = getattr(draw, "mode", "1") == "L"
    ink = 255 if antialias else 1
    if radius < 0.5:
        draw.text((round(x), round(y)), text, fill=ink, font=small_font)
        return
    r = round(radius)
    pad = r + 4
    w = math.ceil(small_font.getlength(text)) + 2 * pad
    ascent, descent = small_font.getmetrics()
    h = ascent + descent + 2 * pad
    temp = Image.new("L" if antialias else "1", (w, h), 0)
    ImageDraw.Draw(temp).text((pad, pad), text, fill=ink, font=small_font)
    # 菱形结构：只沿横竖方向加粗，避免方形膨胀把密集小字的近邻笔画糊成一片
    ys, xs = np.indices((2 * r + 1, 2 * r + 1)) - r
    structure = np.abs(ys) + np.abs(xs) <= r
    if antialias:
        arr = ndimage.grey_dilation(np.asarray(temp, dtype=np.uint8), structure=structure)
    else:
        arr = ndimage.binary_dilation(np.asarray(temp, dtype=bool), structure=structure)
    draw.bitmap((round(x) - pad, round(y) - pad), Image.fromarray(arr), fill=ink)


def _draw_miswrite(draw: ImageDraw.ImageDraw, rng: random.Random, x: float, y_top: float,
                   size: int, wrong_advance: int, angle: float, style: str,
                   font: ImageFont.FreeTypeFont, correct_ch: str, draw_small: bool,
                   resolve_font, offset_cache: dict[tuple[int, int], int]) -> None:
    """画删除线；draw_small 时在正上方略偏右补画小一号重写（Above 模式）。"""
    ascent = font.getmetrics()[0]
    _draw_strikeout(draw, rng, x, y_top, size, wrong_advance, angle, style, ascent)
    if draw_small:
        small_size = max(round(size * 0.6), 1)
        small_font = resolve_font(small_size)
        ascent_small = small_font.getmetrics()[0]
        rx = rng.uniform(-size * 0.03, size * 0.03)
        ry = rng.uniform(-size * 0.03, size * 0.03)
        small_x = x + wrong_advance * 0.45 + rx
        small_baseline = max(y_top - size * 0.45 + ascent_small + ry, ascent_small)
        _paste_thickened_char(draw, small_x, small_baseline - ascent_small,
                              correct_ch, small_font, font)


def _bottom_align_shift(mask: np.ndarray, height: int) -> int:
    """计算把区域框内墨迹贴到框底所需的下移量（``valign="bottom"``）。

    基线框的语义是「框底 = 书写基线」。引擎默认从框顶起笔，直接合成会让字
    浮在基线上方小半行。只依据前景 ``mask[:height]`` 计算，且只向下平移，
    不裁掉用户溢出的开头内容；空框返回 0。
    """
    if height <= 0 or mask.size == 0:
        return 0
    band = mask[:height]
    rows = np.flatnonzero(np.any(band, axis=1))
    if rows.size == 0:
        return 0
    return max(0, (height - 1) - int(rows[-1]))


def _shift_mask_down(mask: np.ndarray, shift: int, height: int) -> np.ndarray:
    """将前景掩码向下平移 ``shift`` 并裁成 ``(height, width)``；混排层共用同一偏移量。"""
    width = mask.shape[1] if mask.ndim == 2 else 0
    out = np.zeros((max(0, height), width), dtype=mask.dtype)
    if shift <= 0 or height <= 0:
        src = mask[:height]
        out[: src.shape[0]] = src
        return out
    src = mask[: max(0, height - shift)]
    out[shift : shift + src.shape[0]] = src
    return out


def _region_has_text(region: TextRegion) -> bool:
    """区域是否包含可渲染文字（纯文本或段落/runs）；空占位区域不进入区域渲染路径。"""
    return bool(region.text.strip()) or bool(
        region.paragraphs
        and any(p.plain_text().strip() or p.text.strip() for p in region.paragraphs)
    )


def _page_top_margin(params: HandwritingParams, page_index: int) -> float:
    """按页取上边距：page_top_margins 覆盖 top_margin，越界回退单值。"""
    margins = params.page_top_margins
    if margins and 0 <= page_index < len(margins):
        return float(margins[page_index])
    return float(params.top_margin)


def _grid_page_geometry(
    params: HandwritingParams,
    grid: GridLayout,
    width: int,
    height: int,
    page_index: int,
) -> tuple[GridMetrics | None, float]:
    """第 page_index 页的格子几何与首行顶边 y（逐页上边距覆盖 grid.y0）。"""
    y0 = float(grid.y0)
    margins = params.page_top_margins
    if margins and 0 <= page_index < len(margins):
        y0 = float(margins[page_index])
    if y0 == float(grid.y0):
        return grid_metrics(grid, width, height), y0
    return grid_metrics(replace(grid, y0=y0), width, height), y0


def _layout_text(
    params: HandwritingParams,
    rand: random.Random,
    text: str,
    start: int,
    width: int,
    height: int,
    force_first_line: bool = False,
    sdt: SdtStore | None = None,
    page_index: int = 0,
) -> Tuple[np.ndarray, int]:
    """在 width×height 画布内排版文字，返回前景掩码与消费的字符数。

    复刻 handright 的 _draw_page + _flow_layout 逻辑：逐字绘制、
    行/字/字号高斯扰动、end_chars/start_chars 换行规则。
    页面路径传背景尺寸，区域路径传框选矩形的宽高；
    区域路径传 force_first_line=True，矩形再矮也至少排一行。

    返回 uint8 覆盖率掩码：抗锯齿开启时边缘为 1..254，关闭时为 0/255。
    """
    page = Image.new(_mask_mode(params), (width, height), 0)
    ink = _ink_value(params)
    sdt_overlay = _sdt_layer(params, (height, width)) if sdt is not None else None

    def finish(consumed: int) -> Tuple[np.ndarray, int]:
        mask = _merge_sdt(_mask_u8(page), sdt_overlay)
        return mask, consumed

    # 纯背景预览（无文字）时不加载字体，允许 font_path 为空
    if start >= len(text):
        return finish(start)
    draw = ImageDraw.Draw(page)
    base_font = ImageFont.truetype(params.font_path, size=int(params.font_size))
    # 按字号缓存字体与字符宽度，避免每次扰动都重建字体/重新测量
    font_cache: dict[int, ImageFont.FreeTypeFont] = {}
    offset_cache: dict[tuple[int, int], int] = {}

    font_size = params.font_size
    # 行距含字高；用浮点加法而非 total_line_spacing 属性（其内部 int()
    # 截断会破坏预览降采样传入的浮点参数，导致行线错位累积）
    line_spacing = float(params.line_spacing) + float(params.font_size)
    end_chars = params.end_chars
    start_chars = params.start_chars
    top, bottom = _page_top_margin(params, page_index), params.bottom_margin
    left, right = params.left_margin, params.right_margin
    text_len = len(text)

    font_size_int = int(font_size)

    # 错字参数提前解包（循环内避免属性查找）
    miswrite_rate = params.miswrite_rate
    miswrite_active = miswrite_rate > 0
    mode = params.miswrite_rewrite_mode
    strikeout_style = params.miswrite_strikeout_style

    def resolve_font(size: int) -> ImageFont.FreeTypeFont:
        if size not in font_cache:
            font_cache[size] = (
                base_font if size == font_size else base_font.font_variant(size=size)
            )
        return font_cache[size]

    i = start
    if force_first_line:
        # 区域路径：首行紧贴区域顶部；矮单行区域（放不下 1.8 行）且无边距时
        # 垂直居中。避免继承整页行距把首字推出框外（对齐 Rust layout.rs）。
        if height > font_size * 1.8 or top > 0:
            y = top
        else:
            y = max((height - font_size) / 2.0, 0)
    else:
        y = top + line_spacing - font_size
    first_line = True
    # 纯文本分页器按 consumed 前进：即使页面太矮/行距太大导致首行起点已在
    # 底边之外，也必须让本页至少消费一个字符，否则 next_start 永远等于 start，
    # generate_pages 会无限产出空页。正常能放下首行时该兜底不触发。
    while (
        y <= height - bottom - font_size
        or (force_first_line and first_line)
        or (first_line and start < text_len)
    ):
        first_line = False
        x = left
        line_has_char = False
        while True:
            if i >= text_len:
                return finish(i)
            ch = text[i]
            if ch == "\n":
                i += 1
                break
            # 一行至少消费一个可见字符：极窄画布或超大边距时若首字也放不下，
            # 不能空转重复开同一行（否则 start 永不前进，分页生成会无限循环）。
            if line_has_char:
                if x > width - right - 2 * font_size and ch in start_chars:
                    break
                if x > width - right - font_size and ch not in end_chars:
                    break

            yj = round(rand.gauss(y, params.line_spacing_sigma))
            font = base_font
            size = font_size_int
            if params.font_size_sigma:
                size = max(round(rand.gauss(font_size, params.font_size_sigma)), 1)
                if size != font_size:
                    font = resolve_font(size)
            word_noise = rand.gauss(0, params.word_spacing_sigma)
            # 写错字模拟：判定只影响渲染，不参与换行；rate=0 时不消耗 RNG（零回归）
            miswrite = False
            if miswrite_active and rand.random() < miswrite_rate:
                miswrite = True
                wrong_ch = _wrong_char(ch, rand)
                angle = rand.gauss(0, 0.15)
                local_seed = rand.getrandbits(64)
            drawn_ch = wrong_ch if miswrite else ch
            if not _sdt_try_draw(sdt, drawn_ch, x, yj, font, sdt_overlay):
                draw.text((round(x), yj), drawn_ch, fill=ink, font=font)
            offset = _char_offset(offset_cache, size, drawn_ch, font)
            char_x = x
            x += params.word_spacing + offset + word_noise
            if miswrite:
                local = random.Random(local_seed)
                _draw_miswrite(
                    draw, local, char_x, yj, size, offset, angle,
                    strikeout_style, font, ch, mode == "above",
                    resolve_font, offset_cache,
                )
                if mode == "rewrite":
                    if not _sdt_try_draw(sdt, ch, x, yj, font, sdt_overlay):
                        draw.text((round(x), yj), ch, fill=ink, font=font)
                    x += _char_offset(offset_cache, size, ch, font) + params.word_spacing

            i += 1
            line_has_char = True
            if i >= text_len:
                return finish(i)
        y += line_spacing
    return finish(i)


def _split_text_rows(rows: np.ndarray) -> list[tuple[int, int]]:
    """把行聚合的 bool 数组按连续段分组，返回 [start, end) 列表。"""
    groups: list[tuple[int, int]] = []
    start: int | None = None
    for idx, v in enumerate(rows):
        if v and start is None:
            start = idx
        elif not v and start is not None:
            groups.append((start, idx))
            start = None
    if start is not None:
        groups.append((start, len(rows)))
    return groups


def _assign_text_bands(
    mask: np.ndarray,
    line_ys: list[float],
    bounds_by_line: dict[int, list[tuple[float, float]]],
    font_size: float,
    line_spacing: float,
) -> list[tuple[np.ndarray | None, float]]:
    """把连通行带按实际字形 bbox 归属到逻辑行。

    旧实现用 ``band.top < yk + line_spacing/2`` 判定，行距很紧或字体 top
    bearing 大于半行距时会把前面的行带错给下一行并丢掉最后一行；这里改为
    与每行实际绘制的字形竖向包围盒求重叠（无重叠时取中心距离最近行）。
    """
    assigned = _assign_band_spans(mask, line_ys, bounds_by_line)
    off_min = -0.85 * float(font_size) - 0.25 * line_spacing
    off_max = 0.8 * line_spacing
    lines: list[tuple[np.ndarray | None, float]] = []
    for li, yk in enumerate(line_ys):
        span = assigned.get(li)
        if span is None:
            lines.append((None, 0.0))
        else:
            s, e = span
            off = min(max(float(s) - yk, off_min), off_max)
            lines.append((mask[s:e], off))
    return lines


def _assign_band_spans(
    mask: np.ndarray,
    line_ys: list[float],
    bounds_by_line: dict[int, list[tuple[float, float]]],
) -> dict[int, tuple[int, int]]:
    """按字形 bbox 重叠把连通行带映射到逻辑行，返回 {line_index: (s, e)}。"""
    rows = np.any(mask, axis=1)
    bands = _split_text_rows(rows)
    assigned: dict[int, tuple[int, int]] = {}
    for s, e in bands:
        mid = (s + e) / 2.0
        best_li: int | None = None
        best_key: tuple[float, float] | None = None
        for li, intervals in bounds_by_line.items():
            if li < 0 or li >= len(line_ys) or not intervals:
                continue
            overlap = 0.0
            dist = float("inf")
            for y0, y1 in intervals:
                if y1 <= y0:
                    continue
                lo = max(float(s), float(y0))
                hi = min(float(e), float(y1))
                if hi > lo:
                    overlap += hi - lo
                if y0 <= mid <= y1:
                    d = 0.0
                elif mid < y0:
                    d = y0 - mid
                else:
                    d = mid - y1
                dist = min(dist, d)
            if not np.isfinite(dist):
                continue
            key = (overlap, -dist)
            if best_key is None or key > best_key:
                best_key = key
                best_li = li
        if best_li is not None:
            prev = assigned.get(best_li)
            assigned[best_li] = (s, e) if prev is None else (min(prev[0], s), max(prev[1], e))
    return assigned


# ---------------------------------------------------------------------------
# 多角色 Run 混排辅助
# ---------------------------------------------------------------------------

def _color_hex_for_run(params: HandwritingParams, run: TextRun, role: HandwritingRole | None) -> str:
    if run.color:
        return run.color
    if role and role.color:
        return role.color
    return params.color

def _effective_font_for_run(
    params: HandwritingParams, role: HandwritingRole | None, size: int,
    font_cache_keyed: dict[tuple[str, int], ImageFont.FreeTypeFont]
) -> ImageFont.FreeTypeFont:
    fp = role.font_path if (role and role.font_path) else params.font_path
    # 缓存 key (路径, 字号)
    key = (fp, size)
    cached = font_cache_keyed.get(key)
    if cached is not None:
        return cached
    try:
        font = ImageFont.truetype(fp, size=size)
    except Exception:
        # 回退主字体
        font = ImageFont.truetype(params.font_path, size=size)
    font_cache_keyed[key] = font
    return font

def _role_perturb_overrides(params: HandwritingParams, role: HandwritingRole | None) -> tuple[int, int, float]:
    """返回该角色实际的 (perturb_x, perturb_y, perturb_theta)；打印体强制 0。"""
    if role and role.printed:
        return 0, 0, 0.0
    px = role.perturb_x_sigma if (role and role.perturb_x_sigma is not None) else params.perturb_x_sigma
    py = role.perturb_y_sigma if (role and role.perturb_y_sigma is not None) else params.perturb_y_sigma
    pt = role.perturb_theta_sigma if (role and role.perturb_theta_sigma is not None) else params.perturb_theta_sigma
    return int(px), int(py), float(pt)

def _layout_paragraph_plain(
    params: HandwritingParams,
    rand: random.Random,
    paragraph: Paragraph,
    width: int,
    sdt: SdtStore | None = None,
) -> list[tuple[np.ndarray | None, float]]:
    """原 _layout_paragraph 的纯文本实现（兼容保持不变）。"""
    base_font = ImageFont.truetype(params.font_path, size=int(params.font_size))
    font_cache: dict[int, ImageFont.FreeTypeFont] = {}
    font_size = params.font_size
    font_size_int = int(font_size)
    line_spacing = float(params.line_spacing) + float(params.font_size)
    end_chars = params.end_chars
    start_chars = params.start_chars
    left = params.left_margin
    right = params.right_margin
    text = paragraph.text
    text_len = len(text)

    # 按字号缓存字符宽度，避免重复 getbbox
    offset_cache: dict[tuple[int, int], int] = {}

    # 错字参数提前解包（循环内避免属性查找）
    miswrite_rate = params.miswrite_rate
    miswrite_active = miswrite_rate > 0
    mode = params.miswrite_rewrite_mode
    strikeout_style = params.miswrite_strikeout_style

    def resolve_font(size: int) -> ImageFont.FreeTypeFont:
        if size not in font_cache:
            font_cache[size] = (
                base_font if size == font_size else base_font.font_variant(size=size)
            )
        return font_cache[size]

    # 阶段一：纯排版（不绘制），随机数消耗顺序与纯文本路径完全一致，
    # 记录每字的 (错字, 原字, x, y, 字号, 行号, 错字标记, 倾角, 局部种子, 重写x)
    # 与每行结束 x（含空格推进量）。错字判定插在每字扰动之后，rate=0 短路。
    chars: list[tuple[str, str, float, int, int, int, bool, float, int, float]] = []
    line_x_ends: list[float] = []
    i = 0
    y = line_spacing - font_size
    line_ys: list[float] = []
    while i < text_len:
        line_ys.append(y)
        x = left + (paragraph.first_line_indent if i == 0 else 0)
        line_has_char = False
        while i < text_len:
            ch = text[i]
            if ch == "\n":
                i += 1
                break
            if (
                not line_has_char
                and i == 0
                and paragraph.first_line_indent
                and (
                    (x > width - right - 2 * font_size and ch in start_chars)
                    or (x > width - right - font_size and ch not in end_chars)
                )
            ):
                # 首行缩进超过可用行宽时放弃缩进，至少让段首字落在区域内，
                # 避免首行每次都在零进度下重排（无限循环）。
                x = left
            # 一行至少消费一个可见字符；极窄宽度下即使无缩进也放不下首字时，
            # 仍先画出再在下一字前换行，保证 i 严格前进。
            if line_has_char:
                if x > width - right - 2 * font_size and ch in start_chars:
                    break
                if x > width - right - font_size and ch not in end_chars:
                    break
            yj = round(rand.gauss(y, params.line_spacing_sigma))
            size = font_size_int
            if params.font_size_sigma:
                size = max(round(rand.gauss(font_size, params.font_size_sigma)), 1)
                if size != font_size:
                    resolve_font(size)
            word_noise = rand.gauss(0, params.word_spacing_sigma)
            miswrite = False
            wrong_ch = ch
            angle = 0.0
            local_seed = 0
            if miswrite_active and rand.random() < miswrite_rate:
                miswrite = True
                wrong_ch = _wrong_char(ch, rand)
                angle = rand.gauss(0, 0.15)
                local_seed = rand.getrandbits(64)
            font = resolve_font(size) if size != font_size_int else base_font
            offset = _char_offset(offset_cache, size, wrong_ch, font)
            x_next = x + params.word_spacing + offset + word_noise
            rewrite_x = x_next if (miswrite and mode == "rewrite") else 0.0
            chars.append((wrong_ch, ch, x, yj, size, len(line_ys) - 1,
                          miswrite, angle, local_seed, rewrite_x))
            x = x_next
            if miswrite and mode == "rewrite":
                x += _char_offset(offset_cache, size, ch, font) + params.word_spacing
            line_has_char = True
            i += 1
        line_x_ends.append(x)
        y += line_spacing

    if not line_ys:
        return []

    # 右对齐：按每行逻辑宽度（含尾部空格）平移到右边距，
    # 这样尾部空格能把文字从右缘“顶”进来，与 Word 行为一致
    shifts: list[float] | None = None
    if paragraph.align == "right":
        right_x = float(width) - float(right)
        shifts = [right_x - xe for xe in line_x_ends]

    # 居中：按锚定字符（含 Rewrite 重写墨迹范围）计算每行平移，
    # 使小字带/重写与锚定字符同移，避免行带被独立居中导致漂移
    center_shifts: list[float] | None = None
    if paragraph.align == "center":
        min_x = [float("inf")] * len(line_ys)
        max_x = [float("-inf")] * len(line_ys)
        for wrong_ch, correct_ch, cx, cy, size, li, miswrite, angle, local_seed, rewrite_x in chars:
            f = resolve_font(size) if size != font_size_int else base_font
            w = _char_offset(offset_cache, size, wrong_ch, f)
            if cx < min_x[li]:
                min_x[li] = cx
            right_w = cx + w
            if miswrite and mode == "rewrite":
                right_w = max(right_w, rewrite_x + _char_offset(offset_cache, size, correct_ch, f))
            if right_w > max_x[li]:
                max_x[li] = right_w
        center_shifts = [
            0.0 if min_x[li] > max_x[li]
            else (float(width) - (max_x[li] - min_x[li])) / 2.0 - min_x[li]
            for li in range(len(line_ys))
        ]

    # 阶段二：逐行在局部画布绘制再裁剪墨迹。每个字的扰动/错字随机种子已在
    # 阶段一固定，逐行绘制与整段画布像素等价；关键是 Above 小字、重写或紧行距
    # 产生跨行重叠墨迹时，不会再把一个连通行带整体错配给某一行而丢失/串行。
    chars_by_line: dict[int, list[tuple]] = {}
    for item in chars:
        chars_by_line.setdefault(item[5], []).append(item)
    off_min = -0.85 * float(params.font_size) - 0.25 * line_spacing
    off_max = 0.8 * line_spacing
    lines: list[tuple[np.ndarray | None, float]] = []
    for li, yk in enumerate(line_ys):
        items = chars_by_line.get(li)
        if not items:
            lines.append((None, 0.0))
            continue
        max_cy = max(int(item[3]) for item in items)
        min_cy = min(int(item[3]) for item in items)
        max_size = max(int(item[4]) for item in items)
        pad = int(math.ceil(1.5 * max_size + 4))
        # 允许局部画布原点为负：首行 y≈0 时 Above 小字会落在段落下边界上方，
        # 必须保留并通过负 off 在页面偏上位置绘制，不能从 0 行裁掉。
        origin_y = min_cy - pad
        local_h = max(1, max_cy + pad - origin_y + 1)
        page = Image.new(_mask_mode(params), (width, local_h), 0)
        ink = _ink_value(params)
        draw = ImageDraw.Draw(page)
        sdt_overlay = _sdt_layer(params, (local_h, width)) if sdt is not None else None
        for wrong_ch, correct_ch, cx, cy_abs, size, _li, miswrite, angle, local_seed, rewrite_x in items:
            font = base_font if size == font_size_int else resolve_font(size)
            cy = int(cy_abs) - origin_y
            shift = 0.0
            if shifts is not None:
                shift = shifts[li]
            elif center_shifts is not None:
                shift = center_shifts[li]
            dx = cx + shift
            if not _sdt_try_draw(sdt, wrong_ch, dx, cy, font, sdt_overlay):
                draw.text((round(dx), cy), wrong_ch, fill=ink, font=font)
            if miswrite:
                local = random.Random(local_seed)
                wrong_advance = _char_offset(offset_cache, size, wrong_ch, font)
                _draw_miswrite(
                    draw, local, dx, cy, size, wrong_advance, angle,
                    strikeout_style, font, correct_ch, mode == "above",
                    resolve_font, offset_cache,
                )
                if mode == "rewrite":
                    if not _sdt_try_draw(sdt, correct_ch, rewrite_x + shift, cy, font, sdt_overlay):
                        draw.text((round(rewrite_x + shift), cy), correct_ch, fill=ink, font=font)
        mask = _merge_sdt(_mask_u8(page), sdt_overlay)
        rows = np.flatnonzero(np.any(mask, axis=1))
        if rows.size == 0:
            lines.append((None, 0.0))
            continue
        s, e = int(rows[0]), int(rows[-1]) + 1
        abs_s = origin_y + s
        off = min(max(float(abs_s) - yk, off_min), off_max)
        lines.append((mask[s:e].copy(), off))
    return lines


def _layout_paragraph_mixed(
    params: HandwritingParams,
    rand: random.Random,
    paragraph: Paragraph,
    width: int,
    sdt: SdtStore | None = None,
) -> list[tuple[dict[str, np.ndarray] | None, float]]:
    """多 Run 混排段落渲染，返回逐行列表 [(该行各颜色的mask字典, 偏移)]。

    每个字典 key 为 #RRGGBB 颜色，value 为该行该颜色的裁剪掩码（H行×W列）。
    空行对应 (None, 0.0)。画布高度按段落自身高度创建。
    支持不同 Run 不同字体/字号/颜色同行混排，自然换行。
    """
    # 角色映射
    role_map: dict[int, HandwritingRole] = {r.id: r for r in params.effective_roles()}
    runs = paragraph.runs or []
    if not runs:
        return [(None, 0.0)]
    # 为每个 Run 解析有效字体/颜色
    # 缓存 (font_path, size) -> font
    font_cache_keyed: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
    offset_cache: dict[tuple[str, int, str], int] = {}  # (font_path, size, ch) -> advance
    # 为便于后续测量，预构建 run_infos
    # 每个 run 的基础字号（未扰动）
    # 每个 Run 的合并键：role_id + 颜色 + 字体区分（用于分层扰动，避免打印/手写同色被合并）
    run_bases: list[tuple[str, str, int, str, bool, HandwritingRole | None, bool, int]] = []  # (text, font_path, base_size, color_hex, printed, role, bold, role_id)
    # (role_id, color) 按首个 Run 出现顺序去重：层绘制/扰动/墨迹种子都对顺序敏感，
    # 不能用 set 迭代顺序，否则会随 PYTHONHASHSEED 改变而破坏跨进程确定性。
    distinct_keys: list[tuple[int, str]] = []
    for run in runs:
        role = role_map.get(run.role_id)
        # 与 _perturb_mask_colored / 墨迹分层一致：id=1 始终是打印体语义；
        # 自定义 roles 列表漏列 id=1 时也不能把它降级成会被扰动的手写层。
        is_printed = bool(role.printed) if role else run.role_id == 1
        is_bold = bool(getattr(run, "bold", False)) and is_printed
        if is_printed and (run.font_family or run.font_file or run.font_size or is_bold):
            if is_bold and (not run.font_family or run.font_family.strip().lower() in ("仿宋", "仿宋_gb2312", "fangsong", "simfang", "宋体", "simsun")):
                try:
                    p = _family_to_file("黑体")
                    fp = str(p) if p and Path(p).is_file() else (run.font_file or (role.font_path if role and role.font_path else params.font_path))
                except Exception:
                    fp = run.font_file or (role.font_path if role and role.font_path else params.font_path)
            elif run.font_file and Path(run.font_file).is_file():
                fp = run.font_file
            elif run.font_family:
                try:
                    p = _family_to_file(run.font_family)
                    if p and Path(p).is_file():
                        fp = str(p)
                    else:
                        fp = role.font_path if (role and role.font_path) else params.font_path
                except Exception:
                    fp = role.font_path if (role and role.font_path) else params.font_path
            else:
                fp = role.font_path if (role and role.font_path) else params.font_path
        else:
            fp = role.font_path if (role and role.font_path) else params.font_path
        # Run 字号覆盖对打印体与手写体都生效（Markdown 标题等富文本样式）。
        if run.font_size and run.font_size > 0:
            base_sz = float(run.font_size)
        else:
            base_sz = float(role.font_size if (role and role.font_size > 0) else params.font_size)
        col = _color_hex_for_run(params, run, role)
        printed = is_printed
        key = (run.role_id, col.lower())
        if key not in distinct_keys:
            distinct_keys.append(key)
        run_bases.append((run.text, fp, base_sz, col.lower(), printed, role, is_bold, run.role_id))

    line_spacing = float(params.line_spacing) + float(params.font_size)
    end_chars = params.end_chars
    start_chars = params.start_chars
    left = params.left_margin
    right = params.right_margin

    # 扁平字符流：记录每个字符归属的 run_idx，便于按 run 取字体/颜色
    # 结构: (ch, run_idx)
    flat: list[tuple[str, int]] = []
    for idx, (text, _, _, _, _, _, _, _) in enumerate(run_bases):
        for ch in text:
            flat.append((ch, idx))
    n = len(flat)
    miswrite_rate = params.miswrite_rate
    miswrite_active = miswrite_rate > 0
    mode = params.miswrite_rewrite_mode
    strikeout_style = params.miswrite_strikeout_style

    def char_font_and_size(run_idx: int, size: int) -> ImageFont.FreeTypeFont:
        _, fp, _, _, _, _, _, _ = run_bases[run_idx]
        # 直接使用 run_bases 解析好的 fp（含打印体原文系统字体），避免再次回落到角色字体
        key = (fp, size)
        cached = font_cache_keyed.get(key)
        if cached is not None:
            return cached
        try:
            font = ImageFont.truetype(fp, size=size)
        except Exception:
            # 回落手写主字体
            try:
                font = ImageFont.truetype(params.font_path, size=size)
            except Exception:
                font = ImageFont.load_default()
        font_cache_keyed[key] = font
        return font

    def char_offset_for(run_idx: int, size: int, ch: str) -> int:
        _, fp, _, _, _, _, _, _ = run_bases[run_idx]
        key = (fp, size, ch)
        cached = offset_cache.get(key)
        if cached is not None:
            return cached
        font = char_font_and_size(run_idx, size)
        off = font.getbbox(ch)[2] - font.getbbox(ch)[0]
        offset_cache[key] = off
        return off

    # 阶段一：排版规划，消耗随机数与纯文本路径一致的顺序（但 per-run 字体影响宽度）
    # 记录每字 (wrong_ch, correct_ch, x, yj, size, li, miswrite, angle, local_seed, rewrite_x, run_idx, color, bold)
    chars: list[tuple[str, str, float, int, int, int, bool, float, int, float, int, str, bool]] = []
    line_x_ends: list[float] = []
    line_ys: list[float] = []
    i = 0
    y = line_spacing - float(params.font_size)
    # run pointer通过 flat 索引 i 来定位
    # 为便于换行判断，我们需要在内层通过 flat[i] 获取当前 run_idx 与字符
    line_start_i = 0
    # 简化：直接按 flat 顺序推进，但段首缩进仅第一行生效
    # 为与 plain 一致，段首缩进加入首行 x 起点
    # 这里复刻 plain 的两层循环结构，但字符源改为 flat
    # 外层：行
    pos = 0
    while pos < n:
        line_ys.append(y)
        # 首行缩进仅对段内首行生效（pos==0 时）
        if pos == 0:
            x = left + paragraph.first_line_indent
        else:
            x = left
        line_has_char = False
        # 内层：行内字符
        while pos < n:
            ch, run_idx = flat[pos]
            _, fp, base_sz, col, printed, role, is_bold, r_id = run_bases[run_idx]
            cur_word_spacing = (
                float(role.word_spacing)
                if role is not None and role.word_spacing is not None
                else float(params.word_spacing)
            )
            if ch == "\n":
                pos += 1
                break
            # 换行判断：使用该 run 的 base_sz 作为阈值参考（类似 plain 的 font_size）
            # 为保证不同字号混排时行尾判断仍稳定，取当前字符对应 base_sz
            cur_font_size = base_sz
            if (
                not line_has_char
                and pos == 0
                and paragraph.first_line_indent
                and (
                    (x > width - right - 2 * cur_font_size and ch in start_chars)
                    or (x > width - right - cur_font_size and ch not in end_chars)
                )
            ):
                # 与 plain 路径同理：超大首行缩进不能把段首字逼到画布外空转。
                x = left
            # 每行第一个可见字符必被消费，避免窄区域/超大边距下内层零进度死循环。
            if line_has_char:
                if x > width - right - 2 * cur_font_size and ch in start_chars:
                    break
                if x > width - right - cur_font_size and ch not in end_chars:
                    break
            if printed:
                yj = round(y)
                size = max(1, int(round(base_sz)))
                word_noise = 0.0
            else:
                ls_sigma = role.line_spacing_sigma if (role and role.line_spacing_sigma is not None) else params.line_spacing_sigma
                fs_sigma = role.font_size_sigma if (role and role.font_size_sigma is not None) else params.font_size_sigma
                ws_sigma = role.word_spacing_sigma if (role and role.word_spacing_sigma is not None) else params.word_spacing_sigma
                yj = round(rand.gauss(y, ls_sigma)) if ls_sigma else round(y)
                size = max(round(rand.gauss(base_sz, fs_sigma)), 1) if fs_sigma else max(1, int(round(base_sz)))
                word_noise = rand.gauss(0, ws_sigma) if ws_sigma else 0.0
            miswrite = False
            wrong_ch = ch
            angle = 0.0
            local_seed = 0
            if not printed and miswrite_active and rand.random() < miswrite_rate:
                miswrite = True
                wrong_ch = _wrong_char(ch, rand)
                angle = rand.gauss(0, 0.15)
                local_seed = rand.getrandbits(64)
            # 测量 wrong_ch 在扰动后字号下的宽度（加粗时额外 +1px 模拟描边宽度）
            font_for_measure = char_font_and_size(run_idx, size)
            offset = char_offset_for(run_idx, size, wrong_ch)
            if is_bold:
                offset += 1
            x_next = x + cur_word_spacing + offset + word_noise
            rewrite_x = x_next if (miswrite and mode == "rewrite") else 0.0
            chars.append((wrong_ch, ch, x, yj, size, len(line_ys)-1, miswrite, angle, local_seed, rewrite_x, run_idx, col, is_bold))
            x = x_next
            if miswrite and mode == "rewrite":
                # 重写字的宽度额外推进（加粗同样 +1）
                extra = 1 if is_bold else 0
                x += char_offset_for(run_idx, size, ch) + extra + cur_word_spacing
            line_has_char = True
            pos += 1
            # 若刚填满一行且下一个字符会导致超宽，外层循环会换行；这里继续直到 pos 满行条件在下一迭代触发
        line_x_ends.append(x)
        y += line_spacing
        # 若当前 pos 指向的字符是 \n 已在内层break消费，无需额外处理
        # 否则若因宽度触发 break，则保留 pos 不动，外层开启新行

    if not line_ys:
        return []

    # 对齐位移
    shifts: list[float] | None = None
    if paragraph.align == "right":
        right_x = float(width) - float(right)
        shifts = [right_x - xe for xe in line_x_ends]
    center_shifts: list[float] | None = None
    if paragraph.align == "center":
        min_x = [float("inf")] * len(line_ys)
        max_x = [float("-inf")] * len(line_ys)
        for wrong_ch, correct_ch, cx, cy, size, li, miswrite, angle, local_seed, rewrite_x, run_idx, col, is_bold in chars:
            font = char_font_and_size(run_idx, size)
            w = char_offset_for(run_idx, size, wrong_ch) + (1 if is_bold else 0)
            if cx < min_x[li]:
                min_x[li] = cx
            right_w = cx + w
            if miswrite and mode == "rewrite":
                # 重写字也在同一颜色层，仍按其宽度计算右边界（重写字跟随原 Run 是否加粗）
                rw = char_offset_for(run_idx, size, correct_ch) + (1 if is_bold else 0)
                right_w = max(right_w, rewrite_x + rw)
            if right_w > max_x[li]:
                max_x[li] = right_w
        center_shifts = [
            0.0 if min_x[li] > max_x[li] else (float(width) - (max_x[li] - min_x[li])) / 2.0 - min_x[li]
            for li in range(len(line_ys))
        ]

    # 阶段二：逐行按 (角色,颜色) 分层绘制。与 plain 同理，逐行局部画布能保留
    # 紧行距/Above 小字跨行重叠时的全部墨迹，不再依赖连通行带猜测归属。
    chars_by_line: dict[int, list[tuple]] = {}
    for item in chars:
        chars_by_line.setdefault(item[5], []).append(item)
    off_min = -0.85 * float(params.font_size) - 0.25 * line_spacing
    off_max = 0.8 * line_spacing
    lines: list[tuple[dict[tuple[int, str], np.ndarray] | None, float]] = []
    for li, yk in enumerate(line_ys):
        items = chars_by_line.get(li)
        if not items:
            lines.append((None, 0.0))
            continue
        max_cy = max(int(item[3]) for item in items)
        min_cy = min(int(item[3]) for item in items)
        max_size = max(int(item[4]) for item in items)
        pad = int(math.ceil(1.5 * max_size + 4))
        origin_y = min_cy - pad
        local_h = max(1, max_cy + pad - origin_y + 1)
        key_to_image: dict[tuple[int, str], Image.Image] = {}
        key_to_draw: dict[tuple[int, str], ImageDraw.ImageDraw] = {}
        sdt_overlays: dict[tuple[int, str], np.ndarray] = {}
        ink = _ink_value(params)
        for wrong_ch, correct_ch, cx, cy_abs, size, _li, miswrite, angle, local_seed, rewrite_x, run_idx, col, is_bold in items:
            rid = run_bases[run_idx][7]
            key = (rid, col)
            if key not in key_to_image:
                img = Image.new(_mask_mode(params), (width, local_h), 0)
                key_to_image[key] = img
                key_to_draw[key] = ImageDraw.Draw(img)
            font = char_font_and_size(run_idx, size)
            cy = int(cy_abs) - origin_y
            shift = 0.0
            if shifts is not None:
                shift = shifts[li]
            elif center_shifts is not None:
                shift = center_shifts[li]
            dx = cx + shift
            draw = key_to_draw[key]
            printed = bool(run_bases[run_idx][4])
            used_sdt = False
            if not printed and sdt is not None and _is_sdt_han(wrong_ch) and sdt.contains(wrong_ch):
                overlay = sdt_overlays.get(key)
                if overlay is None:
                    overlay = _sdt_layer(params, (local_h, width))
                    sdt_overlays[key] = overlay
                used_sdt = _sdt_try_draw(sdt, wrong_ch, dx, cy, font, overlay, printed=printed)
            # 加粗：打印体 bold 用描边模拟（兼容 1-bit 模式）
            if used_sdt:
                pass
            elif is_bold:
                try:
                    draw.text((round(dx), cy), wrong_ch, fill=ink, font=font, stroke_width=1, stroke_fill=ink)
                except TypeError:
                    draw.text((round(dx), cy), wrong_ch, fill=ink, font=font)
                    draw.text((round(dx)+1, cy), wrong_ch, fill=ink, font=font)
            else:
                draw.text((round(dx), cy), wrong_ch, fill=ink, font=font)
            if miswrite:
                local = random.Random(local_seed)
                wrong_advance = char_offset_for(run_idx, size, wrong_ch) + (1 if is_bold else 0)
                def resolve_for_mis(s: int):
                    return char_font_and_size(run_idx, s)
                _draw_miswrite(
                    draw, local, dx, cy, size, wrong_advance, angle,
                    strikeout_style, font, correct_ch, mode == "above",
                    resolve_for_mis, {},
                )
                if mode == "rewrite":
                    used_correct_sdt = False
                    if not printed and sdt is not None and _is_sdt_han(correct_ch) and sdt.contains(correct_ch):
                        overlay = sdt_overlays.get(key)
                        if overlay is None:
                            overlay = _sdt_layer(params, (local_h, width))
                            sdt_overlays[key] = overlay
                        used_correct_sdt = _sdt_try_draw(
                            sdt, correct_ch, rewrite_x + shift, cy, font, overlay, printed=printed
                        )
                    if used_correct_sdt:
                        pass
                    elif is_bold:
                        try:
                            draw.text((round(rewrite_x + shift), cy), correct_ch, fill=ink, font=font, stroke_width=1, stroke_fill=ink)
                        except TypeError:
                            draw.text((round(rewrite_x + shift), cy), correct_ch, fill=ink, font=font)
                            draw.text((round(rewrite_x + shift)+1, cy), correct_ch, fill=ink, font=font)
                    else:
                        draw.text((round(rewrite_x + shift), cy), correct_ch, fill=ink, font=font)
        key_to_mask: dict[tuple[int, str], np.ndarray] = {k: _mask_u8(img) for k, img in key_to_image.items()}
        for key, overlay in sdt_overlays.items():
            if key in key_to_mask:
                _merge_sdt(key_to_mask[key], overlay)
            else:
                key_to_mask[key] = _merge_sdt(
                    np.zeros((local_h, width), dtype=np.uint8), overlay
                )
        union = np.zeros((local_h, width), dtype=np.uint8)
        for m in key_to_mask.values():
            np.maximum(union, m, out=union)
        rows = np.flatnonzero(np.any(union, axis=1))
        if rows.size == 0:
            lines.append((None, 0.0))
            continue
        s, e = int(rows[0]), int(rows[-1]) + 1
        abs_s = origin_y + s
        off = min(max(float(abs_s) - yk, off_min), off_max)
        band_dict: dict[tuple[int, str], np.ndarray] = {}
        for key, full in key_to_mask.items():
            sl = full[s:e]
            if sl.any():
                band_dict[key] = sl.copy()
        lines.append((band_dict if band_dict else None, off))
    return lines


def _role0_has_custom_style(params: HandwritingParams) -> bool:
    """默认角色 0 是否带自定义样式；带样式时单 Run 不能回落忽略角色的 plain 路径。"""
    role = next((r for r in params.effective_roles() if r.id == 0), None)
    if role is None:
        return False
    return bool(
        role.printed
        or role.color is not None
        or role.font_path
        or role.font_size > 0
        or role.word_spacing is not None
        or role.font_size_sigma is not None
        or role.word_spacing_sigma is not None
        or role.line_spacing_sigma is not None
        or role.perturb_x_sigma is not None
        or role.perturb_y_sigma is not None
        or role.perturb_theta_sigma is not None
    )


def _runs_require_styled(paragraph: Paragraph, params: HandwritingParams | None = None) -> bool:
    """段落是否含需要走 mixed 分层路径的 Run（样式/角色/字号/代码标记）。"""
    runs = paragraph.runs
    if runs is None or not any(r.text for r in runs):
        return False
    if len(runs) > 1:
        return True
    r0 = runs[0]
    if (
        r0.role_id != 0
        or r0.color
        or r0.font_family
        or r0.font_file
        or r0.font_size
        or getattr(r0, "bold", False)
        or getattr(r0, "no_math", False)
    ):
        return True
    return bool(params is not None and r0.role_id == 0 and _role0_has_custom_style(params))


def _layout_paragraph(
    params: HandwritingParams,
    rand: random.Random,
    paragraph: Paragraph,
    width: int,
    sdt: SdtStore | None = None,
) -> list[tuple[np.ndarray | None, float]] | list[tuple[dict[str, np.ndarray] | None, float]]:
    """分发：含 runs 的段落走多角色混排，否则走纯文本路径。

    返回类型为 Union：纯文本返回 (mask|None, off)，混排返回 (dict|None, off)。
    调用方需通过 isinstance 检查区分。
    """
    if paragraph.runs is not None and any(r.text for r in paragraph.runs):
        # 若仅单 Run 且 role 0 且无自定义字体/字号/加粗/代码标记，可回落 plain
        # 以保持完全一致的随机数与像素级回归。
        if not _runs_require_styled(paragraph, params):
            r0 = paragraph.runs[0]
            plain_para = Paragraph(text=r0.text, align=paragraph.align, first_line_indent=paragraph.first_line_indent)
            return _layout_paragraph_plain(params, rand, plain_para, width, sdt=sdt)
        return _layout_paragraph_mixed(params, rand, paragraph, width, sdt=sdt)
    return _layout_paragraph_plain(params, rand, paragraph, width, sdt=sdt)


# ---------------------------------------------------------------------------
# 格子对齐排版（对齐 Rust v0.6.3 的 GridLayout / layout_grid_*）
# ---------------------------------------------------------------------------

@dataclass
class _GridCharStyle:
    """格子排版中一个字符的样式快照（按 Run 解析一次，逐字复用）。"""

    font_path: str
    base_size: float
    color: str
    role_id: int
    printed: bool
    bold: bool
    font_size_sigma: float


@dataclass
class _GridPlacement:
    """已确定格位与随机结果的一个待绘制字符。"""

    ch: str
    correct_ch: str
    row: int
    col: int
    squeezed: bool
    miswrite: bool
    angle: float
    local_seed: int
    size: int
    font_path: str
    color: str
    role_id: int
    printed: bool
    bold: bool
    strikeout_style: str


def _grid_default_style(params: HandwritingParams) -> _GridCharStyle:
    return _GridCharStyle(
        font_path=params.font_path,
        base_size=float(params.font_size),
        color=params.color,
        role_id=0,
        printed=False,
        bold=False,
        font_size_sigma=float(params.font_size_sigma),
    )


def _grid_paragraphs_need_layers(params: HandwritingParams) -> bool:
    """段落格子是否必须按 (角色, 颜色) 分层（打印体/多 Run 样式）。"""
    return any(_runs_require_styled(para, params) for para in params.paragraphs or [])


def _grid_style_for_run(
    params: HandwritingParams,
    run: TextRun,
    role_map: dict[int, HandwritingRole],
) -> _GridCharStyle:
    """按普通段落混排的同一套规则解析 Run 字体/颜色/打印体。"""
    role = role_map.get(run.role_id)
    is_printed = bool(role.printed) if role else run.role_id == 1
    is_bold = bool(getattr(run, "bold", False)) and is_printed
    if is_printed and (run.font_family or run.font_file or run.font_size or is_bold):
        if is_bold and (
            not run.font_family
            or run.font_family.strip().lower()
            in ("仿宋", "仿宋_gb2312", "fangsong", "simfang", "宋体", "simsun")
        ):
            fp = str(run.font_file or (role.font_path if role and role.font_path else params.font_path))
            try:
                p = _family_to_file("黑体")
                if p and Path(p).is_file():
                    fp = str(p)
            except Exception:
                pass
        elif run.font_file and Path(run.font_file).is_file():
            fp = run.font_file
        elif run.font_family:
            fp = role.font_path if (role and role.font_path) else params.font_path
            try:
                p = _family_to_file(run.font_family)
                if p and Path(p).is_file():
                    fp = str(p)
            except Exception:
                pass
        else:
            fp = role.font_path if (role and role.font_path) else params.font_path
    else:
        fp = role.font_path if (role and role.font_path) else params.font_path
    # Run 字号覆盖对打印体与手写体都生效（Markdown 标题/代码块）。
    if run.font_size and run.font_size > 0:
        base_sz = float(run.font_size)
    else:
        base_sz = float(role.font_size if (role and role.font_size > 0) else params.font_size)
    sigma = 0.0
    if not is_printed:
        if role is not None and role.font_size_sigma is not None:
            sigma = float(role.font_size_sigma)
        else:
            sigma = float(params.font_size_sigma)
    return _GridCharStyle(
        font_path=fp,
        base_size=base_sz,
        color=_color_hex_for_run(params, run, role).lower(),
        role_id=run.role_id,
        printed=is_printed,
        bold=is_bold,
        font_size_sigma=max(0.0, sigma),
    )


def _plan_grid_pages(
    params: HandwritingParams,
    rand: random.Random,
    width: int,
    height: int,
    *,
    paragraphs: bool,
) -> list[list[_GridPlacement]]:
    """把全文排成逐页放置清单（跨页状态连续，重写正字不会在页尾丢失）。"""
    grid = params.grid
    if grid is None:
        return [[]]
    metrics, _ = _grid_page_geometry(params, grid, width, height, 0)
    if metrics is None:
        raise HandwritingParams.ValidationError(
            "格子参数没有可用的格位：请检查起点/格宽/行列数是否落在背景画布内"
        )

    cols = metrics.cols
    placements: list[_GridPlacement] = []
    row = 0
    col = 0
    row_squeezed = False
    end_chars = params.end_chars
    mode = params.miswrite_rewrite_mode
    rate = float(params.miswrite_rate)
    style_printed = params.miswrite_strikeout_style

    def consume(stream) -> None:
        nonlocal row, col, row_squeezed
        for ch, st in stream:
            if ch == "\r":
                # CRLF / 旧 Mac 换行：\r 不占格。
                continue
            if ch == "\n":
                # 先处理显式换行：刚好满行时只结束当前行，不额外跳一行。
                row += 1
                col = 0
                row_squeezed = False
                continue
            if col >= cols:
                if not row_squeezed and is_closing_punct(ch, end_chars):
                    # 收尾标点挤进本行末格右半，一格最多挤一个，不消费新格。
                    placements.append(
                        _GridPlacement(
                            ch=ch,
                            correct_ch=ch,
                            row=row,
                            col=cols - 1,
                            squeezed=True,
                            miswrite=False,
                            angle=0.0,
                            local_seed=0,
                            size=max(int(round(st.base_size)), 1),
                            font_path=st.font_path,
                            color=st.color,
                            role_id=st.role_id,
                            printed=st.printed,
                            bold=st.bold,
                            strikeout_style=style_printed,
                        )
                    )
                    row_squeezed = True
                    continue
                row += 1
                col = 0
                row_squeezed = False

            # 字号扰动保留（仍居格心）；字距/行距扰动与页边距在格子模式不参与。
            size_f = float(st.base_size)
            if not st.printed and st.font_size_sigma > 0:
                size_f = float(rand.gauss(size_f, st.font_size_sigma))
            size = max(int(round(size_f)), 1)

            draw_ch = ch
            is_miswrite = False
            angle = 0.0
            local_seed = 0
            if not st.printed and rate > 0 and rand.random() < rate:
                is_miswrite = True
                draw_ch = _wrong_char(ch, rand)
                angle = rand.gauss(0, 0.15)
                local_seed = rand.getrandbits(64)

            placements.append(
                _GridPlacement(
                    ch=draw_ch,
                    correct_ch=ch,
                    row=row,
                    col=col,
                    squeezed=False,
                    miswrite=is_miswrite,
                    angle=angle,
                    local_seed=local_seed,
                    size=size,
                    font_path=st.font_path,
                    color=st.color,
                    role_id=st.role_id,
                    printed=st.printed,
                    bold=st.bold,
                    strikeout_style=style_printed,
                )
            )
            col += 1
            if is_miswrite and mode == "rewrite":
                # 后文重写：正字占下一格（可跨行/跨页），不额外消费输入文字。
                if col >= cols:
                    row += 1
                    col = 0
                    row_squeezed = False
                placements.append(
                    _GridPlacement(
                        ch=ch,
                        correct_ch=ch,
                        row=row,
                        col=col,
                        squeezed=False,
                        miswrite=False,
                        angle=0.0,
                        local_seed=0,
                        size=size,
                        font_path=st.font_path,
                        color=st.color,
                        role_id=st.role_id,
                        printed=st.printed,
                        bold=st.bold,
                        strikeout_style=style_printed,
                    )
                )
                col += 1

    if paragraphs:
        role_map = {r.id: r for r in params.effective_roles()}
        default_style = _grid_default_style(params)
        for index, para in enumerate(params.paragraphs or []):
            if index > 0:
                # 每段另起一行；上一段恰好满行时与自然折行重合，不多空一行。
                row += 1
                col = 0
                row_squeezed = False
            runs = para.runs
            if runs is not None and any(r.text for r in runs):
                def run_stream(para_runs=runs):
                    for run in para_runs:
                        st = _grid_style_for_run(params, run, role_map)
                        for ch in run.text:
                            yield ch, st

                consume(run_stream())
            else:
                consume((ch, default_style) for ch in para.text)
    else:
        default_style = _grid_default_style(params)
        consume((ch, default_style) for ch in params.text)

    if not placements:
        return [[]]
    # 逐页容量可能因 page_top_margins（首页页眉导致起点不同）而不同：
    # 按每页实际可用行数切页，再把全局行号映射回页内行号。
    pages: list[list[_GridPlacement]] = []
    current: list[_GridPlacement] = []
    row_base = 0
    page_index = 0
    rows_cap = metrics.rows
    for placement in placements:
        while placement.row >= row_base + rows_cap:
            pages.append(current)
            current = []
            row_base += rows_cap
            page_index += 1
            page_metrics, _ = _grid_page_geometry(params, grid, width, height, page_index)
            if page_metrics is None:
                raise HandwritingParams.ValidationError(
                    f"第 {page_index + 1} 页上边距过大，放不下任何格子行"
                )
            rows_cap = page_metrics.rows
        current.append(placement)
    pages.append(current)
    return pages


def _grid_rasterize_pages(
    params: HandwritingParams,
    pages: list[list[_GridPlacement]],
    width: int,
    height: int,
    *,
    split_layers: bool,
    sdt: SdtStore | None = None,
) -> Iterator[np.ndarray | dict[tuple[int, str], np.ndarray]]:
    """按页惰性栅格化放置清单；分层模式逐页产出 (role_id, 颜色) -> uint8 覆盖率掩码。

    不在函数内汇总全部页面，调用方消费完一页即可释放该页的全尺寸掩码。
    """
    grid = params.grid
    if grid is None:
        return
    metrics, _ = _grid_page_geometry(params, grid, width, height, 0)
    if metrics is None:
        raise HandwritingParams.ValidationError(
            "格子参数没有可用的格位：请检查起点/格宽/行列数是否落在背景画布内"
        )
    font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
    ink = _ink_value(params)

    def get_font(font_path: str, size: int) -> ImageFont.FreeTypeFont:
        key = (font_path, size)
        cached = font_cache.get(key)
        if cached is not None:
            return cached
        try:
            font = ImageFont.truetype(font_path, size=size)
        except Exception:
            try:
                font = ImageFont.truetype(params.font_path, size=size)
            except Exception:
                font = ImageFont.load_default()
        font_cache[key] = font
        return font

    def draw_one(
        draw: ImageDraw.ImageDraw,
        p: _GridPlacement,
        overlay: np.ndarray | None,
        page_metrics: GridMetrics,
        page_y0: float,
        row_base: int,
    ) -> None:
        font = get_font(p.font_path, p.size)
        ascent, descent = font.getmetrics()
        cell_x = float(grid.x0) + p.col * page_metrics.cell_w
        local_row = p.row - row_base
        cell_y = page_y0 + local_row * page_metrics.row_step
        baseline = cell_y + page_metrics.cell_h * 0.5 + (ascent - descent) * 0.5
        y_top = round(baseline - ascent)
        try:
            advance = float(font.getlength(p.ch))
        except Exception:
            bbox = font.getbbox(p.ch)
            advance = float(bbox[2] - bbox[0])
        if p.squeezed:
            # 格心再右移 1/4 格，贴近本行最后一格的前一个字。
            pen_x = cell_x + (page_metrics.cell_w - advance) * 0.5 + page_metrics.cell_w * 0.25
        elif grid.center:
            pen_x = cell_x + (page_metrics.cell_w - advance) * 0.5
        else:
            pen_x = cell_x
        x = round(pen_x)
        used_sdt = _sdt_try_draw(
            sdt, p.ch, x, y_top, font, overlay, printed=p.printed
        )
        if used_sdt:
            pass
        elif p.bold and p.printed:
            try:
                draw.text((x, y_top), p.ch, fill=ink, font=font, stroke_width=1, stroke_fill=ink)
            except TypeError:
                draw.text((x, y_top), p.ch, fill=ink, font=font)
                draw.text((x + 1, y_top), p.ch, fill=ink, font=font)
        else:
            draw.text((x, y_top), p.ch, fill=ink, font=font)
        if p.miswrite:
            local = random.Random(p.local_seed)

            def resolve_font(small_size: int) -> ImageFont.FreeTypeFont:
                return get_font(p.font_path, small_size)

            _draw_miswrite(
                draw,
                local,
                pen_x,
                y_top,
                p.size,
                advance,
                p.angle,
                p.strikeout_style,
                font,
                p.correct_ch,
                params.miswrite_rewrite_mode == "above",
                resolve_font,
                {},
            )

    row_base = 0
    for page_index, page in enumerate(pages):
        page_metrics, page_y0 = _grid_page_geometry(params, grid, width, height, page_index)
        if page_metrics is None:
            raise HandwritingParams.ValidationError(
                f"第 {page_index + 1} 页上边距过大，放不下任何格子行"
            )
        if split_layers:
            layer_imgs: dict[tuple[int, str], Image.Image] = {}
            layer_draws: dict[tuple[int, str], ImageDraw.ImageDraw] = {}
            layer_overlays: dict[tuple[int, str], np.ndarray] = {}
            for placement in page:
                key = (placement.role_id, placement.color.lower())
                if key not in layer_imgs:
                    img = Image.new(_mask_mode(params), (width, height), 0)
                    layer_imgs[key] = img
                    layer_draws[key] = ImageDraw.Draw(img)
                overlay = None
                if (
                    sdt is not None
                    and not placement.printed
                    and _is_sdt_han(placement.ch)
                    and sdt.contains(placement.ch)
                ):
                    overlay = layer_overlays.get(key)
                    if overlay is None:
                        overlay = _sdt_layer(params, (height, width))
                        layer_overlays[key] = overlay
                draw_one(
                    layer_draws[key], placement, overlay,
                    page_metrics, page_y0, row_base,
                )
            yield {
                key: _merge_sdt(_mask_u8(img), layer_overlays.get(key))
                for key, img in layer_imgs.items()
            }
        else:
            img = Image.new(_mask_mode(params), (width, height), 0)
            draw = ImageDraw.Draw(img)
            overlay = _sdt_layer(params, (height, width)) if sdt is not None else None
            for placement in page:
                draw_one(draw, placement, overlay, page_metrics, page_y0, row_base)
            yield _merge_sdt(_mask_u8(img), overlay)
        row_base += page_metrics.rows


# ---------------------------------------------------------------------------
# 笔画扰动（全向量化）
# ---------------------------------------------------------------------------
def _perturbed_positions(
    mask: np.ndarray,
    params: HandwritingParams,
    rng: np.random.Generator,
    *,
    clip: bool = True,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """对前景掩码按笔画做独立随机扰动，返回扰动后的 (ys, xs, 覆盖率)。

    全向量化：一次为所有笔画生成扰动参数，再用 label 索引批量变换
    所有前景像素，避免逐笔画 Python 循环。坐标已裁剪到掩码尺寸内；
    覆盖率为源像素的 uint8 值（bool 掩码视为 255），随像素一起搬运。
    """
    height, width = mask.shape
    if not mask.any():
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty.copy(), np.zeros(0, dtype=np.uint8)

    labels, n_strokes = _stroke_labels(mask)

    # 每笔画的独立扰动参数（批量生成）
    dxs = rng.normal(0, params.perturb_x_sigma, n_strokes)
    dys = rng.normal(0, params.perturb_y_sigma, n_strokes)
    thetas = rng.normal(0, params.perturb_theta_sigma, n_strokes)

    # 每笔画包围盒中心（与 handright 的 (min+max)/2 一致）
    # 约定 centers[i, 0] = x（列），centers[i, 1] = y（行）
    centers = np.zeros((n_strokes, 2), dtype=np.float64)
    slices = ndimage.find_objects(labels)
    for i, sl in enumerate(slices):
        if sl is not None:
            centers[i, 0] = (sl[1].start + sl[1].stop) / 2.0
            centers[i, 1] = (sl[0].start + sl[0].stop) / 2.0

    ys, xs = np.nonzero(labels > 0)
    cov = as_coverage(mask)[ys, xs]
    lbl = labels[ys, xs] - 1  # 0 基标签
    cx = centers[lbl, 0]
    cy = centers[lbl, 1]
    dx = dxs[lbl]
    dy = dys[lbl]
    theta = thetas[lbl]

    ct = np.cos(theta)
    st = np.sin(theta)
    fx = (xs - cx) * ct + (ys - cy) * st + cx
    fy = (ys - cy) * ct - (xs - cx) * st + cy

    nx = np.rint(fx + dx).astype(np.int64)
    ny = np.rint(fy + dy).astype(np.int64)
    if clip:
        valid = (nx >= 0) & (nx < width) & (ny >= 0) & (ny < height)
        return ny[valid], nx[valid], cov[valid]
    return ny, nx, cov


def _perturbed_positions_with_sigmas(
    mask: np.ndarray,
    perturb_x_sigma: int | float,
    perturb_y_sigma: int | float,
    perturb_theta_sigma: float,
    rng: np.random.Generator,
    *,
    clip: bool = True,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """按显式 sigma 对掩码做扰动（用于多角色分色），返回 (ys, xs, 覆盖率)。"""
    height, width = mask.shape
    if not mask.any():
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty.copy(), np.zeros(0, dtype=np.uint8)
    if perturb_x_sigma == 0 and perturb_y_sigma == 0 and perturb_theta_sigma == 0.0:
        ys, xs = np.nonzero(mask)
        return ys, xs, as_coverage(mask)[ys, xs]
    labels, n_strokes = _stroke_labels(mask)
    dxs = rng.normal(0, perturb_x_sigma, n_strokes)
    dys = rng.normal(0, perturb_y_sigma, n_strokes)
    thetas = rng.normal(0, perturb_theta_sigma, n_strokes)
    centers = np.zeros((n_strokes, 2), dtype=np.float64)
    slices = ndimage.find_objects(labels)
    for i, sl in enumerate(slices):
        if sl is not None:
            centers[i, 0] = (sl[1].start + sl[1].stop) / 2.0
            centers[i, 1] = (sl[0].start + sl[0].stop) / 2.0
    ys, xs = np.nonzero(labels > 0)
    cov = as_coverage(mask)[ys, xs]
    lbl = labels[ys, xs] - 1
    cx = centers[lbl, 0]
    cy = centers[lbl, 1]
    dx = dxs[lbl]
    dy = dys[lbl]
    theta = thetas[lbl]
    ct = np.cos(theta)
    st = np.sin(theta)
    fx = (xs - cx) * ct + (ys - cy) * st + cx
    fy = (ys - cy) * ct - (xs - cx) * st + cy
    nx = np.rint(fx + dx).astype(np.int64)
    ny = np.rint(fy + dy).astype(np.int64)
    if clip:
        valid = (nx >= 0) & (nx < width) & (ny >= 0) & (ny < height)
        return ny[valid], nx[valid], cov[valid]
    return ny, nx, cov


def _perturb_mask(
    mask: np.ndarray,
    params: HandwritingParams,
    rng: np.random.Generator,
    background: np.ndarray,
    *,
    ink: InkLayer | None = None,
) -> np.ndarray:
    """对前景掩码按笔画做独立随机扰动并写回画布。返回 RGB 画布（H, W, 3）。

    墨迹按覆盖率与底色混合（``ink.blend_alpha_at``）；``ink`` 给定时同步
    累积进 RGBA 墨迹层。
    """
    canvas = background.copy()
    ny, nx, cov = _perturbed_positions(mask, params, rng)
    _ink_blend_at(canvas, ny, nx, cov, params.fill, ink=ink)
    return canvas


def _perturb_mask_colored(
    colored_masks: dict[str, np.ndarray] | dict[tuple[int, str], np.ndarray],
    params: HandwritingParams,
    rng: np.random.Generator,
    background: np.ndarray,
    *,
    ink: InkLayer | None = None,
) -> np.ndarray:
    """多色版本：colored_masks key=#RRGGBB 或 (role_id, #RRGGBB)，按角色 sigma 分别扰动后着色。

    键为 (role_id, color) 时可精确区分打印/手写同色（如同为 #000000 但打印零扰动）。
    键为旧版 str 时回退按颜色匹配角色。
    """
    canvas = background.copy()
    # 兼容旧版 str 键与新版 tuple 键
    role_by_color: dict[str, HandwritingRole | None] = {}
    for role in params.effective_roles():
        if role.color:
            role_by_color[role.color.lower()] = role
    role_by_id: dict[int, HandwritingRole] = {r.id: r for r in params.effective_roles()}
    for key, mask in colored_masks.items():
        if not mask.any():
            continue
        if isinstance(key, tuple):
            rid, col_hex = key
            role = role_by_id.get(rid)
        else:
            col_hex = key  # type: ignore
            role = role_by_color.get(col_hex.lower())
            rid = role.id if role else 0
        if rid == 1 or (role and role.printed):
            px, py, pt = 0, 0, 0.0
        elif role:
            px = role.perturb_x_sigma if role.perturb_x_sigma is not None else params.perturb_x_sigma
            py = role.perturb_y_sigma if role.perturb_y_sigma is not None else params.perturb_y_sigma
            pt = role.perturb_theta_sigma if role.perturb_theta_sigma is not None else params.perturb_theta_sigma
        else:
            px, py, pt = params.perturb_x_sigma, params.perturb_y_sigma, params.perturb_theta_sigma
        try:
            fill = parse_color(col_hex)
        except ValueError:
            fill = params.fill
        ny, nx, cov = _perturbed_positions_with_sigmas(mask, px, py, pt, rng)
        _ink_blend_at(canvas, ny, nx, cov, fill, ink=ink)
    return canvas


def _alpha_from_perturbed_mask(
    mask: np.ndarray,
    perturb_x_sigma: float,
    perturb_y_sigma: float,
    perturb_theta_sigma: float,
    rng: np.random.Generator,
) -> np.ndarray:
    """按笔画扰动生成 uint8 alpha 覆盖率层（墨迹后处理前的输入层）。

    源掩码的覆盖率随像素搬运；重采样碰撞的重复位置取最大覆盖率。
    """
    alpha = np.zeros(mask.shape, dtype=np.uint8)
    if not mask.any():
        return alpha
    ny, nx, cov = _perturbed_positions_with_sigmas(
        mask, perturb_x_sigma, perturb_y_sigma, perturb_theta_sigma, rng
    )
    _stamp_max(alpha, ny, nx, cov)
    return alpha


# ---------------------------------------------------------------------------
# 引擎
# ---------------------------------------------------------------------------
class FastEngine:
    """基于 numpy/scipy 的高性能手写渲染引擎。"""

    def __init__(self, seed: object | None = None) -> None:
        self._seed = seed
        self._rng = np.random.default_rng(seed)
        # 底图缓存键：(路径, 目标尺寸或 None, mtime_ns, file_size)；值：只读 RGB ndarray。
        self._bg_cache: dict[tuple, np.ndarray] = {}
        self._bg_cache_order: list[tuple] = []
        self._bg_file_loads = 0
        self._bg_cache_hits = 0
        self._bg_resizes = 0
        self._sdt_store: SdtStore | None = None
        self._sdt_store_key: tuple[str, int, int] | None = None

    def _new_rand(self) -> random.Random:
        """排版用的随机源（逐字扰动）。"""
        return random.Random(self._seed)

    def _sdt_store_for(self, params: HandwritingParams) -> SdtStore | None:
        """按参数打开（并在引擎实例内复用）SDT 轨迹包；空路径回退内置包。"""
        if not params.sdt_enabled:
            return None
        pack = resolve_sdt_pack_path(params.sdt_pack_path)
        if not pack:
            # 单文件 exe 未携带 assets/ 且未指定自定义路径；不静默回退字体。
            raise HandwritingParams.ValidationError(
                "未找到内置 SDT 轨迹包（便携包应在 assets/sdt_trajectories.zip），"
                "请选择自定义轨迹包并填写 sdt_pack_path"
            )
        try:
            st = os.stat(pack)
            key = (pack, int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            key = (pack, 0, 0)
        if self._sdt_store is not None and self._sdt_store_key == key:
            return self._sdt_store
        self._sdt_store = _open_sdt_for_params(params)
        self._sdt_store_key = key
        return self._sdt_store

    # ------------------------------------------------------------------
    # 背景（支持多页文档底图：每页一张，尺寸统一到首页）
    # ------------------------------------------------------------------
    def _background_count(self, params: HandwritingParams) -> int:
        return len(params.background_pages) if params.background_pages else 0

    def _background_key(self, path: str, target: tuple[int, int] | None) -> tuple:
        """缓存键包含文件元信息，文件被替换时自动失效（对齐 Rust 思路）。"""
        try:
            st = os.stat(path)
            mtime_ns, fsize = int(st.st_mtime_ns), int(st.st_size)
        except OSError:
            mtime_ns, fsize = 0, 0
        return (str(path), target, mtime_ns, fsize)

    def _bg_cache_get(self, key: tuple) -> np.ndarray | None:
        if not _BG_CACHE_ENABLED:
            return None
        value = self._bg_cache.get(key)
        if value is None:
            return None
        self._bg_cache_hits += 1
        try:
            self._bg_cache_order.remove(key)
        except ValueError:
            pass
        self._bg_cache_order.append(key)
        return value

    def _bg_cache_put(self, key: tuple, value: np.ndarray) -> None:
        if not _BG_CACHE_ENABLED:
            return
        if key in self._bg_cache:
            try:
                self._bg_cache_order.remove(key)
            except ValueError:
                pass
        self._bg_cache[key] = value
        self._bg_cache_order.append(key)
        while len(self._bg_cache_order) > _BG_CACHE_LIMIT:
            oldest = self._bg_cache_order.pop(0)
            self._bg_cache.pop(oldest, None)

    def _decoded_background(self, path: str) -> np.ndarray:
        """读取/取缓存的原尺寸 RGB 背景（不缩放）。"""
        key = self._background_key(path, None)
        cached = self._bg_cache_get(key)
        if cached is not None:
            return cached
        if _BG_CACHE_ENABLED:
            with Image.open(path) as image:
                arr = np.asarray(image.convert("RGB"))
            self._bg_file_loads += 1
            self._bg_cache_put(key, arr)
            return arr
        return np.asarray(Image.open(path).convert("RGB"))

    def clear_background_cache(self) -> None:
        """清空底图缓存（测试/长驻进程手动释放内存用）。"""
        self._bg_cache.clear()
        self._bg_cache_order.clear()

    def background_cache_stats(self) -> dict[str, int]:
        return {
            "entries": len(self._bg_cache),
            "cache_hits": self._bg_cache_hits,
            "file_loads": self._bg_file_loads,
            "resizes": self._bg_resizes,
        }

    def _first_background(self, params: HandwritingParams) -> np.ndarray:
        """首页背景数组（决定画布尺寸与排版边界）。"""
        if params.background_pages:
            path = params.background_pages[0]
        else:
            path = params.background_path
        return self._decoded_background(path)

    def page_background(
        self,
        params: HandwritingParams,
        index: int = 0,
        size: tuple[int, int] | None = None,
    ) -> np.ndarray:
        """第 ``index`` 页（0 基）的底图数组（不含任何墨迹）。

        ``size`` 为期望的 (宽, 高)；缺省取首页背景尺寸。与渲染时使用同一份
        背景缓存与缩放规则，保证与渲染页逐像素对齐（供外部比对 / 调试）。
        """
        if size is None:
            first = self._first_background(params)
            size = (int(first.shape[1]), int(first.shape[0]))
        return self._page_background(
            params, int(index), (int(size[0]), int(size[1]))
        )

    def _page_background(
        self, params: HandwritingParams, index: int, size: tuple[int, int]
    ) -> np.ndarray:
        """第 index 页（0 基）的背景。

        多页文档超出自身页数时复用最后一页；某页尺寸与首页不同时
        统一缩放到首页尺寸（保证排版坐标一致）。
        """
        pages = params.background_pages
        if pages:
            path = pages[min(index, len(pages) - 1)]
        else:
            path = params.background_path
        target = (int(size[0]), int(size[1]))
        if not _BG_CACHE_ENABLED:
            image = Image.open(path).convert("RGB")
            if tuple(image.size) != target:
                image = image.resize(target, Image.Resampling.LANCZOS)
            return np.asarray(image)
        key = self._background_key(path, target)
        cached = self._bg_cache_get(key)
        if cached is not None:
            return cached
        # 先取原尺寸解码缓存（同背景多页且尺寸一致时可直接零拷贝复用）。
        decoded = self._decoded_background(path)
        if (decoded.shape[1], decoded.shape[0]) == target:
            self._bg_cache_put(key, decoded)
            return decoded
        image = Image.fromarray(decoded, mode="RGB").resize(target, Image.Resampling.LANCZOS)
        self._bg_resizes += 1
        arr = np.asarray(image)
        self._bg_cache_put(key, arr)
        return arr

    def render_preview(self, params: HandwritingParams) -> Image.Image:
        """仅渲染第一页，用于预览。"""
        params.validate(require_text=False)
        return next(self.generate_pages(params))

    def generate(self, params: HandwritingParams) -> Iterator[Image.Image]:
        """生成手写图序列（惰性迭代），与引擎接口一致。"""
        return self.generate_pages(params)

    def _region_params(
        self, params: HandwritingParams, region: TextRegion
    ) -> HandwritingParams:
        """构造区域局部的渲染参数：独立字体/字号；排版/扰动/错字/颜色覆盖项。

        支持继承关联的 HandwritingRole 属性（region.role_id 匹配）；
        打印体（角色或区域任一）关闭全部扰动（打印语义始终占优）。
        """
        rp = copy.copy(params)
        rp.text = region.text
        rp.paragraphs = None
        rp.regions = None
        # 格子对齐只作用于主正文；框选区域保持自身流式排版（Rust v0.6.3 语义）。
        rp.grid = None
        # 逐页上边距属于主文档模板，框选区域以自身矩形为界、不继承。
        rp.page_top_margins = None
        # 区域内边距（以矩形自身为界）
        rp.left_margin = region.margin_left or 0
        rp.right_margin = region.margin_right or 0
        rp.top_margin = region.margin_top or 0
        rp.bottom_margin = region.margin_bottom or 0

        is_printed = region.printed or region.role_id == 1

        # 1. 继承 HandwritingRole（匹配 region.role_id；0 = 默认手写不继承）
        role = next(
            (r for r in params.effective_roles() if r.id == region.role_id and r.id != 0),
            None,
        )
        if role is not None:
            if role.font_path and not region.font_path:
                rp.font_path = role.font_path
            if role.color and region.color is None:
                rp.color = role.color
            if role.printed or role.id == 1:
                is_printed = True
            if role.font_size > 0 and region.font_size == 0:
                rp.font_size = role.font_size
            if role.word_spacing is not None and region.word_spacing is None:
                rp.word_spacing = role.word_spacing
            if role.font_size_sigma is not None and region.font_size_sigma is None:
                rp.font_size_sigma = role.font_size_sigma
            if role.word_spacing_sigma is not None and region.word_spacing_sigma is None:
                rp.word_spacing_sigma = role.word_spacing_sigma
            if role.line_spacing_sigma is not None and region.line_spacing_sigma is None:
                rp.line_spacing_sigma = role.line_spacing_sigma
            if role.perturb_x_sigma is not None and region.perturb_x_sigma is None:
                rp.perturb_x_sigma = role.perturb_x_sigma
            if role.perturb_y_sigma is not None and region.perturb_y_sigma is None:
                rp.perturb_y_sigma = role.perturb_y_sigma
            if role.perturb_theta_sigma is not None and region.perturb_theta_sigma is None:
                rp.perturb_theta_sigma = role.perturb_theta_sigma

        # 2. 区域级显式覆盖项
        if region.font_path:
            rp.font_path = region.font_path
        if region.font_size > 0:
            rp.font_size = region.font_size

        # 行间距处理（对齐 Rust 版）：
        # - 区域显式指定则优先；
        # - 其次继承关联角色的行间距；
        # - 多行区域（h > 字号×2）自动设置自然行间距（字号×0.35）；
        # - 单行区域行间距为 0（避免继承整页预设的大行距把字推出框外）。
        if region.line_spacing is not None:
            rp.line_spacing = region.line_spacing
        elif role is not None and role.line_spacing is not None:
            rp.line_spacing = role.line_spacing
        elif region.h > rp.font_size * 2.0:
            rp.line_spacing = round(rp.font_size * 0.35)
        else:
            rp.line_spacing = 0

        # 段落 / 对齐 / 首行缩进：
        if region.paragraphs:
            rp.paragraphs = [copy.copy(p) for p in region.paragraphs]
            rp.text = ""
        elif region.align != "left" or region.indent_em > 0:
            rp.paragraphs = [
                Paragraph(
                    text=region.text,
                    align=region.align,
                    first_line_indent=int(round(region.indent_em * rp.font_size)),
                )
            ]
            rp.text = ""
        elif "\n" in region.text:
            rp.paragraphs = [
                Paragraph(text=t, align="left", first_line_indent=0)
                for t in region.text.split("\n")
            ]
            rp.text = ""
        else:
            rp.text = region.text

        # 逐区域覆盖项（None = 跟随主设置）
        if region.word_spacing is not None:
            rp.word_spacing = region.word_spacing
        if region.line_spacing is not None:
            rp.line_spacing = region.line_spacing
        if region.word_spacing_sigma is not None:
            rp.word_spacing_sigma = region.word_spacing_sigma
        if region.line_spacing_sigma is not None:
            rp.line_spacing_sigma = region.line_spacing_sigma
        if region.font_size_sigma is not None:
            rp.font_size_sigma = region.font_size_sigma
        if region.perturb_x_sigma is not None:
            rp.perturb_x_sigma = region.perturb_x_sigma
        if region.perturb_y_sigma is not None:
            rp.perturb_y_sigma = region.perturb_y_sigma
        if region.perturb_theta_sigma is not None:
            rp.perturb_theta_sigma = region.perturb_theta_sigma
        if region.miswrite_rate is not None:
            rp.miswrite_rate = region.miswrite_rate
        if region.miswrite_strikeout_style is not None:
            rp.miswrite_strikeout_style = region.miswrite_strikeout_style
        if region.color is not None:
            rp.color = region.color

        # 打印体（区域自身或关联角色任一）：零扰动、零错字（优先于任何覆盖项）
        if is_printed:
            rp.word_spacing_sigma = 0
            rp.line_spacing_sigma = 0
            rp.font_size_sigma = 0
            rp.perturb_x_sigma = 0
            rp.perturb_y_sigma = 0
            rp.perturb_theta_sigma = 0.0
            rp.miswrite_rate = 0.0

        # 噪声类参数按区域字号相对主字号的比例缩放（对齐 Rust 版）：sigma 是
        # 绝对像素值，在主文字字号下调出来的数值直接套到小字号区域（如 PDF
        # 识别出的填空位）会相对放大数倍，视觉上字被"摇散"。
        # 均值类（字间距/行距）与旋转（弧度量）保持原值不缩放。
        k = rp.font_size / max(params.font_size, 1.0)
        if abs(k - 1.0) > 1e-3:
            rp.word_spacing_sigma *= k
            rp.line_spacing_sigma *= k
            rp.font_size_sigma *= k
            rp.perturb_x_sigma *= k
            rp.perturb_y_sigma *= k

        # 行距按盒高收敛（对齐 Rust 版）：多行区域（带换行的提取文本）若按
        # 检测行距放不下，会把末尾行挤出盒外被裁掉。估计行数需计入行内换行
        # 余量（逐行 ceil），以"每行均分盒高"为上限收紧行距，
        # 保证内容完整优先于行距还原。
        split_lines = region.text.split("\n")
        if len(split_lines) >= 2:
            char_budget = max(
                math.floor((region.w - rp.left_margin - rp.right_margin) / rp.font_size * 0.95),
                1.0,
            )
            est_lines = sum(
                max(math.ceil(len(line) / char_budget), 1) for line in split_lines
            )
            ls_fit = region.h / est_lines - rp.font_size
            if ls_fit > 0 and rp.line_spacing > ls_fit:
                rp.line_spacing = ls_fit

        # 区域显式覆盖必须优先于角色继承（混排段落/分层绘制读的是 roles）。
        # 在区域局部参数上拷贝角色并写入覆盖值；打印体区域所有角色统一
        # 提升为 printed，使多 Run 段落保留颜色但零扰动、零 SDT/ink。
        local_roles: list[HandwritingRole] = []
        for original in params.effective_roles():
            lr = copy.copy(original)
            # 区域的间距/噪声统一取 rp 的有效值（显式覆盖已合并、按区域字号
            # 缩放、打印体清零），避免局部角色原值反向覆盖区域缩放结果。
            # 主文档混排则按 Run 的角色字距逐字生效。
            lr.word_spacing = rp.word_spacing
            lr.word_spacing_sigma = rp.word_spacing_sigma
            lr.line_spacing_sigma = rp.line_spacing_sigma
            lr.font_size_sigma = rp.font_size_sigma
            lr.perturb_x_sigma = rp.perturb_x_sigma
            lr.perturb_y_sigma = rp.perturb_y_sigma
            lr.perturb_theta_sigma = rp.perturb_theta_sigma
            if region.color is not None:
                lr.color = region.color
            if region.font_path:
                lr.font_path = region.font_path
            if region.font_size > 0:
                lr.font_size = region.font_size
            if is_printed:
                lr.printed = True
                lr.word_spacing_sigma = 0
                lr.line_spacing_sigma = 0
                lr.font_size_sigma = 0
                lr.perturb_x_sigma = 0
                lr.perturb_y_sigma = 0
                lr.perturb_theta_sigma = 0.0
            local_roles.append(lr)
        rp.roles = local_roles
        return rp

    def _is_mixed(self, params: HandwritingParams) -> bool:
        """判断主段落是否含多角色混排（任一段含 runs 且颜色/角色多样）。"""
        return any(_runs_require_styled(p, params) for p in params.paragraphs or [])

    def _main_page_masks(
        self, params: HandwritingParams, width: int, height: int
    ) -> list[np.ndarray | dict[str, np.ndarray]]:
        """主文字（text 或 paragraphs）的逐页墨迹掩码；无文字返回 []。

        混排时返回 list[dict[color->mask]]，纯文本返回 list[uint8 覆盖率掩码]。
        """
        if params.grid is not None:
            # 区域合成需要按页随机访问（先确定总页数），这里保留列表；
            # 无区域的普通格子生成/预览在 _grid_pages 中直接按需逐页消费。
            return list(self._grid_main_page_masks(params, width, height))
        sdt = self._sdt_store_for(params)
        if params.paragraphs:
            if self._is_mixed(params):
                return list(self._paragraph_page_masks_mixed(params, width, height, sdt=sdt))
            return list(self._paragraph_page_masks(params, width, height, sdt=sdt))
        if not params.text.strip():
            return []
        rand = self._new_rand()
        masks: list[np.ndarray] = []
        start = 0
        while True:
            mask, start = _layout_text(
                params, rand, params.text, start, width, height,
                sdt=sdt, page_index=len(masks),
            )
            masks.append(mask)
            if start >= len(params.text):
                break
        return masks

    def _grid_main_page_masks(
        self, params: HandwritingParams, width: int, height: int
    ) -> Iterator[np.ndarray | dict[tuple[int, str], np.ndarray]]:
        """主文字在格子模式下的逐页掩码生成器（纯文本/段落/多 Run 共用）。

        每个页面在消费到它时才栅格化；不再先物化全部页面掩码。
        """
        if params.grid is None:
            return
        has_text = bool(params.text.strip()) or bool(
            params.paragraphs
            and any(p.plain_text().strip() or p.text.strip() for p in params.paragraphs)
        )
        if not has_text:
            return
        rand = self._new_rand()
        sdt = self._sdt_store_for(params)
        if params.paragraphs:
            split_layers = _grid_paragraphs_need_layers(params)
            plans = _plan_grid_pages(params, rand, width, height, paragraphs=True)
            yield from _grid_rasterize_pages(
                params, plans, width, height, split_layers=split_layers, sdt=sdt
            )
            return
        plans = _plan_grid_pages(params, rand, width, height, paragraphs=False)
        yield from _grid_rasterize_pages(params, plans, width, height, split_layers=False, sdt=sdt)

    @staticmethod
    def _empty_ink(shape: tuple[int, ...], with_ink: bool) -> InkLayer | None:
        return InkLayer((int(shape[0]), int(shape[1]))) if with_ink else None

    def _grid_pages(
        self, params: HandwritingParams, *, with_ink: bool = False
    ) -> Iterator[tuple[Image.Image, InkLayer | None]]:
        """格子模式逐页输出 ``(页面, RGBA 墨迹层或 None)``；背景与最终扰动/合成仍复用既有公共路径。"""
        background = self._first_background(params)
        height, width = background.shape[:2]
        page_index = 0
        for mask in self._grid_main_page_masks(params, width, height):
            bg = self._page_background(params, page_index, (width, height))
            layer = self._empty_ink(bg.shape[:2], with_ink)
            yield self._finalize(
                params,
                mask,
                bg,
                page_index=page_index,
                ink=layer,
            ), layer
            page_index += 1
        if page_index == 0:
            bg = self._page_background(params, 0, (width, height))
            layer = self._empty_ink(bg.shape[:2], with_ink)
            yield self._finalize(
                params,
                np.zeros((height, width), dtype=np.uint8),
                bg,
                page_index=0,
                ink=layer,
            ), layer
            page_index = 1
        # 文档底图剩余的空白页也输出，便于用户翻页浏览后再框选。
        while page_index < self._background_count(params):
            canvas = self._page_background(params, page_index, (width, height))
            yield Image.fromarray(canvas, mode="RGB"), self._empty_ink(canvas.shape[:2], with_ink)
            page_index += 1

    def _pages_with_regions(
        self, params: HandwritingParams, *, with_ink: bool = False
    ) -> Iterator[tuple[Image.Image, InkLayer | None]]:
        """框选区域模式：每个区域独立排版，与主文字合成后逐页输出。

        每个区域仅在所属页面（target_page = region.page - 1）渲染，
        超出框选范围的内容单页自然截断（不跨页延伸）。
        总页数取主文字、各区域所在页的最大值（至少 1 页）。
        区域先合成、主文字后合成（重叠时主文字在上）；
        随机源消费顺序固定，相同 seed 下预览与导出逐像素一致。

        逐页产出 ``(页面, RGBA 墨迹层或 None)``；``with_ink`` 时墨迹层随每次
        合成同步累积（供 PDF 模板叠加导出）。
        """
        background = self._first_background(params)
        height, width = background.shape[:2]
        is_mixed_main = self._is_mixed(params)
        main_masks = self._main_page_masks(params, width, height)
        sdt_all = self._sdt_store_for(params)
        ink_active = self._ink_active(params)

        # entries: (局部参数, ox, oy, rw, rh, 单页mask, 目标页索引0基, 是否打印体, 分层mask|None)
        entries: list[
            tuple[
                HandwritingParams,
                int,
                int,
                int,
                int,
                np.ndarray,
                int,
                bool,
                dict[tuple[int, str], np.ndarray] | None,
            ]
        ] = []
        for index, region in enumerate(params.regions or []):
            if not _region_has_text(region):
                continue
            ox = max(0, min(int(region.x), width - 1))
            oy = max(0, min(int(region.y), height - 1))
            rw = max(1, min(int(region.w), width - ox))
            rh = max(1, min(int(region.h), height - oy))
            rp = self._region_params(params, region)
            printed = bool(region.printed or region.role_id == 1)
            if not printed and region.role_id != 0:
                bound = next(
                    (r for r in params.effective_roles() if r.id == region.role_id), None
                )
                printed = bool(bound.printed) if bound else False
            region_sdt = None if printed else sdt_all
            # 每区域独立排版随机源：由主 seed 派生的确定性字符串种子，
            # 保证相同 seed 下预览与导出的逐字扰动完全一致
            rand = random.Random(f"{self._seed}|region{index}")

            # 区域排版：仅排版在所属单页内（超出框选区域的内容直接截断不跨页延伸）。
            # 排版画布高度给足 4 倍盒高（对齐 Rust 版），避免"最后一行放不下被
            # 分到下一页"而被 next() 整行丢弃——越界墨迹最终在合成时裁剪回盒高。
            layout_h = rh * 4
            region_layers: dict[tuple[int, str], np.ndarray] | None = None
            if rp.paragraphs:
                # 检测区域段落是否混排
                mixed = any(_runs_require_styled(p, rp) for p in rp.paragraphs or [])
                if mixed:
                    masks_mixed = list(
                        self._paragraph_page_masks_mixed(rp, rw, layout_h, rand=rand, sdt=region_sdt)
                    )
                    # 区域仅取首页 colored dict；默认路径仍用 union mask 保持旧观感，
                    # ink 启用时保留层信息，确保层内打印体不进入墨迹后处理。
                    mm = masks_mixed[0] if masks_mixed else {}
                    if isinstance(mm, dict) and mm:
                        region_layers = mm
                        union = None
                        for v in mm.values():
                            union = v.copy() if union is None else np.maximum(union, v)
                        mask = union
                    else:
                        mask = np.zeros((layout_h, rw), dtype=np.uint8)
                else:
                    masks = list(
                        self._paragraph_page_masks(rp, rw, layout_h, rand=rand, sdt=region_sdt)
                    )
                    mask = masks[0] if masks else np.zeros((layout_h, rw), dtype=np.uint8)
            else:
                mask, _ = _layout_text(
                    rp, rand, region.text, 0, rw, layout_h, force_first_line=True, sdt=region_sdt
                )
            # 基线框（valign=bottom）：把整个区域（含混排各层）统一下移，
            # 使最后一行墨迹贴住框底；其余区域保持原有从框顶起笔的行为。
            shift = (
                _bottom_align_shift(mask, rh)
                if getattr(region, "valign", "top") == "bottom"
                else 0
            )
            mask = _shift_mask_down(mask, shift, rh)
            if region_layers is not None:
                region_layers = {
                    key: _shift_mask_down(layer, shift, rh)
                    for key, layer in region_layers.items()
                }
            target_page = max(1, int(region.page)) - 1
            entries.append((rp, ox, oy, rw, rh, mask, target_page, printed, region_layers))

        n_pages = max(
            [len(main_masks), self._background_count(params)]
            + [e[6] + 1 for e in entries]
            + [1]
        )
        for page_index in range(n_pages):
            canvas = self._page_background(
                params, page_index, (width, height)
            ).copy()
            layer = self._empty_ink(canvas.shape[:2], with_ink)
            for entry_index, (
                rp, ox, oy, rw, rh, mask, target_page, printed, region_layers
                ) in enumerate(entries):
                if page_index != target_page or not mask.any():
                    continue
                if region_layers:
                    self._draw_region_layers(
                        canvas,
                        rp,
                        region_layers,
                        ox,
                        oy,
                        rw,
                        rh,
                        page_index,
                        entry_index,
                        apply_ink=ink_active,
                        ink=layer,
                    )
                    continue
                # 仅取区域框内原始掩码做笔画扰动；扰动后的笔画可越出区域框，
                # 但必须保留在当前页内（Rust perturb_region_into 的整页裁剪语义）。
                base_mask = mask[:rh] if mask.shape[0] > rh else mask
                ys, xs, cov = _perturbed_positions(base_mask, rp, self._rng, clip=False)
                py = oy + ys
                px = ox + xs
                page_h, page_w = canvas.shape[:2]
                valid = (py >= 0) & (py < page_h) & (px >= 0) & (px < page_w)
                py, px, cov = py[valid], px[valid], cov[valid]
                if not py.size:
                    continue
                if ink_active and not printed:
                    alpha, ax, ay = self._region_alpha_window(
                        py, px, cov, ox, oy, rw, rh, page_h, page_w, float(rp.font_size)
                    )
                    _ink_apply_and_blend(
                        alpha,
                        params.ink,  # type: ignore[arg-type]
                        float(rp.font_size),
                        rp.fill,
                        canvas,
                        _ink_effect_seed(self._seed, "region", page_index, entry_index),
                        ox=ax,
                        oy=ay,
                        ink=layer,
                    )
                else:
                    _ink_blend_at(canvas, py, px, cov, rp.fill, ink=layer)
            if page_index < len(main_masks):
                mm = main_masks[page_index]
                if ink_active:
                    self._apply_ink_mask_to_canvas(
                        canvas, params, mm, page_index, seed_tag="main", ink=layer
                    )
                elif isinstance(mm, dict):
                    # 混排主文字：分色扰动
                    if any(v.any() for v in mm.values()):
                        canvas = _perturb_mask_colored(mm, params, self._rng, canvas, ink=layer)
                elif isinstance(mm, np.ndarray) and mm.any():
                    canvas = _perturb_mask(mm, params, self._rng, canvas, ink=layer)
            yield Image.fromarray(canvas, mode="RGB"), layer

    @staticmethod
    def _region_alpha_window(
        py: np.ndarray,
        px: np.ndarray,
        cov: np.ndarray,
        ox: int,
        oy: int,
        rw: int,
        rh: int,
        page_h: int,
        page_w: int,
        font_size: float,
    ) -> tuple[np.ndarray, int, int]:
        """区域扰动后 alpha 的合成窗口。

        全部墨迹仍在区域框内时沿用原 ``(rh, rw)`` 窗口保持既有像素结果；
        有笔画越出区域框时扩大到包含所有越界墨迹的页内包围盒，避免先按
        区域局部尺寸裁剪把出框部分直接丢掉。
        """
        inside = (px >= ox) & (px < ox + rw) & (py >= oy) & (py < oy + rh)
        if bool(np.all(inside)):
            alpha = np.zeros((rh, rw), dtype=np.uint8)
            _stamp_max(alpha, py - oy, px - ox, cov)
            return alpha, ox, oy
        pad = max(2, int(math.ceil(float(font_size) * 0.5)))
        x0 = max(0, int(px.min()) - pad)
        y0 = max(0, int(py.min()) - pad)
        x1 = min(page_w, int(px.max()) + 1 + pad)
        y1 = min(page_h, int(py.max()) + 1 + pad)
        alpha = np.zeros((max(1, y1 - y0), max(1, x1 - x0)), dtype=np.uint8)
        _stamp_max(alpha, py - y0, px - x0, cov)
        return alpha, x0, y0

    def _draw_region_layers(
        self,
        canvas: np.ndarray,
        rp: HandwritingParams,
        layers: dict[tuple[int, str], np.ndarray],
        ox: int,
        oy: int,
        rw: int,
        rh: int,
        page_index: int,
        entry_index: int,
        *,
        apply_ink: bool = True,
        ink: InkLayer | None = None,
    ) -> None:
        """手写区域的分层合成：打印层零扰动混合，手写层按需进入墨迹后处理。"""
        effects = rp.ink
        use_ink = bool(apply_ink and effects is not None and effects.is_active())
        role_by_id = {r.id: r for r in rp.effective_roles()}
        role_by_color: dict[str, HandwritingRole] = {}
        for role in rp.effective_roles():
            if role.color:
                role_by_color[role.color.lower()] = role
        for layer_index, (key, layer_mask) in enumerate(layers.items()):
            if not layer_mask.any():
                continue
            if isinstance(key, tuple):
                rid, col_hex = key
                role = role_by_id.get(rid)
            else:
                col_hex = key  # type: ignore[assignment]
                role = role_by_color.get(str(col_hex).lower())
                rid = role.id if role else 0
            is_printed = rid == 1 or (role is not None and role.printed)
            try:
                fill = parse_color(str(col_hex))
            except ValueError:
                fill = rp.fill
            if is_printed:
                px, py, pt = 0.0, 0.0, 0.0
            elif role is not None:
                px = role.perturb_x_sigma if role.perturb_x_sigma is not None else rp.perturb_x_sigma
                py = role.perturb_y_sigma if role.perturb_y_sigma is not None else rp.perturb_y_sigma
                pt = role.perturb_theta_sigma if role.perturb_theta_sigma is not None else rp.perturb_theta_sigma
            else:
                px, py, pt = rp.perturb_x_sigma, rp.perturb_y_sigma, rp.perturb_theta_sigma
            source_mask = layer_mask[:rh] if layer_mask.shape[0] > rh else layer_mask
            ys, xs, cov = _perturbed_positions_with_sigmas(
                source_mask, float(px), float(py), float(pt), self._rng, clip=False
            )
            page_h, page_w = canvas.shape[:2]
            py_page = oy + ys
            px_page = ox + xs
            valid = (
                (py_page >= 0) & (py_page < page_h)
                & (px_page >= 0) & (px_page < page_w)
            )
            py_page, px_page, cov = py_page[valid], px_page[valid], cov[valid]
            if not py_page.size:
                continue
            if is_printed or not use_ink:
                _ink_blend_at(canvas, py_page, px_page, cov, fill, ink=ink)
                continue
            assert effects is not None
            alpha, ax, ay = self._region_alpha_window(
                py_page, px_page, cov, ox, oy, rw, rh, page_h, page_w, float(rp.font_size)
            )
            _ink_apply_and_blend(
                alpha,
                effects,
                float(rp.font_size),
                fill,
                canvas,
                _ink_effect_seed(
                    self._seed, f"region_layers:{entry_index}", page_index, layer_index
                ),
                ox=ax,
                oy=ay,
                ink=ink,
            )

    def _paragraph_pages(
        self, params: HandwritingParams, *, with_ink: bool = False
    ) -> Iterator[tuple[Image.Image, InkLayer | None]]:
        """按段落逐页渲染（逐行流式分页），在掩码基础上做笔画扰动。支持混排分色。

        逐页产出 ``(页面, RGBA 墨迹层或 None)``。
        """
        background = self._first_background(params)
        height, width = background.shape[:2]
        page_index = 0
        sdt = self._sdt_store_for(params)
        if self._is_mixed(params):
            for page_dict in self._paragraph_page_masks_mixed(params, width, height, sdt=sdt):
                bg = self._page_background(params, page_index, (width, height))
                layer = self._empty_ink(bg.shape[:2], with_ink)
                # 空页也可能含零掩码；统一走 _finalize（墨迹后处理只在启用时生效）。
                yield self._finalize(params, page_dict, bg, page_index=page_index, ink=layer), layer
                page_index += 1
        else:
            for page_canvas in self._paragraph_page_masks(params, width, height, sdt=sdt):
                bg = self._page_background(params, page_index, (width, height))
                layer = self._empty_ink(bg.shape[:2], with_ink)
                yield self._finalize(
                    params, page_canvas,
                    bg,
                    page_index=page_index,
                    ink=layer,
                ), layer
                page_index += 1
        # 文档底图剩余的空白页也输出，便于用户翻页浏览后再框选
        while page_index < self._background_count(params):
            canvas = self._page_background(params, page_index, (width, height))
            yield Image.fromarray(canvas, mode="RGB"), self._empty_ink(canvas.shape[:2], with_ink)
            page_index += 1

    def _paragraph_page_masks(
        self,
        params: HandwritingParams,
        width: int,
        height: int,
        rand: random.Random | None = None,
        sdt: SdtStore | None = None,
    ) -> Iterator[np.ndarray]:
        """按段落逐页排版，yield 每页 uint8 覆盖率前景掩码（不做笔画扰动）。

        行节奏与纯文本路径对齐：首行绘制基线位于 top + line_spacing（不含字高），
        每行（含段内换行、段落边界、空行）均推进一个完整行距；
        某行的绘制基线越过页底限制时才换页，保证首页不留空白。
        """
        if rand is None:
            rand = self._new_rand()
        line_spacing = float(params.line_spacing) + float(params.font_size)
        lead = line_spacing - float(params.font_size)
        # 预览降采样会使边距为浮点，这里取整以保证 numpy 索引为整数
        bottom = int(params.bottom_margin)
        # 与纯文本路径 _layout_page 的换页条件一致
        limit = height - bottom - float(params.font_size)

        all_lines: list[tuple[np.ndarray | None, float]] = []
        for para in params.paragraphs or []:
            # 与 mixed 路径保持一致：单 Run 但段落 text 为空时也要使用 Run 文本，
            # 不能直接退回只读 Paragraph.text 的 plain 实现而丢字。
            lines = _layout_paragraph(params, rand, para, width, sdt=sdt)
            # _layout_paragraph 可能返回混合类型，但此方法仅处理 plain，混排走 _mixed 分支
            # 为兼容，过滤 dict 类型
            filtered: list[tuple[np.ndarray | None, float]] = []
            for band, off in lines:  # type: ignore
                if isinstance(band, dict):
                    # 混排行中取 union 作为降级（不应进入此分支）
                    if band:
                        union = np.zeros(next(iter(band.values())).shape, dtype=np.uint8)
                        for v in band.values():
                            # band 形状已是行裁剪后，无法直接 union 需重构，此路径仅兜底
                            pass
                        filtered.append((None, off))
                    else:
                        filtered.append((None, off))
                else:
                    filtered.append((band, off))
            if not filtered:
                filtered = [(None, 0.0)]  # 空段保留一行空行
            all_lines.extend(filtered)

        page_canvas = np.zeros((height, width), dtype=np.uint8)
        yielded = False
        page_index = 0
        draw_y = _page_top_margin(params, page_index) + lead
        lines_on_page = 0
        for band, off in all_lines:
            # 与纯文本路径一致：前导空行也占行位；只要本页已排过行（即使仍是
            # 空白），越过页底就应换页，否则后续真实文字会被推到画布外丢掉。
            if draw_y > limit and (page_canvas.any() or lines_on_page > 0):
                yield page_canvas
                yielded = True
                page_index += 1
                page_canvas = np.zeros((height, width), dtype=np.uint8)
                draw_y = _page_top_margin(params, page_index) + lead
                lines_on_page = 0
            if band is not None:
                row0 = int(round(draw_y + off))
                cov = as_coverage(band)
                ys, xs = np.nonzero(band)
                rows = row0 + ys
                # 裁掉越界行（负索引会回绕到页底产生鬼影）
                valid = (rows >= 0) & (rows < height)
                rows_v, xs_v, a = rows[valid], xs[valid], cov[ys[valid], xs[valid]]
                # 紧行距 / Above 小字跨行重叠：按 PIL 单画布的顺序混合语义合成覆盖率，
                # 而不是后写的行覆盖先写的行，保证与纯文本整页画布逐像素一致。
                page_canvas[rows_v, xs_v] = over_coverage(page_canvas[rows_v, xs_v], a).astype(
                    np.uint8
                )
            lines_on_page += 1
            draw_y += line_spacing
        if page_canvas.any() or not yielded:
            yield page_canvas

    def _paragraph_page_masks_mixed(
        self,
        params: HandwritingParams,
        width: int,
        height: int,
        rand: random.Random | None = None,
        sdt: SdtStore | None = None,
    ) -> Iterator[dict[tuple[int, str], np.ndarray]]:
        """混排版逐页掩码：yield 每页 dict[(role_id, color_hex) -> uint8 覆盖率掩码]。"""
        if rand is None:
            rand = self._new_rand()
        line_spacing = float(params.line_spacing) + float(params.font_size)
        lead = line_spacing - float(params.font_size)
        bottom = int(params.bottom_margin)
        limit = height - bottom - float(params.font_size)

        all_lines: list[tuple[dict[tuple[int, str], np.ndarray] | None, float]] = []
        for para in params.paragraphs or []:
            lines = _layout_paragraph(params, rand, para, width, sdt=sdt)  # type: ignore
            # 统一为 mixed 形式：plain 行转 dict[(role_id,color)]
            converted: list[tuple[dict[tuple[int, str], np.ndarray] | None, float]] = []
            for band, off in lines:  # type: ignore
                if band is None:
                    converted.append((None, off))
                elif isinstance(band, dict):
                    # 兼容旧版 str 键与新版 tuple 键
                    if band and isinstance(next(iter(band.keys())), str):
                        # 旧版 str -> 转为 (0, color) 的默认角色
                        converted.append(({ (0, k): v for k, v in band.items()}, off))  # type: ignore
                    else:
                        converted.append((band, off))  # type: ignore
                else:
                    # bool mask -> dict以默认角色+颜色
                    if band.any():
                        converted.append(({(0, params.color.lower()): band}, off))
                    else:
                        converted.append((None, off))
            if not converted:
                converted = [(None, 0.0)]
            all_lines.extend(converted)

        # 初始化空页字典（按需创建 (role,color) 键）
        # 保持键按首次出现顺序（dict 即有序集合），避免页层顺序受哈希随机化影响。
        all_keys: dict[tuple[int, str], None] = {}
        for d, _ in all_lines:
            if d:
                for key in d.keys():
                    all_keys.setdefault(key, None)
        if not all_keys:
            all_keys[(0, params.color.lower())] = None

        page_dict: dict[tuple[int, str], np.ndarray] = {
            k: np.zeros((height, width), dtype=np.uint8) for k in all_keys
        }
        yielded = False
        page_index = 0
        draw_y = _page_top_margin(params, page_index) + lead
        lines_on_page = 0
        for band_dict, off in all_lines:
            if draw_y > limit and (any(v.any() for v in page_dict.values()) or lines_on_page > 0):
                yield page_dict
                yielded = True
                page_index += 1
                page_dict = {k: np.zeros((height, width), dtype=np.uint8) for k in all_keys}
                draw_y = _page_top_margin(params, page_index) + lead
                lines_on_page = 0
            if band_dict is not None:
                for key in list(band_dict.keys()):
                    if key not in page_dict:
                        page_dict[key] = np.zeros((height, width), dtype=np.uint8)
                        all_keys[key] = None
                row0 = int(round(draw_y + off))
                for key, band in band_dict.items():
                    cov = as_coverage(band)
                    ys, xs = np.nonzero(band)
                    rows = row0 + ys
                    valid = (rows >= 0) & (rows < height)
                    target = page_dict[key]
                    rows_v, xs_v, a = rows[valid], xs[valid], cov[ys[valid], xs[valid]]
                    # 同上：跨行重叠按 PIL 单画布的顺序混合语义合成覆盖率
                    target[rows_v, xs_v] = over_coverage(target[rows_v, xs_v], a).astype(
                        np.uint8
                    )
            lines_on_page += 1
            draw_y += line_spacing
        if any(v.any() for v in page_dict.values()) or not yielded:
            yield page_dict

    @staticmethod
    def _ink_active(params: HandwritingParams) -> bool:
        return params.ink is not None and params.ink.is_active()

    def _apply_ink_mask_to_canvas(
        self,
        canvas: np.ndarray,
        params: HandwritingParams,
        mask: np.ndarray | dict,
        page_index: int,
        *,
        seed_tag: str = "main",
        ink: InkLayer | None = None,
    ) -> None:
        """按 alpha 层做墨迹后处理并混合进 canvas；打印体层零扰动按覆盖率混合。"""
        effects = params.ink
        if effects is None or not effects.is_active():
            return
        if isinstance(mask, dict):
            role_by_id = {r.id: r for r in params.effective_roles()}
            role_by_color: dict[str, HandwritingRole] = {}
            for role in params.effective_roles():
                if role.color:
                    role_by_color[role.color.lower()] = role
            for layer_index, (key, layer_mask) in enumerate(mask.items()):
                if not isinstance(layer_mask, np.ndarray) or not layer_mask.any():
                    continue
                if isinstance(key, tuple):
                    rid, col_hex = key
                    role = role_by_id.get(rid)
                else:
                    col_hex = key  # type: ignore[assignment]
                    role = role_by_color.get(str(col_hex).lower())
                    rid = role.id if role else 0
                printed = rid == 1 or (role is not None and role.printed)
                try:
                    fill = parse_color(str(col_hex))
                except ValueError:
                    fill = params.fill
                if printed:
                    ys, xs = np.nonzero(layer_mask)
                    if ys.size:
                        _ink_blend_at(canvas, ys, xs, as_coverage(layer_mask)[ys, xs], fill, ink=ink)
                    continue
                if role is not None and not printed:
                    px = role.perturb_x_sigma if role.perturb_x_sigma is not None else params.perturb_x_sigma
                    py = role.perturb_y_sigma if role.perturb_y_sigma is not None else params.perturb_y_sigma
                    pt = role.perturb_theta_sigma if role.perturb_theta_sigma is not None else params.perturb_theta_sigma
                else:
                    px, py, pt = params.perturb_x_sigma, params.perturb_y_sigma, params.perturb_theta_sigma
                alpha = _alpha_from_perturbed_mask(
                    layer_mask, float(px), float(py), float(pt), self._rng
                )
                _ink_apply_and_blend(
                    alpha,
                    effects,
                    float(params.font_size),
                    fill,
                    canvas,
                    _ink_effect_seed(self._seed, seed_tag, page_index, layer_index),
                    ink=ink,
                )
            return
        if not isinstance(mask, np.ndarray) or not mask.any():
            return
        alpha = _alpha_from_perturbed_mask(
            mask,
            float(params.perturb_x_sigma),
            float(params.perturb_y_sigma),
            float(params.perturb_theta_sigma),
            self._rng,
        )
        _ink_apply_and_blend(
            alpha,
            effects,
            float(params.font_size),
            params.fill,
            canvas,
            _ink_effect_seed(self._seed, seed_tag, page_index, 0),
            ink=ink,
        )

    # _finalize 使用 self._rng，与 generate_pages 共用同一随机源
    def _finalize(
        self,
        params: HandwritingParams,
        mask,
        background,
        page_index: int = 0,
        *,
        ink: InkLayer | None = None,
    ) -> Image.Image:
        if self._ink_active(params):
            canvas = np.asarray(background).copy()
            self._apply_ink_mask_to_canvas(canvas, params, mask, page_index, ink=ink)
            return Image.fromarray(canvas, mode="RGB")
        if isinstance(mask, dict):
            return Image.fromarray(
                _perturb_mask_colored(mask, params, self._rng, background, ink=ink), mode="RGB"
            )
        return Image.fromarray(
            _perturb_mask(mask, params, self._rng, background, ink=ink), mode="RGB"
        )

    def generate_pages(self, params: HandwritingParams) -> Iterator[Image.Image]:
        """逐页生成手写图（惰性迭代）。"""
        for page, _layer in self._generate(params, with_ink=False):
            yield page

    def generate_with_ink_layers(
        self,
        params: HandwritingParams,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Iterator[tuple[Image.Image, Image.Image]]:
        """逐页产出 ``(渲染页, RGBA 墨迹层)``，供 PDF 模板叠加导出。

        引擎只做结构校验（require_text=False）：文字是否必填由
        GUI/CLI 各自决定，纯背景预览在这里合法。

        墨迹层由合成过程直接累积（覆盖率 × 真实墨色），与渲染页满足
        ``页面 == over(墨迹层, 底图)``（整数取整 ±1）；无墨迹的页产出全透明层。
        ``cancel_check`` 返回 True 时在页间（含末页之后）抛出 InterruptedError。
        """
        for page, layer in self._generate(params, with_ink=True):
            if cancel_check is not None and cancel_check():
                raise InterruptedError("导出已取消")
            assert layer is not None
            yield page, layer.to_image()
        if cancel_check is not None and cancel_check():
            raise InterruptedError("导出已取消")

    def _generate(
        self,
        params: HandwritingParams,
        *,
        with_ink: bool,
    ) -> Iterator[tuple[Image.Image, InkLayer | None]]:
        params.validate(require_text=False)
        # 仅含空占位区域（如按格子批量生成后尚未填字）时不走区域合成路径：
        # 格子预览保持逐页惰性栅格化，不因空区域物化全部页面掩码。
        if params.regions and any(_region_has_text(r) for r in params.regions):
            yield from self._pages_with_regions(params, with_ink=with_ink)
            return
        if params.grid is not None:
            yield from self._grid_pages(params, with_ink=with_ink)
            return
        if params.paragraphs:
            yield from self._paragraph_pages(params, with_ink=with_ink)
            return
        background = self._first_background(params)
        height, width = background.shape[:2]
        rand = self._new_rand()
        sdt = self._sdt_store_for(params)
        start = 0
        page_index = 0
        while True:
            mask, start = _layout_text(
                params, rand, params.text, start, width, height,
                sdt=sdt, page_index=page_index,
            )
            bg = self._page_background(params, page_index, (width, height))
            layer = self._empty_ink(bg.shape[:2], with_ink)
            image = self._finalize(
                params,
                mask,
                bg,
                page_index=page_index,
                ink=layer,
            )
            yield image, layer
            page_index += 1
            if start >= len(params.text):
                break
        # 文档底图剩余的空白页也输出，便于用户翻页浏览后再框选
        while page_index < self._background_count(params):
            canvas = self._page_background(params, page_index, (width, height))
            yield Image.fromarray(canvas, mode="RGB"), self._empty_ink(canvas.shape[:2], with_ink)
            page_index += 1

    def save_all(
        self,
        params: HandwritingParams,
        out_dir: str | Path,
        cancel_check: Callable[[], bool] | None = None,
    ) -> list[Path]:
        """将全部手写页导出到 out_dir，返回文件路径列表。

        cancel_check: 可选的协作取消回调；返回 True 时在页间抛出 InterruptedError。
        """
        return save_pages(self.generate_pages(params), out_dir, cancel_check)
