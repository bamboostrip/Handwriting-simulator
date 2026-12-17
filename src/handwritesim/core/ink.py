"""墨迹级后处理：弹性形变、逐行浓淡、干笔飞白与 alpha 混合。

算法对齐 Rust v0.6.3 ``core::ink``，但用 NumPy 向量化实现。
默认由调用方仅在 ``InkParams.is_active()`` 为真时进入这条路径；关闭时旧引擎
直接走原来的二值掩码直写路径，输出逐像素不变。

模块只处理传入的 alpha 覆盖率层（uint8 0..255），不负责 SDT/字体渲染，也不
负责打印体判定（由引擎按角色风格决定哪些层进入后处理）。
"""

from __future__ import annotations

import hashlib
import math
from typing import Iterable

import numpy as np

from .models import InkParams

_TAU = 2.0 * math.pi


def effect_seed(base: object, tag: str, page: int, part: int) -> int:
    """由全局 seed 派生稳定 64 位种子（不受 PYTHONHASHSEED 影响）。"""
    payload = f"ink-effects|{base}|{tag}|{int(page)}|{int(part)}".encode("utf-8", "replace")
    digest = hashlib.blake2b(payload, digest_size=8).digest()
    return int.from_bytes(digest, "little")


def ink_bbox(alpha: np.ndarray) -> tuple[int, int, int, int] | None:
    """返回非零 alpha 的包围盒 ``(min_x, min_y, max_x_exclusive, max_y_exclusive)``。"""
    arr = np.asarray(alpha)
    if arr.ndim != 2 or arr.size == 0:
        return None
    mask = arr != 0
    if not mask.any():
        return None
    rows = np.flatnonzero(mask.any(axis=1))
    cols = np.flatnonzero(mask.any(axis=0))
    return int(cols[0]), int(rows[0]), int(cols[-1] + 1), int(rows[-1] + 1)


def ink_bands(
    alpha: np.ndarray, bbox: tuple[int, int, int, int] | None = None
) -> list[tuple[int, int, int, int]]:
    """按连续非空行切分墨迹带；返回每带的 ``(min_x, min_y, max_x, max_y)``。"""
    arr = np.asarray(alpha)
    if arr.ndim != 2 or arr.size == 0:
        return []
    box = bbox if bbox is not None else ink_bbox(arr)
    if box is None:
        return []
    min_x, min_y, max_x, max_y = box
    if min_x >= max_x or min_y >= max_y:
        return []
    sub = arr[min_y:max_y, min_x:max_x] != 0
    row_has = sub.any(axis=1)
    bands: list[tuple[int, int, int, int]] = []
    start: int | None = None
    for offset, has in enumerate(row_has):
        if has and start is None:
            start = offset
        elif not has and start is not None:
            bands.append((min_x, min_y + start, max_x, min_y + offset))
            start = None
    if start is not None:
        bands.append((min_x, min_y + start, max_x, max_y))
    if not bands:
        return [(min_x, min_y, max_x, max_y)]
    # 收窄每个带的 x 包围盒（与 Rust 输出一致，也减少后续纹理计算面积）。
    narrowed: list[tuple[int, int, int, int]] = []
    for bx0, by0, bx1, by1 in bands:
        cols = np.flatnonzero((arr[by0:by1, bx0:bx1] != 0).any(axis=0))
        if cols.size:
            narrowed.append((int(bx0 + cols[0]), by0, int(bx0 + cols[-1] + 1), by1))
        else:
            narrowed.append((bx0, by0, bx1, by1))
    return narrowed


