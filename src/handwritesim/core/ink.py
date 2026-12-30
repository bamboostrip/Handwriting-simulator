"""墨迹级后处理：弹性形变、逐行浓淡、干笔飞白与 alpha 混合。

算法对齐 Rust v0.6.3 ``core::ink``，但用 NumPy 向量化实现。
默认由调用方仅在 ``InkParams.is_active()`` 为真时进入这条路径；关闭时旧引擎
直接走原来的二值掩码直写路径，输出逐像素不变。

模块只处理传入的 alpha 覆盖率层（uint8 0..255），不负责 SDT/字体渲染，也不
负责打印体判定（由引擎按角色风格决定哪些层进入后处理）。

抗锯齿开启后，引擎的常规合成也走这里的 ``blend_alpha_at``（稀疏版）：字形
覆盖率与墨色按同一整数公式混合进画布；``InkLayer`` 同步累积「覆盖率 × 真实
墨色」的 RGBA 墨迹层，供 PDF 模板叠加导出直接取用（不再由渲染页与底图差集
反推 alpha）。
"""

from __future__ import annotations

import hashlib
import math
from typing import Iterable

import numpy as np
from PIL import Image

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


def as_coverage(alpha: np.ndarray) -> np.ndarray:
    """把任意整数 / bool 掩码规范成 uint8 覆盖率：bool 视为完全覆盖（0/255）。

    注意与 :func:`blend_alpha` 的差别：那里非 uint8 整数只做 dtype 转换（bool
    会变成 0/1），是为了保持既有调用方的语义；本函数面向引擎的掩码路径，
    二值掩码的 1 表示"整像素覆盖"，必须放大到 255。
    """
    src = np.asarray(alpha)
    if src.dtype == np.bool_:
        return src.astype(np.uint8) * 255
    if src.dtype != np.uint8:
        if np.issubdtype(src.dtype, np.floating):
            raise TypeError("alpha 必须是 uint8 0..255 覆盖率数组")
        src = src.astype(np.uint8, copy=False)
    return src


def _rgb_u32(fill: Iterable[int] | tuple[int, int, int]) -> np.ndarray:
    rgb = np.asarray(tuple(int(c) for c in fill)[:3], dtype=np.uint32)
    if rgb.size != 3:
        raise ValueError("fill 必须是 RGB 三元组")
    return rgb


def _mix_u8(dst: np.ndarray, a: np.ndarray, rgb: np.ndarray) -> np.ndarray:
    """整数混合公式 ``(fill*a + dst*(255-a) + 127)//255``（与 Rust 一致，四舍五入）。

    ``dst``/``a``/``rgb`` 均为 uint32：``dst`` 形状 (..., 3)，``a`` 形状 (..., 1)，
    ``rgb`` 形状 (3,)。稠密 :func:`blend_alpha` 与稀疏 :func:`blend_alpha_at`
    共用本函数，保证两条路径逐像素一致。
    """
    return (rgb * a + dst * (255 - a) + 127) // 255


def over_coverage(dst: np.ndarray, a: np.ndarray) -> np.ndarray:
    """覆盖率 over 覆盖率（同一支笔两次经过同一像素）：``(a*255 + dst*(255-a) + 127)//255``。

    与 PIL 在 "L" 画布上 ``draw.bitmap`` 的混合取整**逐值一致**（已穷举 256×256
    验证），因此引擎"逐行局部画布再拼回整页"与"整页单画布"在跨行重叠处逐像素
    相同。返回 uint32，由调用方裁回 uint8。
    """
    d = dst.astype(np.uint32)
    s = a.astype(np.uint32)
    return (s * 255 + d * (255 - s) + 127) // 255


def _blend_window(
    src_shape: tuple[int, int],
    page_shape: tuple[int, int],
    ox: int,
    oy: int,
) -> tuple[slice, slice, slice, slice, int, int] | None:
    """计算局部 alpha 贴到画布上的裁剪窗口；完全越界返回 None。

    返回 ``(sy, sx, dy, dx, dy0, dx0)``：``src[sy, sx]`` 与 ``canvas[dy, dx, :3]``
    是形状相同的对应区域，``(dy0, dx0)`` 为其在画布上的左上角。负偏移与
    超出页边界均安全裁剪。
    """
    h, w = int(src_shape[0]), int(src_shape[1])
    if h == 0 or w == 0:
        return None
    page_h, page_w = int(page_shape[0]), int(page_shape[1])
    ox = int(ox)
    oy = int(oy)
    sx0 = max(0, -ox)
    sy0 = max(0, -oy)
    dx0 = max(0, ox)
    dy0 = max(0, oy)
    cw = min(w - sx0, page_w - dx0)
    ch = min(h - sy0, page_h - dy0)
    if cw <= 0 or ch <= 0:
        return None
    return (
        slice(sy0, sy0 + ch),
        slice(sx0, sx0 + cw),
        slice(dy0, dy0 + ch),
        slice(dx0, dx0 + cw),
        dy0,
        dx0,
    )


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
    window = _blend_window(src.shape, canvas.shape[:2], ox, oy)
    if window is None:
        return
    sy, sx, dy, dx, _oy, _ox = window
    dst = canvas[dy, dx, :3]
    a = src[sy, sx].astype(np.uint32)[..., None]
    dst[...] = _mix_u8(dst.astype(np.uint32), a, _rgb_u32(fill)).astype(np.uint8)


