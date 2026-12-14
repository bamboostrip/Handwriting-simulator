"""预览区控件：等比缩放显示 + 框选 / 拖动 / 8 向缩放。

坐标换算以**实际显示位图的逻辑尺寸**为基准，兼容系统 DPI 缩放
（devicePixelRatio ≠ 1）；几何算法本身在 ``geometry.SelectionGeometry``，
此处只负责 Qt 事件、橡皮带与绘制。
"""

from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtWidgets

from ..theme import TOKENS
from .geometry import Rect, SelectionGeometry

# 区域高亮色（两种主题一致，无需按主题查表）
_OVERLAY_COLOR = TOKENS["light"]["overlay"]


def _as_tuple(rect: QtCore.QRect) -> Rect:
    """QRect → (left, top, right, bottom) 闭区间四元组。"""
    return (rect.left(), rect.top(), rect.right(), rect.bottom())


def _as_qrect(rect: Rect) -> QtCore.QRect:
    """(left, top, right, bottom) → QRect（含端点，与原语义一致）。"""
    return QtCore.QRect(QtCore.QPoint(rect[0], rect[1]), QtCore.QPoint(rect[2], rect[3]))


class PreviewLabel(QtWidgets.QLabel):
    """预览区：保持宽高比缩放，随窗口尺寸自适应；支持框选文字区域。

    框选模式下按住鼠标拖出矩形，松开后发出 region_selected 信号；
    set_region_rects 用于临时高亮（如悬浮区域列表项时），
    坐标均为预览图像素坐标（调用方负责与原始背景坐标互转）。
    """

    region_selected = QtCore.pyqtSignal(object)  # QtCore.QRect（预览图坐标）
    region_geometry_changed = QtCore.pyqtSignal(object)  # 调整后的新矩形（预览图坐标）
    region_edit_cancelled = QtCore.pyqtSignal()  # 编辑态被取消（Esc/点击框外）

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._source: QtGui.QPixmap | None = None
        self._disp: QtGui.QPixmap | None = None  # 缩放后实际显示的位图
        self._rects: list[QtCore.QRect] = []     # 临时高亮的矩形（预览图坐标）
        self._region_mode = False
        self._rubber: QtWidgets.QRubberBand | None = None
        self._origin: QtCore.QPoint | None = None      # 新建拖拽起点（控件坐标）
        self._edit_rect: QtCore.QRect | None = None    # 调整中区域（预览图坐标）
        self._adjust: str | None = None                # move / tl / tr / bl / br / l / r / t / b
        self._press_pos: QtCore.QPoint | None = None   # 按下位置（控件坐标）
        self._press_rect: QtCore.QRect | None = None   # 按下时编辑框（控件坐标）
        self._geometry = SelectionGeometry(tolerance=8, min_size=4)
        self._screen_hooked = False
        # 无按键移动也接收 move 事件，用于边缘/四角的光标提示
        self.setMouseTracking(True)
        # 允许点击聚焦以接收 Esc 退出调整
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

    # ---- 区域框选 ----
    def set_region_mode(self, on: bool) -> None:
        """开关框选模式；开启时光标变为十字，并结束进行中的区域调整。"""
        if on and self._edit_rect is not None:
            self._finish_edit(emit=True)
        self._region_mode = on
        if on:
            self.setCursor(QtCore.Qt.CursorShape.CrossCursor)
        else:
            self.unsetCursor()
            if self._rubber is not None:
                self._rubber.hide()

    def set_region_rects(self, rects: list[QtCore.QRect]) -> None:
        """设置临时高亮的区域矩形（预览图坐标），立即重绘；空列表清除。"""
        self._rects = list(rects)
        self._rescale()

    # ---- 区域调整（点击列表项进入）----
    def _ensure_rubber(self) -> None:
        if self._rubber is None:
            self._rubber = QtWidgets.QRubberBand(
                QtWidgets.QRubberBand.Shape.Rectangle, self
            )

    def _display_area(self) -> QtCore.QRect:
        """显示位图在控件内的矩形区域（用于把调整限制在图纸范围内）。"""
        geo = self._display_geometry()
        if geo is None:
            return self.rect()
        dw, dh, ox, oy = geo
        return QtCore.QRect(
            round(ox), round(oy), max(1, round(dw)), max(1, round(dh))
        )

    def _rect_to_widget(self, source_rect: QtCore.QRect) -> QtCore.QRect:
        """预览图坐标矩形 -> 控件坐标矩形。"""
        geo = self._display_geometry()
        if geo is None or self._source is None or self._source.isNull():
            return QtCore.QRect(source_rect)
        k = geo[0] / max(1, self._source.width())
        return QtCore.QRect(
            round(geo[2] + source_rect.x() * k),
            round(geo[3] + source_rect.y() * k),
            max(1, round(source_rect.width() * k)),
            max(1, round(source_rect.height() * k)),
        )

    def begin_region_edit(self, source_rect: QtCore.QRect) -> None:
        """进入调整模式：按预览图坐标显示可拖动/缩放的编辑框。"""
        if self._source is None or self._source.isNull():
            return
        self._ensure_rubber()
        self._edit_rect = QtCore.QRect(source_rect)
        self._rubber.setGeometry(self._rect_to_widget(self._edit_rect))
        self._rubber.show()

    def end_region_edit(self) -> None:
        """静默退出调整模式（窗口主动调用，不发取消信号）。"""
        self._finish_edit(emit=False)

    def is_editing(self) -> bool:
        return self._edit_rect is not None

    def _finish_edit(self, emit: bool) -> None:
        had = self._edit_rect is not None
        self._edit_rect = None
        self._adjust = None
        self._press_pos = None
        self._press_rect = None
        # 新建拖拽与编辑共用橡皮带：仅当没有进行中的新建拖拽时才隐藏
        if self._origin is None and self._rubber is not None:
            self._rubber.hide()
        self.unsetCursor()
        if emit and had:
            self.region_edit_cancelled.emit()

    def _hit_zone(self, pos: QtCore.QPoint) -> str:
        """判断控件坐标命中编辑框的部位：角/边/内部/外部。"""
        if self._rubber is None or not self._rubber.isVisible():
            return "outside"
        return self._geometry.zone(
            (pos.x(), pos.y()), _as_tuple(self._rubber.geometry())
        )

    _ZONE_CURSORS = {
        "tl": QtCore.Qt.CursorShape.SizeFDiagCursor,
        "br": QtCore.Qt.CursorShape.SizeFDiagCursor,
        "tr": QtCore.Qt.CursorShape.SizeBDiagCursor,
        "bl": QtCore.Qt.CursorShape.SizeBDiagCursor,
        "l": QtCore.Qt.CursorShape.SizeHorCursor,
        "r": QtCore.Qt.CursorShape.SizeHorCursor,
        "t": QtCore.Qt.CursorShape.SizeVerCursor,
        "b": QtCore.Qt.CursorShape.SizeVerCursor,
        "move": QtCore.Qt.CursorShape.SizeAllCursor,
    }

    def _update_cursor(self, zone: str) -> None:
        if zone == "outside":
            if self._region_mode:
                self.setCursor(QtCore.Qt.CursorShape.CrossCursor)
            else:
                self.unsetCursor()
        else:
            self.setCursor(self._ZONE_CURSORS[zone])

    def _begin_adjust(self, zone: str, pos: QtCore.QPoint) -> None:
        self._adjust = zone
        self._press_pos = QtCore.QPoint(pos)
        self._press_rect = QtCore.QRect(self._rubber.geometry())
        self.setCursor(self._ZONE_CURSORS[zone])

    def _apply_adjust(self, pos: QtCore.QPoint) -> None:
        """按当前调整部位更新编辑框几何（限制在显示区内）。"""
        if self._rubber is None or self._press_rect is None or self._press_pos is None:
            return
        area = _as_tuple(self._display_area())
        rect = self._geometry.adjust(
            self._adjust or "",
            _as_tuple(self._press_rect),
            (self._press_pos.x(), self._press_pos.y()),
            (pos.x(), pos.y()),
            area,
        )
        if rect is not None:
            self._rubber.setGeometry(_as_qrect(rect))

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key.Key_Escape and self._edit_rect is not None:
            self._finish_edit(emit=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def _dpr(self) -> float:
        """当前屏幕的设备像素比（Retina 为 2，普通屏为 1）。"""
        dpr = self.devicePixelRatioF()
        return dpr if dpr > 0 else 1.0

    def _display_geometry(self) -> tuple[float, float, float, float] | None:
        """显示位图的逻辑几何 (宽, 高, x偏移, y偏移)；尚未就绪返回 None。"""
        if self._disp is None or self._disp.isNull():
            return None
        dpr = self._disp.devicePixelRatio()
        if dpr <= 0:
            dpr = 1.0
        dw = self._disp.width() / dpr
        dh = self._disp.height() / dpr
        return dw, dh, (self.width() - dw) / 2.0, (self.height() - dh) / 2.0

    def _map_to_source(self, pos: QtCore.QPoint) -> QtCore.QPoint:
        """控件坐标 -> 预览图像素坐标（钳制在图内）。

        按实际显示位图的逻辑尺寸线性换算：显示位图与源位图的
        devicePixelRatio 相同，直接用原始像素宽高相除即可，
        系统缩放（DPR ≠ 1）不会引入偏差。
        """
        if self._source is None or self._source.isNull():
            return QtCore.QPoint(0, 0)
        geo = self._display_geometry()
        if geo is None:
            # 尚未完成首次缩放：退化为整控件映射
            lw = max(1, self.width())
            lh = max(1, self.height())
            x = round(pos.x() * self._source.width() / lw)
            y = round(pos.y() * self._source.height() / lh)
        else:
            dw, dh, ox, oy = geo
            x = round((pos.x() - ox) * self._source.width() / dw)
            y = round((pos.y() - oy) * self._source.height() / dh)
        x = max(0, min(x, self._source.width() - 1))
        y = max(0, min(y, self._source.height() - 1))
        return QtCore.QPoint(x, y)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._source is None or self._source.isNull():
            super().mousePressEvent(event)
            return
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position().toPoint()
        # 已有编辑框优先命中：抓取移动/缩放（即使处于新建模式）
        if self._edit_rect is not None:
            zone = self._hit_zone(pos)
            if zone != "outside":
                self._begin_adjust(zone, pos)
                event.accept()
                return
        if self._region_mode:
            # 新建框选拖拽；若处于编辑态先退出
            if self._edit_rect is not None:
                self._finish_edit(emit=True)
            self._origin = QtCore.QPoint(pos)
            self._ensure_rubber()
            self._rubber.setGeometry(QtCore.QRect(self._origin, QtCore.QSize()))
            self._rubber.show()
            event.accept()
            return
        if self._edit_rect is not None:
            # 非新建模式下点击框外：结束调整
            self._finish_edit(emit=True)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = event.position().toPoint()
        if self._adjust is not None:
            self._apply_adjust(pos)
            event.accept()
            return
        if (
            self._region_mode
            and self._origin is not None
            and self._rubber is not None
            and self._rubber.isVisible()
        ):
            self._rubber.setGeometry(
                QtCore.QRect(self._origin, pos).normalized()
            )
            event.accept()
            return
        if self._edit_rect is not None:
            self._update_cursor(self._hit_zone(pos))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._adjust is not None:
            rect = self._rubber.geometry() if self._rubber is not None else None
            press_rect = self._press_rect
            self._adjust = None
            self._press_pos = None
            self._press_rect = None
            self._update_cursor(self._hit_zone(event.position().toPoint()))
            if rect is not None and press_rect is not None and rect != press_rect:
                tl = self._map_to_source(rect.topLeft())
                br = self._map_to_source(rect.bottomRight())
                self._edit_rect = QtCore.QRect(tl, br).normalized()
                self.region_geometry_changed.emit(QtCore.QRect(self._edit_rect))
            event.accept()
            return
        if (
            self._region_mode
            and self._origin is not None
            and self._rubber is not None
            and self._rubber.isVisible()
        ):
            self._rubber.hide()
            rect = self._rubber.geometry()
            self._origin = None
            # 过滤误触：按控件坐标判断拖动距离（与用户感知一致，
            # 源坐标会随背景分辨率放大，不适合作为阈值）。
            # QRect 宽高含端点：移动 2px 的橡皮带宽为 3，阈值取 4
            if rect.width() < 4 or rect.height() < 4:
                return
            tl = self._map_to_source(rect.topLeft())
            br = self._map_to_source(rect.bottomRight())
            source_rect = QtCore.QRect(tl, br).normalized()
            if source_rect.width() >= 4 and source_rect.height() >= 4:
                self.region_selected.emit(source_rect)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def setPixmap(self, pixmap: QtGui.QPixmap | None) -> None:  # type: ignore[override]
        self._source = pixmap
        self._rescale()

    def pixmap(self) -> QtGui.QPixmap | None:  # type: ignore[override]
        return self._source

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._rescale()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        # 窗口跨屏拖动 / 系统缩放比例变化时重新按新 DPR 渲染
        handle = self.window().windowHandle()
        if handle is not None and not self._screen_hooked:
            handle.screenChanged.connect(lambda _screen: self._rescale())
            self._screen_hooked = True

    def event(self, event: QtCore.QEvent) -> bool:
        dpr_change = getattr(QtCore.QEvent.Type, "DevicePixelRatioChange", None)
        if dpr_change is not None and event.type() == dpr_change:
            self._rescale()
        return super().event(event)

    def _rescale(self) -> None:
        if self._source is None or self._source.isNull():
            return
        # 按**设备像素**缩放后再标记 DPR：Retina（DPR=2）下位图分辨率等于
        # 实际物理像素，Qt 直接 1:1 贴图；若按逻辑尺寸缩放（DPR=1），
        # 系统会把位图再放大一倍，预览看起来就发虚。
        dpr = self._dpr()
        target = QtCore.QSize(
            max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr))
        )
        disp = self._source.scaled(
            target,
            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            QtCore.Qt.TransformationMode.SmoothTransformation,
        )
        disp.setDevicePixelRatio(dpr)
        self._disp = disp
        pm = disp
        if self._rects:
            pm = self._draw_rect_overlays(pm)
        super().setPixmap(pm)
        # 编辑中的调整框跟随新的显示几何重新定位（预览重渲染/窗口缩放后）
        if (
            self._edit_rect is not None
            and self._origin is None
            and self._adjust is None
            and self._rubber is not None
        ):
            self._rubber.setGeometry(self._rect_to_widget(self._edit_rect))
            self._rubber.show()

    def _draw_rect_overlays(self, pm: QtGui.QPixmap) -> QtGui.QPixmap:
        """把高亮矩形画到缩放后的位图上（虚线框 + 浅色填充）。

        位图内部没有留白偏移，源坐标按原始像素宽高等比缩放即可；
        先对 painter 做 scale，再直接用源坐标绘制，兼容 DPR ≠ 1。
        线宽按逻辑 2px 换算成设备像素，Retina 上不会细成一根发丝。
        """
        if self._source is None or self._source.isNull():
            return pm
        k = pm.width() / max(1, self._source.width())
        color = QtGui.QColor(_OVERLAY_COLOR)
        painter = QtGui.QPainter(pm)
        pen = QtGui.QPen(
            color,
            max(1.0, 2.0 * self._dpr() / k),
            QtCore.Qt.PenStyle.DashLine,
        )
        painter.setPen(pen)
        color.setAlpha(28)
        painter.setBrush(color)
        painter.scale(k, k)
        for r in self._rects:
            painter.drawRect(r)
        painter.end()
        return pm


__all__ = ["PreviewLabel"]
