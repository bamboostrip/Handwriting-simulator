"""预览框选的纯几何算法（本模块不导入 Qt，可脱离界面与渲染单测）。

所有坐标与矩形都用原生 Python 类型：

- ``Point = (x, y)``、``Size = (w, h)``
- ``Rect = (left, top, right, bottom)``，**右 / 下为闭区间**，四个分量直接对应
  ``QRect`` 的 ``left() / top() / right() / bottom()``（内部 x1 / y1 / x2 / y2），
  宽高因此是 ``right - left + 1``，与 ``QRect.width() / height()`` 一致、互转无 off-by-one。
- ``DisplayGeometry = (dw, dh, ox, oy)``：显示位图在控件内的逻辑几何
  （宽、高、x 偏移、y 偏移），与 ``ui.PreviewLabel._display_geometry()`` 同构。

取舍说明：主窗口 ``ui.PreviewLabel`` 的原实现全部是 ``QRect`` 的整数运算
（translate / moveLeft / width 等），而 ``QRect`` 与 ``Rect`` 四元组互转无损
（``QRect(QPoint(l, t), QPoint(r, b))`` 直接写入 x1 / y1 / x2 / y2），
因此这里**不需要**引入 PySide6 的 ``QRectF / QPointF``：Qt 对象的读取与构造
留在 ``ui.py`` 的薄封装中，本模块只做数值计算。``zone()`` 对 "move" 的判定
刻意复刻了 ``QRect.contains()`` 对负尺寸矩形的特例，保证任意输入下与原实现逐位一致。

注：经 ``handwritesim.gui`` 包路径导入时，``gui/__init__`` 会顺带加载 ``MainWindow``
（PySide6），这是包的既有行为，与本模块无关。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal, TypeAlias

Point: TypeAlias = tuple[int, int]
"""控件 / 预览图像素坐标 (x, y)。"""

Size: TypeAlias = tuple[int, int]
"""宽高 (w, h)。"""

Rect: TypeAlias = tuple[int, int, int, int]
"""(left, top, right, bottom)，闭区间，对应 QRect 的 x1 / y1 / x2 / y2。"""

DisplayGeometry: TypeAlias = tuple[float, float, float, float]
"""显示位图在控件内的逻辑几何 (宽, 高, x 偏移, y 偏移)。"""

Zone: TypeAlias = Literal[
    "tl", "tr", "bl", "br", "l", "r", "t", "b", "move", "outside"
]
"""命中部位：四角 / 四边 / 内部移动 / 外部。"""

ZONE_TOLERANCE: Final[int] = 8
"""边缘命中容差（逻辑像素），与原 ``_hit_zone`` 内嵌常量一致。"""

MIN_SELECTION_SIZE: Final[int] = 4
"""调整后允许的最小宽高（含端点），小于该值视为误触、保持原几何。"""

ZONES: Final[tuple[str, ...]] = ("tl", "tr", "bl", "br", "l", "r", "t", "b", "move")
"""可调整的命中部位（不含 outside）。"""


def _rect_contains(rect: Rect, x: int, y: int) -> bool:
    """与 ``QRect.contains(QPoint)`` 等价的闭区间判定。

    宽高 ≥ 0 的矩形即 ``left <= x <= right and top <= y <= bottom``；
    Qt 对宽或高为负的矩形按 ``normalized()`` 后的范围 ``[right + 1, left - 1]``
    判定，这里用 min / max 统一表达，使任意输入都与 Qt 结果相同
    （预览框的橡皮带几何实际不会出现负尺寸）。
    """
    left, top, right, bottom = rect
    return (
        min(left, right + 1) <= x <= max(left - 1, right)
        and min(top, bottom + 1) <= y <= max(top - 1, bottom)
    )


@dataclass(frozen=True)
class SelectionGeometry:
    """矩形选区的命中判定与拖动 / 缩放计算。

    Args:
        tolerance: 边缘命中容差（逻辑像素）。
        min_size: 调整后的最小宽高（含端点），小于该值视为误触、保持原几何。
    """

    tolerance: int = ZONE_TOLERANCE
    min_size: int = MIN_SELECTION_SIZE

    # ------------------------------------------------------------------
    # 命中判定
    # ------------------------------------------------------------------
    def zone(self, pos: Point, rect: Rect) -> Zone:
        """判断坐标命中矩形的哪个部位（角 / 边 / 内部移动 / 外部）。

        判定顺序与原实现一致：四角 → 四边 → 内部 → 外部；"靠近某边"指
        ``abs(坐标 - 边) <= tolerance``（闭区间，含等号），同时候选时
        角优先于边、左 / 上优先于右 / 下。
        """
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
        if _rect_contains(rect, x, y):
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
            新矩形；缩放结果的宽或高小于 ``min_size`` 时返回 ``None``
            （调用方保持上一几何）。
        """
        # 先把当前坐标钳制到 area 内（闭区间）
        x = max(area[0], min(pos[0], area[2]))
        y = max(area[1], min(pos[1], area[3]))

        if zone == "move":
            dx = x - press_pos[0]
            dy = y - press_pos[1]
            width = press_rect[2] - press_rect[0] + 1
            height = press_rect[3] - press_rect[1] + 1
            left = press_rect[0] + dx
            top = press_rect[1] + dy
            # 整体平移后再钳制：右 / 下边贴住 area 时左 / 上坐标上限为
            # area - 宽高 + 1；选区比 area 还大时该上限为负，会被 max 抬回
            # area 左上角（与原实现一致）。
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
        # 拖过对边时自动归一化（左上取小、右下取大）
        new: Rect = (
            min(left, right),
            min(top, bottom),
            max(left, right),
            max(top, bottom),
        )
        # 过小的增量直接忽略：阈值是闭的下界（>= min_size 才接受）
        if new[2] - new[0] + 1 < self.min_size:
            return None
        if new[3] - new[1] + 1 < self.min_size:
            return None
        return new


