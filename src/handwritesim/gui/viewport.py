"""预览视口几何：contain-fit、缩放、平移、聚焦区域的纯函数（不依赖 Qt）。

与 Rust 版 ``handwrite-sim/src/viewport.ts`` 语义一致。坐标约定：

- 底图坐标（``Rect``）与归一化中心（``cx / cy``）以**背景原始像素**为准，
  与区域存储一致；
- ``draw_rect`` 返回**容器 CSS 像素**；缩放只改变显示尺寸，绝不改写区域坐标。

视口模型：

- ``fit`` 模式：始终等于「适应窗口」比例，窗口尺寸变化自动跟随；
- ``manual`` 模式：保留用户选择的绝对比例（CSS 像素 / 底图像素），
  窗口变大时不会自动缩回，只做下限与边界钳制。

所有函数都是纯函数：不修改入参（``ViewState`` / ``Rect`` 为 frozen dataclass），
也不抛异常。对 NaN / ±inf 做了防御性退化（Rust 版对部分非有限输入会传播 NaN，
这里统一收敛到有限、可预测的值，有限输入下的数值结果与 Rust 版一致）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final, Literal, TypeAlias

MAX_ABS_SCALE: Final[float] = 4.0
"""手动缩放上限：400%（超过后只是插值放大，不再有新细节）。"""

FOCUS_MAX_SCALE: Final[float] = 2.0
"""「聚焦区域」上限：200%，避免小格子被放到过度模糊。"""

ViewMode: TypeAlias = Literal["fit", "manual"]
"""视口模式：``fit`` 适应窗口 / ``manual`` 手动比例。"""

_DEFAULT_FOCUS_PAD: Final[float] = 32.0
"""「聚焦区域」默认留白（CSS 像素）。"""

_MIN_FOCUS_AVAIL: Final[float] = 40.0
"""「聚焦区域」扣除留白后可用空间的下限，防止极小窗口把比例压成 0。"""

_FIT_EPS: Final[float] = 1e-6
"""目标比例不高于 ``fit + _FIT_EPS`` 时退回 fit 模式的容差。"""

_SCALE_EPS: Final[float] = 1e-9
"""目标比例与当前比例相差小于该值时视为未缩放。"""


@dataclass(frozen=True, slots=True)
class ViewState:
    """预览视口状态。

    Attributes:
        mode: ``"fit"`` 跟随窗口；``"manual"`` 使用绝对比例。
        scale: manual 模式下每个底图像素对应的 CSS 像素数（fit 模式忽略）。
        cx: 画面中心在底图中的归一化横坐标（0..1），仅 manual 模式有意义。
        cy: 画面中心在底图中的归一化纵坐标（0..1），仅 manual 模式有意义。
    """

    mode: ViewMode = "fit"
    scale: float = 0.0
    cx: float = 0.5
    cy: float = 0.5


@dataclass(frozen=True, slots=True)
class Rect:
    """底图 / 容器坐标系下的矩形（左上角 + 宽高，单位均为像素）。"""

    x: float
    y: float
    w: float
    h: float


# ---------------------------------------------------------------- 内部工具


def _clamp_number(value: float, lo: float, hi: float) -> float:
    """把有限数钳制到 ``[lo, hi]``；NaN 退化到 ``lo``。"""
    if math.isnan(value):
        return lo
    return max(lo, min(value, hi))


def _fit_or_zero(fit: float) -> float:
    """把非法（非有限 / 非正）的 fit 比例收敛为 0，其余原样返回。"""
    if not math.isfinite(fit) or fit <= 0:
        return 0.0
    return fit


def _is_pos_finite(value: float) -> bool:
    """是否为有限正数（NaN / ±inf / 0 / 负数都返回 False）。"""
    return math.isfinite(value) and value > 0


def _clamp_axis(center: float, drawn: float, view_len: float) -> float:
    """单轴中心钳制。

    图纸比视口大时不允许露出底色（``drawn > view_len`` 等价于
    ``center ∈ [view_len / (2 * drawn), 1 - view_len / (2 * drawn)]``）；
    比视口小时固定居中。非有限的中心回退到 0.5。
    """
    if not math.isfinite(center):
        center = 0.5
    if not (math.isfinite(drawn) and math.isfinite(view_len)):
        return 0.5
    if drawn <= view_len:
        return 0.5
    if drawn <= 0:
        # 退化：视口长度为负而图纸长度为 0，边界退化为无穷，中心保持不变。
        return center
    half = view_len / (2.0 * drawn)
    lo = half
    hi = 1.0 - half
    if lo > hi:
        return 0.5
    return max(lo, min(center, hi))


# ---------------------------------------------------------------- 公共 API


def make_fit_view() -> ViewState:
    """新建「适应窗口」视口。"""
    return ViewState(mode="fit", scale=0.0, cx=0.5, cy=0.5)


def fit_scale(
    nat_w: float, nat_h: float, cw: float, ch: float
) -> float:
    """contain-fit 比例：整页完整可见时的显示比例。

    任一边长非正、非有限或视口尺寸非法时返回 0。
    """
    if not (
        _is_pos_finite(nat_w)
        and _is_pos_finite(nat_h)
        and _is_pos_finite(cw)
        and _is_pos_finite(ch)
    ):
        return 0.0
    return min(cw / nat_w, ch / nat_h)


def effective_scale(view: ViewState, fit: float) -> float:
    """当前实际显示比例（CSS 像素 / 底图像素）。

    fit 模式直接跟随 ``fit``（不设上限）；manual 模式钳制到
    ``[min(fit, MAX_ABS_SCALE), MAX_ABS_SCALE]``。
    """
    f = _fit_or_zero(fit)
    if view.mode == "fit":
        return f
    low = min(f, MAX_ABS_SCALE)
    return _clamp_number(view.scale, low, MAX_ABS_SCALE)


def draw_rect(
    view: ViewState,
    fit: float,
    nat_w: float,
    nat_h: float,
    cw: float,
    ch: float,
) -> Rect:
    """按视口状态算出图纸在容器中的矩形（已居中 / 钳制，不会把图纸拖出视野）。"""
    scale = effective_scale(view, fit)
    # 防御：非法尺寸按 0 处理，保证返回值有限。
    cw = cw if math.isfinite(cw) else 0.0
    ch = ch if math.isfinite(ch) else 0.0
    nat_w = nat_w if _is_pos_finite(nat_w) else 0.0
    nat_h = nat_h if _is_pos_finite(nat_h) else 0.0
    dw = nat_w * scale
    dh = nat_h * scale
    cx = _clamp_axis(view.cx, dw, cw)
    cy = _clamp_axis(view.cy, dh, ch)
    return Rect(
        x=cw / 2.0 - cx * dw,
        y=ch / 2.0 - cy * dh,
        w=dw,
        h=dh,
    )


def clamp_view(
    view: ViewState,
    fit: float,
    nat_w: float,
    nat_h: float,
    cw: float,
    ch: float,
) -> ViewState:
    """钳制视口：比例不小于当前适应比例（且不超过 4），中心不越界。"""
    f = _fit_or_zero(fit)
    low = min(f, MAX_ABS_SCALE)
    scale = _clamp_number(effective_scale(view, f), low, MAX_ABS_SCALE)
    nat_w_s = nat_w if _is_pos_finite(nat_w) else 0.0
    nat_h_s = nat_h if _is_pos_finite(nat_h) else 0.0
    cw_s = cw if math.isfinite(cw) else 0.0
    ch_s = ch if math.isfinite(ch) else 0.0
    cx = _clamp_axis(view.cx, nat_w_s * scale, cw_s)
    cy = _clamp_axis(view.cy, nat_h_s * scale, ch_s)
    return ViewState(mode=view.mode, scale=scale, cx=cx, cy=cy)


def zoom_at(
    view: ViewState,
    fit: float,
    nat_w: float,
    nat_h: float,
    cw: float,
    ch: float,
    px: float,
    py: float,
    next_scale: float,
) -> ViewState:
    """以容器内一点 ``(px, py)`` 为锚点缩放：缩放前后该点对应的底图像素保持不动。

    目标比例不高于适应窗口（``<= fit + 1e-6``）时直接回到 fit 模式；
    目标比例钳制到 ``[min(fit, 4), 4]``。非有限的 ``next_scale``（NaN）或
    非有限的光标坐标分别视为「忽略本次缩放」与「以视口中心为锚点」。
    """
    f = _fit_or_zero(fit)
    current = effective_scale(view, f)
    if not (current > 0) or not (_is_pos_finite(nat_w) and _is_pos_finite(nat_h)):
        return view
    if not (math.isfinite(cw) and math.isfinite(ch)):
        return view
    if math.isnan(next_scale):
        return view
    low = min(f, MAX_ABS_SCALE)
    next_s = _clamp_number(next_scale, low, MAX_ABS_SCALE)
    if next_s <= f + _FIT_EPS:
        return make_fit_view()
    if abs(next_s - current) < _SCALE_EPS:
        return view

    rect = draw_rect(view, f, nat_w, nat_h, cw, ch)
    if not (math.isfinite(rect.w) and math.isfinite(rect.h) and rect.w > 0 and rect.h > 0):
        return view
    # 光标可能在留白区：夹到图纸边缘，避免缩放瞬间跳帧
    if not math.isfinite(px):
        px = cw / 2.0
    if not math.isfinite(py):
        py = ch / 2.0
    u = _clamp_number((px - rect.x) / rect.w, 0.0, 1.0)
    v = _clamp_number((py - rect.y) / rect.h, 0.0, 1.0)

    dw = nat_w * next_s
    dh = nat_h * next_s
    if not (math.isfinite(dw) and math.isfinite(dh)):
        return view
    x = px - u * dw
    y = py - v * dh
    cx = (cw / 2.0 - x) / dw
    cy = (ch / 2.0 - y) / dh
    moved = ViewState(mode="manual", scale=next_s, cx=cx, cy=cy)
    return clamp_view(moved, f, nat_w, nat_h, cw, ch)


def pan_by(
    base: ViewState,
    dx: float,
    dy: float,
    fit: float,
    nat_w: float,
    nat_h: float,
    cw: float,
    ch: float,
) -> ViewState:
    """平移：``dx / dy`` 是鼠标自按下以来的**累计**位移（CSS 像素），
    基于按下时的视口 ``base`` 计算，避免多次 move 累积漂移。

    适应窗口状态下无平移余量，原样返回；非有限的位移视为无效，原样返回。
    """
    if base.mode == "fit":
        return base
    f = _fit_or_zero(fit)
    scale = effective_scale(base, f)
    if not (scale > 0) or not (_is_pos_finite(nat_w) and _is_pos_finite(nat_h)):
        return base
    if not (math.isfinite(dx) and math.isfinite(dy)):
        return base
    cx = base.cx - dx / (nat_w * scale)
    cy = base.cy - dy / (nat_h * scale)
    moved = ViewState(mode="manual", scale=scale, cx=cx, cy=cy)
    return clamp_view(moved, f, nat_w, nat_h, cw, ch)


def focus_rect_view(
    rect: Rect,
    nat_w: float,
    nat_h: float,
    cw: float,
    ch: float,
    pad: float = 32.0,
) -> ViewState:
    """把某个区域（底图像素）放到视口中央。

    四周留 ``pad`` 边距，比例不超过 ``FOCUS_MAX_SCALE``（2 倍），且不小于适应
    比例；区域太大（或窗口太小 / 尺寸非法）无法放大时退回适应窗口。
    """
    fit = fit_scale(nat_w, nat_h, cw, ch)
    if not (fit > 0) or not (nat_w > 0) or not (nat_h > 0):
        return make_fit_view()
    if not (
        math.isfinite(rect.x)
        and math.isfinite(rect.y)
        and math.isfinite(rect.w)
        and math.isfinite(rect.h)
    ):
        return make_fit_view()
    if not (rect.w > 0) or not (rect.h > 0):
        return make_fit_view()
    if not math.isfinite(pad):
        pad = _DEFAULT_FOCUS_PAD

    avail_w = max(_MIN_FOCUS_AVAIL, cw - pad * 2.0)
    avail_h = max(_MIN_FOCUS_AVAIL, ch - pad * 2.0)
    target = min(avail_w / rect.w, avail_h / rect.h, FOCUS_MAX_SCALE)
    scale = _clamp_number(target, min(fit, MAX_ABS_SCALE), MAX_ABS_SCALE)
    if scale <= fit + _FIT_EPS:
        return make_fit_view()

    cx = (rect.x + rect.w / 2.0) / nat_w
    cy = (rect.y + rect.h / 2.0) / nat_h
    focused = ViewState(mode="manual", scale=scale, cx=cx, cy=cy)
    return clamp_view(focused, fit, nat_w, nat_h, cw, ch)


def percent_of(view: ViewState, fit: float) -> int:
    """显示百分比（按绝对比例：100% = 1 底图像素 : 1 CSS 像素）。

    取整方式对齐 JS ``Math.round``（四舍五入、.5 向上），而非 Python 的
    银行家舍入，保证与 Rust 版显示一致。
    """
    scaled = effective_scale(view, fit) * 100.0
    if not math.isfinite(scaled):
        return 0
    return int(math.floor(scaled + 0.5))


__all__ = [
    "FOCUS_MAX_SCALE",
    "MAX_ABS_SCALE",
    "Rect",
    "ViewMode",
    "ViewState",
    "clamp_view",
    "draw_rect",
    "effective_scale",
    "fit_scale",
    "focus_rect_view",
    "make_fit_view",
    "pan_by",
    "percent_of",
    "zoom_at",
]
