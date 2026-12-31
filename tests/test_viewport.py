"""预览视口几何（handwritesim.gui.viewport）单测。

覆盖：fit / manual 比例、缩放上下限与锚点不漂移、平移累计与钳制、focus 居中与
上限、窗口 resize 后的钳制、百分比、零尺寸与非法值。标注「Rust 参考」的期望值
来自直接用 Node 运行 ``handwrite-sim/src/viewport.ts`` 的实测输出，用于锁定两端
口径一致（全部为有限输入，Python 版与 Rust 版逐场景误差 < 1e-12）。
"""

from __future__ import annotations

import math
from dataclasses import FrozenInstanceError

import pytest

from handwritesim.gui.viewport import (
    FOCUS_MAX_SCALE,
    MAX_ABS_SCALE,
    Rect,
    ViewState,
    clamp_view,
    draw_rect,
    effective_scale,
    fit_scale,
    focus_rect_view,
    make_fit_view,
    pan_by,
    percent_of,
    zoom_at,
)


def manual(scale: float, cx: float = 0.5, cy: float = 0.5) -> ViewState:
    return ViewState(mode="manual", scale=scale, cx=cx, cy=cy)


def rect_tuple(rect: Rect) -> tuple[float, float, float, float]:
    return (rect.x, rect.y, rect.w, rect.h)


def assert_view(
    view: ViewState, mode: str, scale: float, cx: float, cy: float
) -> None:
    assert view.mode == mode
    assert view.scale == pytest.approx(scale)
    assert view.cx == pytest.approx(cx)
    assert view.cy == pytest.approx(cy)


# ----------------------------------------------------------------------
# 常量 / 构造 / dataclass 不可变
# ----------------------------------------------------------------------


def test_constants():
    assert MAX_ABS_SCALE == 4.0
    assert FOCUS_MAX_SCALE == 2.0


def test_make_fit_view_defaults():
    view = make_fit_view()
    assert view == ViewState()
    assert (view.mode, view.scale, view.cx, view.cy) == ("fit", 0.0, 0.5, 0.5)
    # 每次都返回独立实例，调用方可以放心替换引用
    assert make_fit_view() is not make_fit_view()


def test_view_state_and_rect_are_frozen():
    with pytest.raises(FrozenInstanceError):
        make_fit_view().scale = 1.0  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        Rect(0.0, 0.0, 1.0, 1.0).x = 5.0  # type: ignore[misc]


# ----------------------------------------------------------------------
# fit_scale：contain-fit
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("nat_w", "nat_h", "cw", "ch", "expected"),
    [
        (1000, 500, 800, 600, 0.8),  # 宽受限（Rust 参考 fit_basic）
        (500, 1000, 800, 600, 0.6),  # 高受限（Rust 参考 fit_tall）
        (1920, 1080, 800, 800, 800 / 1920),  # Rust 参考 fit_frac
        (1000, 1000, 800, 600, 0.6),
        (100, 100, 800, 600, 6.0),  # fit 可以超过 MAX_ABS_SCALE
    ],
)
def test_fit_scale_is_contain_fit(nat_w, nat_h, cw, ch, expected):
    assert fit_scale(nat_w, nat_h, cw, ch) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("nat_w", "nat_h", "cw", "ch"),
    [
        (0, 500, 800, 600),
        (1000, 0, 800, 600),
        (1000, 500, 0, 600),
        (1000, 500, 800, 0),
        (-1000, 500, 800, 600),
        (1000, 500, -800, 600),
        (math.nan, 500, 800, 600),
        (1000, math.nan, 800, 600),
        (1000, 500, math.nan, 600),
        (1000, 500, 800, math.nan),
        (math.inf, 500, 800, 600),
        (1000, 500, math.inf, 600),
        (math.inf, math.inf, math.inf, math.inf),
    ],
)
def test_fit_scale_invalid_dimensions_return_zero(nat_w, nat_h, cw, ch):
    assert fit_scale(nat_w, nat_h, cw, ch) == 0.0


# ----------------------------------------------------------------------
# effective_scale：fit 跟随窗口；manual 钳制到 [min(fit, 4), 4]
# ----------------------------------------------------------------------


def test_effective_scale_fit_mode_follows_fit_and_ignores_stored_scale():
    view = ViewState(mode="fit", scale=3.0, cx=0.1, cy=0.1)
    assert effective_scale(view, 0.8) == pytest.approx(0.8)
    # fit 模式不设 4 倍上限（窗口远大于图纸时按实际 fit 显示）
    assert effective_scale(make_fit_view(), 8.0) == pytest.approx(8.0)