# ----------------------------------------------------------------------
# 坐标换算（显示位图 ⇄ 控件 ⇄ 预览图）
# ----------------------------------------------------------------------
def effective_dpr(dpr: float) -> float:
    """位图 ``devicePixelRatio()`` 为非正数时按 1.0 处理（与原实现一致）。"""
    if dpr <= 0:
        return 1.0
    return dpr


def display_geometry(
    disp_width: int,
    disp_height: int,
    dpr: float,
    widget_width: int,
    widget_height: int,
) -> DisplayGeometry:
    """显示位图在控件内的逻辑几何 ``(dw, dh, ox, oy)``。

    位图按设备像素渲染时 ``disp_width / disp_height`` 是物理像素，
    除以 DPR 得到逻辑尺寸；``QLabel`` 居中对齐，偏移为剩余空间的一半。
    """
    dpr = effective_dpr(dpr)
    dw = disp_width / dpr
    dh = disp_height / dpr
    return dw, dh, (widget_width - dw) / 2.0, (widget_height - dh) / 2.0


def display_area(geo: DisplayGeometry) -> Rect:
    """显示位图所占的整数矩形（用于把调整限制在图纸范围内）。

    偏移四舍五入、宽高至少 1px，等价于
    ``QRect(round(ox), round(oy), max(1, round(dw)), max(1, round(dh)))``。
    """
    dw, dh, ox, oy = geo
    x = round(ox)
    y = round(oy)
    return x, y, x + max(1, round(dw)) - 1, y + max(1, round(dh)) - 1


def source_to_widget_scale(logical_width: float, source_width: int) -> float:
    """源图坐标 -> 控件逻辑坐标的缩放比（源宽按至少 1 计，避免除零）。"""
    return logical_width / max(1, source_width)


def rect_to_widget(
    source_rect: Rect, geo: DisplayGeometry, source_width: int
) -> Rect:
    """预览图坐标矩形 -> 控件坐标矩形（缩放后宽高至少 1px）。"""
    left, top, right, bottom = source_rect
    dw, _dh, ox, oy = geo
    k = source_to_widget_scale(dw, source_width)
    x = round(ox + left * k)
    y = round(oy + top * k)
    w = max(1, round((right - left + 1) * k))
    h = max(1, round((bottom - top + 1) * k))
    return x, y, x + w - 1, y + h - 1


def map_to_source(
    pos: Point,
    source_size: Size,
    geo: DisplayGeometry | None,
    widget_size: Size,
) -> Point:
    """控件坐标 -> 预览图像素坐标（钳制在图内）。

    按实际显示位图的逻辑尺寸 ``geo`` 线性换算：显示位图与源位图的
    devicePixelRatio 相同，直接用原始像素宽高相除即可，系统缩放
    （DPR ≠ 1）不会引入偏差。``geo`` 为 ``None``（尚未完成首次缩放）时
    退化为整控件映射，控件宽高按至少 1 计。
    """
    sw, sh = source_size
    if geo is None:
        lw = max(1, widget_size[0])
        lh = max(1, widget_size[1])
        x = round(pos[0] * sw / lw)
        y = round(pos[1] * sh / lh)
    else:
        dw, dh, ox, oy = geo
        x = round((pos[0] - ox) * sw / dw)
        y = round((pos[1] - oy) * sh / dh)
    return max(0, min(x, sw - 1)), max(0, min(y, sh - 1))


__all__ = [
    "DisplayGeometry",
    "MIN_SELECTION_SIZE",
    "Point",
    "Rect",
    "SelectionGeometry",
    "Size",
    "ZONE_TOLERANCE",
    "ZONES",
    "Zone",
    "display_area",
    "display_geometry",
    "effective_dpr",
    "map_to_source",
    "rect_to_widget",
    "source_to_widget_scale",
]
