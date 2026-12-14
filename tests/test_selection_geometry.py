"""框选几何逻辑单测（纯 Python，无需 QApplication）。

原先命中判定与缩放算法埋在 ``PreviewLabel`` 的鼠标事件里，
只能靠构造 QMouseEvent 间接验证；抽出 ``SelectionGeometry`` 后
可以直接对边界条件断言。
"""

from __future__ import annotations

import pytest

from handwritesim.gui.widgets.geometry import SelectionGeometry

GEO = SelectionGeometry(tolerance=8, min_size=4)
RECT = (100, 100, 199, 199)  # 100×100，闭区间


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