def blend_alpha(
    alpha: np.ndarray,
    fill: Iterable[int] | tuple[int, int, int],
    canvas: np.ndarray,
    ox: int = 0,
    oy: int = 0,
) -> None:
    """把局部 uint8 alpha 覆盖率按 0..255 混合进 RGB 画布（原地修改）。

    与 Rust ``blend_alpha`` 一致：``a==255`` 直接写墨色，``a==0`` 跳过；
    整数混合公式 ``(fill*a + dst*(255-a) + 127)//255`` 保留四舍五入。
    越界（包括负偏移）安全裁剪。
    """
    src = np.asarray(alpha)
    if src.ndim != 2:
        raise ValueError("alpha 必须是二维 uint8 数组")
    if src.dtype != np.uint8:
        if np.issubdtype(src.dtype, np.floating):
            raise TypeError("alpha 必须是 uint8 0..255 覆盖率数组")
        src = src.astype(np.uint8, copy=False)
    if canvas.ndim != 3 or canvas.shape[2] < 3:
        raise ValueError("canvas 必须是 H×W×3 的 uint8 RGB 数组")
    h, w = src.shape
    if h == 0 or w == 0:
        return
    page_h, page_w = canvas.shape[:2]
    ox = int(ox)
    oy = int(oy)
    sx0 = max(0, -ox)
    sy0 = max(0, -oy)
    dx0 = max(0, ox)
    dy0 = max(0, oy)
    cw = min(w - sx0, page_w - dx0)
    ch = min(h - sy0, page_h - dy0)
    if cw <= 0 or ch <= 0:
        return
    src_slice = src[sy0 : sy0 + ch, sx0 : sx0 + cw]
    dst = canvas[dy0 : dy0 + ch, dx0 : dx0 + cw, :3]
    rgb = np.asarray(tuple(int(c) for c in fill)[:3], dtype=np.uint32)
    if rgb.size != 3:
        raise ValueError("fill 必须是 RGB 三元组")
    a = src_slice.astype(np.uint32)[..., None]
    d = dst.astype(np.uint32)
    mixed = (rgb[None, None, :] * a + d * (255 - a) + 127) // 255
    dst[...] = mixed.astype(np.uint8)


def _sample_field(
    field: np.ndarray, lx: np.ndarray, ly: np.ndarray, step: float
) -> np.ndarray:
    """双线性采样低分辨率随机场（坐标已相对于区域左上角）。"""
    gh, gw = field.shape
    fx = np.clip(lx / step, 0.0, float(gw - 1))
    fy = np.clip(ly / step, 0.0, float(gh - 1))
    ix = np.floor(fx).astype(np.int64)
    iy = np.floor(fy).astype(np.int64)
    ix1 = np.minimum(ix + 1, gw - 1)
    iy1 = np.minimum(iy + 1, gh - 1)
    tx = fx - ix
    ty = fy - iy
    top = field[iy, ix] * (1.0 - tx) + field[iy, ix1] * tx
    bot = field[iy1, ix] * (1.0 - tx) + field[iy1, ix1] * tx
    return top * (1.0 - ty) + bot * ty