def blend_alpha_at(
    canvas: np.ndarray,
    ys: np.ndarray,
    xs: np.ndarray,
    alpha: np.ndarray,
    fill: Iterable[int] | tuple[int, int, int],
    *,
    ink: InkLayer | None = None,
) -> None:
    """稀疏版 :func:`blend_alpha`：只在 ``(ys, xs)`` 处按覆盖率把 ``fill`` 混进画布。

    引擎把字形掩码按笔画扰动取整后得到一组目标像素，这里逐像素用与稠密路径
    完全相同的整数公式混合。同一目标位置被多个源像素命中时（旋转 / 平移取整
    后的重采样碰撞）取**最大**覆盖率：先按覆盖率稳定排序再花式赋值，使
    numpy「最后写入者胜出」的语义等价于 max，且结果与像素顺序无关。

    ``ink`` 给定时，同一批（已去重的）墨迹同步 over 合成进 RGBA 墨迹层，保证
    ``canvas == over(ink, background)`` 恒成立。
    """
    if canvas.ndim != 3 or canvas.shape[2] < 3:
        raise ValueError("canvas 必须是 H×W×3 的 uint8 RGB 数组")
    ys = np.asarray(ys)
    xs = np.asarray(xs)
    cov = as_coverage(alpha)
    if ys.size == 0:
        return
    if ys.shape != xs.shape or ys.shape != cov.shape:
        raise ValueError("ys / xs / alpha 形状必须一致")
    keep = cov > 0
    if not keep.all():
        ys, xs, cov = ys[keep], xs[keep], cov[keep]
        if ys.size == 0:
            return
    if ys.dtype != np.int64:
        ys = ys.astype(np.int64)
        xs = xs.astype(np.int64)
    rgb = _rgb_u32(fill)
    solid = cov == 255
    if solid.all():
        # 二值掩码：每个像素都完全覆盖，重复位置取哪一个结果都一样，无需排序去重；
        # 也不需要读目标值——与旧引擎的直写路径等价且同样快。
        if ink is not None:
            ink.composite_at(ys, xs, cov, fill)
        canvas[ys, xs] = rgb.astype(np.uint8)
        return
    order = np.argsort(cov, kind="stable")
    ys, xs, cov = ys[order], xs[order], cov[order]
    if ink is not None:
        ink.composite_at(ys, xs, cov, fill)
    solid = cov == 255  # 重排后重新计算（升序后实心像素位于末尾）
    # 完全覆盖的像素不需要读目标值（抗锯齿下约 3/4 是这类），直接写墨色；
    # 只有半透明边缘才走 gather + 整数混合。先混合半透明、最后写实心块：
    # 碰撞位置由实心（= 最大覆盖率）胜出，与去重语义一致。
    # 升序后半透明像素在前、实心在后；首个 True 的位置 = 半透明像素数（无实心时全部为半透明）
    n_partial = int(np.argmax(solid)) if solid.any() else int(ys.size)
    dst = canvas[ys[:n_partial], xs[:n_partial]].astype(np.uint32)
    canvas[ys[:n_partial], xs[:n_partial]] = _mix_u8(
        dst, cov[:n_partial].astype(np.uint32)[:, None], rgb
    ).astype(np.uint8)
    if n_partial < ys.size:
        canvas[ys[n_partial:], xs[n_partial:]] = rgb.astype(np.uint8)


