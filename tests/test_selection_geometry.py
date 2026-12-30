"""框选几何逻辑单测（纯 Python，无需 QApplication）。

命中判定与缩放算法原先埋在 ``PreviewLabel`` 的鼠标事件里，
只能靠构造 QMouseEvent 间接验证；抽出 ``gui.geometry`` 后
可以直接对边界条件断言。

前 7 个用例移植自 PR #4 的 ``widgets/geometry.py`` 版本（行为与 main 一致）；
其余按 main 的行为补充边界：零尺寸 / 负尺寸矩形、DPR ≠ 1 的坐标换算、
钳制到画布边界，以及与原先内嵌 QRect 实现的逐位一致性
（仅用 QtCore 值类型，不需要 QApplication，也不依赖字体或渲染）。
"""

from __future__ import annotations

import random

import pytest
from PySide6.QtCore import QPoint, QRect

from handwritesim.gui.geometry import (
    MIN_SELECTION_SIZE,
    ZONES,
    ZONE_TOLERANCE,
    Rect,
    SelectionGeometry,
    display_area,
    display_geometry,
    effective_dpr,
    map_to_source,
    rect_to_widget,
    source_to_widget_scale,
)

GEO = SelectionGeometry(tolerance=8, min_size=4)
RECT = (100, 100, 199, 199)  # 100×100，闭区间
AREA = (0, 0, 399, 399)


# ---------------------------------------------------------------------------
# 移植自 PR #4
# ---------------------------------------------------------------------------
def test_zone_corners_and_edges() -> None:
    assert GEO.zone((100, 100), RECT) == "tl"
    assert GEO.zone((199, 100), RECT) == "tr"
    assert GEO.zone((100, 199), RECT) == "bl"
    assert GEO.zone((199, 199), RECT) == "br"
    assert GEO.zone((100, 150), RECT) == "l"
    assert GEO.zone((199, 150), RECT) == "r"
    assert GEO.zone((150, 100), RECT) == "t"
    assert GEO.zone((150, 199), RECT) == "b"


def test_zone_inside_outside_and_tolerance() -> None:
    assert GEO.zone((150, 150), RECT) == "move"
    assert GEO.zone((0, 0), RECT) == "outside"
    # 容差内的外扩命中边缘（≤8px），超出则算外部
    assert GEO.zone((93, 150), RECT) == "l"
    assert GEO.zone((91, 150), RECT) == "outside"


def test_move_translates_and_clamps() -> None:
    area = (0, 0, 399, 399)
    moved = GEO.adjust("move", RECT, (150, 150), (170, 180), area)
    assert moved == (120, 130, 219, 229)

    # 左上越界：被钳制在 area 内
    clamped = GEO.adjust("move", (0, 0, 99, 99), (50, 50), (-100, -100), area)
    assert clamped == (0, 0, 99, 99)

    # 右下越界：右/下边贴住 area，尺寸不变
    clamped2 = GEO.adjust("move", RECT, (150, 150), (999, 999), area)
    assert clamped2 == (300, 300, 399, 399)


def test_resize_from_left_edge() -> None:
    area = (0, 0, 399, 399)
    # 拉左边框向内收 40px
    resized = GEO.adjust("l", RECT, (100, 150), (140, 150), area)
    assert resized == (140, 100, 199, 199)
    # 拉左边框向外扩（越过右边界后自动归一化）
    flipped = GEO.adjust("l", RECT, (100, 150), (260, 150), area)
    assert flipped == (199, 100, 260, 199)


def test_resize_below_min_size_returns_none() -> None:
    area = (0, 0, 399, 399)
    # 把宽度压到 3px（<4）应忽略，保持原几何
    assert GEO.adjust("r", RECT, (199, 150), (102, 150), area) is None


def test_adjust_clamps_position_into_area() -> None:
    area = (0, 0, 399, 399)
    # 目标点远在区域外时，先钳制到 area 边界再计算
    resized = GEO.adjust("r", RECT, (199, 150), (999, 150), area)
    assert resized == (100, 100, 399, 199)


@pytest.mark.parametrize("zone", ["tl", "tr", "bl", "br", "l", "r", "t", "b"])
def test_resize_never_inverts(zone: str) -> None:
    """任意方向缩放后 left<=right、top<=bottom。"""
    area = (0, 0, 399, 399)
    result = GEO.adjust(zone, RECT, (150, 150), (30, 30), area)
    if result is not None:
        assert result[0] <= result[2]
        assert result[1] <= result[3]