def test_effective_scale_manual_clamps_between_min_fit_and_max():
    assert effective_scale(manual(0.1), 0.8) == pytest.approx(0.8)  # 下限 = fit
    assert effective_scale(manual(2.0), 0.8) == pytest.approx(2.0)
    assert effective_scale(manual(10.0), 0.8) == pytest.approx(MAX_ABS_SCALE)
    # fit 本身超过 4 时，manual 下限取 4（上下限重合，恒为 4）
    assert effective_scale(manual(1.0), 5.0) == pytest.approx(MAX_ABS_SCALE)
    assert effective_scale(manual(10.0), 6.0) == pytest.approx(MAX_ABS_SCALE)


def test_effective_scale_non_finite_is_defended():
    # fit 非法 → 视为 0：fit 视图比例为 0；manual 比例按下限 0 钳制
    for bad_fit in (math.nan, math.inf, -math.inf, 0.0, -1.0):
        assert effective_scale(make_fit_view(), bad_fit) == 0.0
        assert effective_scale(manual(2.0), bad_fit) == pytest.approx(2.0)
        assert effective_scale(manual(-1.0), bad_fit) == 0.0
    # manual 比例非有限：NaN / -inf 退化到下限，+inf 退化到上限
    assert effective_scale(manual(math.nan), 0.6) == pytest.approx(0.6)
    assert effective_scale(manual(-math.inf), 0.6) == pytest.approx(0.6)
    assert effective_scale(manual(math.inf), 0.6) == pytest.approx(4.0)


# ----------------------------------------------------------------------
# draw_rect：容器像素矩形，居中 / 钳制
# ----------------------------------------------------------------------


def test_draw_rect_fit_centers_with_letterboxing():
    fit = fit_scale(1000, 500, 800, 600)
    rect = draw_rect(make_fit_view(), fit, 1000, 500, 800, 600)
    assert rect_tuple(rect) == pytest.approx((0, 100, 800, 400))  # Rust 参考


def test_draw_rect_fit_tall_centers_horizontally():
    fit = fit_scale(500, 1000, 800, 600)
    rect = draw_rect(make_fit_view(), fit, 500, 1000, 800, 600)
    assert rect_tuple(rect) == pytest.approx((250, 0, 300, 600))  # Rust 参考


def test_draw_rect_fit_fractional_scale():
    fit = fit_scale(1920, 1080, 800, 800)
    rect = draw_rect(make_fit_view(), fit, 1920, 1080, 800, 800)
    assert fit == pytest.approx(800 / 1920)
    assert rect_tuple(rect) == pytest.approx((0, 175, 800, 450))  # Rust 参考


def test_draw_rect_fit_mode_is_not_capped_at_four():
    # fit = 6 > 4，但 fit 模式仍按 6 倍绘制；clamp_view 里才出现 4 的上限
    fit = fit_scale(100, 100, 800, 600)
    assert fit == pytest.approx(6.0)
    rect = draw_rect(make_fit_view(), fit, 100, 100, 800, 600)
    assert rect_tuple(rect) == pytest.approx((100, 0, 600, 600))  # Rust 参考
    clamped = clamp_view(make_fit_view(), fit, 100, 100, 800, 600)
    assert_view(clamped, "fit", 4.0, 0.5, 0.5)  # Rust 参考


def test_draw_rect_centers_artwork_smaller_than_viewport():
    # fit=6 > 4：manual 上限 4 倍时，400x400 的图纸仍小于 800x600 视口，固定居中
    view = manual(4.0, 0.9, 0.9)
    rect = draw_rect(view, 6.0, 100, 100, 800, 600)
    assert rect_tuple(rect) == pytest.approx((200, 100, 400, 400))  # Rust 参考


@pytest.mark.parametrize(
    ("cx", "cy", "expected"),
    [
        (0.0, 0.0, (0, 0, 2000, 2000)),
        (1.0, 1.0, (-1200, -1400, 2000, 2000)),
        (0.45, 0.45, (-500, -600, 2000, 2000)),
    ],
)
def test_draw_rect_clamps_artwork_edges_to_viewport(cx, cy, expected):
    # 2000x2000 图纸在 800x600 视口内：不能露出底色（左/上边 <= 0，右/下边 >= 视口）
    rect = draw_rect(manual(2.0, cx, cy), 0.6, 1000, 1000, 800, 600)
    assert rect_tuple(rect) == pytest.approx(expected)  # Rust 参考
    assert rect.x <= 0.0 and rect.y <= 0.0
    assert rect.x + rect.w >= 800.0 and rect.y + rect.h >= 600.0


def test_draw_rect_non_finite_center_falls_back_to_middle():
    rect = draw_rect(manual(2.0, math.nan, -math.inf), 0.6, 1000, 1000, 800, 600)
    assert rect_tuple(rect) == pytest.approx((-600, -700, 2000, 2000))