class InkLayer:
    """逐页 RGBA 墨迹层：按 Porter-Duff over 累积「覆盖率 × 真实墨色」。

    引擎每往画布混合一批墨迹，就把同一批 over 合成到这里。由 over 的结合律，
    任意时刻都有 ``canvas == over(ink, background)``（整数取整 ±1）。
    PDF 模板叠加导出直接把 :meth:`to_image` 的结果当透明图层盖到原始页面上，
    不再由「渲染页 − 底图」差集反推 alpha：浅色墨写在深底上不会消失，半透明
    边缘也不会被二次混合提亮。

    内部以**预乘** RGB（uint16，``color*alpha``，最大 65025）保存，合成全程整数
    乘加、无除法；只在 :meth:`to_image` 时反预乘成普通 RGBA。
    """

    __slots__ = ("_pre", "alpha")

    def __init__(self, shape: tuple[int, int]) -> None:
        height, width = int(shape[0]), int(shape[1])
        if height <= 0 or width <= 0:
            raise ValueError(f"墨迹层尺寸必须为正：{shape!r}")
        self._pre = np.zeros((height, width, 3), dtype=np.uint16)
        self.alpha = np.zeros((height, width), dtype=np.uint8)

    @property
    def shape(self) -> tuple[int, int]:
        return self.alpha.shape

    def is_empty(self) -> bool:
        return not bool(self.alpha.any())

    def composite_at(
        self,
        ys: np.ndarray,
        xs: np.ndarray,
        coverage: np.ndarray,
        fill: Iterable[int] | tuple[int, int, int],
    ) -> None:
        """把一批墨迹 over 合成进来。

        同一批内若有重复位置（调用方已按覆盖率升序排列），花式赋值"最后写入者
        胜出"等价于取最大覆盖率的近似；正常路径下同一位置只会有一个贡献者。
        """
        ys = np.asarray(ys)
        xs = np.asarray(xs)
        cov = as_coverage(coverage)
        if ys.size == 0:
            return
        height, width = self.alpha.shape
        if int(ys.min()) < 0 or int(ys.max()) >= height or int(xs.min()) < 0 or int(xs.max()) >= width:
            raise IndexError("墨迹坐标越出墨迹层范围")
        rgb = _rgb_u32(fill)
        # 完全覆盖的像素：P_out = fill*255、a_out = 255，与已有内容无关，直接写
        solid = cov == 255
        if solid.any():
            self._pre[ys[solid], xs[solid]] = (rgb * 255).astype(np.uint16)
            self.alpha[ys[solid], xs[solid]] = 255
            if solid.all():
                return
            partial = ~solid
            ys, xs, cov = ys[partial], xs[partial], cov[partial]
        a_s = cov.astype(np.uint32)[:, None]
        a_d = self.alpha[ys, xs].astype(np.uint32)[:, None]
        p_d = self._pre[ys, xs].astype(np.uint32)
        inv = 255 - a_s
        # over（预乘）：P_out = fill*a_s + P_d*(255-a_s)/255；a_out = a_s + a_d*(255-a_s)/255
        p_out = rgb[None, :] * a_s + (p_d * inv + 127) // 255
        a_out = np.minimum(a_s + (a_d * inv + 127) // 255, 255)
        # 预乘不变量 P <= 255*A：P 与 A 各自取整并不对称（P 最多可高出 127），
        # 不夹紧的话 to_image 反预乘会算出 256 并被 uint8 回绕成 0
        # （浅色墨两次半覆盖叠加时边缘突然变黑）。
        self._pre[ys, xs] = np.minimum(p_out, a_out * 255).astype(np.uint16)
        self.alpha[ys, xs] = a_out[..., 0].astype(np.uint8)

    def composite_dense(
        self,
        alpha: np.ndarray,
        fill: Iterable[int] | tuple[int, int, int],
        ox: int = 0,
        oy: int = 0,
    ) -> None:
        """把局部稠密 alpha 层（同 :func:`blend_alpha` 的裁剪规则）合成进来。"""
        src = as_coverage(alpha)
        if src.ndim != 2:
            raise ValueError("alpha 必须是二维 uint8 数组")
        window = _blend_window(src.shape, self.alpha.shape, ox, oy)
        if window is None:
            return
        sy, sx, dy, dx, dy0, dx0 = window
        part = src[sy, sx]
        yy, xx = np.nonzero(part)
        if yy.size == 0:
            return
        self.composite_at(yy + dy0, xx + dx0, part[yy, xx], fill)

    def to_image(self) -> Image.Image:
        """反预乘为普通 RGBA 图（alpha=0 处 RGB 为 0）。

        只在有墨像素上做整数除法（整页 uint32 临时数组在 300 DPI 下有数百 MB，
        而墨迹通常只占页面面积的个位数百分比）。
        """
        rgba = np.zeros(self.alpha.shape + (4,), dtype=np.uint8)
        ys, xs = np.nonzero(self.alpha)
        if ys.size:
            a = self.alpha[ys, xs].astype(np.uint32)[:, None]
            pre = self._pre[ys, xs].astype(np.uint32)
            # 单贡献者时 pre == color*a，(pre + a//2)//a == color 精确还原
            rgba[ys, xs, :3] = np.minimum((pre + a // 2) // a, 255).astype(np.uint8)
        rgba[..., 3] = self.alpha
        return Image.fromarray(rgba, "RGBA")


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
    *,
    ink: InkLayer | None = None,
) -> None:
    """对局部 alpha 做后处理（若启用）再 alpha 混合进整页 canvas。

    ``ink`` 给定时，后处理后的 alpha 层同步 over 合成进 RGBA 墨迹层。
    """
    work = postprocess_alpha(alpha, effects, em_size, seed)
    blend_alpha(work, fill, canvas, ox=ox, oy=oy)
    if ink is not None:
        ink.composite_dense(work, fill, ox=ox, oy=oy)