# ---------------------------------------------------------------------------
# 边界：默认常量、零尺寸 / 负尺寸矩形、钳制与阈值
# ---------------------------------------------------------------------------
def test_default_geometry_matches_main_constants() -> None:
    """PreviewLabel 使用的默认容差 / 最小尺寸就是 main 内嵌的 8 / 4。"""
    assert ZONE_TOLERANCE == 8
    assert MIN_SELECTION_SIZE == 4
    default = SelectionGeometry()
    assert default.zone((93, 150), RECT) == "l"        # 容差 8 内命中左边缘
    assert default.zone((91, 150), RECT) == "outside"
    assert default.adjust("r", RECT, (199, 150), (102, 150), AREA) is None  # 宽 3 < 4 被忽略


def test_zone_collapsed_rect_has_handles_but_never_move() -> None:
    """零尺寸矩形（QRect(x, y, 0, 0) ⇔ (x, y, x-1, y-1)）仍可抓角，但永不成 move。"""
    collapsed = (10, 10, 9, 9)
    assert GEO.zone((10, 10), collapsed) == "tl"
    assert GEO.zone((1, 10), collapsed) == "tr"
    assert GEO.zone((1, 1), collapsed) == "br"
    for x in range(-20, 40):
        for y in range(-20, 40):
            assert GEO.zone((x, y), collapsed) != "move"
    assert GEO.zone((30, 30), collapsed) == "outside"


def test_zone_negative_rect_follows_qrect_contains() -> None:
    """负尺寸矩形（right < left-1）的 move 判定复刻 QRect.contains 的 normalized 语义。

    QRect(100, 100, -49, -49) 的有效范围是 51..99：原实现直接调用 ``contains``，
    纯算法版对同样输入必须判 "move"，范围外且不在容差内判 "outside"。
    """
    inverted = (100, 100, 50, 50)
    for p in ((60, 60), (91, 91), (59, 59)):
        assert GEO.zone(p, inverted) == "move"
    for p in ((40, 40), (110, 110)):
        assert GEO.zone(p, inverted) == "outside"


def test_move_boundary_cases() -> None:
    """选区比画布大时钳制抬回 area 左上角；零位移时矩形逐位不变。"""
    big = (0, 0, 499, 499)  # 500×500，比 area（400×400）大
    assert GEO.adjust("move", big, (100, 100), (999, 999), AREA) == (0, 0, 499, 499)
    assert GEO.adjust("move", big, (100, 100), (-999, -999), AREA) == (0, 0, 499, 499)
    assert GEO.adjust("move", RECT, (150, 150), (150, 150), AREA) == RECT


def test_resize_exactly_min_size_is_accepted() -> None:
    """宽度恰为 4（>= 阈值）时接受，3 则忽略——阈值是闭的下界。"""
    assert GEO.adjust("r", RECT, (199, 150), (103, 150), AREA) == (100, 100, 103, 199)
    assert GEO.adjust("r", RECT, (199, 150), (102, 150), AREA) is None


# ---------------------------------------------------------------------------
# 坐标换算：DPR ≠ 1、留白、钳制
# ---------------------------------------------------------------------------
def test_display_geometry_letterbox_and_dpr() -> None:
    """DPR=2 时 400×300 设备像素位图在 200×200 控件内逻辑尺寸 200×150、上下各留白 25。"""
    assert display_geometry(400, 300, 2.0, 200, 200) == (200.0, 150.0, 0.0, 25.0)
    assert display_geometry(200, 150, 1.0, 200, 200) == (200.0, 150.0, 0.0, 25.0)
    # 非正 DPR 视为 1.0
    assert display_geometry(200, 150, 0, 200, 200) == display_geometry(200, 150, 1.0, 200, 200)


def test_map_to_source_independent_of_dpr() -> None:
    """同一控件坐标在 DPR=1 与 DPR=2 下必须映射到同一预览图像素。"""
    source = (400, 300)
    geo_dpr1 = display_geometry(200, 150, 1.0, 200, 200)
    geo_dpr2 = display_geometry(400, 300, 2.0, 200, 200)
    assert geo_dpr1 == geo_dpr2
    for pos in ((0, 25), (100, 100), (199, 174), (37, 61)):
        assert map_to_source(pos, source, geo_dpr1, (200, 200)) == map_to_source(
            pos, source, geo_dpr2, (200, 200)
        )
    assert map_to_source((100, 100), source, geo_dpr2, (200, 200)) == (200, 150)
    assert map_to_source((0, 25), source, geo_dpr2, (200, 200)) == (0, 0)