def test_draw_rect_zero_and_invalid_viewport_stays_finite():
    rect = draw_rect(make_fit_view(), 0.0, 1000, 500, 0, 0)
    assert rect_tuple(rect) == pytest.approx((0, 0, 0, 0))  # Rust 参考 zero_rect
    for bad in (math.nan, math.inf, -math.inf):
        rect = draw_rect(make_fit_view(), 0.0, 1000, 500, bad, bad)
        assert rect_tuple(rect) == pytest.approx((0, 0, 0, 0))
        assert all(math.isfinite(v) for v in rect_tuple(rect))


def test_draw_rect_non_finite_natural_dimensions_stay_finite():
    rect = draw_rect(make_fit_view(), 0.8, math.nan, 500, 800, 600)
    assert rect_tuple(rect) == pytest.approx((400, 100, 0, 400))
    assert all(math.isfinite(v) for v in rect_tuple(rect))


# ----------------------------------------------------------------------
# clamp_view：比例下限 fit、上限 4、中心不越界
# ----------------------------------------------------------------------


def test_clamp_view_clamps_scale_and_center():
    view = clamp_view(manual(2.0, 0.0, 1.0), 0.6, 1000, 1000, 800, 600)
    assert_view(view, "manual", 2.0, 0.2, 0.85)  # Rust 参考 clamp_manual


def test_clamp_view_raises_scale_to_fit_and_caps_at_max():
    low = clamp_view(manual(0.1, 0.5, 0.5), 0.6, 1000, 1000, 800, 600)
    assert_view(low, "manual", 0.6, 0.5, 0.5)  # Rust 参考 clamp_low
    high = clamp_view(manual(10.0, 0.5, 0.5), 0.6, 1000, 1000, 800, 600)
    assert_view(high, "manual", 4.0, 0.5, 0.5)  # Rust 参考 clamp_high


def test_clamp_view_centers_artwork_smaller_than_viewport():
    view = clamp_view(manual(4.0, 0.9, 0.1), 6.0, 100, 100, 800, 600)
    assert_view(view, "manual", 4.0, 0.5, 0.5)  # Rust 参考 clamp_center_small


def test_clamp_view_preserves_mode():
    view = clamp_view(ViewState("fit", 3.0, 0.0, 1.0), 0.6, 1000, 1000, 800, 600)
    assert_view(view, "fit", 0.6, 0.5, 0.5)  # Rust 参考 clamp_fit_mode


def test_clamp_view_manual_with_zero_fit_uses_zero_lower_bound():
    # 零尺寸视口（fit=0）：manual 比例不抬高，仅钳制到 [0, 4]，中心钳制到 [0, 1]
    view = clamp_view(manual(2.0, 2.0, -1.0), 0.0, 1000, 1000, 800, 600)
    assert_view(view, "manual", 2.0, 0.8, 0.15)  # Rust 参考 clamp_zero_fit_manual


def test_clamp_view_non_finite_center_and_scale():
    view = clamp_view(manual(2.0, math.nan, math.inf), 0.6, 1000, 1000, 800, 600)
    assert_view(view, "manual", 2.0, 0.5, 0.5)
    nan_scale = clamp_view(manual(math.nan, 0.5, 0.5), 0.6, 1000, 1000, 800, 600)
    assert_view(nan_scale, "manual", 0.6, 0.5, 0.5)
    inf_scale = clamp_view(manual(math.inf, 0.5, 0.5), 0.6, 1000, 1000, 800, 600)
    assert_view(inf_scale, "manual", 4.0, 0.5, 0.5)


# ----------------------------------------------------------------------
# zoom_at：锚点不漂移、目标 <= fit 回 fit、上限 4
# ----------------------------------------------------------------------


@pytest.mark.parametrize("px,py", [(300, 200), (500, 400), (400, 300), (250, 350), (0, 0)])
def test_zoom_at_keeps_anchor_pixel_fixed(px, py):
    base = manual(1.0, 0.5, 0.5)
    fit = 0.6
    before = draw_rect(base, fit, 1000, 1000, 800, 600)
    u = (px - before.x) / before.w  # 光标下的底图归一化像素
    v = (py - before.y) / before.h

    zoomed = zoom_at(base, fit, 1000, 1000, 800, 600, px, py, 2.0)
    after = draw_rect(zoomed, fit, 1000, 1000, 800, 600)
    assert (px - after.x) / after.w == pytest.approx(u, abs=1e-9)
    assert (py - after.y) / after.h == pytest.approx(v, abs=1e-9)