def warp_elastic(
    alpha: np.ndarray,
    bbox: tuple[int, int, int, int],
    em_size: float,
    strength_ratio: float,
    rng: np.random.Generator,
) -> np.ndarray:
    """平滑随机位移场 + 前向双线性 splat，返回同形状的新 alpha。"""
    arr = np.asarray(alpha, dtype=np.uint8)
    height, width = arr.shape
    min_x, min_y, max_x, max_y = bbox
    if strength_ratio <= 0.0 or min_x >= max_x or min_y >= max_y:
        return arr.copy()
    strength = max(float(em_size), 1.0) * 0.003 * float(strength_ratio)
    smoothness = max(float(em_size) * 0.55, 2.0)
    pad = int(math.ceil(strength * 2.5 + 2.0))
    x0 = max(0, min_x - pad)
    y0 = max(0, min_y - pad)
    x1 = min(width, max_x + pad)
    y1 = min(height, max_y + pad)
    if x0 >= x1 or y0 >= y1:
        return arr.copy()
    grid_step = max(float(round(smoothness)), 2.0)
    grid_w = int(math.ceil((x1 - x0) / grid_step)) + 2
    grid_h = int(math.ceil((y1 - y0) / grid_step)) + 2
    field_x = rng.standard_normal((grid_h, grid_w))
    field_y = rng.standard_normal((grid_h, grid_w))
    # 对齐 Rust normalize_field：只除以标准差（不显式去均值）。
    for field in (field_x, field_y):
        std = float(field.std())
        if std > 1e-6:
            field /= std
    # 只在源墨迹像素上做 splat，输出保持在带留边的局部包围盒内。
    sub = arr[min_y:max_y, min_x:max_x]
    ys, xs = np.nonzero(sub)
    if ys.size == 0:
        return arr.copy()
    gx = xs + (min_x - x0)
    gy = ys + (min_y - y0)
    dx = np.clip(_sample_field(field_x, gx.astype(np.float64), gy.astype(np.float64), grid_step), -2.5, 2.5) * strength
    dy = np.clip(_sample_field(field_y, gx.astype(np.float64), gy.astype(np.float64), grid_step), -2.5, 2.5) * strength
    sx = (xs + min_x).astype(np.float64) + dx
    sy = (ys + min_y).astype(np.float64) + dy
    ix = np.floor(sx).astype(np.int64)
    iy = np.floor(sy).astype(np.int64)
    tx = sx - ix
    ty = sy - iy
    src_a = sub[ys, xs].astype(np.float64)
    lw = x1 - x0
    lh = y1 - y0
    accum = np.zeros(lw * lh, dtype=np.float64)
    for px, py, wgt in (
        (ix, iy, (1.0 - tx) * (1.0 - ty)),
        (ix + 1, iy, tx * (1.0 - ty)),
        (ix, iy + 1, (1.0 - tx) * ty),
        (ix + 1, iy + 1, tx * ty),
    ):
        lx = px - x0
        ly = py - y0
        valid = (lx >= 0) & (lx < lw) & (ly >= 0) & (ly < lh)
        if not valid.any():
            continue
        vals = np.rint(src_a[valid] * wgt[valid]).astype(np.int64)
        keep = vals != 0
        if not keep.any():
            continue
        inds = ly[valid][keep] * lw + lx[valid][keep]
        np.add.at(accum, inds, vals[keep])
    local = np.minimum(accum, 255.0).astype(np.uint8).reshape(lh, lw)
    out = np.zeros_like(arr)
    out[y0:y1, x0:x1] = local
    return out


def _vary_density(
    alpha: np.ndarray,
    band: tuple[int, int, int, int],
    jitter: float,
    rng: np.random.Generator,
) -> None:
    min_x, min_y, max_x, max_y = band
    if min_x >= max_x or min_y >= max_y:
        return
    jitter = float(np.clip(jitter, 0.0, 1.0))
    phase = float(rng.uniform(0.0, _TAU))
    cycles = float(rng.uniform(0.5, 1.8))
    band_gain = 1.0 - jitter * float(rng.uniform(0.0, 0.35))
    span = max(max_x - min_x, 1)
    xs = np.arange(min_x, max_x, dtype=np.float64)
    t = (xs - min_x) / float(span)
    wave = 0.5 + 0.5 * np.sin(_TAU * cycles * t + phase)
    flow = band_gain * (1.0 - jitter * (0.3 + 0.7 * wave))
    region = alpha[min_y:max_y, min_x:max_x].astype(np.float64)
    scaled = np.floor(region * flow[None, :] + 0.5)
    alpha[min_y:max_y, min_x:max_x] = np.clip(scaled, 0, 255).astype(np.uint8)