def test_map_to_source_clamps_to_canvas() -> None:
    """控件坐标落在留白 / 控件外时，结果钳制到 [0, w-1] × [0, h-1]。"""
    geo = display_geometry(200, 150, 1.0, 200, 200)
    assert map_to_source((-50, -50), (400, 300), geo, (200, 200)) == (0, 0)
    assert map_to_source((300, 300), (400, 300), geo, (200, 200)) == (399, 299)
    assert map_to_source((100, 10), (400, 300), geo, (200, 200)) == (200, 0)  # 上方留白
    assert map_to_source((100, 190), (400, 300), geo, (200, 200)) == (200, 299)  # 下方留白


def test_map_to_source_without_display_falls_back_to_widget() -> None:
    """尚未完成首次缩放（geo=None）时按整控件尺寸映射；零尺寸控件不会除零。"""
    assert map_to_source((50, 75), (400, 300), None, (100, 150)) == (200, 150)
    assert map_to_source((7, 9), (400, 300), None, (0, 0)) == (399, 299)


def test_display_area_rounds_and_keeps_at_least_one_pixel() -> None:
    """显示区整数矩形：偏移四舍五入、宽高至少 1px，与 QRect(x, y, max(1, w), max(1, h)) 一致。"""
    assert display_area((200.0, 150.0, 0.0, 25.0)) == (0, 25, 199, 174)
    assert display_area((0.4, 0.2, 10.6, 20.5)) == (11, 20, 11, 20)  # 宽高取整为 0 → 提升为 1
    # .5 取整沿用 Python round 的银行家舍入（main 原实现同样调用 round）
    assert display_area((200.5, 150.49, 0.5, 25.5)) == (0, 26, 199, 175)


def test_rect_to_widget_scales_and_never_zero_size() -> None:
    """预览图矩形按缩放比映射到控件坐标，结果宽高至少 1px。"""
    geo = (200.0, 150.0, 0.0, 0.0)  # k = 0.5，无留白
    assert rect_to_widget((100, 100, 199, 149), geo, 400) == (50, 50, 99, 74)
    assert rect_to_widget((0, 0, 399, 299), geo, 400) == (0, 0, 199, 149)
    # 1×1 源像素在 k=0.5 下四舍五入为 0 → 提升为 1px
    assert rect_to_widget((10, 10, 10, 10), geo, 400) == (5, 5, 5, 5)
    # 上下留白 25：源 (100,100,199,149) → 控件 (50, 75, 99, 99)
    assert rect_to_widget((100, 100, 199, 149), (200.0, 150.0, 0.0, 25.0), 400) == (50, 75, 99, 99)


def test_scale_and_dpr_guards() -> None:
    """源宽为 0 时缩放比按 1 计避免除零；非正 DPR 视为 1.0。"""
    assert source_to_widget_scale(200.0, 400) == 0.5
    assert source_to_widget_scale(200.0, 0) == 200.0
    assert effective_dpr(0) == 1.0
    assert effective_dpr(-2.5) == 1.0
    assert effective_dpr(2.0) == 2.0


# ---------------------------------------------------------------------------
# 与 main 原内嵌 QRect 实现的逐位一致性（仅用 QtCore 值类型，无需 QApplication）
# ---------------------------------------------------------------------------
def _legacy_hit_zone(pos: QPoint, r: QRect) -> str:
    """main 原先内嵌在 PreviewLabel._hit_zone 的 QRect 判定（逐字拷贝，作为对照基准）。"""
    m = 8
    near_l = abs(pos.x() - r.left()) <= m
    near_r = abs(pos.x() - r.right()) <= m
    near_t = abs(pos.y() - r.top()) <= m
    near_b = abs(pos.y() - r.bottom()) <= m
    in_v = r.top() <= pos.y() <= r.bottom()
    in_h = r.left() <= pos.x() <= r.right()
    if near_l and near_t:
        return "tl"
    if near_r and near_t:
        return "tr"
    if near_l and near_b:
        return "bl"
    if near_r and near_b:
        return "br"
    if near_l and in_v:
        return "l"
    if near_r and in_v:
        return "r"
    if near_t and in_h:
        return "t"
    if near_b and in_h:
        return "b"
    if r.contains(pos):
        return "move"
    return "outside"