def test_zoom_at_anchor_reference_values():
    # Rust 参考 zoom_anchor：光标 (300, 200) 下是底图 (400, 400) 像素
    zoomed = zoom_at(manual(1.0, 0.5, 0.5), 0.6, 1000, 1000, 800, 600, 300, 200, 2.0)
    assert_view(zoomed, "manual", 2.0, 0.45, 0.45)
    assert rect_tuple(draw_rect(zoomed, 0.6, 1000, 1000, 800, 600)) == pytest.approx(
        (-500, -600, 2000, 2000)
    )
    # Rust 参考 zoom_corner：光标在容器左上角
    corner = zoom_at(manual(1.0, 0.5, 0.5), 0.6, 1000, 1000, 800, 600, 0, 0, 2.0)
    assert_view(corner, "manual", 2.0, 0.3, 0.35)


def test_zoom_at_anchor_when_zooming_out():
    # Rust 参考 zoom_out：2 倍缩到 1 倍，锚点 (300, 200) 下的像素不动
    base = manual(2.0, 0.5, 0.5)
    before = draw_rect(base, 0.6, 1000, 1000, 800, 600)
    u = (300 - before.x) / before.w
    v = (200 - before.y) / before.h
    zoomed = zoom_at(base, 0.6, 1000, 1000, 800, 600, 300, 200, 1.0)
    assert_view(zoomed, "manual", 1.0, 0.55, 0.55)
    after = draw_rect(zoomed, 0.6, 1000, 1000, 800, 600)
    assert (300 - after.x) / after.w == pytest.approx(u, abs=1e-9)
    assert (200 - after.y) / after.h == pytest.approx(v, abs=1e-9)


def test_zoom_at_from_fit_enters_manual_around_cursor():
    fit = fit_scale(1000, 500, 800, 600)
    assert fit == pytest.approx(0.8)
    # 容器中心 (400, 300) 是图纸中心：放大后仍居中（Rust 参考）
    zoomed = zoom_at(make_fit_view(), fit, 1000, 500, 800, 600, 400, 300, 1.6)
    assert_view(zoomed, "manual", 1.6, 0.5, 0.5)
    assert rect_tuple(draw_rect(zoomed, fit, 1000, 500, 800, 600)) == pytest.approx(
        (-400, -100, 1600, 800)
    )
    # 非中心锚点 (400, 250)：光标下像素保持不动
    before = draw_rect(make_fit_view(), fit, 1000, 500, 800, 600)
    u = (400 - before.x) / before.w
    v = (250 - before.y) / before.h
    zoomed2 = zoom_at(make_fit_view(), fit, 1000, 500, 800, 600, 400, 250, 1.6)
    assert_view(zoomed2, "manual", 1.6, 0.5, 0.4375)
    after2 = draw_rect(zoomed2, fit, 1000, 500, 800, 600)
    assert (400 - after2.x) / after2.w == pytest.approx(u, abs=1e-9)
    assert (250 - after2.y) / after2.h == pytest.approx(v, abs=1e-9)


@pytest.mark.parametrize("next_scale", [0.0, 0.5, 0.6, 0.6000005, -1.0])
def test_zoom_at_target_not_above_fit_returns_fit_view(next_scale):
    base = manual(2.0, 0.4, 0.4)
    result = zoom_at(base, 0.6, 1000, 1000, 800, 600, 100, 100, next_scale)
    assert result == make_fit_view()


def test_zoom_at_caps_target_at_four():
    zoomed = zoom_at(manual(1.0, 0.5, 0.5), 0.6, 1000, 1000, 800, 600, 400, 300, 10.0)
    assert_view(zoomed, "manual", 4.0, 0.5, 0.5)  # Rust 参考 zoom_clamp_max


def test_zoom_at_same_scale_returns_view_unchanged():
    base = manual(2.0, 0.5, 0.5)
    result = zoom_at(base, 0.6, 1000, 1000, 800, 600, 300, 200, 2.0)
    assert result == base


def test_zoom_at_clamps_cursor_in_margin_to_artwork_edge():
    # 光标在图纸上方留白（y=20）：锚点夹到图纸上边缘，放大后图纸顶边贴住视口顶边
    fit = fit_scale(1000, 500, 800, 600)
    zoomed = zoom_at(make_fit_view(), fit, 1000, 500, 800, 600, 400, 20, 2.0)
    assert_view(zoomed, "manual", 2.0, 0.5, 0.3)  # Rust 参考 zoom_margin
    rect = draw_rect(zoomed, fit, 1000, 500, 800, 600)
    assert rect_tuple(rect) == pytest.approx((-600, 0, 2000, 1000))
    assert (400 - rect.x) / rect.w == pytest.approx(0.5)  # 水平锚点仍精确


