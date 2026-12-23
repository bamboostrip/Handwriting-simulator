"""主界面：纯 Qt 控件 + 自动布局（不再依赖背景图片）。

所有界面文字均为真实 QLabel，窗口可自由缩放，控件随布局自适应，
任何尺寸下都保持可读。控件属性名与旧版保持一致，main_window 可无缝复用。

右栏分为 6 个可折叠分组：
① 预设（高频操作置顶） ② 文本内容 ③ 文字区域 ④ 笔迹角色 ⑤ 导入素材 ⑥ 笔迹仿真与版式；
折叠状态与主题偏好写入 QSettings（组织/应用名沿用 updater.py 的约定）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from PySide6 import QtCore, QtGui, QtWidgets

from ..core.paths import bundled_sdt_pack_path
from ..core.updater import _SETTINGS_APPLICATION, _SETTINGS_ORGANIZATION
from .collapsible import CollapsibleSection
from .resources import resource_path

_ARROW_LIGHT = resource_path("ui", "arrow_down.svg").replace("\\", "/")
_ARROW_DARK = resource_path("ui", "arrow_down_dark.svg").replace("\\", "/")

# ----------------------------------------------------------------------
# QSettings 键：与 updater.py 共用同一组织/应用名，界面偏好集中存放
# ----------------------------------------------------------------------
_KEY_THEME_PREFERENCE = "theme/preference"
_KEY_PANEL_COLLAPSE = "panel/collapse"
_KEY_PANEL_LAYOUT_VERSION = "panel/layout_version"
_PANEL_LAYOUT_VERSION = 2  # v2: 预设置顶并默认展开；旧版折叠记录迁移一次

# 六组的固定顺序与 QSettings 中的键（JSON，true = 折叠）
PANEL_GROUPS: tuple[str, ...] = ("preset", "text", "regions", "roles", "import", "sim")

# 主题三态：auto（跟随系统）/ light / dark
THEME_PREFERENCES: tuple[str, ...] = ("auto", "light", "dark")
_THEME_LABELS = {"auto": "跟随系统", "light": "浅色", "dark": "深色"}

_LIGHT_QSS = """
QMainWindow, QDialog, QMessageBox {
    background: #f4f7f4;
}
QWidget {
    color: #2b3430;
    font: 10pt "楷体";
}
QWidget#central, QWidget#panel, QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {
    background: #f4f7f4;
}
QScrollArea {
    border: none;
}
QLabel {
    background: transparent;
    color: #2b3430;
}
QLabel[hint="true"] {
    color: #6b7a70;
    font-size: 11px;
}
QCheckBox, QRadioButton {
    background: transparent;
    color: #2b3430;
}
QTextEdit, QLineEdit, QSpinBox, QDoubleSpinBox {
    background: #ffffff;
    border: 1px solid #c9d6cd;
    border-radius: 4px;
    padding: 2px 6px;
    color: #2b3430;
    selection-background-color: #9ddc80;
    selection-color: #2b3430;
}
QTextEdit:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: #79c267;
}
/* 仅扩大数字框上下按钮的点击热区（宽度 20px），其余外观保持系统默认 */
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 20px;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 20px;
}
QComboBox {
    background: #ffffff;
    border: 1px solid #c9d6cd;
    border-radius: 4px;
    padding: 2px 24px 2px 6px;
    color: #2b3430;
}
QComboBox:focus {
    border-color: #79c267;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 20px;
    border-left: 1px solid #c9d6cd;
}
QComboBox::down-arrow {
    image: url("__ARROW_DOWN_SVG__");
    width: 12px;
    height: 12px;
}
QComboBox QAbstractItemView {
    background: #ffffff;
    border: 1px solid #c9d6cd;
    selection-background-color: #9ddc80;
    selection-color: #2b3430;
    color: #2b3430;
    padding: 2px;
}
QComboBox QAbstractItemView::item {
    min-height: 22px;
    padding: 2px 4px;
}
QListWidget {
    background: #ffffff;
    border: 1px solid #c9d6cd;
    border-radius: 4px;
    color: #2b3430;
    selection-background-color: #9ddc80;
    selection-color: #2b3430;
}
QPushButton {
    background: #dcf7e6;
    border: 1px solid #b7e4c9;
    border-radius: 4px;
    padding: 4px 12px;
    color: #2b3430;
}
QPushButton:hover { background: #c9f0d8; }
QPushButton:pressed { background: #b2e5c4; }
QPushButton:checked {
    background: #b2e5c4;
    border-color: #79c267;
}
QPushButton[primary="true"] {
    background: #9ddc80;
    border: 1px solid #7fc465;
    font-weight: bold;
    color: #2b3430;
}
QPushButton[primary="true"]:hover { background: #8ed271; }
QPushButton[collapsible="true"] {
    text-align: left;
    font-weight: bold;
    background: #eef5f0;
    border: 1px solid #d3ded6;
}
/* 状态栏文字入口（版本 / 关于与更新、主题切换）：链接风格 */
QPushButton[link="true"] {
    background: transparent;
    border: none;
    padding: 2px 6px;
    color: #2e7d32;
}
QPushButton[link="true"]:hover {
    color: #1b5e20;
}
QPushButton[link="true"]:pressed {
    background: transparent;
    color: #1b5e20;
}
QGroupBox {
    background: #f4f7f4;
    border: 1px solid #d3ded6;
    border-radius: 6px;
    margin-top: 12px;
    padding: 14px 8px 8px 8px;
    font-weight: bold;
    color: #2b3430;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    background: #f4f7f4;
    color: #2b3430;
}
PreviewLabel {
    background: #c8d0ca;
    border: 1px solid #d3ded6;
    border-radius: 6px;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #d3ded6;
    border-radius: 3px;
}
QSlider::sub-page:horizontal {
    background: #9ddc80;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #7fc465;
    width: 14px;
    margin-top: -4px;
    margin-bottom: -4px;
    border-radius: 7px;
}
QScrollBar:vertical { width: 10px; background: transparent; }
QScrollBar::handle:vertical { background: #c3cec6; border-radius: 5px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { height: 10px; background: transparent; }
QScrollBar::handle:horizontal { background: #c3cec6; border-radius: 5px; min-width: 24px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QToolTip {
    background: #ffffff;
    color: #2b3430;
    border: 1px solid #c9d6cd;
    padding: 4px 8px;
    border-radius: 4px;
}
QMenuBar {
    background: transparent;
    color: #2b3430;
    font: 10pt "楷体";
}
QMenuBar::item {
    background: transparent;
    padding: 4px 8px;
    border-radius: 4px;
}
QMenuBar::item:selected {
    background: #dcf7e6;
}
QMenu {
    background: #ffffff;
    color: #2b3430;
    border: 1px solid #c9d6cd;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 4px 20px 4px 20px;
    border-radius: 4px;
}
QMenu::item:selected {
    background: #9ddc80;
    color: #2b3430;
}
QMenu::separator {
    height: 1px;
    background: #d3ded6;
    margin: 4px 6px;
}
QTextBrowser {
    background: #ffffff;
    border: 1px solid #c9d6cd;
    border-radius: 4px;
    padding: 4px 8px;
    color: #2b3430;
}
QLabel a, QTextBrowser a {
    color: #2e7d32;
    text-decoration: underline;
}
QProgressBar {
    background: #e6eee8;
    border: 1px solid #c9d6cd;
    border-radius: 4px;
    text-align: center;
    color: #2b3430;
    height: 16px;
}
QProgressBar::chunk {
    background: #9ddc80;
    border-radius: 3px;
}
""".replace("__ARROW_DOWN_SVG__", _ARROW_LIGHT)

_DARK_QSS = """
QMainWindow, QDialog, QMessageBox {
    background: #181c19;
}
QWidget {
    color: #dce5df;
    font: 10pt "楷体";
}
QWidget#central, QWidget#panel, QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {
    background: #181c19;
}
QScrollArea {
    border: none;
}
QLabel {
    background: transparent;
    color: #dce5df;
}
QLabel[hint="true"] {
    color: #8e9e95;
    font-size: 11px;
}
QCheckBox, QRadioButton {
    background: transparent;
    color: #dce5df;
}
QTextEdit, QLineEdit, QSpinBox, QDoubleSpinBox {
    background: #232b26;
    border: 1px solid #38453d;
    border-radius: 4px;
    padding: 2px 6px;
    color: #e8f0eb;
    selection-background-color: #3d6e35;
    selection-color: #ffffff;
}
QTextEdit:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: #5ea84d;
}
/* 仅扩大数字框上下按钮的点击热区（宽度 20px），其余外观保持系统默认 */
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 20px;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 20px;
}
QComboBox {
    background: #232b26;
    border: 1px solid #38453d;
    border-radius: 4px;
    padding: 2px 24px 2px 6px;
    color: #e8f0eb;
}
QComboBox:focus {
    border-color: #5ea84d;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 20px;
    border-left: 1px solid #38453d;
}
QComboBox::down-arrow {
    image: url("__ARROW_DOWN_DARK_SVG__");
    width: 12px;
    height: 12px;
}
QComboBox QAbstractItemView {
    background: #232b26;
    border: 1px solid #38453d;
    selection-background-color: #3d6e35;
    selection-color: #ffffff;
    color: #e8f0eb;
    padding: 2px;
}
QComboBox QAbstractItemView::item {
    min-height: 22px;
    padding: 2px 4px;
}
QListWidget {
    background: #232b26;
    border: 1px solid #38453d;
    border-radius: 4px;
    color: #e8f0eb;
    selection-background-color: #3d6e35;
    selection-color: #ffffff;
}
QPushButton {
    background: #26382c;
    border: 1px solid #3a5441;
    border-radius: 4px;
    padding: 4px 12px;
    color: #dce5df;
}
QPushButton:hover { background: #324739; }
QPushButton:pressed { background: #1c2b21; }
QPushButton:checked {
    background: #36543e;
    border-color: #5ea84d;
    color: #ffffff;
}
QPushButton[primary="true"] {
    background: #3f7e34;
    border: 1px solid #4f9c42;
    font-weight: bold;
    color: #ffffff;
}
QPushButton[primary="true"]:hover { background: #4a913d; }
QPushButton[primary="true"]:pressed { background: #33662a; }
QPushButton[collapsible="true"] {
    text-align: left;
    font-weight: bold;
    background: #202923;
    border: 1px solid #35443a;
    color: #8ed271;
}
/* 状态栏文字入口（版本 / 关于与更新、主题切换）：链接风格 */
QPushButton[link="true"] {
    background: transparent;
    border: none;
    padding: 2px 6px;
    color: #8ed271;
}
QPushButton[link="true"]:hover {
    color: #a7e08f;
}
QPushButton[link="true"]:pressed {
    background: transparent;
    color: #a7e08f;
}
QGroupBox {
    background: #181c19;
    border: 1px solid #303d34;
    border-radius: 6px;
    margin-top: 12px;
    padding: 14px 8px 8px 8px;
    font-weight: bold;
    color: #dce5df;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    background: #181c19;
    color: #8ed271;
}
PreviewLabel {
    background: #242c27;
    border: 1px solid #303d34;
    border-radius: 6px;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #303d34;
    border-radius: 3px;
}
QSlider::sub-page:horizontal {
    background: #468a3b;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #5ea84d;
    width: 14px;
    margin-top: -4px;
    margin-bottom: -4px;
    border-radius: 7px;
}
QScrollBar:vertical { width: 10px; background: transparent; }
QScrollBar::handle:vertical { background: #38453d; border-radius: 5px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { height: 10px; background: transparent; }
QScrollBar::handle:horizontal { background: #38453d; border-radius: 5px; min-width: 24px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QToolTip {
    background: #232b26;
    color: #e8f0eb;
    border: 1px solid #38453d;
    padding: 4px 8px;
    border-radius: 4px;
}
QMenuBar {
    background: transparent;
    color: #dce5df;
    font: 10pt "楷体";
}
QMenuBar::item {
    background: transparent;
    padding: 4px 8px;
    border-radius: 4px;
}
QMenuBar::item:selected {
    background: #26382c;
}
QMenu {
    background: #232b26;
    color: #e8f0eb;
    border: 1px solid #38453d;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 4px 20px 4px 20px;
    border-radius: 4px;
}
QMenu::item:selected {
    background: #3d6e35;
    color: #ffffff;
}
QMenu::separator {
    height: 1px;
    background: #38453d;
    margin: 4px 6px;
}
QTextBrowser {
    background: #232b26;
    border: 1px solid #38453d;
    border-radius: 4px;
    padding: 4px 8px;
    color: #e8f0eb;
}
QLabel a, QTextBrowser a {
    color: #8ed271;
    text-decoration: underline;
}
QProgressBar {
    background: #1e2621;
    border: 1px solid #38453d;
    border-radius: 4px;
    text-align: center;
    color: #e8f0eb;
    height: 16px;
}
QProgressBar::chunk {
    background: #3f7e34;
    border-radius: 3px;
}
""".replace("__ARROW_DOWN_DARK_SVG__", _ARROW_DARK)


def is_dark_mode() -> bool:
    """判断当前系统环境是否处于深色模式（只看系统，不看用户偏好）。"""
    try:
        app = QtWidgets.QApplication.instance()
        if app is not None:
            scheme = app.styleHints().colorScheme()
            if scheme == QtCore.Qt.ColorScheme.Dark:
                return True
            if scheme == QtCore.Qt.ColorScheme.Light:
                return False
            # 回退：检查系统调色板背景亮度
            window_color = app.palette().color(QtGui.QPalette.ColorRole.Window)
            return window_color.lightness() < 128
    except Exception:
        pass
    return False


# ----------------------------------------------------------------------
# 界面偏好：主题三态 + 右栏折叠状态（QSettings 持久化）
# ----------------------------------------------------------------------
def _panel_settings() -> QtCore.QSettings:
    """构造界面偏好的 QSettings。

    组织名 / 应用名沿用 updater.py 的 ``_SETTINGS_ORGANIZATION`` /
    ``_SETTINGS_APPLICATION``，与更新检查共用同一配置位置。
    测试可 monkeypatch 本函数，把配置写到临时 INI 文件。
    """
    return QtCore.QSettings(_SETTINGS_ORGANIZATION, _SETTINGS_APPLICATION)


def get_theme_preference() -> str:
    """读取主题偏好："auto"（跟随系统）/ "light" / "dark"；非法值退回 auto。"""
    try:
        raw = _panel_settings().value(_KEY_THEME_PREFERENCE, "auto")
    except Exception:  # noqa: BLE001 - 配置后端异常不应阻塞界面
        return "auto"
    pref = str(raw or "auto").strip().lower()
    return pref if pref in THEME_PREFERENCES else "auto"


def set_theme_preference(pref: str) -> str:
    """写入主题偏好并返回规范化后的值（非法值按 auto 处理）。"""
    normalized = str(pref or "").strip().lower()
    if normalized not in THEME_PREFERENCES:
        normalized = "auto"
    try:
        settings = _panel_settings()
        settings.setValue(_KEY_THEME_PREFERENCE, normalized)
        settings.sync()
    except Exception:  # noqa: BLE001
        pass
    return normalized


def cycle_theme_preference() -> str:
    """按 跟随系统 → 浅色 → 深色 → 跟随系统 循环并持久化，返回新偏好。"""
    idx = THEME_PREFERENCES.index(get_theme_preference())
    return set_theme_preference(THEME_PREFERENCES[(idx + 1) % len(THEME_PREFERENCES)])


def theme_preference_label(pref: str | None = None) -> str:
    """主题偏好的中文文案（跟随系统 / 浅色 / 深色）。"""
    key = pref if pref in _THEME_LABELS else get_theme_preference()
    return _THEME_LABELS[key]


def effective_dark() -> bool:
    """当前实际生效的深色与否：手动偏好优先，auto 时跟随系统。"""
    pref = get_theme_preference()
    if pref == "dark":
        return True
    if pref == "light":
        return False
    return is_dark_mode()


# ----------------------------------------------------------------------
# 右栏折叠状态：QSettings 键 panel/collapse，JSON，true = 折叠
# ----------------------------------------------------------------------
def load_panel_collapse_state() -> dict[str, bool]:
    """读取六组折叠状态；无记录或内容异常时返回空字典（调用方取默认值）。"""
    try:
        raw = _panel_settings().value(_KEY_PANEL_COLLAPSE, "")
    except Exception:  # noqa: BLE001
        return {}
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "ignore")
    if not raw:
        return {}
    try:
        data = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    state: dict[str, bool] = {}
    for key in PANEL_GROUPS:
        value = data.get(key)
        if isinstance(value, bool):
            state[key] = value
        elif isinstance(value, (int, float)):
            state[key] = bool(value)
    return state


def save_panel_collapse_state(state: Mapping[str, bool]) -> None:
    """把六组折叠状态写入 QSettings（JSON；缺省组按展开处理）。"""
    payload = json.dumps(
        {key: bool(state.get(key, False)) for key in PANEL_GROUPS},
        ensure_ascii=False,
    )
    try:
        settings = _panel_settings()
        settings.setValue(_KEY_PANEL_COLLAPSE, payload)
        settings.sync()
    except Exception:  # noqa: BLE001
        pass


def get_theme_qss(dark: bool | None = None) -> str:
    """获取指定或当前生效模式（含手动偏好）的主题 QSS。"""
    if dark is None:
        dark = effective_dark()
    return _DARK_QSS if dark else _LIGHT_QSS


def apply_theme(
    app_or_widget: QtWidgets.QWidget | QtWidgets.QApplication | None = None,
    dark: bool | None = None,
) -> None:
    """应用深色或浅色主题；未显式指定时优先用户偏好，其次系统。"""
    if dark is None:
        dark = effective_dark()
    qss = get_theme_qss(dark)
    app = QtWidgets.QApplication.instance()
    if app is not None:
        app.setStyleSheet(qss)
    if app_or_widget is not None and app_or_widget is not app:
        app_or_widget.setStyleSheet(qss)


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


class PreviewLabel(QtWidgets.QLabel):
    """预览区：保持宽高比缩放，随窗口尺寸自适应；支持框选文字区域。

    框选模式下按住鼠标拖出矩形，松开后发出 region_selected 信号；
    set_region_rects 用于临时高亮（如悬浮区域列表项时），
    坐标均为预览图像素坐标（调用方负责与原始背景坐标互转）。
    坐标换算以实际显示位图的逻辑尺寸为基准，兼容系统 DPI 缩放。
    """

    region_selected = QtCore.Signal(object)  # QtCore.QRect（预览图坐标）
    region_geometry_changed = QtCore.Signal(object)  # 调整后的新矩形（预览图坐标）
    region_edit_cancelled = QtCore.Signal()  # 编辑态被取消（Esc/点击框外）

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
        r = self._rubber.geometry()
        m = 8  # 边缘命中容差（逻辑像素）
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
        area = self._display_area()
        p = QtCore.QPoint(
            max(area.left(), min(pos.x(), area.right())),
            max(area.top(), min(pos.y(), area.bottom())),
        )
        if self._adjust == "move":
            dx = p.x() - self._press_pos.x()
            dy = p.y() - self._press_pos.y()
            r = QtCore.QRect(self._press_rect)
            r.translate(dx, dy)
            r.moveLeft(max(area.left(), min(r.left(), area.right() - r.width() + 1)))
            r.moveTop(max(area.top(), min(r.top(), area.bottom() - r.height() + 1)))
            self._rubber.setGeometry(r)
            return
        l = self._press_rect.left()
        t = self._press_rect.top()
        rr = self._press_rect.right()
        b = self._press_rect.bottom()
        if "l" in self._adjust:
            l = p.x()
        if "r" in self._adjust:
            rr = p.x()
        if "t" in self._adjust:
            t = p.y()
        if "b" in self._adjust:
            b = p.y()
        new = QtCore.QRect(
            QtCore.QPoint(min(l, rr), min(t, b)),
            QtCore.QPoint(max(l, rr), max(t, b)),
        )
        # 过小的增量直接忽略，保持上一几何
        if new.width() >= 4 and new.height() >= 4:
            self._rubber.setGeometry(new)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key.Key_Escape and self._edit_rect is not None:
            self._finish_edit(emit=True)
            event.accept()
            return
        super().keyPressEvent(event)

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

    def _rescale(self) -> None:
        if self._source is None or self._source.isNull():
            return
        self._disp = self._source.scaled(
            self.size(),
            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            QtCore.Qt.TransformationMode.SmoothTransformation,
        )
        pm = self._disp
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
        """
        if self._source is None or self._source.isNull():
            return pm
        k = pm.width() / max(1, self._source.width())
        painter = QtGui.QPainter(pm)
        pen = QtGui.QPen(
            QtGui.QColor("#e5484d"), max(1, round(2 / k)), QtCore.Qt.PenStyle.DashLine
        )
        painter.setPen(pen)
        painter.setBrush(QtGui.QColor(229, 72, 77, 28))
        painter.scale(k, k)
        for r in self._rects:
            painter.drawRect(r)
        painter.end()
        return pm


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
        Form.resize(1040, 680)
        Form.setMinimumSize(QtCore.QSize(960, 640))
        icon = QtGui.QIcon()
        icon.addPixmap(QtGui.QPixmap(resource_path("ui", "3d.ico")), QtGui.QIcon.Mode.Normal, QtGui.QIcon.State.Off)
        Form.setWindowIcon(icon)
        Form.setWindowOpacity(0.98)

        central = QtWidgets.QWidget(Form)
        central.setObjectName("central")
        Form.setCentralWidget(central)
        root = QtWidgets.QHBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(10)

        # ---- 左侧：预览区 + 翻页导航 ----
        left = QtWidgets.QWidget(central)
        left_col = QtWidgets.QVBoxLayout(left)
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(6)
        self.label_11 = PreviewLabel(left)
        self.label_11.setObjectName("label_11")
        self.label_11.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Ignored
        )
        left_col.addWidget(self.label_11, 1)
        row_nav = QtWidgets.QHBoxLayout()
        self.btn_prev = QtWidgets.QPushButton(left)
        self.btn_prev.setObjectName("btn_prev")
        row_nav.addWidget(self.btn_prev)
        self.label_page = QtWidgets.QLabel(left)
        self.label_page.setObjectName("label_page")
        self.label_page.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        row_nav.addWidget(self.label_page, 1)
        self.btn_next = QtWidgets.QPushButton(left)
        self.btn_next.setObjectName("btn_next")
        row_nav.addWidget(self.btn_next)
        self.btn_preview_bg = QtWidgets.QPushButton(left)
        self.btn_preview_bg.setObjectName("btn_preview_bg")
        row_nav.addWidget(self.btn_preview_bg)
        self.btn_select_region = QtWidgets.QPushButton(left)
        self.btn_select_region.setObjectName("btn_select_region")
        self.btn_select_region.setCheckable(True)
        row_nav.addWidget(self.btn_select_region)
        left_col.addLayout(row_nav)
        root.addWidget(left, 1)

        # ---- 右侧：参数面板（可滚动） ----
        scroll = QtWidgets.QScrollArea(central)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        # 正常宽度下右栏内容完全适配（见 _allow_compact_numeric_input）；
        # 若系统字体/DPI 异常放大，仍允许横向滚动而不是把右侧控件永久裁掉。
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        right = QtWidgets.QWidget(central)
        right.setFixedWidth(400)
        right_col = QtWidgets.QVBoxLayout(right)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(8)
        right_col.addWidget(scroll, 1)
        root.addWidget(right)
        panel = QtWidgets.QWidget(scroll)
        scroll.setWidget(panel)
        self.panel = panel  # 右栏滚动内容容器（便于定位控件与测试断言）
        v = QtWidgets.QVBoxLayout(panel)
        v.setContentsMargins(2, 2, 6, 2)
        v.setSpacing(8)

        # ---- 右栏分组：按使用阶段分 6 组折叠（对齐 Rust 0.5.0 右栏重排） ----
        # 折叠状态读自 QSettings（键 panel/collapse，JSON，true=折叠），首次按默认策略；
        # 各分组折叠时只隐藏内容、不销毁控件，保住编辑器焦点/选区与列表悬浮态。
        collapse_state = load_panel_collapse_state()
        # 预设从底部移到最上方属于布局迁移：旧版本保存的 preset 折叠态（当时默认折叠）
        # 只丢弃一次，让老用户首次升级也能直接看到高频预设控件；之后仍按用户选择记忆。
        try:
            settings = _panel_settings()
            try:
                layout_version = int(settings.value(_KEY_PANEL_LAYOUT_VERSION, 1) or 1)
            except (TypeError, ValueError):
                layout_version = 1
            if layout_version < _PANEL_LAYOUT_VERSION:
                collapse_state.pop("preset", None)
                settings.setValue(_KEY_PANEL_LAYOUT_VERSION, _PANEL_LAYOUT_VERSION)
                settings.sync()
        except Exception:  # noqa: BLE001 - 偏好读写异常不应阻塞界面
            pass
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
        self.btn_manual_regions = QtWidgets.QPushButton(self.group_regions)
        self.btn_manual_regions.setObjectName("btn_manual_regions")
        row_region_btns.addWidget(self.btn_manual_regions)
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

        # (2) 文档底图 / (3) 背景图片 / (4) 字体：标签 + 路径框 + 选择按钮 + 一句说明
        grid_file = QtWidgets.QGridLayout()
        grid_file.setColumnStretch(1, 1)
        grid_file.setHorizontalSpacing(6)
        grid_file.setVerticalSpacing(4)
        # 文档底图：PDF / Word 打印预览作为多页背景
        self.label_doc = QtWidgets.QLabel(panel)
        grid_file.addWidget(self.label_doc, 0, 0)
        self.lineEdit_14 = QtWidgets.QLineEdit(panel)
        self.lineEdit_14.setObjectName("lineEdit_14")
        self.lineEdit_14.setReadOnly(True)
        self.lineEdit_14.setPlaceholderText("可选：导入 PDF / Word 作为打印底图")
        grid_file.addWidget(self.lineEdit_14, 0, 1)
        self.pushButton_8 = QtWidgets.QPushButton(panel)
        self.pushButton_8.setObjectName("pushButton_8")
        grid_file.addWidget(self.pushButton_8, 0, 2)
        grid_file.addWidget(
            _hint_label(panel, "逐页作为背景打印底图，可选「识别高亮填空」或「纯底图」"),
            1, 1, 1, 2,
        )
        # 背景图片
        self.label_bg = QtWidgets.QLabel(panel)
        grid_file.addWidget(self.label_bg, 2, 0)
        self.lineEdit_2 = QtWidgets.QLineEdit(panel)
        self.lineEdit_2.setObjectName("lineEdit_2")
        grid_file.addWidget(self.lineEdit_2, 2, 1)
        self.pushButton_2 = QtWidgets.QPushButton(panel)
        self.pushButton_2.setObjectName("pushButton_2")
        grid_file.addWidget(self.pushButton_2, 2, 2)
        grid_file.addWidget(
            _hint_label(panel, "手写所依托的背景图片（png/jpg/webp/bmp）"),
            3, 1, 1, 2,
        )
        # 字体
        self.label_font = QtWidgets.QLabel(panel)
        grid_file.addWidget(self.label_font, 4, 0)
        self.lineEdit = QtWidgets.QLineEdit(panel)
        self.lineEdit.setObjectName("lineEdit")
        grid_file.addWidget(self.lineEdit, 4, 1)
        self.pushButton = QtWidgets.QPushButton(panel)
        self.pushButton.setObjectName("pushButton")
        grid_file.addWidget(self.pushButton, 4, 2)
        grid_file.addWidget(
            _hint_label(panel, "手写字体文件（.ttf/.ttc/.otf），留空则使用系统字体"),
            5, 1, 1, 2,
        )
        body_import.addLayout(grid_file)
        self.btn_blank_paper = QtWidgets.QPushButton("生成空白纸张…", panel)
        self.btn_blank_paper.setObjectName("btn_blank_paper")
        body_import.addWidget(self.btn_blank_paper)
        body_import.addWidget(
            _hint_label(panel, "自定义尺寸 / DPI / 底色 / 纹路；导出 PDF 按纸张 DPI 保持物理尺寸")
        )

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
        self.label_margin_center.setStyleSheet(
            "color: #4ca6a6; font-weight: bold; border: none; background: transparent;"
        )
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

        # 预览 / 导出
        row_btn = QtWidgets.QHBoxLayout()
        self.pushButton_3 = QtWidgets.QPushButton(panel)
        self.pushButton_3.setObjectName("pushButton_3")
        self.pushButton_3.setProperty("primary", True)
        self.pushButton_3.setMinimumHeight(34)
        row_btn.addWidget(self.pushButton_3, 1)
        self.pushButton_5 = QtWidgets.QPushButton(panel)
        self.pushButton_5.setObjectName("pushButton_5")
        self.pushButton_5.setProperty("primary", True)
        self.pushButton_5.setMinimumHeight(34)
        row_btn.addWidget(self.pushButton_5, 1)
        self.pushButton_7 = QtWidgets.QPushButton(panel)
        self.pushButton_7.setObjectName("pushButton_7")
        self.pushButton_7.setProperty("primary", True)
        self.pushButton_7.setMinimumHeight(34)
        row_btn.addWidget(self.pushButton_7, 1)
        right_col.addLayout(row_btn)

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


        if not Form.styleSheet() and (QtWidgets.QApplication.instance() is None or not QtWidgets.QApplication.instance().styleSheet()):
            apply_theme(Form)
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
        Form.setWindowTitle(_translate("Form", "手写模拟"))
        self.btn_prev.setText("◀ 上一页")
        self.btn_next.setText("下一页 ▶")
        self.btn_preview_bg.setText("预览底色")
        self.btn_select_region.setText("框选文字")
        self.btn_select_region.setToolTip(
            "勾选后在预览图上按住鼠标拖出矩形，松开后输入该区域的文字\n"
            "（可独立选择手写体 / 打印体，实现混排）"
        )
        self.group_regions.setTitle("手写 / 打印混排")
        self.label_regions_hint.setText(
            "「框选文字」后在预览图拖出矩形；或点「手动框选…」在整页一次画多个文本框 / 横线并逐框填字。"
            "单击列表项可调整边框，双击可编辑文字。"
        )
        self.btn_manual_regions.setText("手动框选…")
        self.btn_manual_regions.setToolTip(
            "打开整页手动框选窗口：画多个文本框或横线基线，逐框填写文字并自动分色；"
            "只替换本页手动标注，不影响文档自动识别出的填空区域"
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
        self.label_bg.setText(_translate("Form", "背景"))
        self.pushButton_2.setText(_translate("Form", "选择"))
        self.label_doc.setText(_translate("Form", "文档底图"))
        self.pushButton_8.setText(_translate("Form", "导入"))
        self.pushButton_8.setToolTip(
            "把 PDF / Word 文档的打印预览逐页作为背景（替换当前背景图片），"
            "然后在预览上框选需要手写填写的位置"
        )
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