def _legacy_apply_adjust(
    zone: str, press_rect: QRect, press_pos: QPoint, pos: QPoint, area: QRect
) -> QRect | None:
    """main 原先内嵌在 PreviewLabel._apply_adjust 的 QRect 算术（逐字拷贝）。

    返回 None 表示"过小增量被忽略、保持上一几何"。
    """
    p = QPoint(
        max(area.left(), min(pos.x(), area.right())),
        max(area.top(), min(pos.y(), area.bottom())),
    )
    if zone == "move":
        dx = p.x() - press_pos.x()
        dy = p.y() - press_pos.y()
        r = QRect(press_rect)
        r.translate(dx, dy)
        r.moveLeft(max(area.left(), min(r.left(), area.right() - r.width() + 1)))
        r.moveTop(max(area.top(), min(r.top(), area.bottom() - r.height() + 1)))
        return r
    l = press_rect.left()
    t = press_rect.top()
    rr = press_rect.right()
    b = press_rect.bottom()
    if "l" in zone:
        l = p.x()
    if "r" in zone:
        rr = p.x()
    if "t" in zone:
        t = p.y()
    if "b" in zone:
        b = p.y()
    new = QRect(QPoint(min(l, rr), min(t, b)), QPoint(max(l, rr), max(t, b)))
    if new.width() >= 4 and new.height() >= 4:
        return new
    return None


def _tup(rect: QRect) -> Rect:
    return (rect.left(), rect.top(), rect.right(), rect.bottom())


def _as_qrect(rect: Rect) -> QRect:
    return QRect(QPoint(rect[0], rect[1]), QPoint(rect[2], rect[3]))


def test_zone_matches_legacy_qrect_hit_zone() -> None:
    """zone() 与原 QRect 判定在正常 / 零尺寸 / 负尺寸矩形的网格上逐一相同。"""
    rects = [(100, 100, 199, 199), (0, 0, 0, 0), (10, 10, 9, 9), (100, 100, 50, 50), (300, 200, 299, 299)]
    for l, t, r, b in rects:
        qrect = QRect(QPoint(l, t), QPoint(r, b))
        rect = (l, t, r, b)
        for x in range(min(l, r) - 10, max(l, r) + 11):
            for y in range(min(t, b) - 10, max(t, b) + 11):
                assert GEO.zone((x, y), rect) == _legacy_hit_zone(QPoint(x, y), qrect), (rect, (x, y))


def test_adjust_matches_legacy_qrect_arithmetic() -> None:
    """adjust() 与原 QRect translate/moveLeft/moveTop/两角点构造的结果逐位相同。"""
    rng = random.Random(20261230)
    for _ in range(3000):
        press_rect = QRect(
            rng.randint(-50, 300), rng.randint(-50, 300), rng.randint(-5, 200), rng.randint(-5, 200)
        )
        area = QRect(rng.randint(-20, 50), rng.randint(-20, 50), rng.randint(1, 400), rng.randint(1, 400))
        press_pos = QPoint(rng.randint(-100, 500), rng.randint(-100, 500))
        pos = QPoint(rng.randint(-100, 500), rng.randint(-100, 500))
        zone = rng.choice(ZONES)
        expected = _legacy_apply_adjust(zone, press_rect, press_pos, pos, area)
        got = GEO.adjust(
            zone, _tup(press_rect), (press_pos.x(), press_pos.y()), (pos.x(), pos.y()), _tup(area)
        )
        if expected is None:
            assert got is None, (zone, press_rect, area)
        else:
            assert got is not None and _as_qrect(got) == expected, (zone, press_rect, area, got, expected)


def test_display_area_and_rect_to_widget_match_legacy_qrect_construction() -> None:
    """display_area / rect_to_widget 与原 QRect(x, y, w, h) 构造结果逐位相同。"""
    rng = random.Random(20261231)
    for _ in range(3000):
        dw, dh = rng.uniform(0, 800), rng.uniform(0, 600)
        ox, oy = rng.uniform(-10, 10), rng.uniform(-10, 10)
        geo = (dw, dh, ox, oy)
        assert _as_qrect(display_area(geo)) == QRect(
            round(ox), round(oy), max(1, round(dw)), max(1, round(dh))
        )
        sw = rng.randint(0, 2000)
        sr = QRect(
            rng.randint(-5, 900),
            rng.randint(-5, 900),
            rng.choice((0, 1, 2, rng.randint(3, 400))),
            rng.choice((0, 1, 2, rng.randint(3, 400))),
        )
        k = geo[0] / max(1, sw)
        expected = QRect(
            round(geo[2] + sr.x() * k),
            round(geo[3] + sr.y() * k),
            max(1, round(sr.width() * k)),
            max(1, round(sr.height() * k)),
        )
        assert _as_qrect(rect_to_widget(_tup(sr), geo, sw)) == expected, (geo, sw, sr)