def test_zoom_at_invalid_inputs():
    base = manual(1.0, 0.5, 0.5)
    # 零尺寸视口：fit 视图没有可缩放比例，原样返回
    assert zoom_at(make_fit_view(), 0.0, 1000, 500, 0, 0, 100, 100, 2.0) == make_fit_view()
    # 零 / 非有限底图尺寸
    assert zoom_at(base, 0.6, 0, 0, 800, 600, 300, 200, 2.0) == base
    assert zoom_at(base, 0.6, math.nan, 1000, 800, 600, 300, 200, 2.0) == base
    assert zoom_at(base, 0.6, 1000, math.inf, 800, 600, 300, 200, 2.0) == base
    # 非有限目标比例 / 非有限视口：忽略本次缩放
    assert zoom_at(base, 0.6, 1000, 1000, 800, 600, 300, 200, math.nan) == base
    assert zoom_at(base, 0.6, 1000, 1000, math.nan, 600, 300, 200, 2.0) == base
    assert zoom_at(base, 0.6, 1000, 1000, 800, math.inf, 300, 200, 2.0) == base


def test_zoom_at_non_finite_cursor_uses_view_center():
    base = manual(1.0, 0.5, 0.5)
    center = zoom_at(base, 0.6, 1000, 1000, 800, 600, 400, 300, 2.0)
    assert_view(center, "manual", 2.0, 0.5, 0.5)
    assert zoom_at(base, 0.6, 1000, 1000, 800, 600, math.nan, 300, 2.0) == center
    assert zoom_at(base, 0.6, 1000, 1000, 800, 600, 400, math.inf, 2.0) == center
    assert zoom_at(base, 0.6, 1000, 1000, 800, 600, math.nan, -math.inf, 2.0) == center


def test_zoom_at_zero_size_viewport_with_manual_state_does_not_crash():
    view = zoom_at(manual(1.0, 0.5, 0.5), 0.6, 1000, 1000, 0, 0, 0, 0, 2.0)
    assert view.scale == pytest.approx(2.0)
    assert all(math.isfinite(v) for v in (view.scale, view.cx, view.cy))


# ----------------------------------------------------------------------
# pan_by：基于按下时 base 的累计位移 + 钳制
# ----------------------------------------------------------------------


def test_pan_by_moves_artwork_with_cumulative_delta():
    base = manual(1.0, 0.5, 0.5)
    view = pan_by(base, 100, 50, 0.6, 1000, 1000, 800, 600)
    assert_view(view, "manual", 1.0, 0.4, 0.45)  # Rust 参考 pan_basic
    # 图纸随拖动向右 / 向下各移动 100 / 50 像素
    assert rect_tuple(draw_rect(view, 0.6, 1000, 1000, 800, 600)) == pytest.approx(
        (0, -150, 1000, 1000)
    )


def test_pan_by_clamps_to_artwork_bounds():
    base = manual(1.0, 0.5, 0.5)
    view = pan_by(base, -10000, 10000, 0.6, 1000, 1000, 800, 600)
    assert_view(view, "manual", 1.0, 0.6, 0.3)  # Rust 参考 pan_clamp
    rect = draw_rect(view, 0.6, 1000, 1000, 800, 600)
    assert rect_tuple(rect) == pytest.approx((-200, 0, 1000, 1000))
    assert rect.x + rect.w == pytest.approx(800.0)
    assert rect.y == pytest.approx(0.0)


def test_pan_by_returns_fit_base_unchanged():
    base = make_fit_view()
    assert pan_by(base, 100, 50, 0.6, 1000, 1000, 800, 600) == base
    # 即使 fit 视图里存了非零 scale，也不应产生平移
    stored = ViewState("fit", 3.0, 0.1, 0.1)
    assert pan_by(stored, 100, 50, 0.6, 1000, 1000, 800, 600) == stored


def test_pan_by_scales_delta_by_effective_scale():
    view = pan_by(manual(3.0, 0.5, 0.5), 100, 50, 0.6, 1000, 1000, 800, 600)
    assert_view(view, "manual", 3.0, 0.5 - 100 / 3000, 0.5 - 50 / 3000)  # Rust 参考


def test_pan_by_uses_press_time_base_not_accumulated_state():
    # 契约：同一按下会话内每次 move 都传累计位移，并始终以按下时 base 为基准。
    base = manual(1.0, 0.5, 0.5)
    fit = 0.6
    # 拖动途中先撞到左边界（-10000 被钳到 cx=0.6），随后回拖 100 像素：
    # 正确的累计位移是 -9900（仍贴左边界），而不是在钳制后的状态上再加 100。
    correct = pan_by(base, -9900, 0, fit, 1000, 1000, 800, 600)
    assert_view(correct, "manual", 1.0, 0.6, 0.5)
    naive_first = pan_by(base, -10000, 0, fit, 1000, 1000, 800, 600)
    naive_second = pan_by(naive_first, 100, 0, fit, 1000, 1000, 800, 600)
    assert_view(naive_second, "manual", 1.0, 0.5, 0.5)
    assert naive_second != correct  # 漂移：所以必须从按下时 base 重算