def _dry_brush(
    alpha: np.ndarray,
    band: tuple[int, int, int, int],
    probability: float,
    min_opacity: float,
    em_size: float,
    rng: np.random.Generator,
) -> None:
    probability = float(np.clip(probability, 0.0, 1.0))
    if float(rng.random()) >= probability:
        return
    min_opacity = float(np.clip(min_opacity, 0.0, 1.0))
    min_x, min_y, max_x, max_y = band
    if min_x >= max_x or min_y >= max_y:
        return
    direction = int(rng.integers(0, 4))
    step = max(float(em_size) * 0.10, 2.0)
    grid_w = max(int(math.ceil((max_x - min_x) / step)) + 2, 2)
    grid_h = max(int(math.ceil((max_y - min_y) / step)) + 2, 2)
    texture = rng.random((grid_h, grid_w))
    ys = np.arange(min_y, max_y, dtype=np.float64)[:, None]
    xs = np.arange(min_x, max_x, dtype=np.float64)[None, :]
    # 采样纹理时坐标要相对 band 原点；提前生成网格避免整页广播过大。
    fx = np.clip((xs - min_x) / step, 0.0, float(grid_w - 1))
    fy = np.clip((ys - min_y) / step, 0.0, float(grid_h - 1))
    ix = np.floor(fx).astype(np.int64)
    iy = np.floor(fy).astype(np.int64)
    ix1 = np.minimum(ix + 1, grid_w - 1)
    iy1 = np.minimum(iy + 1, grid_h - 1)
    tx = fx - ix
    ty = fy - iy
    top = texture[iy, ix] * (1.0 - tx) + texture[iy, ix1] * tx
    bot = texture[iy1, ix] * (1.0 - tx) + texture[iy1, ix1] * tx
    n = top * (1.0 - ty) + bot * ty
    dry = 1.0 - (1.0 - min_opacity) * n * n * n
    region = alpha[min_y:max_y, min_x:max_x].astype(np.float64)
    if direction in (0, 1):
        length = max_x - min_x
        t = np.arange(length, dtype=np.float64) / float(length - 1) if length > 1 else np.zeros(length)
        factor = min_opacity + (1.0 - min_opacity) * t
        if direction == 1:
            factor = factor[::-1]
        scaled = region * factor[None, :] * dry
    else:
        length = max_y - min_y
        t = np.arange(length, dtype=np.float64) / float(length - 1) if length > 1 else np.zeros(length)
        factor = min_opacity + (1.0 - min_opacity) * t
        if direction == 3:
            factor = factor[::-1]
        scaled = region * factor[:, None] * dry
    alpha[min_y:max_y, min_x:max_x] = np.clip(np.floor(scaled + 0.5), 0, 255).astype(np.uint8)


def postprocess_alpha(
    alpha: np.ndarray,
    effects: InkParams,
    em_size: float,
    seed: int,
) -> np.ndarray:
    """对 alpha 做效果处理并返回新数组（不修改调用方输入）。"""
    arr = np.asarray(alpha)
    if arr.ndim != 2:
        raise ValueError("alpha 必须是二维数组")
    if arr.dtype != np.uint8:
        if np.issubdtype(arr.dtype, np.floating):
            raise TypeError("alpha 必须是 uint8 0..255 覆盖率数组")
        arr = arr.astype(np.uint8, copy=False)
    work = arr.copy()
    if effects is None or not effects.is_active():
        return work
    bbox = ink_bbox(work)
    if bbox is None:
        return work
    rng = np.random.default_rng(int(seed) & ((1 << 64) - 1))
    if effects.elasticity > 0.0:
        work = warp_elastic(work, bbox, em_size, effects.elasticity, rng)
        bbox = ink_bbox(work) or bbox
    for band in ink_bands(work, bbox):
        if effects.density_jitter > 0.0:
            _vary_density(work, band, effects.density_jitter, rng)
        if effects.dry_brush_probability > 0.0 and effects.dry_brush_min_opacity < 1.0:
            _dry_brush(
                work,
                band,
                effects.dry_brush_probability,
                effects.dry_brush_min_opacity,
                em_size,
                rng,
            )
    return work


def apply_and_blend(
    alpha: np.ndarray,
    effects: InkParams,
    em_size: float,
    fill: Iterable[int] | tuple[int, int, int],
    canvas: np.ndarray,
    seed: int,
    ox: int = 0,
    oy: int = 0,
) -> None:
    """对局部 alpha 做后处理（若启用）再 alpha 混合进整页 canvas。"""
    work = postprocess_alpha(alpha, effects, em_size, seed)
    blend_alpha(work, fill, canvas, ox=ox, oy=oy)
