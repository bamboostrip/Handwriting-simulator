"""手动框选：在模板页上直接画「文本框」或「横线」。

自动识别（方格 / 横线 / 高亮）覆盖不了所有版式——封面的签名处、表格外的
空白段落、只有文字没有格线的页面，都需要人工指一下位置。本对话框把整页
按可用空间缩放显示，拖拽即可画：

- **文本框**：拖出一个矩形，应用后成为一个可写段落区域（区域内自动换行）；
- **横线**：沿一条假想的书写基线左右拖，生成**单行**书写区域（区域底部即基线，
  行高可调，默认取该页识别出的行带高度 / 行距）。

画好的标注会随模板页一起保存（同一页复制时会各自带走一份），
点选后可删除，也可以用「撤销」「清空」。

坐标一律存**背景图原始像素**，与预览缩放无关——和 ``TextRegion`` 的约定一致。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image
from PyQt6 import QtCore, QtGui, QtWidgets

# 每个框一个颜色：既用于画布/列表的标识，也作为该框手写的墨色，
# 这样一页上多个框一眼能分清，导出的字也是分色的。
MANUAL_PALETTE: tuple[str, ...] = (
    "#111111",  # 墨黑
    "#1f6feb",  # 蓝
    "#c62828",  # 红
    "#2e7d32",  # 绿
    "#ef6c00",  # 橙
    "#6a1b9a",  # 紫
    "#00838f",  # 青
    "#5d4037",  # 棕
)


def color_for(index: int) -> str:
    return MANUAL_PALETTE[index % len(MANUAL_PALETTE)]


# 新建标注的最小尺寸（原始像素），防止误点产生 0 尺寸区域
_MIN_BOX = 8
_MIN_LINE_W = 20
# 画布最多解码到这么宽（再大对齐精度也没用，只会吃内存）
_MAX_DECODE_WIDTH = 1600


def _page_pixmap(path: str) -> tuple[QtGui.QPixmap, tuple[int, int]]:
    """按显示需要解码整页（返回绘制用 QPixmap 与原始像素尺寸）。

    原始像素尺寸用于坐标换算，必须来自文件本身而不是缩放后的图。
    """
    try:
        with Image.open(path) as image:
            size = image.size
    except Exception:  # noqa: BLE001 - 读不出尺寸时退回 QImageReader
        reader = QtGui.QImageReader(str(path))
        size = (reader.size().width(), reader.size().height())
    reader = QtGui.QImageReader(str(path))
    reader.setAutoTransform(True)
    if size[0] > _MAX_DECODE_WIDTH:
        scale = _MAX_DECODE_WIDTH / size[0]
        reader.setScaledSize(
            QtCore.QSize(
                _MAX_DECODE_WIDTH, max(1, round(size[1] * scale))
            )
        )
    image = reader.read()
    pixmap = QtGui.QPixmap.fromImage(image) if not image.isNull() else QtGui.QPixmap()
    return pixmap, (int(size[0]), int(size[1]))


class PageCanvas(QtWidgets.QWidget):
    """整页画布：显示底图 + 已有标注，支持拖拽新建 / 点选 / 删除。

    画布在可用空间内等比居中显示整页，所有鼠标坐标都换算回原始像素，
    这样窗口怎么缩放都不影响标注精度。
    """

    items_changed = QtCore.pyqtSignal()
    selection_changed = QtCore.pyqtSignal(int)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.CrossCursor)
        # 画布尺寸 = 原图尺寸 × 缩放；外层 QScrollArea 负责滚动，放大后仍能看清一格的边界
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed
        )
        self._zoom = 0.35

        self._pixmap = QtGui.QPixmap()
        self._page_size: tuple[int, int] = (0, 0)
        self._items: list[dict] = []
        self._grid: object | None = None
        self._mode = "box"          # box | line
        self._line_height = 60
        self._selected = -1
        self._press: QtCore.QPointF | None = None   # 原始像素坐标
        self._current: QtCore.QPointF | None = None
        # 拖动已有标注：命中序号 + 起点快照（-1 表示这次是新建）
        self._drag_index = -1
        self._drag_origin: dict | None = None
        self._drag_moved = False

    # ------------------------------------------------------------------
    # 外部接口
    # ------------------------------------------------------------------
    def load_page(self, path: str) -> bool:
        pixmap, size = _page_pixmap(path)
        self._pixmap = pixmap
        self._page_size = size
        self._apply_zoom()
        self.update()
        return not pixmap.isNull()

    # ---- 缩放 ----
    def fit_zoom(self, viewport: QtCore.QSize) -> float:
        """整页塞进可视区域的缩放比例。"""
        page_w, page_h = self._page_size
        if not page_w or not page_h or viewport.width() <= 0:
            return self._zoom
        return min(viewport.width() / page_w, viewport.height() / page_h)

    def zoom(self) -> float:
        return self._zoom

    def set_zoom(self, zoom: float) -> None:
        self._zoom = min(max(float(zoom), 0.05), 4.0)
        self._apply_zoom()
        self.update()

    def _apply_zoom(self) -> None:
        page_w, page_h = self._page_size
        if not page_w or not page_h:
            return
        self.setFixedSize(
            max(1, int(round(page_w * self._zoom))),
            max(1, int(round(page_h * self._zoom))),
        )

    def set_items(self, items: list[dict]) -> None:
        self._items = [dict(item) for item in items]
        self._selected = -1
        self.selection_changed.emit(-1)
        self.update()

    def items(self) -> list[dict]:
        return [dict(item) for item in self._items]

    def set_grid(self, grid: object | None) -> None:
        """叠加自动识别出的格线，方便对齐手画的位置。"""
        self._grid = grid
        self.update()

    def set_mode(self, mode: str) -> None:
        self._mode = "line" if mode == "line" else "box"
        self.setCursor(
            QtCore.Qt.CursorShape.CrossCursor
            if self._mode == "box"
            else QtCore.Qt.CursorShape.SizeVerCursor
        )
        self.update()

    def set_line_height(self, height: int) -> None:
        self._line_height = max(6, int(height))

    def selected_index(self) -> int:
        return self._selected

    def select(self, index: int) -> None:
        """外部（右侧文字列表）选中某个标注。"""
        if index == self._selected:
            return
        self._selected = index if 0 <= index < len(self._items) else -1
        self.selection_changed.emit(self._selected)
        self.update()

    def set_text(self, index: int, text: str) -> None:
        """把框内文字写回标注（不触发重绘：画布不显示文字）。"""
        if 0 <= index < len(self._items):
            self._items[index]["text"] = text

    def item_at(self, index: int) -> dict | None:
        if 0 <= index < len(self._items):
            return dict(self._items[index])
        return None

    def remove_selected(self) -> None:
        if 0 <= self._selected < len(self._items):
            del self._items[self._selected]
            self._selected = -1
            self.selection_changed.emit(-1)
            self.items_changed.emit()
            self.update()

    def undo(self) -> None:
        if self._items:
            self._items.pop()
            self._selected = -1
            self.selection_changed.emit(-1)
            self.items_changed.emit()
            self.update()

    def clear(self) -> None:
        if self._items:
            self._items.clear()
            self._selected = -1
            self.selection_changed.emit(-1)
            self.items_changed.emit()
            self.update()

    # ------------------------------------------------------------------
    # 坐标换算：原始像素 <-> 控件坐标
    # ------------------------------------------------------------------
    def _view_rect(self) -> QtCore.QRectF:
        """画布控件本身就是页面（尺寸已按缩放固定），不做信箱式留边。"""
        if self._pixmap.isNull():
            return QtCore.QRectF()
        return QtCore.QRectF(self.rect())

    def _scale(self) -> tuple[float, float]:
        view = self._view_rect()
        page_w, page_h = self._page_size
        if view.isEmpty() or not page_w or not page_h:
            return 0.0, 0.0
        return view.width() / page_w, view.height() / page_h

    def to_page(self, point: QtCore.QPointF) -> QtCore.QPointF:
        view = self._view_rect()
        sx, sy = self._scale()
        if not sx or not sy:
            return QtCore.QPointF(0, 0)
        page_w, page_h = self._page_size
        x = (point.x() - view.x()) / sx
        y = (point.y() - view.y()) / sy
        return QtCore.QPointF(
            min(max(x, 0.0), float(page_w)), min(max(y, 0.0), float(page_h))
        )

    def _map_rect(self, x: float, y: float, w: float, h: float) -> QtCore.QRectF:
        view = self._view_rect()
        sx, sy = self._scale()
        return QtCore.QRectF(view.x() + x * sx, view.y() + y * sy, w * sx, h * sy)

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------
    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), self.palette().window())
        view = self._view_rect()
        if view.isEmpty():
            painter.setPen(self.palette().color(QtGui.QPalette.ColorRole.WindowText))
            painter.drawText(
                self.rect(),
                QtCore.Qt.AlignmentFlag.AlignCenter,
                "页面尚未载入",
            )
            painter.end()
            return

        painter.fillRect(view, QtGui.QColor("#ffffff"))
        painter.drawPixmap(view, self._pixmap, QtCore.QRectF(self._pixmap.rect()))
        self._paint_grid(painter)
        self._paint_items(painter)
        self._paint_rubber(painter)
        painter.end()

    def _paint_grid(self, painter: QtGui.QPainter) -> None:
        grid = self._grid
        if grid is None or not getattr(grid, "ok", False):
            return
        pen = QtGui.QPen(QtGui.QColor(235, 64, 52, 110))
        pen.setWidthF(1.0)
        painter.setPen(pen)
        view = self._view_rect()
        sx, sy = self._scale()
        for y in list(getattr(grid, "horizontal", []))[:400]:
            wy = view.y() + y * sy
            painter.drawLine(QtCore.QPointF(view.left(), wy), QtCore.QPointF(view.right(), wy))
        for x in list(getattr(grid, "vertical", []))[:400]:
            wx = view.x() + x * sx
            painter.drawLine(QtCore.QPointF(wx, view.top()), QtCore.QPointF(wx, view.bottom()))

    def _paint_items(self, painter: QtGui.QPainter) -> None:
        for index, item in enumerate(self._items):
            rect = self._map_rect(
                item["x"], item["y"], item["w"], item["h"]
            )
            selected = index == self._selected
            color = QtGui.QColor(str(item.get("color") or "#1f6feb"))
            if item.get("kind") == "line":
                # 横线：半透明书写带 + 基线
                painter.fillRect(rect, QtGui.QColor(color.red(), color.green(), color.blue(), 30))
                pen = QtGui.QPen(color)
                pen.setWidthF(2.0 if selected else 1.6)
                painter.setPen(pen)
                base_y = rect.bottom()
                painter.drawLine(
                    QtCore.QPointF(rect.left(), base_y), QtCore.QPointF(rect.right(), base_y)
                )
                dash = QtGui.QPen(color)
                dash.setStyle(QtCore.Qt.PenStyle.DashLine)
                dash.setWidthF(1.0)
                painter.setPen(dash)
                painter.drawLine(
                    QtCore.QPointF(rect.left(), rect.top()), QtCore.QPointF(rect.right(), rect.top())
                )
            else:
                painter.fillRect(rect, QtGui.QColor(color.red(), color.green(), color.blue(), 24))
                pen = QtGui.QPen(color)
                pen.setWidthF(2.0 if selected else 1.4)
                painter.setPen(pen)
                painter.drawRect(rect)
            if selected:
                highlight = QtGui.QColor("#000000")
                highlight.setAlpha(120)
                pen = QtGui.QPen(highlight)
                pen.setWidthF(3.2)
                painter.setPen(pen)
                painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                painter.drawRect(rect.adjusted(-2, -2, 2, 2))
                painter.setBrush(color)
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
                for corner in (
                    rect.topLeft(),
                    rect.topRight(),
                    rect.bottomLeft(),
                    rect.bottomRight(),
                ):
                    painter.drawRect(QtCore.QRectF(corner.x() - 3, corner.y() - 3, 6, 6))
                painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)

    def _paint_rubber(self, painter: QtGui.QPainter) -> None:
        if self._press is None or self._current is None:
            return
        rect = self._rubber_rect()
        if rect is None:
            return
        pen = QtGui.QPen(QtGui.QColor("#1f7ae0"))
        pen.setStyle(QtCore.Qt.PenStyle.DashLine)
        pen.setWidthF(1.4)
        painter.setPen(pen)
        painter.setBrush(QtGui.QColor(31, 122, 224, 26))
        painter.drawRect(rect)
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)

    def _rubber_rect(self) -> QtCore.QRectF | None:
        if self._press is None or self._current is None:
            return None
        press, current = self._press, self._current
        if self._mode == "line":
            y = (press.y() + current.y()) / 2
            left, right = sorted((press.x(), current.x()))
            return self._map_rect(left, y - self._line_height / 2, right - left, self._line_height)
        rect = QtCore.QRectF(press, current).normalized()
        return self._map_rect(rect.x(), rect.y(), rect.width(), rect.height())

    # ------------------------------------------------------------------
    # 鼠标 / 键盘
    # ------------------------------------------------------------------
    def _hit_test(self, point: QtCore.QPointF) -> int:
        """返回命中的标注序号（后画的优先，便于删掉叠在上面的那个）。"""
        page = self.to_page(point)
        for index in range(len(self._items) - 1, -1, -1):
            item = self._items[index]
            if (
                item["x"] <= page.x() <= item["x"] + item["w"]
                and item["y"] <= page.y() <= item["y"] + item["h"]
            ):
                return index
        return -1

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        index = self._hit_test(event.position())
        # 按住 Shift 强制新建（否则落在已有标注上会变成拖动）
        force_new = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier)
        self._selected = index
        self.selection_changed.emit(index)
        self._press = self.to_page(event.position())
        self._current = QtCore.QPointF(self._press)
        if index >= 0 and not force_new:
            self._drag_index = index
            self._drag_origin = dict(self._items[index])
            self._drag_moved = False
        else:
            self._drag_index = -1
            self._drag_origin = None
        self.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
        self.update()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if self._press is None:
            super().mouseMoveEvent(event)
            return
        page = self.to_page(event.position())
        if self._drag_index >= 0 and self._drag_origin is not None:
            self._move_dragged(page)
            return
        self._current = page
        self.update()

    def _move_dragged(self, page: QtCore.QPointF) -> None:
        """把选中的标注整体平移到鼠标位置（限制在页面内）。"""
        origin = self._drag_origin
        if origin is None or not (0 <= self._drag_index < len(self._items)):
            return
        page_w, page_h = self._page_size
        dx = page.x() - self._press.x()
        dy = page.y() - self._press.y()
        x = min(max(0.0, origin["x"] + dx), max(0.0, page_w - origin["w"]))
        y = min(max(0.0, origin["y"] + dy), max(0.0, page_h - origin["h"]))
        item = dict(origin)
        item["x"] = int(round(x))
        item["y"] = int(round(y))
        self._items[self._drag_index] = item
        self._drag_moved = abs(dx) + abs(dy) > 1.5
        self.update()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() != QtCore.Qt.MouseButton.LeftButton or self._press is None:
            super().mouseReleaseEvent(event)
            return
        end = self.to_page(event.position())
        start = self._press
        self._press = None
        self._current = None
        if self._drag_index >= 0:
            moved = self._drag_moved
            self._drag_index = -1
            self._drag_origin = None
            self._drag_moved = False
            if moved:
                self.items_changed.emit()
            self.update()
            return
        item = self._build_item(start, end)
        if item is not None:
            self._items.append(item)
            self._selected = len(self._items) - 1
            self.selection_changed.emit(self._selected)
            self.items_changed.emit()
        self.update()

    def _build_item(self, start: QtCore.QPointF, end: QtCore.QPointF) -> dict | None:
        # 最小尺寸按「屏幕 4px」换算：否则缩得很小时一点抖动就会留下碎块
        sx, sy = self._scale()
        min_box = max(_MIN_BOX, 4.0 / sx) if sx else _MIN_BOX
        min_line = max(_MIN_LINE_W, 4.0 / sx) if sx else _MIN_LINE_W
        if self._mode == "line":
            left, right = sorted((start.x(), end.x()))
            if right - left < min_line:
                return None
            baseline = round((start.y() + end.y()) / 2)
            height = max(6, int(self._line_height))
            return {
                "kind": "line",
                "x": int(round(left)),
                "y": max(0, baseline - height),
                "w": int(round(right - left)),
                "h": height,
                "text": "",
                "color": color_for(len(self._items)),
            }
        rect = QtCore.QRectF(start, end).normalized()
        if rect.width() < min_box or rect.height() < min_box:
            return None
        return {
            "kind": "box",
            "x": int(round(rect.x())),
            "y": int(round(rect.y())),
            "w": int(round(rect.width())),
            "h": int(round(rect.height())),
            "text": "",
            "color": color_for(len(self._items)),
        }

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        if key in (QtCore.Qt.Key.Key_Delete, QtCore.Qt.Key.Key_Backspace):
            self.remove_selected()
            return
        if key == QtCore.Qt.Key.Key_Escape:
            self._press = None
            self._current = None
            self._drag_index = -1
            self._drag_origin = None
            self._selected = -1
            self.selection_changed.emit(-1)
            self.update()
            return
        if key in (QtCore.Qt.Key.Key_Left, QtCore.Qt.Key.Key_Right) and self._items:
            step = -1 if key == QtCore.Qt.Key.Key_Left else 1
            self._selected = (self._selected + step) % len(self._items)
            self.selection_changed.emit(self._selected)
            self.update()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:  # noqa: N802
        index = self._hit_test(QtCore.QPointF(event.pos()))
        if index < 0:
            return
        self._selected = index
        self.selection_changed.emit(index)
        self.update()
        menu = QtWidgets.QMenu(self)
        kind = "文本框" if self._items[index].get("kind") == "box" else "横线"
        action = menu.addAction(f"删除这个{kind}")
        if menu.exec(event.globalPos()) is action:
            self.remove_selected()


class ManualRegionDialog(QtWidgets.QDialog):
    """手动框选窗口：大画布 + 工具条，返回 ``items`` 列表。"""

    def __init__(
        self,
        parent: QtWidgets.QWidget | None = None,
        *,
        page_path: str,
        page_label: str = "",
        items: list[dict] | None = None,
        line_height: int = 60,
        grid: object | None = None,
        page_grid: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("手动框选：在模板上添加文本框 / 横线")
        self.resize(980, 780)
        self.setMinimumSize(720, 560)
        self._page_path = page_path
        self._edits: list[QtWidgets.QLineEdit] = []

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        title = QtWidgets.QLabel(
            (page_label or Path(page_path).name)
            + "　·　拖拽画「文本框」或沿基线拖「横线」；拖动已有标注可移动"
            "（按 Shift 强制新建），点选后按 Delete 删除",
            self,
        )
        title.setProperty("hint", True)
        title.setWordWrap(True)
        layout.addWidget(title)

        # 工具条
        tools = QtWidgets.QHBoxLayout()
        self.btn_box = QtWidgets.QPushButton("文本框", self)
        self.btn_box.setObjectName("manual_tool_box")
        self.btn_box.setCheckable(True)
        self.btn_box.setChecked(True)
        self.btn_box.setToolTip("拖出一个矩形：区域内文字自动换行（段落）")
        self.btn_line = QtWidgets.QPushButton("横线", self)
        self.btn_line.setObjectName("manual_tool_line")
        self.btn_line.setCheckable(True)
        self.btn_line.setToolTip("沿书写基线左右拖：生成单行书写区域（区域底部 = 基线）")
        group = QtWidgets.QButtonGroup(self)
        group.setExclusive(True)
        group.addButton(self.btn_box, 0)
        group.addButton(self.btn_line, 1)
        group.idClicked.connect(self._on_tool_changed)
        tools.addWidget(self.btn_box)
        tools.addWidget(self.btn_line)

        tools.addSpacing(10)
        self.label_line_height = QtWidgets.QLabel("行高", self)
        tools.addWidget(self.label_line_height)
        self.spin_line_height = QtWidgets.QSpinBox(self)
        self.spin_line_height.setObjectName("manual_line_height")
        self.spin_line_height.setRange(12, 400)
        self.spin_line_height.setValue(max(12, int(line_height or 60)))
        self.spin_line_height.setSuffix(" px")
        self.spin_line_height.setToolTip(
            "横线区域的高度：一行手写大致占这么高（默认取该页识别出的行带高度 / 行距）"
        )
        self.spin_line_height.valueChanged.connect(self._on_line_height_changed)
        tools.addWidget(self.spin_line_height)

        tools.addSpacing(10)
        self.btn_undo = QtWidgets.QPushButton("撤销", self)
        self.btn_undo.clicked.connect(lambda: self.canvas.undo())
        self.btn_remove = QtWidgets.QPushButton("删除选中", self)
        self.btn_remove.clicked.connect(lambda: self.canvas.remove_selected())
        self.btn_clear = QtWidgets.QPushButton("清空", self)
        self.btn_clear.clicked.connect(lambda: self.canvas.clear())
        for btn in (self.btn_undo, self.btn_remove, self.btn_clear):
            tools.addWidget(btn)
        tools.addStretch(1)
        self.check_show_grid = QtWidgets.QCheckBox("叠加识别格线", self)
        self.check_show_grid.setChecked(bool(grid) and page_grid)
        self.check_show_grid.setEnabled(grid is not None)
        self.check_show_grid.toggled.connect(self._on_show_grid_toggled)
        tools.addWidget(self.check_show_grid)
        layout.addLayout(tools)

        # 缩放：A4 页面缩到 480px 时一格只有 20px，放大后才能精确点中格线
        zoom_row = QtWidgets.QHBoxLayout()
        zoom_row.setContentsMargins(0, 0, 0, 0)
        zoom_row.addWidget(QtWidgets.QLabel("缩放", self))
        self.btn_zoom_out = QtWidgets.QPushButton("－", self)
        self.btn_zoom_out.setFixedWidth(30)
        self.btn_zoom_out.setToolTip("缩小")
        self.btn_zoom_fit = QtWidgets.QPushButton("适应窗口", self)
        self.btn_zoom_fit.setToolTip("整页显示（默认），放大后可用滚动条或触控板平移")
        self.btn_zoom_in = QtWidgets.QPushButton("＋", self)
        self.btn_zoom_in.setFixedWidth(30)
        self.btn_zoom_in.setToolTip("放大：看清每格边界，画得更准")
        self.label_zoom = QtWidgets.QLabel("—", self)
        self.label_zoom.setProperty("hint", True)
        self.label_zoom.setMinimumWidth(52)
        for widget in (
            self.btn_zoom_out,
            self.btn_zoom_fit,
            self.btn_zoom_in,
            self.label_zoom,
        ):
            zoom_row.addWidget(widget)
        zoom_row.addStretch(1)
        zoom_row.addWidget(
            QtWidgets.QLabel("放大后可拖动滚动条平移，画框更准", self)
        )
        layout.addLayout(zoom_row)

        self.canvas = PageCanvas(self)
        self.scroll = QtWidgets.QScrollArea(self)
        self.scroll.setObjectName("manual_scroll")
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignVCenter
        )
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setWidget(self.canvas)
        body = QtWidgets.QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)
        body.addWidget(self.scroll, 1)
        body.addWidget(self._build_text_panel(), 0)
        layout.addLayout(body, 1)

        bottom = QtWidgets.QHBoxLayout()
        self.label_count = QtWidgets.QLabel("", self)
        self.label_count.setProperty("hint", True)
        bottom.addWidget(self.label_count, 1)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        ok = buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        ok.setText("确定")
        ok.setProperty("primary", True)
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        bottom.addWidget(buttons)
        layout.addLayout(bottom)

        self._grid = grid
        self.canvas.set_grid(grid if self.check_show_grid.isChecked() else None)
        self.canvas.set_line_height(self.spin_line_height.value())
        self.canvas.set_items(list(items or []))
        self._on_tool_changed(0)
        if not self.canvas.load_page(page_path):
            self.label_count.setText("页面图片无法载入，可能已被清理，请重新载入文档")
        self._auto_fit = True
        self.btn_zoom_in.clicked.connect(lambda: self._zoom_by(1.25))
        self.btn_zoom_out.clicked.connect(lambda: self._zoom_by(1 / 1.25))
        self.btn_zoom_fit.clicked.connect(self._fit_to_view)
        self.canvas.items_changed.connect(self._on_items_changed)
        self.canvas.selection_changed.connect(self._on_selection_changed)
        self._refresh_text_rows()
        self._refresh_count()
        self._refresh_count_state()

    # ------------------------------------------------------------------
    # 框内文字：一个框对应一段文字
    # ------------------------------------------------------------------
    def _build_text_panel(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QGroupBox("框内文字（一个框一段）", self)
        panel.setFixedWidth(268)
        v = QtWidgets.QVBoxLayout(panel)
        v.setContentsMargins(8, 6, 8, 8)
        v.setSpacing(6)

        self._rows_host = QtWidgets.QWidget(panel)
        self._rows_layout = QtWidgets.QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(4)
        scroll = QtWidgets.QScrollArea(panel)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setWidget(self._rows_host)
        v.addWidget(scroll, 1)

        self.label_rows_empty = QtWidgets.QLabel(
            "先在左边画一个框，这里会出现对应的输入行；\n"
            "每个框可以单独写内容，应用后各自落在自己的框里。",
            panel,
        )
        self.label_rows_empty.setProperty("hint", True)
        self.label_rows_empty.setWordWrap(True)
        v.addWidget(self.label_rows_empty)

        hint = QtWidgets.QLabel(
            "颜色 = 识别标识，也是这个框的墨色。点框会在右侧高亮对应的输入行。",
            panel,
        )
        hint.setProperty("hint", True)
        hint.setWordWrap(True)
        v.addWidget(hint)
        return panel

    def _row_edits(self) -> list[QtWidgets.QLineEdit]:
        return list(self._edits)

    def _refresh_text_rows(self) -> None:
        """按当前标注重建输入行（新增 / 删除框时调用）。

        行会整体重建，因此``_edits``要同步维护：直接 ``findChildren`` 会把
        ``deleteLater`` 尚未回收的旧控件也找出来，导致"写到了上一行"。
        """
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._edits = []
        items = self.canvas.items()
        for index, item in enumerate(items):
            self._rows_layout.addWidget(self._make_row(index, item))
        self._rows_layout.addStretch(1)
        self.label_rows_empty.setVisible(not items)

    def _make_row(self, index: int, item: dict) -> QtWidgets.QWidget:
        row = QtWidgets.QWidget(self._rows_host)
        h = QtWidgets.QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)

        color = str(item.get("color") or color_for(index))
        chip = QtWidgets.QLabel(str(index + 1), row)
        chip.setFixedSize(18, 18)
        chip.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        chip.setStyleSheet(
            f"background:{color}; color:#ffffff; border-radius:3px; font-size:11px;"
        )
        chip.setToolTip("框 " + str(index + 1) + f"（{color}）")
        h.addWidget(chip)

        edit = QtWidgets.QLineEdit(row)
        edit.setObjectName("manual_row_edit")
        edit.setPlaceholderText("这个框写什么")
        edit.setText(str(item.get("text") or ""))
        edit.textEdited.connect(lambda text, i=index: self._on_row_text_edited(i, text))
        edit.cursorPositionChanged.connect(
            lambda i=index: self.canvas.select(i)
        )
        h.addWidget(edit, 1)
        self._edits.append(edit)
        return row

    def _on_row_text_edited(self, index: int, text: str) -> None:
        self.canvas.set_text(index, text)

    # ------------------------------------------------------------------
    # 缩放
    # ------------------------------------------------------------------
    def _zoom_by(self, factor: float) -> None:
        self._auto_fit = False
        self.canvas.set_zoom(self.canvas.zoom() * factor)
        self._update_zoom_label()

    def _fit_to_view(self) -> None:
        self._auto_fit = True
        viewport = self.scroll.viewport().size()
        padding = 4
        fit = self.canvas.fit_zoom(
            QtCore.QSize(
                max(1, viewport.width() - padding), max(1, viewport.height() - padding)
            )
        )
        self.canvas.set_zoom(fit)
        self._update_zoom_label()

    def _update_zoom_label(self) -> None:
        self.label_zoom.setText(f"{round(self.canvas.zoom() * 100)}%")

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        # 首帧布局完成后才知道视口尺寸，延后一拍再算「适应窗口」
        if self._auto_fit:
            QtCore.QTimer.singleShot(0, self._fit_to_view)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        if getattr(self, "_auto_fit", False):
            QtCore.QTimer.singleShot(0, self._fit_to_view)

    # ------------------------------------------------------------------
    def _on_tool_changed(self, index: int) -> None:
        self.canvas.set_mode("box" if index == 0 else "line")
        enabled = index == 1
        self.label_line_height.setEnabled(enabled)
        self.spin_line_height.setEnabled(enabled)

    def _on_line_height_changed(self, value: int) -> None:
        self.canvas.set_line_height(value)

    def _on_show_grid_toggled(self, checked: bool) -> None:
        self.canvas.set_grid(self._grid if checked else None)

    def _on_items_changed(self) -> None:
        self._refresh_text_rows()
        self._refresh_count()

    def _on_selection_changed(self, index: int) -> None:
        edits = self._row_edits()
        if 0 <= index < len(edits):
            edits[index].setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
        self._refresh_count_state()

    def _refresh_count(self) -> None:
        items = self.canvas.items()
        boxes = sum(1 for item in items if item.get("kind") == "box")
        lines = sum(1 for item in items if item.get("kind") == "line")
        self.label_count.setText(
            f"本页标注 {len(items)} 处（文本框 {boxes} · 横线 {lines}）"
            if items
            else "还没有标注：用「文本框」拖一个矩形，或用「横线」沿基线拖一条"
        )
        self._refresh_count_state()

    def _refresh_count_state(self) -> None:
        self.btn_remove.setEnabled(self.canvas.selected_index() >= 0)
        self.btn_undo.setEnabled(bool(self.canvas.items()))
        self.btn_clear.setEnabled(bool(self.canvas.items()))

    @property
    def items(self) -> list[dict]:
        """确认后的标注列表（原始像素坐标）。"""
        return self.canvas.items()