@pytest.mark.parametrize(
    ("dx", "dy"),
    [
        (math.nan, 0.0),
        (0.0, math.nan),
        (math.inf, 0.0),
        (0.0, -math.inf),
    ],
)
def test_pan_by_non_finite_delta_returns_base(dx, dy):
    base = manual(1.0, 0.5, 0.5)
    assert pan_by(base, dx, dy, 0.6, 1000, 1000, 800, 600) == base


def test_pan_by_invalid_geometry_returns_base():
    base = manual(1.0, 0.5, 0.5)
    assert pan_by(base, 100, 50, 0.6, 0, 0, 800, 600) == base
    assert pan_by(base, 100, 50, 0.6, math.nan, 1000, 800, 600) == base
    assert pan_by(base, 100, 50, 0.6, 1000, math.inf, 800, 600) == base


def test_pan_by_recovers_non_finite_base_center():
    base = manual(1.0, math.nan, math.inf)
    view = pan_by(base, 0, 0, 0.6, 1000, 1000, 800, 600)
    assert_view(view, "manual", 1.0, 0.5, 0.5)
    # 视口尺寸非法时仍返回有限结果（不抛异常、不产生 NaN）
    odd = pan_by(manual(1.0, 0.5, 0.5), 100, 50, 0.6, 1000, 1000, math.nan, 600)
    assert all(math.isfinite(v) for v in (odd.scale, odd.cx, odd.cy))


# ----------------------------------------------------------------------
# focus_rect_view：区域居中、留白、上限 2 倍、太大回 fit
# ----------------------------------------------------------------------


def test_focus_rect_view_centers_region_in_viewport():
    region = Rect(100, 100, 200, 200)
    view = focus_rect_view(region, 1000, 1000, 800, 600)
    assert_view(view, "manual", 2.0, 0.2, 0.2)  # Rust 参考 focus_center
    rect = draw_rect(view, 0.6, 1000, 1000, 800, 600)
    assert rect_tuple(rect) == pytest.approx((0, -100, 2000, 2000))  # Rust 参考
    # 区域中心落在容器中心
    center_x = rect.x + (region.x + region.w / 2) * view.scale
    center_y = rect.y + (region.y + region.h / 2) * view.scale
    assert (center_x, center_y) == pytest.approx((400.0, 300.0))


def test_focus_rect_view_scale_is_capped_at_two():
    # 50x50 的小格子本可放到 10 倍以上，但上限 2 倍（FOCUS_MAX_SCALE）
    view = focus_rect_view(Rect(400, 400, 50, 50), 1000, 1000, 800, 600)
    assert_view(view, "manual", 2.0, 0.425, 0.425)  # Rust 参考 focus_tiny
    assert view.scale == pytest.approx(FOCUS_MAX_SCALE)


def test_focus_rect_view_respects_padding():
    region = Rect(1000, 1000, 4000, 3000)
    fit = fit_scale(10000, 10000, 800, 600)
    assert fit == pytest.approx(0.06)
    view = focus_rect_view(region, 10000, 10000, 800, 600, pad=32.0)
    # Rust 参考 focus_pad：高度方向受 pad 约束，比例 = (600 - 2*32) / 3000
    assert_view(view, "manual", 536 / 3000, 0.3, 0.25)
    rect = draw_rect(view, fit, 10000, 10000, 800, 600)
    # 区域四边在容器中的位置：上下各留 pad，左右居中
    left = rect.x + region.x * view.scale
    top = rect.y + region.y * view.scale
    right = rect.x + (region.x + region.w) * view.scale
    bottom = rect.y + (region.y + region.h) * view.scale
    assert top == pytest.approx(32.0)
    assert bottom == pytest.approx(600.0 - 32.0)
    assert (left + right) / 2 == pytest.approx(400.0)
    assert left == pytest.approx(800.0 - right)
    assert view.scale <= FOCUS_MAX_SCALE


def test_focus_rect_view_falls_back_to_fit_when_region_too_large():
    # 整页区域：target = 0.536 < fit = 0.6 → 放大无意义，退回适应窗口
    assert focus_rect_view(Rect(0, 0, 1000, 1000), 1000, 1000, 800, 600) == make_fit_view()
    # 比底图还大的区域同理
    assert focus_rect_view(Rect(-500, -500, 3000, 3000), 1000, 1000, 800, 600) == make_fit_view()


