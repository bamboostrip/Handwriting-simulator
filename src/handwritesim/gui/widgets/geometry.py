"""框选区域的纯几何逻辑（不依赖 Qt，可单独单测）。

坐标一律用 ``(left, top, right, bottom)`` 四元组表示，**右/下为闭区间**
（与 ``QRect.left()/right()/top()/bottom()`` 语义一致），
这样与 Qt 的 QRect 互转不产生 off-by-one。

原实现散落在 ``PreviewLabel`` 的 ``_hit_zone`` / ``_apply_adjust`` 里，
混在鼠标事件与 QRubberBand 操作中间，无法脱离界面测试；
这里抽出来之后，边缘命中判定与缩放算法都可以直接断言。
"""

from __future__ import annotations

from dataclasses import dataclass

# (left, top, right, bottom)，闭区间
Rect = tuple[int, int, int, int]
Point = tuple[int, int]

# 命中部位：四角 / 四边 / 内部移动 / 外部
ZONES: tuple[str, ...] = ("tl", "tr", "bl", "br", "l", "r", "t", "b", "move")


@dataclass(frozen=True)
class SelectionGeometry:
    """矩形选区的命中判定与拖动/缩放计算。

    Args:
        tolerance: 边缘命中容差（逻辑像素）。
        min_size: 缩放后的最小宽高，小于该值视为误触、保持原几何。
    """

    tolerance: int = 8
    min_size: int = 4

    # ------------------------------------------------------------------
    # 命中判定
    # ------------------------------------------------------------------
    def zone(self, pos: Point, rect: Rect) -> str:
        """判断坐标命中矩形的哪个部位。"""
        x, y = pos
        left, top, right, bottom = rect
        m = self.tolerance
        near_l = abs(x - left) <= m
        near_r = abs(x - right) <= m
        near_t = abs(y - top) <= m
        near_b = abs(y - bottom) <= m
        in_v = top <= y <= bottom
        in_h = left <= x <= right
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
        if in_h and in_v:
            return "move"
        return "outside"

    # ------------------------------------------------------------------
    # 拖动 / 缩放
    # ------------------------------------------------------------------
    def adjust(
        self,
        zone: str,
        press_rect: Rect,
        press_pos: Point,
        pos: Point,
        area: Rect,
    ) -> Rect | None:
        """按拖动部位计算新的矩形。

        Args:
            zone: ``zone()`` 的返回值（``move`` 或 8 个方向之一）。
            press_rect: 按下瞬间的矩形。
            press_pos: 按下瞬间的坐标。
            pos: 当前坐标。
            area: 允许活动的区域（通常是显示位图所占矩形）。

        Returns:
            新矩形；缩放结果小于 ``min_size`` 时返回 ``None``（保持原几何）。
        """
        x = max(area[0], min(pos[0], area[2]))
        y = max(area[1], min(pos[1], area[3]))

        if zone == "move":
            dx = x - press_pos[0]
            dy = y - press_pos[1]
            width = press_rect[2] - press_rect[0] + 1
            height = press_rect[3] - press_rect[1] + 1
            left = press_rect[0] + dx
            top = press_rect[1] + dy
            left = max(area[0], min(left, area[2] - width + 1))
            top = max(area[1], min(top, area[3] - height + 1))
            return (left, top, left + width - 1, top + height - 1)

        left, top, right, bottom = press_rect
        if "l" in zone:
            left = x
        if "r" in zone:
            right = x
        if "t" in zone:
            top = y
        if "b" in zone:
            bottom = y
        new: Rect = (
            min(left, right),
            min(top, bottom),
            max(left, right),
            max(top, bottom),
        )
        if new[2] - new[0] + 1 < self.min_size:
            return None
        if new[3] - new[1] + 1 < self.min_size:
            return None
        return new


__all__ = ["Point", "Rect", "SelectionGeometry", "ZONES"]
