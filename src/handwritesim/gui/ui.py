"""主界面：纯 Qt 控件 + 自动布局（不再依赖背景图片）。

所有界面文字均为真实 QLabel，窗口可自由缩放，控件随布局自适应，
任何尺寸下都保持可读。控件属性名与旧版保持一致，main_window 可无缝复用。

右栏分为 6 个可折叠分组：
① 预设（高频操作置顶） ② 文本内容 ③ 文字区域 ④ 笔迹角色 ⑤ 导入素材 ⑥ 笔迹仿真与版式；
折叠状态与主题偏好写入 QSettings（组织/应用名沿用 updater.py 的约定）。
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

import math

from .resources import resource_path
from .viewport import (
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
from .viewport import Rect as ViewRect
from .welcome_panel import WelcomePanel
from ..core.paths import bundled_sdt_pack_path
from .collapsible import CollapsibleSection
from .geometry import (
    Rect,
    SelectionGeometry,
    display_area,
    display_geometry,
    effective_dpr,
    map_to_source,
    rect_to_widget,
    source_to_widget_scale,
)
from .resources import resource_path
from .theme import (  # noqa: F401 - 按原路径重新导出，保持调用方不变
    _DARK_QSS,
    _LIGHT_QSS,
    PANEL_GROUPS,
    THEME_PREFERENCES,
    apply_theme,
    build_palette,
    build_qss,
    cycle_theme_preference,
    effective_dark,
    get_theme_preference,
    get_theme_qss,
    is_dark_mode,
    load_panel_collapse_state,
    repolish,
    save_panel_collapse_state,
    set_dynamic_property,
    set_theme_preference,
    template_text,
    template_tokens,
    theme_key,
    theme_preference_label,
    token,
)


class NoWheelSpinBox(QtWidgets.QSpinBox):
    """禁用鼠标滚轮改值的整数输入框，避免与滚动面板冲突。"""

    def wheelEvent(self, event) -> None:
        event.ignore()


class NoWheelDoubleSpinBox(QtWidgets.QDoubleSpinBox):
    """禁用鼠标滚轮改值的浮点输入框，避免与滚动面板冲突。"""

    def wheelEvent(self, event) -> None:
        event.ignore()


class NoWheelComboBox(QtWidgets.QComboBox):
    """禁用鼠标滚轮切换的下拉框，避免滚动面板时误切换选项。"""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setView(QtWidgets.QListView(self))

    def wheelEvent(self, event) -> None:
        event.ignore()


def _rect_tuple(rect: QtCore.QRect) -> Rect:
    """QRect -> (left, top, right, bottom)（闭区间，直接对应 x1 / y1 / x2 / y2）。"""
    return (rect.left(), rect.top(), rect.right(), rect.bottom())


def _rect_from_tuple(rect: Rect) -> QtCore.QRect:
    """(left, top, right, bottom) -> QRect（两角点构造，含端点，与原语义一致）。"""
    return QtCore.QRect(
        QtCore.QPoint(rect[0], rect[1]), QtCore.QPoint(rect[2], rect[3])
    )


class PreviewLabel(QtWidgets.QLabel):
    """预览区：保持宽高比缩放，随窗口尺寸自适应；支持缩放/平移与框选文字区域。

    - 滚轮（含 Ctrl+滚轮 / 触控板）以光标为中心缩放，范围 [适应窗口, 400%]
    - 中键拖拽，或非框选 / 非调整态下空白处左键拖拽平移（3px 阈值）
    - 框选模式下按住鼠标拖出矩形，松开后发出 region_selected 信号
    - set_region_rects 用于临时高亮（如悬浮区域列表项时）
    坐标均为预览图像素坐标（调用方负责与原始背景坐标互转）。
    """

    region_selected = QtCore.Signal(object)  # QtCore.QRect（预览图坐标）
    region_geometry_changed = QtCore.Signal(object)  # 调整后的新矩形（预览图坐标）
    region_edit_cancelled = QtCore.Signal()  # 编辑态被取消（Esc/点击框外）
    view_changed = QtCore.Signal()  # 缩放 / 平移 / 适应窗口变化

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._source: QtGui.QPixmap | None = None
        self._disp: QtGui.QPixmap | None = None  # 适应窗口的位图（兼容旧坐标测试）
        self._rects: list[QtCore.QRect] = []     # 临时高亮的矩形（预览图坐标）
        self._region_mode = False
        self._rubber: QtWidgets.QRubberBand | None = None
        self._origin: QtCore.QPoint | None = None      # 新建拖拽起点（控件坐标）
        self._edit_rect: QtCore.QRect | None = None    # 调整中区域（预览图坐标）
        self._adjust: str | None = None                # move / tl / tr / bl / br / l / r / t / b
        self._press_pos: QtCore.QPoint | None = None   # 按下位置（控件坐标）
        self._press_rect: QtCore.QRect | None = None   # 按下时编辑框（控件坐标）
        self._geometry = SelectionGeometry()           # 命中 / 拖动缩放纯算法（容差 8、最小 4px）
        self._screen_hooked = False                    # 已挂接跨屏 DPR 变化监听
        # 视口状态（与 Rust viewport.ts 对齐）：fit / manual
        self._view = make_fit_view()
        self._panning = False
        self._pan_moved = False
        self._pan_button = QtCore.Qt.MouseButton.NoButton
        self._pan_start = QtCore.QPoint()
        self._pan_base = make_fit_view()
        self._canvas_color: str | None = None
        # 无按键移动也接收 move 事件，用于边缘/四角的光标提示
        self.setMouseTracking(True)
        # 允许点击聚焦以接收 Esc / 缩放快捷键
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

    # ---- 视口：适应 / 缩放 / 平移 / 聚焦区域 ----
    def _source_logical_size(self) -> tuple[float, float]:
        """源位图的逻辑尺寸（按 DPR 折算；测试可能构造 DPR=2 的 QPixmap）。"""
        if self._source is None or self._source.isNull():
            return 0.0, 0.0
        dpr = effective_dpr(self._source.devicePixelRatio())
        return self._source.width() / dpr, self._source.height() / dpr

    def _fit_value(self) -> float:
        lw, lh = self._source_logical_size()
        return fit_scale(lw, lh, float(self.width()), float(self.height()))

    def _draw_rect_now(self) -> Rect | None:
        lw, lh = self._source_logical_size()
        fit = self._fit_value()
        if lw <= 0 or lh <= 0 or fit <= 0:
            return None
        return draw_rect(
            self._view, fit, lw, lh, float(self.width()), float(self.height())
        )

    def view_state(self):
        """当前视口状态（fit / manual）。"""
        return self._view

    def scale_factor(self) -> float:
        """当前显示比例（CSS 像素 / 预览图像素）。"""
        fit = self._fit_value()
        return effective_scale(self._view, fit) if fit > 0 else 0.0

    def zoom_percent(self) -> int:
        fit = self._fit_value()
        return percent_of(self._view, fit) if fit > 0 else 0

    def is_fit_view(self) -> bool:
        fit = self._fit_value()
        return self._view.mode == "fit" or self.scale_factor() <= fit + 1e-6

    def can_pan(self) -> bool:
        draw = self._draw_rect_now()
        if draw is None:
            return False
        return draw.w > self.width() + 0.5 or draw.h > self.height() + 0.5

    def _set_view(self, view) -> None:
        fit = self._fit_value()
        lw, lh = self._source_logical_size()
        if fit <= 0 or lw <= 0 or lh <= 0:
            normalized = make_fit_view()
        elif view.mode == "fit":
            normalized = make_fit_view()
        else:
            normalized = clamp_view(
                view, fit, lw, lh, float(self.width()), float(self.height())
            )
        if normalized == self._view:
            return
        self._view = normalized
        self._sync_rubber_to_view()
        self._update_base_cursor()
        self.update()
        self.view_changed.emit()

    def reset_view(self) -> None:
        """回到「适应窗口」。"""
        self._set_view(make_fit_view())

    def set_fit_view(self) -> None:
        self.reset_view()

    def _zoom_to(self, next_scale: float, anchor_x: float, anchor_y: float) -> None:
        lw, lh = self._source_logical_size()
        fit = self._fit_value()
        if fit <= 0 or lw <= 0 or lh <= 0:
            return
        self._set_view(
            zoom_at(
                self._view, fit, lw, lh, float(self.width()), float(self.height()),
                anchor_x, anchor_y, next_scale,
            )
        )

    def zoom_in(self) -> None:
        if self._fit_value() <= 0:
            return
        self._zoom_to(self.scale_factor() * 1.25, self.width() / 2.0, self.height() / 2.0)

    def zoom_out(self) -> None:
        fit = self._fit_value()
        if fit <= 0 or self.is_fit_view():
            return
        next_scale = self.scale_factor() / 1.25
        if next_scale <= fit * 1.001:
            self.reset_view()
            return
        self._zoom_to(next_scale, self.width() / 2.0, self.height() / 2.0)

    def set_actual_zoom(self) -> None:
        """缩放到 1:1（100%，一个预览像素对应一个逻辑像素）。"""
        if self._fit_value() <= 0:
            return
        self._zoom_to(1.0, self.width() / 2.0, self.height() / 2.0)

    def focus_region(self, source_rect: QtCore.QRect, pad: float = 36.0) -> None:
        """把预览图坐标中的某个区域聚焦到视口中央（上限 200%，不越界）。"""
        lw, lh = self._source_logical_size()
        fit = self._fit_value()
        if fit <= 0 or lw <= 0 or lh <= 0 or source_rect.isEmpty():
            return
        kx = lw / max(1, self._source.width())
        ky = lh / max(1, self._source.height())
        self._set_view(
            focus_rect_view(
                ViewRect(
                    source_rect.x() * kx,
                    source_rect.y() * ky,
                    max(1.0, source_rect.width() * kx),
                    max(1.0, source_rect.height() * ky),
                ),
                lw, lh, float(self.width()), float(self.height()), pad,
            )
        )

    def _normalize_view(self) -> None:
        """窗口尺寸变化后重新钳制 manual 视口（fit 模式自动跟随）。"""
        if self._view.mode == "fit":
            self.update()
            # fit 比例随控件尺寸变化：即使视口模式仍是 fit，也要通知外层刷新缩放
            # 百分比与按钮状态（否则 resize 后显示的是旧尺寸下的百分比）。
            self.view_changed.emit()
            return
        lw, lh = self._source_logical_size()
        fit = self._fit_value()
        if fit <= 0 or lw <= 0 or lh <= 0:
            return
        new_view = clamp_view(
            self._view, fit, lw, lh, float(self.width()), float(self.height())
        )
        if new_view != self._view:
            self._view = new_view
            self.view_changed.emit()
        self._sync_rubber_to_view()
        self.update()

    def _palette_dark(self) -> bool:
        """按当前调色板判定深浅，避免 QSS 与绘制层在显式主题下取到不同 token。"""
        # 取 QApplication 的调色板而非 self.palette()：PreviewLabel 的 QSS 里写了
        # `PreviewLabel { background: ... }`，QStyleSheetStyle 会把控件自身的
        # Window 角色解析成无效色（lightness 0），导致浅色主题也被当成深色，
        # 预览画布误用深色 preview_bg（近黑）。主题统一在 QApplication 层下发，
        # 那里才是可靠的判定来源。
        app = QtWidgets.QApplication.instance()
        palette = app.palette() if app is not None else self.palette()
        return palette.color(QtGui.QPalette.ColorRole.Window).lightness() < 128

    def set_canvas_color(self, color: str | None) -> None:
        """设置预览画布底色（None = 跟随主题 token）。"""
        self._canvas_color = color
        self.update()

    # ---- 区域框选 ----
    def set_region_mode(self, on: bool) -> None:
        """开关框选模式；开启时光标变为十字，并结束进行中的区域调整。"""
        if on and self._edit_rect is not None:
            self._finish_edit(emit=True)
        self._region_mode = on
        self._update_base_cursor()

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
        return _rect_from_tuple(display_area(geo))

    def _rect_to_widget(self, source_rect: QtCore.QRect) -> QtCore.QRect:
        """预览图坐标矩形 -> 控件坐标矩形。"""
        geo = self._display_geometry()
        if geo is None or self._source is None or self._source.isNull():
            return QtCore.QRect(source_rect)
        return _rect_from_tuple(
            rect_to_widget(_rect_tuple(source_rect), geo, self._source.width())
        )

    def _sync_rubber_to_view(self) -> None:
        if (
            self._edit_rect is not None
            and self._origin is None
            and self._adjust is None
            and self._rubber is not None
        ):
            self._rubber.setGeometry(self._rect_to_widget(self._edit_rect))
            self._rubber.show()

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
        self._update_base_cursor()
        if emit and had:
            self.region_edit_cancelled.emit()

    def _hit_zone(self, pos: QtCore.QPoint) -> str:
        """判断控件坐标命中编辑框的部位：角/边/内部/外部（算法见 geometry.SelectionGeometry.zone）。"""
        if self._rubber is None or not self._rubber.isVisible():
            return "outside"
        return self._geometry.zone(
            (pos.x(), pos.y()), _rect_tuple(self._rubber.geometry())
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
            self._update_base_cursor()
        else:
            self.setCursor(self._ZONE_CURSORS[zone])

    def _update_base_cursor(self) -> None:
        """没有命中编辑框 / 正在拖拽时的基础光标。"""
        if self._panning and self._pan_moved:
            self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
        elif self._region_mode:
            self.setCursor(QtCore.Qt.CursorShape.CrossCursor)
        elif self.can_pan():
            self.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()

    def _begin_adjust(self, zone: str, pos: QtCore.QPoint) -> None:
        self._adjust = zone
        self._press_pos = QtCore.QPoint(pos)
        self._press_rect = QtCore.QRect(self._rubber.geometry())
        self.setCursor(self._ZONE_CURSORS[zone])

    def _apply_adjust(self, pos: QtCore.QPoint) -> None:
        """按当前调整部位更新编辑框几何（限制在显示区内；算法见 geometry.SelectionGeometry.adjust）。"""
        if self._rubber is None or self._press_rect is None or self._press_pos is None:
            return
        area = _rect_tuple(self._display_area())
        new = self._geometry.adjust(
            self._adjust or "",
            _rect_tuple(self._press_rect),
            (self._press_pos.x(), self._press_pos.y()),
            (pos.x(), pos.y()),
            area,
        )
        if new is not None:  # 过小的增量被忽略：保持上一几何
            self._rubber.setGeometry(_rect_from_tuple(new))

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key.Key_Escape and self._edit_rect is not None:
            self._finish_edit(emit=True)
            event.accept()
            return
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            if event.key() == QtCore.Qt.Key.Key_0:
                self.reset_view()
                event.accept()
                return
            if event.key() == QtCore.Qt.Key.Key_1:
                self.set_actual_zoom()
                event.accept()
                return
            if event.key() in (QtCore.Qt.Key.Key_Equal, QtCore.Qt.Key.Key_Plus):
                self.zoom_in()
                event.accept()
                return
            if event.key() == QtCore.Qt.Key.Key_Minus:
                self.zoom_out()
                event.accept()
                return
        super().keyPressEvent(event)

    def _dpr(self) -> float:
        """当前屏幕的设备像素比（Retina 为 2，普通屏为 1）。"""
        dpr = self.devicePixelRatioF()
        return dpr if dpr > 0 else 1.0

    def _display_geometry(self) -> tuple[float, float, float, float] | None:
        """显示位图的逻辑几何 (宽, 高, x偏移, y偏移)；尚未就绪返回 None。"""
        draw = self._draw_rect_now()
        if draw is None:
            return None
        return draw.w, draw.h, draw.x, draw.y

    def _map_to_source(self, pos: QtCore.QPoint) -> QtCore.QPoint:
        """控件坐标 -> 预览图像素坐标（钳制在图内；算法见 geometry.map_to_source）。"""
        if self._source is None or self._source.isNull():
            return QtCore.QPoint(0, 0)
        x, y = map_to_source(
            (pos.x(), pos.y()),
            (self._source.width(), self._source.height()),
            self._display_geometry(),  # None 时退化为整控件映射
            (self.width(), self.height()),
        )
        return QtCore.QPoint(x, y)

    # ---- 平移 ----
    def _can_begin_pan(self) -> bool:
        return (
            self._source is not None
            and not self._source.isNull()
            and self.can_pan()
            and self._origin is None
            and self._adjust is None
        )

    def _begin_pan(self, pos: QtCore.QPoint, button) -> None:
        self._panning = True
        self._pan_moved = False
        self._pan_button = button
        self._pan_start = QtCore.QPoint(pos)
        self._pan_base = self._view
        self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)

    def _apply_pan(self, pos: QtCore.QPoint) -> None:
        fit = self._fit_value()
        lw, lh = self._source_logical_size()
        if fit <= 0 or lw <= 0 or lh <= 0:
            return
        dx = float(pos.x() - self._pan_start.x())
        dy = float(pos.y() - self._pan_start.y())
        if not self._pan_moved and abs(dx) + abs(dy) < 3:
            return
        self._pan_moved = True
        self._set_view(
            pan_by(
                self._pan_base, dx, dy, fit, lw, lh,
                float(self.width()), float(self.height()),
            )
        )

    def _end_pan(self) -> bool:
        was = self._panning
        moved = self._pan_moved
        self._panning = False
        self._pan_moved = False
        self._pan_button = QtCore.Qt.MouseButton.NoButton
        self._update_base_cursor()
        return was and moved

    # ---- 交互事件 ----
    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = event.position().toPoint()
        # 中键：任何模式下都可用于平移（避免与左键框选 / 调整语义冲突）
        if event.button() == QtCore.Qt.MouseButton.MiddleButton:
            if self._can_begin_pan():
                self._begin_pan(pos, event.button())
                event.accept()
                return
            event.accept()
            return
        if self._source is None or self._source.isNull():
            super().mousePressEvent(event)
            return
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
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
            event.accept()
            return
        # 放大后空白处左键拖拽平移（适应窗口时无平移余量）
        if self._can_begin_pan():
            self._begin_pan(pos, event.button())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = event.position().toPoint()
        if self._panning:
            self._apply_pan(pos)
            event.accept()
            return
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
        if self._panning:
            moved = self._end_pan()
            event.accept()
            return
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
            # 过滤误触：按控件坐标判断拖动距离（与用户感知一致）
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

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        """以光标为中心缩放，指数步进；拖框 / 调整 / 平移期间不改变视口。"""
        if self._source is None or self._source.isNull():
            super().wheelEvent(event)
            return
        event.accept()
        if (
            self._adjust is not None
            or self._origin is not None
            or self._panning
            or self._fit_value() <= 0
        ):
            return
        dy = float(event.angleDelta().y())
        if not dy:
            dy = float(event.pixelDelta().y()) * 8.0
        if not dy:
            return
        p = event.position()
        # 注意符号：Qt 的 angleDelta().y() 向上滚（远离用户）为正，与浏览器
        # wheel.deltaY（向下为正）相反。对齐 Rust 版习惯：向上滚放大、向下滚缩小；
        # 否则在「适应窗口」下向上滚只会撞下限、看起来像滚轮缩放没生效。
        next_scale = self.scale_factor() * math.exp(dy * 0.0015)
        self._zoom_to(next_scale, p.x(), p.y())

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if (
            event.button() == QtCore.Qt.MouseButton.LeftButton
            and not self._region_mode
            and self._edit_rect is None
        ):
            self.reset_view()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def setPixmap(  # type: ignore[override]
        self, pixmap: QtGui.QPixmap | None, *, reset_view: bool = True
    ) -> None:
        """设置当前页位图；reset_view=False 用于同页重渲染，保留缩放/平移视口。"""
        self._source = pixmap
        if reset_view:
            self._view = make_fit_view()
        self._panning = False
        self._pan_moved = False
        self._rescale()
        if not reset_view:
            self._normalize_view()
        self._update_base_cursor()
        self.view_changed.emit()

    def pixmap(self) -> QtGui.QPixmap | None:  # type: ignore[override]
        return self._source

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._rescale()
        self._normalize_view()
        self._update_base_cursor()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        # 窗口跨屏拖动 / 系统缩放比例变化时重新按新 DPR 渲染
        handle = self.window().windowHandle()
        if handle is not None and not self._screen_hooked:
            handle.screenChanged.connect(self._rescale)
            self._screen_hooked = True

    def event(self, event: QtCore.QEvent) -> bool:
        dpr_change = getattr(QtCore.QEvent.Type, "DevicePixelRatioChange", None)
        handled = super().event(event)
        if dpr_change is not None and event.type() == dpr_change:
            # 先让基类更新缓存 DPR，再按新值重渲染
            self._rescale()
        return handled

    def _rescale(self) -> None:
        if self._source is None or self._source.isNull():
            self.update()
            return
        # 适应窗口位图：保留 _disp 供坐标测试与叠加层断言；实际绘制直接使用源位图，
        # 放大到 400% 时仍保持源分辨率清晰。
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
        if self._rects:
            self._disp = self._draw_rect_overlays(self._disp)
        self.update()
        # 编辑中的调整框跟随新的显示几何重新定位（预览重渲染/窗口缩放后）
        if self._edit_rect is not None and self._origin is None and self._adjust is None:
            self._sync_rubber_to_view()

    def _draw_rect_overlays(self, pm: QtGui.QPixmap) -> QtGui.QPixmap:
        """把高亮矩形画到缩放后的位图上（虚线框 + 浅色填充）。

        保留给 _disp 的叠加层断言与旧坐标测试；屏幕绘制由 paintEvent 直接完成。
        """
        if self._source is None or self._source.isNull():
            return pm
        k = source_to_widget_scale(
            pm.width() / effective_dpr(pm.devicePixelRatio()), self._source.width()
        )
        painter = QtGui.QPainter(pm)
        overlay = QtGui.QColor(token("overlay", self._palette_dark()))
        pen = QtGui.QPen(overlay, max(1.0, 2.0 / k), QtCore.Qt.PenStyle.DashLine)
        painter.setPen(pen)
        fill = QtGui.QColor(overlay)
        fill.setAlpha(28)
        painter.setBrush(fill)
        painter.scale(k, k)
        for r in self._rects:
            painter.drawRect(r)
        painter.end()
        return pm

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        """自绘预览：圆角画布 + 源位图按视口缩放平移 + 高亮叠加。"""
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        outer = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 16.0
        path = QtGui.QPainterPath()
        path.addRoundedRect(outer, radius, radius)
        dark = self._palette_dark()
        bg = QtGui.QColor(self._canvas_color or token("preview_bg", dark))
        painter.fillPath(path, bg)

        if self._source is not None and not self._source.isNull():
            geo = self._display_geometry()
            if geo is not None:
                dw, dh, ox, oy = geo
                painter.save()
                painter.setClipPath(path)
                painter.setRenderHint(
                    QtGui.QPainter.RenderHint.SmoothPixmapTransform, True
                )
                target = QtCore.QRectF(ox, oy, dw, dh)
                painter.drawPixmap(
                    target, self._source, QtCore.QRectF(self._source.rect())
                )
                if self._rects:
                    k = dw / max(1, self._source.width())
                    overlay = QtGui.QColor(token("overlay", dark))
                    fill = QtGui.QColor(overlay)
                    fill.setAlpha(28)
                    pen = QtGui.QPen(overlay, 2.0, QtCore.Qt.PenStyle.DashLine)
                    painter.setPen(pen)
                    painter.setBrush(fill)
                    for r in self._rects:
                        painter.drawRect(
                            QtCore.QRectF(
                                ox + r.x() * k, oy + r.y() * k,
                                r.width() * k, r.height() * k,
                            )
                        )
                painter.restore()

        border_pen = QtGui.QPen(
            QtGui.QColor(token("border_soft", dark)), 1.0
        )
        painter.setPen(border_pen)
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.end()


def _hint_label(parent: QtWidgets.QWidget, text: str) -> QtWidgets.QLabel:
    """构造一行小字说明（QSS 中 ``QLabel[hint="true"]`` 为次要灰色文字）。"""
    label = QtWidgets.QLabel(text, parent)
    label.setWordWrap(True)
    label.setProperty("hint", True)
    return label


def _allow_compact_numeric_input(widget: QtWidgets.QAbstractSpinBox) -> None:
    """让数值输入框在窄右栏内按可用宽度收缩。

    QDoubleSpinBox 的最小宽度按最大值全部位数 + 按钮计算；本项目的上限
    （如 100000.000000）会把四列表格撑到约 640px，超过 400px 右栏后内容被
    裁掉。水平 Ignored 仍保留可编辑、滚轮禁用的既有行为，正常宽度由布局
    拉伸分配，极端长数值可在框内横向滚动查看。
    """
    policy = widget.sizePolicy()
    policy.setHorizontalPolicy(QtWidgets.QSizePolicy.Policy.Ignored)
    widget.setSizePolicy(policy)


class Ui_Form(object):
    def setupUi(self, Form):
        Form.setObjectName("Form")
        Form.resize(1160, 760)
        Form.setMinimumSize(QtCore.QSize(960, 640))
        icon = QtGui.QIcon()
        icon.addPixmap(QtGui.QPixmap(resource_path("ui", "3d.ico")), QtGui.QIcon.Mode.Normal, QtGui.QIcon.State.Off)
        Form.setWindowIcon(icon)
        Form.setWindowOpacity(0.98)

        central = QtWidgets.QWidget(Form)
        central.setObjectName("central")
        Form.setCentralWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(18, 14, 18, 12)
        root.setSpacing(12)

        # ---- 顶部品牌栏：标识 + 标题 + 使用指南入口 ----
        header = QtWidgets.QWidget(central)
        header.setObjectName("brand_header")
        header_row = QtWidgets.QHBoxLayout(header)
        header_row.setContentsMargins(4, 0, 4, 0)
        header_row.setSpacing(10)
        self.label_brand_icon = QtWidgets.QLabel(header)
        self.label_brand_icon.setObjectName("brand_icon")
        self.label_brand_icon.setFixedSize(32, 32)
        self.label_brand_icon.setScaledContents(True)
        _brand_pix = QtGui.QPixmap(resource_path("ui", "3d.ico"))
        if not _brand_pix.isNull():
            self.label_brand_icon.setPixmap(
                _brand_pix.scaled(
                    32, 32,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
            )
        header_row.addWidget(self.label_brand_icon)
        brand_text = QtWidgets.QVBoxLayout()
        brand_text.setContentsMargins(0, 0, 0, 0)
        brand_text.setSpacing(0)
        self.label_brand_title = QtWidgets.QLabel("手写模拟器", header)
        self.label_brand_title.setObjectName("brand_title")
        brand_text.addWidget(self.label_brand_title)
        self.label_brand_sub = QtWidgets.QLabel("HandWriteSim · 把普通文字变成真实手写", header)
        self.label_brand_sub.setObjectName("brand_sub")
        brand_text.addWidget(self.label_brand_sub)
        header_row.addLayout(brand_text)
        header_row.addStretch(1)
        self.label_live_badge = QtWidgets.QLabel("实时预览 · 本地离线", header)
        self.label_live_badge.setObjectName("label_zoom")
        header_row.addWidget(self.label_live_badge)
        self.btn_guide = QtWidgets.QPushButton("使用指南", header)
        self.btn_guide.setObjectName("btn_guide")
        self.btn_guide.setProperty("link", True)
        self.btn_guide.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_guide.setToolTip("打开使用指南，查看各功能用法")
        header_row.addWidget(self.btn_guide)
        root.addWidget(header)

        # ---- 主体：左侧预览工作台 + 右侧参数面板 ----
        body = QtWidgets.QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(16)
        root.addLayout(body, 1)

        left = QtWidgets.QWidget(central)
        left.setObjectName("preview_col")
        left_col = QtWidgets.QVBoxLayout(left)
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(10)

        # 错误横幅：冷启动 / 参数 / 预设资源问题在此提示，可带一键处理入口
        self.error_banner = QtWidgets.QFrame(left)
        self.error_banner.setObjectName("error_banner")
        error_row = QtWidgets.QHBoxLayout(self.error_banner)
        error_row.setContentsMargins(12, 8, 8, 8)
        error_row.setSpacing(8)
        self.label_error_icon = QtWidgets.QLabel("!", self.error_banner)
        self.label_error_icon.setObjectName("error_icon")
        self.label_error_icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        error_row.addWidget(self.label_error_icon)
        self.label_error_message = QtWidgets.QLabel("", self.error_banner)
        self.label_error_message.setObjectName("error_message")
        self.label_error_message.setWordWrap(True)
        self.label_error_message.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
        )
        error_row.addWidget(self.label_error_message, 1)
        self.btn_error_action = QtWidgets.QPushButton("", self.error_banner)
        self.btn_error_action.setObjectName("btn_error_action")
        self.btn_error_action.setProperty("ghost", True)
        self.btn_error_action.setVisible(False)
        error_row.addWidget(self.btn_error_action)
        self.btn_error_close = QtWidgets.QPushButton("", self.error_banner)
        self.btn_error_close.setObjectName("btn_error_close")
        self.btn_error_close.setProperty("tool", True)
        self.btn_error_close.setToolTip("关闭提示")
        self.btn_error_close.setFixedWidth(28)
        error_row.addWidget(self.btn_error_close)
        self.error_banner.setVisible(False)
        left_col.addWidget(self.error_banner)

        # 预览卡片：顶部工具条（缩放）+ 画布 / 欢迎页 + 底部分页条
        self.preview_card = QtWidgets.QFrame(left)
        self.preview_card.setObjectName("preview_card")
        card_layout = QtWidgets.QVBoxLayout(self.preview_card)
        card_layout.setContentsMargins(12, 10, 12, 10)
        card_layout.setSpacing(8)

        topbar = QtWidgets.QFrame(self.preview_card)
        topbar.setObjectName("preview_topbar")
        top_row = QtWidgets.QHBoxLayout(topbar)
        top_row.setContentsMargins(6, 0, 4, 0)
        top_row.setSpacing(2)
        self.label_preview_title = QtWidgets.QLabel("预览", topbar)
        self.label_preview_title.setObjectName("preview_title")
        top_row.addWidget(self.label_preview_title)
        top_row.addStretch(1)
        # 缩放能力提示：滚轮缩放无需按 Ctrl，放在工具条上让用户一眼能看到
        self.label_zoom_hint = QtWidgets.QLabel("滚轮缩放", topbar)
        self.label_zoom_hint.setObjectName("label_zoom_hint")
        self.label_zoom_hint.setProperty("hint", True)
        self.label_zoom_hint.setToolTip(
            "在预览区滚动鼠标滚轮即可放大 / 缩小（以光标为中心，适应窗口 ~ 400%）；"
            "放大后按住空白处或中键拖拽平移；双击预览区回到适应窗口"
        )
        top_row.addWidget(self.label_zoom_hint)
        top_row.addSpacing(6)
        self.btn_zoom_out = QtWidgets.QPushButton("−", topbar)
        self.btn_zoom_out.setObjectName("btn_zoom_out")
        self.btn_zoom_out.setProperty("tool", True)
        self.btn_zoom_out.setToolTip("缩小（Ctrl+-）")
        self.btn_zoom_out.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        top_row.addWidget(self.btn_zoom_out)
        self.btn_zoom_fit = QtWidgets.QPushButton("适应", topbar)
        self.btn_zoom_fit.setObjectName("btn_zoom_fit")
        self.btn_zoom_fit.setProperty("tool", True)
        self.btn_zoom_fit.setToolTip("适应窗口（Ctrl+0）")
        self.btn_zoom_fit.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        top_row.addWidget(self.btn_zoom_fit)
        self.btn_zoom_actual = QtWidgets.QPushButton("1:1", topbar)
        self.btn_zoom_actual.setObjectName("btn_zoom_actual")
        self.btn_zoom_actual.setProperty("tool", True)
        self.btn_zoom_actual.setToolTip("实际大小 100%（Ctrl+1）")
        self.btn_zoom_actual.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        top_row.addWidget(self.btn_zoom_actual)
        self.btn_zoom_in = QtWidgets.QPushButton("+", topbar)
        self.btn_zoom_in.setObjectName("btn_zoom_in")
        self.btn_zoom_in.setProperty("tool", True)
        self.btn_zoom_in.setToolTip("放大（Ctrl++）")
        self.btn_zoom_in.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        top_row.addWidget(self.btn_zoom_in)
        self.label_zoom = QtWidgets.QLabel("100%", topbar)
        self.label_zoom.setObjectName("label_zoom")
        self.label_zoom.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.label_zoom.setToolTip("当前显示比例（100% = 预览图 1:1）")
        top_row.addWidget(self.label_zoom)
        card_layout.addWidget(topbar)

        self.preview_stack = QtWidgets.QStackedWidget(self.preview_card)
        self.preview_stack.setObjectName("preview_stage")
        self.label_11 = PreviewLabel(self.preview_stack)
        self.label_11.setObjectName("label_11")
        self.label_11.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding
        )
        self.preview_stack.addWidget(self.label_11)
        self.welcome_panel = WelcomePanel(self.preview_stack)
        self.preview_stack.addWidget(self.welcome_panel)
        self.preview_stack.setCurrentWidget(self.label_11)
        card_layout.addWidget(self.preview_stack, 1)

        footer = QtWidgets.QFrame(self.preview_card)
        footer.setObjectName("preview_footer")
        row_nav = QtWidgets.QHBoxLayout(footer)
        row_nav.setContentsMargins(4, 0, 4, 0)
        row_nav.setSpacing(6)
        self.btn_prev = QtWidgets.QPushButton("上一页", footer)
        self.btn_prev.setObjectName("btn_prev")
        self.btn_prev.setProperty("ghost", True)
        row_nav.addWidget(self.btn_prev)
        self.label_page = QtWidgets.QLabel("第 1 / 1 页", footer)
        self.label_page.setObjectName("label_page")
        self.label_page.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        row_nav.addWidget(self.label_page)
        self.btn_next = QtWidgets.QPushButton("下一页", footer)
        self.btn_next.setObjectName("btn_next")
        self.btn_next.setProperty("ghost", True)
        row_nav.addWidget(self.btn_next)
        row_nav.addStretch(1)
        self.btn_preview_bg = QtWidgets.QPushButton("预览底色", footer)
        self.btn_preview_bg.setObjectName("btn_preview_bg")
        self.btn_preview_bg.setProperty("ghost", True)
        row_nav.addWidget(self.btn_preview_bg)
        self.btn_select_region = QtWidgets.QPushButton("框选文字", footer)
        self.btn_select_region.setObjectName("btn_select_region")
        self.btn_select_region.setProperty("ghost", True)
        self.btn_select_region.setCheckable(True)
        row_nav.addWidget(self.btn_select_region)
        card_layout.addWidget(footer)
        left_col.addWidget(self.preview_card, 1)
        body.addWidget(left, 1)

        # ---- 右侧参数面板（可滚动） ----
        scroll = QtWidgets.QScrollArea(central)
        scroll.setObjectName("right_scroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        # 正常宽度下右栏内容完全适配（见 _allow_compact_numeric_input）；
        # 若系统字体/DPI 异常放大，仍允许横向滚动而不是把右侧控件永久裁掉。
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        right = QtWidgets.QWidget(central)
        right.setObjectName("right_panel")
        right.setFixedWidth(410)
        right_col = QtWidgets.QVBoxLayout(right)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(8)
        right_col.addWidget(scroll, 1)
        body.addWidget(right)
        panel = QtWidgets.QWidget(scroll)
        scroll.setWidget(panel)
        self.panel = panel  # 右栏滚动内容容器（便于定位控件与测试断言）
        v = QtWidgets.QVBoxLayout(panel)
        v.setContentsMargins(2, 2, 6, 2)
        v.setSpacing(8)

        # ---- 右栏分组：按使用阶段分 6 组折叠（对齐 Rust 0.5.0 右栏重排） ----
        # 折叠状态读自 QSettings（键 panel/collapse，JSON，true=折叠），首次按默认策略；
        # 各分组折叠时只隐藏内容、不销毁控件，保住编辑器焦点/选区与列表悬浮态。
        # 旧版预设置底折叠的布局迁移也在读取时一次性完成（见 theme.load_panel_collapse_state）。
        collapse_state = load_panel_collapse_state()
        self.sections: dict[str, CollapsibleSection] = {}

        def add_section(key: str, title: str, default_collapsed: bool) -> CollapsibleSection:
            """按固定顺序创建折叠组，并把折叠态变化写回 QSettings。"""
            section = CollapsibleSection(
                title,
                panel,
                collapsed=collapse_state.get(key, default_collapsed),
                key=key,
            )
            section.set_collapse_callback(self._persist_collapse_state)
            v.addWidget(section)
            self.sections[key] = section
            return section

        # ① 预设（高频操作，置顶且默认展开）：下拉快捷切换 + 载入/保存按钮
        body_preset = add_section("preset", "预设", False).content_layout

        # ② 文本内容（默认展开）：对齐/缩进工具行 + 选区角色标记条 + 段落状态 + 编辑器
        body_text = add_section("text", "文本内容", False).content_layout

        # 排版工具按钮（「导入 docx」已移入 ⑤ 导入素材，统一导入入口）
        row_tools = QtWidgets.QHBoxLayout()
        self.btn_align_left = QtWidgets.QPushButton(panel)
        self.btn_align_left.setObjectName("btn_align_left")
        self.btn_center = QtWidgets.QPushButton(panel)
        self.btn_center.setObjectName("btn_center")
        self.btn_align_right = QtWidgets.QPushButton(panel)
        self.btn_align_right.setObjectName("btn_align_right")
        self.btn_indent = QtWidgets.QPushButton(panel)
        self.btn_indent.setObjectName("btn_indent")
        row_tools.addWidget(self.btn_align_left)
        row_tools.addWidget(self.btn_center)
        row_tools.addWidget(self.btn_align_right)
        row_tools.addWidget(self.btn_indent)
        row_tools.addStretch(1)
        body_text.addLayout(row_tools)

        # 选区角色标记条：仅当编辑器存在非空选区时显示（selectionChanged 驱动，
        # 见 main_window._update_mark_buttons）；无选区整条隐藏，避免无效点击。
        self.widget_marks = QtWidgets.QWidget(panel)
        self.widget_marks.setObjectName("widget_marks")
        row_marks = QtWidgets.QHBoxLayout(self.widget_marks)
        row_marks.setContentsMargins(0, 0, 0, 0)
        row_marks.setSpacing(6)
        self.btn_mark_print = QtWidgets.QPushButton(self.widget_marks)
        self.btn_mark_print.setObjectName("btn_mark_print")
        self.btn_mark_role1 = QtWidgets.QPushButton(self.widget_marks)
        self.btn_mark_role1.setObjectName("btn_mark_role1")
        self.btn_mark_role2 = QtWidgets.QPushButton(self.widget_marks)
        self.btn_mark_role2.setObjectName("btn_mark_role2")
        self.btn_mark_clear = QtWidgets.QPushButton(self.widget_marks)
        self.btn_mark_clear.setObjectName("btn_mark_clear")
        row_marks.addWidget(self.btn_mark_print)
        row_marks.addWidget(self.btn_mark_role1)
        row_marks.addWidget(self.btn_mark_role2)
        row_marks.addWidget(self.btn_mark_clear)
        row_marks.addStretch(1)
        body_text.addWidget(self.widget_marks)
        self.widget_marks.setVisible(False)

        # 段落状态提示行（段数 / 字数 / 选区字数，由 main_window 实时刷新）
        self.label_text = QtWidgets.QLabel(panel)
        self.label_text.setObjectName("label_text")
        self.label_text.setWordWrap(True)
        self.label_text.setProperty("hint", True)
        body_text.addWidget(self.label_text)

        self.textEdit = QtWidgets.QTextEdit(panel)
        self.textEdit.setObjectName("textEdit")
        # 文本输入区适当加大，便于一次录入大量文字
        self.textEdit.setMinimumHeight(120)
        self.textEdit.setMaximumHeight(200)
        body_text.addWidget(self.textEdit)

        # ③ 文字区域（N）：区域非空时展开（首次无区域则折叠，生成首个区域后自动展开，
        # 见 main_window._refresh_region_list）；group_regions 整体搬入，避免双标题
        body_regions = add_section("regions", "文字区域", True).content_layout

        # 框选文字区域（实验特性：手写 / 打印混排）
        self.group_regions = QtWidgets.QGroupBox(panel)
        self.group_regions.setObjectName("group_regions")
        gr = QtWidgets.QVBoxLayout(self.group_regions)
        self.label_regions_hint = QtWidgets.QLabel(self.group_regions)
        self.label_regions_hint.setWordWrap(True)
        self.label_regions_hint.setProperty("hint", True)
        gr.addWidget(self.label_regions_hint)
        self.region_list = QtWidgets.QListWidget(self.group_regions)
        self.region_list.setObjectName("region_list")
        self.region_list.setMinimumHeight(64)
        self.region_list.setMaximumHeight(120)
        gr.addWidget(self.region_list)
        row_region_btns = QtWidgets.QHBoxLayout()
        self.btn_region_delete = QtWidgets.QPushButton(self.group_regions)
        self.btn_region_delete.setObjectName("btn_region_delete")
        row_region_btns.addWidget(self.btn_region_delete)
        self.btn_region_clear = QtWidgets.QPushButton(self.group_regions)
        self.btn_region_clear.setObjectName("btn_region_clear")
        row_region_btns.addWidget(self.btn_region_clear)
        row_region_btns.addStretch(1)
        gr.addLayout(row_region_btns)
        body_regions.addWidget(self.group_regions)

        # ④ 笔迹角色（N，默认折叠）：group_roles 整体搬入
        body_roles = add_section("roles", "笔迹角色", True).content_layout

        # 笔迹角色管理（多角色手写槽位，动态高亮映射）
        self.group_roles = QtWidgets.QGroupBox(panel)
        self.group_roles.setObjectName("group_roles")
        gro = QtWidgets.QVBoxLayout(self.group_roles)
        self.label_roles_hint = QtWidgets.QLabel(self.group_roles)
        self.label_roles_hint.setWordWrap(True)
        self.label_roles_hint.setProperty("hint", True)
        gro.addWidget(self.label_roles_hint)
        self.role_list = QtWidgets.QListWidget(self.group_roles)
        self.role_list.setObjectName("role_list")
        self.role_list.setMinimumHeight(72)
        self.role_list.setMaximumHeight(130)
        gro.addWidget(self.role_list)
        row_role_btns = QtWidgets.QHBoxLayout()
        self.btn_role_add = QtWidgets.QPushButton(self.group_roles)
        self.btn_role_add.setObjectName("btn_role_add")
        row_role_btns.addWidget(self.btn_role_add)
        self.btn_role_edit = QtWidgets.QPushButton(self.group_roles)
        self.btn_role_edit.setObjectName("btn_role_edit")
        row_role_btns.addWidget(self.btn_role_edit)
        self.btn_role_del = QtWidgets.QPushButton(self.group_roles)
        self.btn_role_del.setObjectName("btn_role_del")
        row_role_btns.addWidget(self.btn_role_del)
        self.btn_role_manage = QtWidgets.QPushButton(self.group_roles)
        self.btn_role_manage.setObjectName("btn_role_manage")
        row_role_btns.addWidget(self.btn_role_manage)
        row_role_btns.addStretch(1)
        gro.addLayout(row_role_btns)
        body_roles.addWidget(self.group_roles)

        # ⑤ 导入素材（默认展开）：四个「导入文件」入口统一收拢，各配一句说明
        body_import = add_section("import", "导入素材", False).content_layout

        # (1) 待处理文本：Word 正文文本导入（原在文本内容组的对齐按钮行，属性名保持不变）
        self.btn_import_docx = QtWidgets.QPushButton(panel)
        self.btn_import_docx.setObjectName("btn_import_docx")
        body_import.addWidget(self.btn_import_docx)
        body_import.addWidget(
            _hint_label(panel, "导入为待处理文本，保留文档中的高亮 / 角色标记")
        )
        self.btn_import_markdown = QtWidgets.QPushButton(panel)
        self.btn_import_markdown.setObjectName("btn_import_markdown")
        self.btn_import_markdown.setText("导入 Markdown 正文文本 (.md)")
        body_import.addWidget(self.btn_import_markdown)
        body_import.addWidget(
            _hint_label(panel, "显式选择 Markdown 文件导入；公式本轮保留源码并提示，不自动探测")
        )

        # (2) 背景 / 底图（统一入口）与字体：标签 + 路径框 + 选择按钮 + 一句说明
        grid_file = QtWidgets.QGridLayout()
        grid_file.setColumnStretch(1, 1)
        grid_file.setHorizontalSpacing(6)
        grid_file.setVerticalSpacing(4)
        # 背景 / 底图：统一走「背景与底图」二级窗口
        self.label_bg = QtWidgets.QLabel(panel)
        grid_file.addWidget(self.label_bg, 0, 0)
        self.lineEdit_2 = QtWidgets.QLineEdit(panel)
        self.lineEdit_2.setObjectName("lineEdit_2")
        grid_file.addWidget(self.lineEdit_2, 0, 1)
        self.btn_choose_background = QtWidgets.QPushButton(panel)
        self.btn_choose_background.setObjectName("btn_choose_background")
        grid_file.addWidget(self.btn_choose_background, 0, 2)
        grid_file.addWidget(
            _hint_label(
                panel,
                "图片 / 多页图片 / PDF·Word 模板 / 内置素材 / 空白纸张，统一在「背景与底图」窗口选择",
            ),
            1, 1, 1, 2,
        )
        # 当前背景摘要（文档模板页数 / 空白纸张 DPI 等，只读）
        self.label_doc = QtWidgets.QLabel(panel)
        grid_file.addWidget(self.label_doc, 2, 0)
        self.lineEdit_14 = QtWidgets.QLineEdit(panel)
        self.lineEdit_14.setObjectName("lineEdit_14")
        self.lineEdit_14.setReadOnly(True)
        self.lineEdit_14.setPlaceholderText("当前背景摘要（如文档模板页数、空白纸张 DPI）")
        grid_file.addWidget(self.lineEdit_14, 2, 1, 1, 2)
        # 字体
        self.label_font = QtWidgets.QLabel(panel)
        grid_file.addWidget(self.label_font, 3, 0)
        self.lineEdit = QtWidgets.QLineEdit(panel)
        self.lineEdit.setObjectName("lineEdit")
        grid_file.addWidget(self.lineEdit, 3, 1)
        self.pushButton = QtWidgets.QPushButton(panel)
        self.pushButton.setObjectName("pushButton")
        grid_file.addWidget(self.pushButton, 3, 2)
        grid_file.addWidget(
            _hint_label(panel, "手写字体文件（.ttf/.ttc/.otf），留空则使用系统字体"),
            4, 1, 1, 2,
        )
        body_import.addLayout(grid_file)

        # ⑥ 笔迹仿真与版式（默认折叠）：文字颜色 + 排版参数 + 笔画扰动 + 写错字 + 边距
        body_sim = add_section("sim", "笔迹仿真与版式", True).content_layout

        # 文字颜色（#RRGGBB 十六进制）
        row_color = QtWidgets.QHBoxLayout()
        self.label_color = QtWidgets.QLabel(panel)
        row_color.addWidget(self.label_color)
        self.lineEdit_10 = QtWidgets.QLineEdit(panel)
        self.lineEdit_10.setObjectName("lineEdit_10")
        self.lineEdit_10.setMaximumWidth(96)
        self.lineEdit_10.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        row_color.addWidget(self.lineEdit_10)
        row_color.addStretch(1)
        body_sim.addLayout(row_color)

        # 排版参数
        self.group_layout = QtWidgets.QGroupBox(panel)
        gl = QtWidgets.QGridLayout(self.group_layout)
        self.label_head_val = QtWidgets.QLabel(self.group_layout)
        self.label_head_val.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        gl.addWidget(self.label_head_val, 0, 1)
        self.label_head_sigma = QtWidgets.QLabel(self.group_layout)
        self.label_head_sigma.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        gl.addWidget(self.label_head_sigma, 0, 3)
        self.label_word_spacing = QtWidgets.QLabel(self.group_layout)
        gl.addWidget(self.label_word_spacing, 1, 0)
        self.lineEdit_7 = QtWidgets.QLineEdit(self.group_layout)
        self.lineEdit_7.setObjectName("lineEdit_7")
        self.lineEdit_7.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        gl.addWidget(self.lineEdit_7, 1, 1)
        self.label_sigma_1 = QtWidgets.QLabel(self.group_layout)
        gl.addWidget(self.label_sigma_1, 1, 2)
        self.spinBox = NoWheelDoubleSpinBox(self.group_layout)
        self.spinBox.setObjectName("spinBox")
        gl.addWidget(self.spinBox, 1, 3)
        self.label_line_spacing = QtWidgets.QLabel(self.group_layout)
        gl.addWidget(self.label_line_spacing, 2, 0)
        self.lineEdit_8 = QtWidgets.QLineEdit(self.group_layout)
        self.lineEdit_8.setObjectName("lineEdit_8")
        self.lineEdit_8.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        gl.addWidget(self.lineEdit_8, 2, 1)
        self.label_sigma_2 = QtWidgets.QLabel(self.group_layout)
        gl.addWidget(self.label_sigma_2, 2, 2)
        self.spinBox_2 = NoWheelDoubleSpinBox(self.group_layout)
        self.spinBox_2.setObjectName("spinBox_2")
        gl.addWidget(self.spinBox_2, 2, 3)
        self.label_font_size = QtWidgets.QLabel(self.group_layout)
        gl.addWidget(self.label_font_size, 3, 0)
        self.lineEdit_9 = QtWidgets.QLineEdit(self.group_layout)
        self.lineEdit_9.setObjectName("lineEdit_9")
        self.lineEdit_9.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        gl.addWidget(self.lineEdit_9, 3, 1)
        self.label_sigma_3 = QtWidgets.QLabel(self.group_layout)
        gl.addWidget(self.label_sigma_3, 3, 2)
        self.spinBox_3 = NoWheelDoubleSpinBox(self.group_layout)
        self.spinBox_3.setObjectName("spinBox_3")
        gl.addWidget(self.spinBox_3, 3, 3)
        gl.setColumnStretch(1, 1)
        body_sim.addWidget(self.group_layout)

        # 格子对齐（背景原图像素坐标；仅主正文生效，覆盖普通流式排版）
        self.group_grid = QtWidgets.QGroupBox(panel)
        self.group_grid.setObjectName("group_grid")
        gg = QtWidgets.QGridLayout(self.group_grid)
        gg.setSpacing(6)
        self.checkBox_grid = QtWidgets.QCheckBox(self.group_grid)
        self.checkBox_grid.setObjectName("checkBox_grid")
        self.checkBox_grid.setChecked(False)
        gg.addWidget(self.checkBox_grid, 0, 0, 1, 4)

        def _grid_spin(name: str, label: str, tooltip: str, row: int, col: int) -> None:
            lbl = QtWidgets.QLabel(label, self.group_grid)
            spin = NoWheelDoubleSpinBox(self.group_grid)
            spin.setObjectName(name)
            spin.setDecimals(6)
            spin.setRange(0.0, 100000.0)
            spin.setSingleStep(1.0)
            spin.setToolTip(tooltip)
            lbl.setToolTip(tooltip)
            setattr(self, name, spin)
            gg.addWidget(lbl, row, col)
            gg.addWidget(spin, row, col + 1)

        _grid_spin("doubleSpinBox_grid_x0", "起点 X", "第 1 格左边界（背景原图像素，可为小数）", 1, 0)
        _grid_spin("doubleSpinBox_grid_y0", "起点 Y", "第 1 行格子顶边（背景原图像素，可为小数）", 1, 2)
        _grid_spin("doubleSpinBox_grid_cell_w", "格宽", "格宽 = 横向步进（相邻两字原点距离，背景原图像素）", 2, 0)
        _grid_spin("doubleSpinBox_grid_cell_h", "格高", "格子高，用于字形垂直居中；0 表示与行步进相同（背景原图像素）", 2, 2)
        _grid_spin("doubleSpinBox_grid_row_step", "行步进", "相邻两行格子顶边距离，含行间空隙（背景原图像素）", 3, 0)

        gg.addWidget(QtWidgets.QLabel("列数", self.group_grid), 4, 0)
        self.spinBox_grid_cols = NoWheelSpinBox(self.group_grid)
        self.spinBox_grid_cols.setObjectName("spinBox_grid_cols")
        self.spinBox_grid_cols.setRange(0, 500)
        self.spinBox_grid_cols.setSpecialValueText("自动")
        self.spinBox_grid_cols.setToolTip("每行格数；0 = 自动按画布宽度推算，上限 500")
        gg.addWidget(self.spinBox_grid_cols, 4, 1)
        gg.addWidget(QtWidgets.QLabel("行数", self.group_grid), 4, 2)
        self.spinBox_grid_rows = NoWheelSpinBox(self.group_grid)
        self.spinBox_grid_rows.setObjectName("spinBox_grid_rows")
        self.spinBox_grid_rows.setRange(0, 500)
        self.spinBox_grid_rows.setSpecialValueText("自动")
        self.spinBox_grid_rows.setToolTip("每页可用行数；0 = 自动按画布高度推算，上限 500")
        gg.addWidget(self.spinBox_grid_rows, 4, 3)

        row_grid_actions = QtWidgets.QHBoxLayout()
        self.checkBox_grid_center = QtWidgets.QCheckBox("格内居中", self.group_grid)
        self.checkBox_grid_center.setObjectName("checkBox_grid_center")
        self.checkBox_grid_center.setChecked(True)
        self.checkBox_grid_center.setToolTip("开：字形按实际尺寸在格内横纵居中；关：贴格子左边界落笔")
        row_grid_actions.addWidget(self.checkBox_grid_center)
        row_grid_actions.addStretch(1)
        self.btn_detect_grid = QtWidgets.QPushButton("按背景识别格子", self.group_grid)
        self.btn_detect_grid.setObjectName("btn_detect_grid")
        self.btn_detect_grid.setToolTip("根据当前背景图片自动识别等距稿纸格子；失败时请手填参数")
        row_grid_actions.addWidget(self.btn_detect_grid)
        gg.addLayout(row_grid_actions, 5, 0, 1, 4)

        row_grid_actions2 = QtWidgets.QHBoxLayout()
        self.btn_calibrate_grid = QtWidgets.QPushButton("校准排版", self.group_grid)
        self.btn_calibrate_grid.setObjectName("btn_calibrate_grid")
        self.btn_calibrate_grid.setToolTip(
            "按识别出的格子推荐字号并启用格子对齐；多页模板各页格线起点不同时自动写入逐页上边距"
        )
        row_grid_actions2.addWidget(self.btn_calibrate_grid)
        self.btn_generate_grid_regions = QtWidgets.QPushButton("生成文字区域", self.group_grid)
        self.btn_generate_grid_regions.setObjectName("btn_generate_grid_regions")
        self.btn_generate_grid_regions.setToolTip(
            "按当前格子参数批量生成文字区域：每格一个适合作文纸/表格填空，每行一个适合整行书写"
        )
        row_grid_actions2.addWidget(self.btn_generate_grid_regions)
        self.combo_grid_granularity = QtWidgets.QComboBox(self.group_grid)
        self.combo_grid_granularity.setObjectName("combo_grid_granularity")
        self.combo_grid_granularity.addItems(["每格一个", "每行一个"])
        self.combo_grid_granularity.setToolTip("生成文字区域的粒度：每格一个 / 每行一个")
        row_grid_actions2.addWidget(self.combo_grid_granularity)
        row_grid_actions2.addStretch(1)
        gg.addLayout(row_grid_actions2, 6, 0, 1, 4)

        self.label_grid_info = QtWidgets.QLabel(self.group_grid)
        self.label_grid_info.setObjectName("label_grid_info")
        self.label_grid_info.setWordWrap(True)
        self.label_grid_info.setProperty("hint", True)
        self.label_grid_info.setText("未启用格子对齐")
        gg.addWidget(self.label_grid_info, 7, 0, 1, 4)
        gg.addWidget(
            _hint_label(
                self.group_grid,
                "坐标、格宽、格高、行步进均为背景原图像素（预览降采样时自动等比缩放）。"
                "启用后按行列落格，字距/行距扰动与页边距在此模式下不参与；框选区域不继承格子。"
                "「校准排版」按格高推荐字号并启用格子对齐；多页模板首页带页眉时可写入逐页上边距。",
            ),
            8,
            0,
            1,
            4,
        )
        gg.setColumnStretch(1, 1)
        gg.setColumnStretch(3, 1)
        body_sim.addWidget(self.group_grid)

        # SDT 轨迹渲染（实验，默认关闭；便携包随附内置轨迹包，也支持自定义包）
        self.group_sdt = QtWidgets.QGroupBox(panel)
        self.group_sdt.setObjectName("group_sdt")
        gs = QtWidgets.QGridLayout(self.group_sdt)
        gs.setSpacing(6)
        self.checkBox_sdt = QtWidgets.QCheckBox("启用 SDT 轨迹渲染（实验）", self.group_sdt)
        self.checkBox_sdt.setObjectName("checkBox_sdt")
        self.checkBox_sdt.setChecked(False)
        self.checkBox_sdt.setToolTip("仅替换手写汉字的字形绘制；未覆盖字符、英文数字、打印体回退字体轮廓")
        gs.addWidget(self.checkBox_sdt, 0, 0, 1, 3)
        self.lineEdit_sdt_pack = QtWidgets.QLineEdit(self.group_sdt)
        self.lineEdit_sdt_pack.setObjectName("lineEdit_sdt_pack")
        bundled_sdt = bundled_sdt_pack_path()
        if bundled_sdt:
            self.lineEdit_sdt_pack.setText(bundled_sdt)
        self.lineEdit_sdt_pack.setPlaceholderText("轨迹包路径（默认使用便携包内置的 sdt_trajectories.zip）")
        self.lineEdit_sdt_pack.setToolTip(
            "zip 内为 <码点>.npy（如 4e00.npy），或目录内同样布局。"
            "便携版默认使用 assets/sdt_trajectories.zip；也可点击“选择…”或直接填写自定义包路径。"
        )
        gs.addWidget(self.lineEdit_sdt_pack, 1, 0, 1, 2)
        self.pushButton_sdt_pack = QtWidgets.QPushButton("选择…", self.group_sdt)
        self.pushButton_sdt_pack.setObjectName("pushButton_sdt_pack")
        gs.addWidget(self.pushButton_sdt_pack, 1, 2)
        gs.addWidget(
            _hint_label(
                self.group_sdt,
                "实验且默认关闭。便携包已附带内置轨迹包，可直接勾选启用；也可改用自定义 zip 或目录。"
                "单独运行未携带 assets/ 的 exe 时，需另行选择轨迹包。",
            ),
            2,
            0,
            1,
            3,
        )
        gs.setColumnStretch(0, 1)
        body_sim.addWidget(self.group_sdt)

        # 墨迹级后处理（实验，默认关闭；范围 0~1）
        self.group_ink = QtWidgets.QGroupBox(panel)
        self.group_ink.setObjectName("group_ink")
        gi = QtWidgets.QGridLayout(self.group_ink)
        gi.setSpacing(6)
        self.checkBox_ink = QtWidgets.QCheckBox("启用墨迹级后处理（实验）", self.group_ink)
        self.checkBox_ink.setObjectName("checkBox_ink")
        self.checkBox_ink.setChecked(False)
        self.checkBox_ink.setToolTip("弹性形变、逐行浓淡、干笔飞白；打印体不参与，固定 seed 可复现")
        gi.addWidget(self.checkBox_ink, 0, 0, 1, 3)

        def _ink_spin(name: str, label: str, value: float, tooltip: str, row: int) -> None:
            lbl = QtWidgets.QLabel(label, self.group_ink)
            spin = NoWheelDoubleSpinBox(self.group_ink)
            spin.setObjectName(name)
            spin.setDecimals(6)
            spin.setRange(0.0, 1.0)
            spin.setSingleStep(0.05)
            spin.setValue(value)
            spin.setToolTip(tooltip)
            lbl.setToolTip(tooltip)
            setattr(self, name, spin)
            gi.addWidget(lbl, row, 0, 1, 2)
            gi.addWidget(spin, row, 2)

        _ink_spin("doubleSpinBox_ink_elasticity", "弹性形变", 1.0, "0~1；1.0 对应约 0.003em 的平滑位移", 1)
        _ink_spin("doubleSpinBox_ink_density", "墨色浓淡", 0.30, "0~1；按连续墨迹行施加缓慢浓淡变化", 2)
        _ink_spin("doubleSpinBox_ink_dry_probability", "飞白概率", 0.60, "0~1；按行触发干笔飞白的概率", 3)
        _ink_spin("doubleSpinBox_ink_dry_opacity", "飞白最低不透明度", 0.55, "0~1；飞白处最低 alpha 覆盖率", 4)
        gi.addWidget(
            _hint_label(self.group_ink, "实验且默认关闭。关闭时走旧渲染路径逐像素不变；打印体区域不参与后处理。"),
            5,
            0,
            1,
            3,
        )
        gi.setColumnStretch(1, 1)
        body_sim.addWidget(self.group_ink)

        # 笔画扰动
        self.group_perturb = QtWidgets.QGroupBox(panel)
        gp = QtWidgets.QGridLayout(self.group_perturb)
        self.label_perturb_x = QtWidgets.QLabel(self.group_perturb)
        gp.addWidget(self.label_perturb_x, 0, 0)
        self.spinBox_5 = NoWheelDoubleSpinBox(self.group_perturb)
        self.spinBox_5.setObjectName("spinBox_5")
        gp.addWidget(self.spinBox_5, 0, 1)
        self.label_perturb_y = QtWidgets.QLabel(self.group_perturb)
        gp.addWidget(self.label_perturb_y, 1, 0)
        self.spinBox_4 = NoWheelDoubleSpinBox(self.group_perturb)
        self.spinBox_4.setObjectName("spinBox_4")
        gp.addWidget(self.spinBox_4, 1, 1)
        for sb in (self.spinBox, self.spinBox_2, self.spinBox_3, self.spinBox_4, self.spinBox_5):
            sb.setDecimals(4)
            sb.setRange(0.0, 1000000.0)
            sb.setSingleStep(0.5)
        # 显式写入基线的实际默认扰动（字距/行距/字号 σ=2，笔画偏移 σ=4）；
        # 不再依赖空文本回退或 setProperty，避免首启显示值与实际采集值不一致。
        for sb, default in (
            (self.spinBox, 2.0),
            (self.spinBox_2, 2.0),
            (self.spinBox_3, 2.0),
            (self.spinBox_4, 4.0),
            (self.spinBox_5, 4.0),
        ):
            sb.setValue(default)
        self.label_perturb_theta = QtWidgets.QLabel(self.group_perturb)
        gp.addWidget(self.label_perturb_theta, 2, 0)
        self.doubleSpinBox_6 = NoWheelDoubleSpinBox(self.group_perturb)
        self.doubleSpinBox_6.setObjectName("doubleSpinBox_6")
        self.doubleSpinBox_6.setSingleStep(0.01)
        self.doubleSpinBox_6.setDecimals(6)
        self.doubleSpinBox_6.setProperty("value", 0.05)
        self.doubleSpinBox_6.setRange(0.0, 1000.0)
        gp.addWidget(self.doubleSpinBox_6, 2, 1)
        gp.setColumnStretch(1, 1)
        body_sim.addWidget(self.group_perturb)

        # 写错字：错字率（0~30%）+ 重写方式 + 涂改方式
        self.group_miswrite = QtWidgets.QGroupBox(panel)
        gmw = QtWidgets.QGridLayout(self.group_miswrite)
        gmw.setSpacing(6)
        self.label_miswrite_rate = QtWidgets.QLabel(self.group_miswrite)
        gmw.addWidget(self.label_miswrite_rate, 0, 0)
        self.miswrite_rate_slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal, self.group_miswrite)
        self.miswrite_rate_slider.setObjectName("miswrite_rate_slider")
        self.miswrite_rate_slider.setRange(0, 100000)  # 0~100%，步进 0.001%
        self.miswrite_rate_slider.setValue(0)
        gmw.addWidget(self.miswrite_rate_slider, 0, 1)
        self.label_miswrite_rate_value = QtWidgets.QLabel(self.group_miswrite)
        self.label_miswrite_rate_value.setObjectName("label_miswrite_rate_value")
        self.label_miswrite_rate_value.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.label_miswrite_rate_value.setMinimumWidth(40)
        gmw.addWidget(self.label_miswrite_rate_value, 0, 2)
        self.label_miswrite_mode = QtWidgets.QLabel(self.group_miswrite)
        gmw.addWidget(self.label_miswrite_mode, 1, 0)
        self.miswrite_mode_combo = QtWidgets.QComboBox(self.group_miswrite)
        self.miswrite_mode_combo.setObjectName("miswrite_mode_combo")
        gmw.addWidget(self.miswrite_mode_combo, 1, 1, 1, 2)
        self.label_miswrite_style = QtWidgets.QLabel(self.group_miswrite)
        gmw.addWidget(self.label_miswrite_style, 2, 0)
        self.miswrite_style_combo = QtWidgets.QComboBox(self.group_miswrite)
        self.miswrite_style_combo.setObjectName("miswrite_style_combo")
        gmw.addWidget(self.miswrite_style_combo, 2, 1, 1, 2)
        gmw.setColumnStretch(1, 1)
        body_sim.addWidget(self.group_miswrite)

        # 边距：位置式布局——上/下/左/右输入框环绕中心“边距”，位置即含义
        self.group_margin = QtWidgets.QGroupBox(panel)
        gm = QtWidgets.QGridLayout(self.group_margin)
        gm.setSpacing(6)
        self.lineEdit_3 = QtWidgets.QLineEdit(self.group_margin)  # 上
        self.lineEdit_3.setObjectName("lineEdit_3")
        self.lineEdit_3.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lineEdit_4 = QtWidgets.QLineEdit(self.group_margin)  # 下
        self.lineEdit_4.setObjectName("lineEdit_4")
        self.lineEdit_4.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lineEdit_5 = QtWidgets.QLineEdit(self.group_margin)  # 左
        self.lineEdit_5.setObjectName("lineEdit_5")
        self.lineEdit_5.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lineEdit_6 = QtWidgets.QLineEdit(self.group_margin)  # 右
        self.lineEdit_6.setObjectName("lineEdit_6")
        self.lineEdit_6.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.label_margin_center = QtWidgets.QLabel(self.group_margin)
        self.label_margin_center.setObjectName("label_margin_center")
        self.label_margin_center.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        # 样式走 QSS 的 QLabel[accent="true"]（颜色来自主题 token，不再内联硬编码）
        self.label_margin_center.setProperty("accent", True)
        gm.addWidget(self.lineEdit_3, 0, 1)
        gm.addWidget(self.lineEdit_5, 1, 0)
        gm.addWidget(self.label_margin_center, 1, 1)
        gm.addWidget(self.lineEdit_6, 1, 2)
        gm.addWidget(self.lineEdit_4, 2, 1)
        gm.setColumnStretch(0, 1)
        gm.setColumnStretch(2, 1)
        # 边界提示（仅预览）：开关 + 提示颜色 #RRGGBB
        row_bounds = QtWidgets.QHBoxLayout()
        self.checkBox_bounds = QtWidgets.QCheckBox(self.group_margin)
        self.checkBox_bounds.setObjectName("checkBox_bounds")
        self.checkBox_bounds.setChecked(False)
        row_bounds.addWidget(self.checkBox_bounds)
        self.lineEdit_13 = QtWidgets.QLineEdit(self.group_margin)
        self.lineEdit_13.setObjectName("lineEdit_13")
        self.lineEdit_13.setMaximumWidth(96)
        self.lineEdit_13.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        row_bounds.addWidget(self.lineEdit_13)
        row_bounds.addStretch(1)
        gm.addLayout(row_bounds, 3, 0, 1, 3)
        body_sim.addWidget(self.group_margin)

        # ① 预设控件（填充到顶部已创建的分组）：下拉快捷切换 + 载入/保存按钮
        row_preset = QtWidgets.QHBoxLayout()
        self.label_preset = QtWidgets.QLabel(panel)
        row_preset.addWidget(self.label_preset)
        self.combo_preset = NoWheelComboBox(panel)
        self.combo_preset.setObjectName("combo_preset")
        self.combo_preset.setMinimumWidth(90)
        row_preset.addWidget(self.combo_preset, 1)
        self.pushButton_6 = QtWidgets.QPushButton(panel)
        self.pushButton_6.setObjectName("pushButton_6")
        row_preset.addWidget(self.pushButton_6)
        self.pushButton_4 = QtWidgets.QPushButton(panel)
        self.pushButton_4.setObjectName("pushButton_4")
        row_preset.addWidget(self.pushButton_4)
        body_preset.addLayout(row_preset)

        # 面板底部留伸缩空间：全部折叠时组头紧凑排列，不被均分拉高
        v.addStretch(1)

        # 预览 / 导出：固定在右栏底部的大号主操作区
        self.action_bar = QtWidgets.QFrame(right)
        self.action_bar.setObjectName("action_bar")
        row_btn = QtWidgets.QHBoxLayout(self.action_bar)
        row_btn.setContentsMargins(2, 8, 2, 0)
        row_btn.setSpacing(8)
        self.pushButton_3 = QtWidgets.QPushButton(self.action_bar)
        self.pushButton_3.setObjectName("pushButton_3")
        self.pushButton_3.setProperty("secondary", True)
        self.pushButton_3.setMinimumHeight(38)
        row_btn.addWidget(self.pushButton_3, 1)
        self.pushButton_5 = QtWidgets.QPushButton(self.action_bar)
        self.pushButton_5.setObjectName("pushButton_5")
        self.pushButton_5.setProperty("secondary", True)
        self.pushButton_5.setMinimumHeight(38)
        row_btn.addWidget(self.pushButton_5, 1)
        self.pushButton_7 = QtWidgets.QPushButton(self.action_bar)
        self.pushButton_7.setObjectName("pushButton_7")
        self.pushButton_7.setProperty("primary", True)
        self.pushButton_7.setMinimumHeight(38)
        row_btn.addWidget(self.pushButton_7, 1)
        right_col.addWidget(self.action_bar)

        # 右栏宽度固定 400px（视口约 390px）。数值框默认按范围最大值的完整
        # 位数计算最小宽度，排版/格子两组会把内容撑到 600px 以上；统一允许
        # 水平收缩，并让两组的值输入列共同参与拉伸，避免右侧 σ/坐标框被裁掉。
        for widget in (
            self.spinBox, self.spinBox_2, self.spinBox_3,
            self.doubleSpinBox_grid_x0, self.doubleSpinBox_grid_y0,
            self.doubleSpinBox_grid_cell_w, self.doubleSpinBox_grid_cell_h,
            self.doubleSpinBox_grid_row_step,
            self.spinBox_grid_cols, self.spinBox_grid_rows,
        ):
            _allow_compact_numeric_input(widget)
        gl.setColumnStretch(1, 1)
        gl.setColumnStretch(3, 1)

        # ---- 底部状态栏按钮（由主窗口挂到 QMainWindow.statusBar()） ----
        # 标题行的「ℹ️ 关于」已移除：版本 + 关于与更新收进状态栏左侧，
        # 主题切换（跟随系统 / 浅色 / 深色）放在状态栏右侧；属性名 btn_about 保留。
        self.btn_about = QtWidgets.QPushButton("关于与更新", Form)
        self.btn_about.setObjectName("btn_about")
        self.btn_about.setProperty("link", True)
        self.btn_about.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_about.setToolTip("查看软件版本、开源仓库及更新")

        self.btn_theme = QtWidgets.QPushButton("跟随系统", Form)
        self.btn_theme.setObjectName("btn_theme")
        self.btn_theme.setProperty("link", True)
        self.btn_theme.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_theme.setToolTip("切换界面主题：跟随系统 → 浅色 → 深色")


        # 主题统一在 QApplication 层应用（调色板 + QSS），不在主窗口上留组件级样式表
        # 副本：否则组件级样式表会遮蔽 app 级主题更新，系统深浅色切换时已打开的
        # 主窗口不会刷新。app 尚未套用主题（如直接构造窗口）时在这里补一次 app 级应用。
        app = QtWidgets.QApplication.instance()
        if app is not None and not app.styleSheet() and not Form.styleSheet():
            apply_theme(app)
        self.retranslateUi(Form)
        QtCore.QMetaObject.connectSlotsByName(Form)

    # ------------------------------------------------------------------
    # 右栏折叠状态持久化
    # ------------------------------------------------------------------
    def _persist_collapse_state(self, _collapsed: bool | None = None) -> None:
        """把六组折叠状态写回 QSettings（键 panel/collapse，JSON，true=折叠）。"""
        save_panel_collapse_state(
            {key: section.is_collapsed() for key, section in self.sections.items()}
        )

    def retranslateUi(self, Form):
        _translate = QtCore.QCoreApplication.translate
        Form.setWindowTitle(_translate("Form", "手写模拟器"))
        self.btn_prev.setText("上一页")
        self.btn_next.setText("下一页")
        self.btn_preview_bg.setText("预览底色")
        self.btn_select_region.setText("框选文字")
        self.btn_select_region.setToolTip(
            "勾选后在预览图上按住鼠标拖出矩形，松开后输入该区域的文字\n"
            "（可独立选择手写体 / 打印体，实现混排）"
        )
        self.group_regions.setTitle("手写 / 打印混排")
        self.label_regions_hint.setText(
            "点「框选文字」后在预览图上拖出矩形，即可为框内文字单独设置字体与样式。"
            "单击列表项可调整边框，双击可编辑文字；悬浮列表项会在预览图上高亮对应区域。"
        )
        self.btn_region_delete.setText("删除选中")
        self.btn_region_clear.setText("清空")
        self.label_page.setText("第 1 / 1 页")
        self.label_text.setText(_translate("Form", "待处理文本"))
        self.btn_align_left.setText("左对齐")
        self.btn_center.setText("居中")
        self.btn_align_right.setText("右对齐")
        self.btn_indent.setText("首行缩进")
        self.btn_import_docx.setText(_translate("Form", "导入 Word 正文文本 (.docx)"))
        self.textEdit.setPlaceholderText(_translate(
            "Form",
            "请输入文本内容，支持多行。\n",
        ))
        self.label_font.setText(_translate("Form", "字体"))
        self.pushButton.setText(_translate("Form", "选择"))
        self.label_bg.setText(_translate("Form", "背景 / 底图"))
        self.btn_choose_background.setText(_translate("Form", "选择背景…"))
        self.btn_choose_background.setToolTip(
            "打开「背景与底图」窗口：本地图片 / 多页图片 / PDF·Word 页面模板 / "
            "内置素材 / 空白纸张"
        )
        self.label_doc.setText(_translate("Form", "当前模板"))
        self.label_color.setText(_translate("Form", "文字颜色"))
        self.lineEdit_10.setText("#000000")
        self.lineEdit_10.setPlaceholderText("#000000")
        self.label_preset.setText(_translate("Form", "预设"))
        self.pushButton_6.setText(_translate("Form", "载入预设"))
        self.pushButton_4.setText(_translate("Form", "保存预设"))
        self.group_layout.setTitle(_translate("Form", "排版参数"))
        self.label_head_val.setText(_translate("Form", "数值"))
        self.label_head_sigma.setText(_translate("Form", "扰动 σ"))
        self.label_word_spacing.setText(_translate("Form", "字水平间距"))
        self.lineEdit_7.setPlaceholderText("5")
        self.label_sigma_1.setText("σ")
        self.label_line_spacing.setText(_translate("Form", "字竖直间距"))
        self.lineEdit_8.setPlaceholderText("48")
        self.label_sigma_2.setText("σ")
        self.label_font_size.setText(_translate("Form", "字体大小"))
        self.lineEdit_9.setPlaceholderText("36")
        self.label_sigma_3.setText("σ")
        self.group_perturb.setTitle(_translate("Form", "笔画扰动"))
        self.label_perturb_x.setText(_translate("Form", "水平笔画位移"))
        self.label_perturb_y.setText(_translate("Form", "竖直笔画位移"))
        self.label_perturb_theta.setText(_translate("Form", "笔画旋转"))
        self.group_margin.setTitle(_translate("Form", "边距"))
        self.label_margin_center.setText(_translate("Form", "边距"))
        self.checkBox_bounds.setText(_translate("Form", "边界提示(仅预览)"))
        self.lineEdit_13.setText("#4ca6a6")
        self.lineEdit_13.setPlaceholderText("#4ca6a6")
        self.lineEdit_3.setPlaceholderText("30")
        self.lineEdit_4.setPlaceholderText("30")
        self.lineEdit_5.setPlaceholderText("30")
        self.lineEdit_6.setPlaceholderText("30")
        self.pushButton_3.setText(_translate("Form", "预览"))
        self.pushButton_5.setText(_translate("Form", "导出"))
        self.pushButton_7.setText(_translate("Form", "导出 PDF"))
        self.group_miswrite.setTitle(_translate("Form", "写错字"))
        self.label_miswrite_rate.setText(_translate("Form", "错字率"))
        self.miswrite_rate_slider.setToolTip(_translate("Form", "0~30%"))
        self.label_miswrite_mode.setText(_translate("Form", "重写方式"))
        self.miswrite_mode_combo.addItems(["右上方重写", "后文重写"])
        self.label_miswrite_style.setText(_translate("Form", "涂改方式"))
        self.miswrite_style_combo.addItems(["单横线", "双横线", "斜线", "叉号"])
        self.group_roles.setTitle(_translate("Form", "字体 / 颜色 / 扰动"))
        self.label_roles_hint.setText(_translate("Form", "动态映射：Word 中首次出现的背景色→手写角色1，次出现→手写角色2… 在此调整各角色字体/颜色/扰动。"))
        self.btn_role_add.setText(_translate("Form", "新增"))
        self.btn_role_edit.setText(_translate("Form", "编辑"))
        self.btn_role_del.setText(_translate("Form", "删除"))
        self.btn_role_manage.setText(_translate("Form", "管理…"))
        self.btn_mark_print.setText(_translate("Form", "设为打印"))
        self.btn_mark_print.setToolTip(_translate("Form", "将选中文字设为打印体（灰底）"))
        self.btn_mark_role1.setText(_translate("Form", "角色1 黄"))
        self.btn_mark_role1.setToolTip(_translate("Form", "设为手写角色1（黄底）"))
        self.btn_mark_role2.setText(_translate("Form", "角色2 绿"))
        self.btn_mark_role2.setToolTip(_translate("Form", "设为手写角色2（绿底）"))
        self.btn_mark_clear.setText(_translate("Form", "清除标记"))
        self.btn_mark_clear.setToolTip(_translate("Form", "清除选中文字的角色标记，回到默认手写"))
        self.group_grid.setTitle("格子对齐")
        self.checkBox_grid.setText("启用格子对齐（按稿纸格子一行一列落笔）")
        self.group_sdt.setTitle("SDT 轨迹渲染（实验）")
        self.group_ink.setTitle("墨迹后处理（实验）")