def test_focus_rect_view_clamps_to_artwork_at_edges():
    view = focus_rect_view(Rect(0, 0, 100, 100), 1000, 1000, 800, 600)
    assert_view(view, "manual", 2.0, 0.2, 0.15)  # Rust 参考 focus_edge
    rect = draw_rect(view, 0.6, 1000, 1000, 800, 600)
    # 区域在左上角：不能露出底色，图纸左上角贴住视口左上角
    assert rect_tuple(rect) == pytest.approx((0, 0, 2000, 2000))


def test_focus_rect_view_available_space_has_40px_floor():
    # pad=500 使 800x600 视口扣除留白后为负：可用空间取 40 下限
    view = focus_rect_view(Rect(0, 0, 100, 100), 10000, 10000, 800, 600, pad=500)
    assert_view(view, "manual", 0.4, 0.1, 0.075)  # Rust 参考 focus_pad40


def test_focus_rect_view_negative_pad_matches_rust():
    view = focus_rect_view(Rect(1000, 1000, 4000, 3000), 10000, 10000, 800, 600, pad=-10)
    assert_view(view, "manual", 0.205, 0.3, 0.25)  # Rust 参考 focus_pad_negative


def test_focus_rect_view_default_pad_is_32():
    region = Rect(1000, 1000, 4000, 3000)
    assert focus_rect_view(region, 10000, 10000, 800, 600) == focus_rect_view(
        region, 10000, 10000, 800, 600, pad=32.0
    )


@pytest.mark.parametrize(
    "region",
    [
        Rect(0, 0, 0, 100),
        Rect(0, 0, 100, 0),
        Rect(0, 0, -10, 100),
        Rect(0, 0, 100, -10),
        Rect(math.nan, 0, 100, 100),
        Rect(0, math.inf, 100, 100),
        Rect(0, 0, math.nan, 100),
        Rect(0, 0, 100, math.inf),
        Rect(0, 0, math.inf, 100),
    ],
)
def test_focus_rect_view_invalid_region_falls_back_to_fit(region):
    assert focus_rect_view(region, 1000, 1000, 800, 600) == make_fit_view()


@pytest.mark.parametrize(
    ("nat_w", "nat_h", "cw", "ch"),
    [
        (0, 1000, 800, 600),
        (1000, 0, 800, 600),
        (1000, 1000, 0, 600),
        (1000, 1000, 800, 0),
        (1000, 1000, 0, 0),
        (math.nan, 1000, 800, 600),
        (1000, 1000, math.inf, 600),
    ],
)
def test_focus_rect_view_invalid_geometry_falls_back_to_fit(nat_w, nat_h, cw, ch):
    assert focus_rect_view(Rect(10, 10, 20, 20), nat_w, nat_h, cw, ch) == make_fit_view()


@pytest.mark.parametrize("pad", [math.nan, math.inf, -math.inf])
def test_focus_rect_view_non_finite_pad_uses_default(pad):
    region = Rect(1000, 1000, 4000, 3000)
    assert focus_rect_view(region, 10000, 10000, 800, 600, pad) == focus_rect_view(
        region, 10000, 10000, 800, 600, 32.0
    )


def test_focus_rect_view_never_exceeds_cap_and_stays_above_fit():
    regions = [
        Rect(100, 100, 200, 200),
        Rect(400, 400, 50, 50),
        Rect(0, 0, 100, 100),
        Rect(900, 900, 100, 100),
        Rect(300, 300, 300, 300),
    ]
    fit = fit_scale(1000, 1000, 800, 600)
    for region in regions:
        view = focus_rect_view(region, 1000, 1000, 800, 600)
        if view.mode == "manual":
            assert fit + 1e-6 < view.scale <= FOCUS_MAX_SCALE + 1e-12
            assert view == clamp_view(view, fit, 1000, 1000, 800, 600)
        else:
            assert view == make_fit_view()


# ----------------------------------------------------------------------
# 窗口 resize：fit 跟随；manual 保留比例、只做下限与边界钳制
# ----------------------------------------------------------------------


def test_fit_view_follows_window_resize():
    view = make_fit_view()
    f_small = fit_scale(1000, 500, 800, 600)
    r_small = draw_rect(view, f_small, 1000, 500, 800, 600)
    assert rect_tuple(r_small) == pytest.approx((0, 100, 800, 400))
    # 缩小窗口：重新按 fit 绘制，仍完整可见并居中
    f_tiny = fit_scale(1000, 500, 400, 300)
    r_tiny = draw_rect(view, f_tiny, 1000, 500, 400, 300)
    assert rect_tuple(r_tiny) == pytest.approx((0, 50, 400, 200))  # Rust 参考
    # 放大窗口：fit 随之变大
    f_big = fit_scale(1000, 500, 1600, 1200)
    assert f_big == pytest.approx(1.6)
    r_big = draw_rect(view, f_big, 1000, 500, 1600, 1200)
    assert rect_tuple(r_big) == pytest.approx((0, 200, 1600, 800))


def test_manual_view_keeps_absolute_scale_when_window_grows():
    view = manual(2.0, 0.2, 0.2)
    # 窗口放大到 1600x1200（fit=1.2）：manual 不缩回，仍按 2.0 绘制
    assert effective_scale(view, 1.2) == pytest.approx(2.0)
    clamped = clamp_view(view, 1.2, 1000, 1000, 1600, 1200)
    assert_view(clamped, "manual", 2.0, 0.4, 0.3)  # Rust 参考 resize_manual_bigger
    rect = draw_rect(view, 1.2, 1000, 1000, 1600, 1200)
    assert rect_tuple(rect) == pytest.approx((0, 0, 2000, 2000))  # Rust 参考


def test_manual_view_clamps_center_when_window_shrinks():
    # 窗口缩到 400x300（fit=0.3）：比例仍是 2.0，但中心被限制在可见边界内
    view = clamp_view(manual(2.0, 0.2, 0.2), 0.3, 1000, 1000, 400, 300)
    assert_view(view, "manual", 2.0, 0.2, 0.2)
    rect = draw_rect(view, 0.3, 1000, 1000, 400, 300)
    assert rect_tuple(rect) == pytest.approx((-200, -250, 2000, 2000))
    # 极端中心值在缩小后仍不会把图纸拖出视野
    edge = clamp_view(manual(2.0, 0.0, 0.0), 0.3, 1000, 1000, 400, 300)
    assert_view(edge, "manual", 2.0, 0.1, 0.075)


def test_manual_view_scale_rises_to_fit_when_window_exceeds_manual_scale():
    # 窗口放大到 3200x2400（fit=2.4 > manual 2.0）：下限抬到 fit，居中显示
    view = manual(2.0, 0.2, 0.2)
    clamped = clamp_view(view, 2.4, 1000, 1000, 3200, 2400)
    assert_view(clamped, "manual", 2.4, 0.5, 0.5)  # Rust 参考 resize_manual_fit_exceeds
    rect = draw_rect(view, 2.4, 1000, 1000, 3200, 2400)
    assert rect_tuple(rect) == pytest.approx((400, 0, 2400, 2400))  # Rust 参考


def test_manual_scale_stays_capped_at_four_when_fit_exceeds_four():
    # fit=12：manual 比例上限仍是 4，400x400 的图纸小于 1600x1200 视口 → 居中
    fit = fit_scale(100, 100, 1600, 1200)
    assert fit == pytest.approx(12.0)
    view = manual(10.0, 0.9, 0.1)
    assert effective_scale(view, fit) == pytest.approx(4.0)
    clamped = clamp_view(view, fit, 100, 100, 1600, 1200)
    assert_view(clamped, "manual", 4.0, 0.5, 0.5)
    rect = draw_rect(view, fit, 100, 100, 1600, 1200)
    assert rect_tuple(rect) == pytest.approx((600, 400, 400, 400))


# ----------------------------------------------------------------------
# percent_of：绝对比例百分比，取整对齐 JS Math.round（.5 向上）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("view", "fit", "expected"),
    [
        (make_fit_view(), 0.8, 80),
        (manual(1.0), 0.8, 100),
        (manual(2.0), 0.8, 200),
        (manual(10.0), 0.8, 400),  # 10 倍被钳到 4 倍 → 400%
        (manual(0.1), 0.8, 80),  # 低于 fit 时按 fit 显示 → 80%
        (make_fit_view(), 0.125, 13),  # 12.5%：JS Math.round 进位为 13
        (make_fit_view(), 1 / 3, 33),
        (make_fit_view(), 0.0, 0),
        (make_fit_view(), 8.0, 800),  # fit 模式不设 4 倍上限
    ],
)
def test_percent_of(view, fit, expected):
    assert percent_of(view, fit) == expected


def test_percent_of_matches_js_round_half_up_not_python_bankers_round():
    # Python 内置 round(12.5) == 12，而 JS Math.round(12.5) == 13；这里跟随 JS/Rust
    assert percent_of(make_fit_view(), 0.125) == 13
    assert percent_of(make_fit_view(), 0.145) == 14
    assert isinstance(percent_of(make_fit_view(), 0.8), int)


def test_percent_of_non_finite_scale_is_defended():
    assert percent_of(make_fit_view(), math.nan) == 0
    assert percent_of(manual(2.0), math.nan) == 200


def test_percent_of_huge_fit_does_not_overflow():
    # 极端但有限的 fit（比例 * 100 溢出为 inf）不能抛 OverflowError
    result = percent_of(make_fit_view(), 1e308)
    assert isinstance(result, int)
