"""主题层：语义色 token + 单份 QSS 模板 + QPalette + 界面偏好持久化。

设计目标（替代原先两份各约 240 行、逐行复制的 ``_LIGHT_QSS`` / ``_DARK_QSS``）：

- **单一来源**：颜色只在 :data:`TOKENS` 里定义一次，QSS 模板（``base.qss.tmpl``）
  与 :class:`QPalette` 都从同一份 token 取值，改一处两侧同步。
- **结构只写一遍**：两套主题共用一份模板，深浅差异只体现在 token 取值
  （含下拉 / 翻页 / 折叠箭头与关闭图标 SVG）；两主题 token 键集合一致由
  ``tests/test_theme_tokens.py`` 守护。
- **系统原生字体**：模板不写 ``font-family``，界面直接使用 Qt/系统默认 UI 字体
  （Windows 原生字体回退由系统处理），避免跨平台强制字体栈触发额外字体匹配。
- **基础色交给 QPalette**：页面底色、正文 / 输入框文字色等同时由调色板下发，
  QSS 未覆盖的原生控件（文件对话框等）因此也能跟随主题。
- **系统深色判定不被主题回写污染**：``apply_theme`` 会把主题调色板写入
  ``QApplication``，所以 :func:`is_dark_mode` 的回退路径改用
  ``QStyle.standardPalette()``（系统标准调色板），避免"自己判定自己"。
- **界面偏好集中存放**：主题三态偏好与右栏六组折叠状态写入 ``QSettings``
  （组织 / 应用名沿用 ``updater.py`` 的约定），测试可 monkeypatch
  :func:`_panel_settings` 指向临时 INI。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from string import Template

from PySide6 import QtCore, QtGui, QtWidgets

from ...core.app_settings import _SETTINGS_APPLICATION, _SETTINGS_ORGANIZATION
from ..resources import resource_path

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

# ----------------------------------------------------------------------
# 语义色 token：两套主题必须键集合完全一致（见 tests/test_theme_tokens.py）
# 视觉方向参考 motty：近黑炭灰 / 冷灰白基底 + 薄荷绿强调 + 细描边卡片。
# ----------------------------------------------------------------------
TOKENS: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#f3f5f7",
        "surface": "#ffffff",
        "surface_alt": "#f7f9fb",
        "text": "#18212b",
        "text_muted": "#6b7785",
        "field_bg": "#ffffff",
        "field_fg": "#18212b",
        "border": "#dbe2e8",
        "border_soft": "#e7ecf1",
        "separator": "#e7ecf1",
        "accent": "#12b981",
        "accent_soft": "#dff8ee",
        "accent_border": "#0ea371",
        "sel_fg": "#ffffff",
        "btn_bg": "#ffffff",
        "btn_border": "#dbe2e8",
        "btn_hover": "#f1f5f8",
        "btn_pressed": "#e6ecf1",
        "btn_checked": "#dff8ee",
        "checked_fg": "#0a7a57",
        "primary_bg": "#12b981",
        "primary_border": "#0fa873",
        "primary_hover": "#10a974",
        "primary_pressed": "#0c8f62",
        "primary_fg": "#ffffff",
        "collapsible_bg": "#ffffff",
        "collapsible_border": "#e4e9ee",
        "collapsible_fg": "#18212b",
        "group_title_fg": "#33404d",
        "link": "#0a8a63",
        "link_hover": "#066b4c",
        "preview_bg": "#e8edf1",
        "scrollbar_handle": "#c5ced7",
        "progress_bg": "#e8edf1",
        "progress_fill": "#12b981",
        "slider_fill": "#12b981",
        "slider_handle": "#12b981",
        "accent_text": "#0a8a63",
        "overlay": "#ef4444",
        "danger": "#e5484d",
        "danger_bg": "#fff1f0",
        "danger_border": "#ffc9c7",
        "danger_fg": "#a61b1b",
        "badge_bg": "#dff8ee",
        "badge_fg": "#0a7a57",
        "toolbar_bg": "#ffffff",
        "step_number_bg": "#eef2f6",
        "step_number_fg": "#6b7785",
        "arrow_down": resource_path("ui", "arrow_down.svg").replace("\\", "/"),
        "arrow_left": resource_path("ui", "arrow_left.svg").replace("\\", "/"),
        "arrow_right": resource_path("ui", "arrow_right.svg").replace("\\", "/"),
        "close_icon": resource_path("ui", "close.svg").replace("\\", "/"),
    },
    "dark": {
        "bg": "#0a0e13",
        "surface": "#11171e",
        "surface_alt": "#151c24",
        "text": "#e7eef5",
        "text_muted": "#8b98a7",
        "field_bg": "#0d131a",
        "field_fg": "#e7eef5",
        "border": "#27323e",
        "border_soft": "#1d2732",
        "separator": "#1d2732",
        "accent": "#2ee6a6",
        "accent_soft": "#12352b",
        "accent_border": "#2ee6a6",
        "sel_fg": "#04140e",
        "btn_bg": "#161e27",
        "btn_border": "#2a3644",
        "btn_hover": "#1c2732",
        "btn_pressed": "#111820",
        "btn_checked": "#164034",
        "checked_fg": "#b9ffe6",
        "primary_bg": "#2ee6a6",
        "primary_border": "#2ee6a6",
        "primary_hover": "#54efb9",
        "primary_pressed": "#24c992",
        "primary_fg": "#04140e",
        "collapsible_bg": "#11171e",
        "collapsible_border": "#202b36",
        "collapsible_fg": "#e7eef5",
        "group_title_fg": "#a9b8c8",
        "link": "#2ee6a6",
        "link_hover": "#78f5d0",
        "preview_bg": "#070b10",
        "scrollbar_handle": "#2e3c4a",
        "progress_bg": "#1a232d",
        "progress_fill": "#2ee6a6",
        "slider_fill": "#2ee6a6",
        "slider_handle": "#2ee6a6",
        "accent_text": "#2ee6a6",
        "overlay": "#ff6b6b",
        "danger": "#ff6b6b",
        "danger_bg": "#2a1418",
        "danger_border": "#5b2931",
        "danger_fg": "#ffb4b4",
        "badge_bg": "#12352b",
        "badge_fg": "#7ff0cf",
        "toolbar_bg": "#11171e",
        "step_number_bg": "#1b2530",
        "step_number_fg": "#8b98a7",
        "arrow_down": resource_path("ui", "arrow_down_dark.svg").replace("\\", "/"),
        "arrow_left": resource_path("ui", "arrow_left_dark.svg").replace("\\", "/"),
        "arrow_right": resource_path("ui", "arrow_right_dark.svg").replace("\\", "/"),
        "close_icon": resource_path("ui", "close_dark.svg").replace("\\", "/"),
    },
}


def theme_key(dark: bool) -> str:
    """bool → TOKENS 的键名。"""
    return "dark" if dark else "light"


def token(name: str, dark: bool | None = None) -> str:
    """按主题取单个 token（未指定主题时按当前生效主题）。"""
    if dark is None:
        dark = effective_dark()
    return TOKENS[theme_key(dark)][name]


# ----------------------------------------------------------------------
# QSS 模板
# ----------------------------------------------------------------------
@lru_cache(maxsize=1)
def template_text() -> str:
    """读取 QSS 模板文本（打包后从 _MEIPASS 的包目录读取）。"""
    try:
        from importlib import resources

        return resources.files(__package__).joinpath("base.qss.tmpl").read_text("utf-8")
    except Exception:  # noqa: BLE001 - 打包/冻结环境资源定位失败时退回文件路径
        return Path(__file__).with_name("base.qss.tmpl").read_text(encoding="utf-8")


@lru_cache(maxsize=2)
def build_qss(dark: bool) -> str:
    """按主题生成 QSS（同一主题的结果被缓存，字符串比较可用于断言）。"""
    return Template(template_text()).safe_substitute(TOKENS[theme_key(bool(dark))])


def template_tokens() -> set[str]:
    """模板里引用的全部 token 名（供测试校验完整性）。"""
    return set(re.findall(r"\$\{(\w+)\}", template_text()))


# ----------------------------------------------------------------------
# 调色板：基础色（页面底、正文、输入框、选中、提示）
# ----------------------------------------------------------------------
def build_palette(dark: bool) -> QtGui.QPalette:
    """构造与 token 一致的 QPalette，供 QSS 未覆盖的原生控件使用。"""
    t = TOKENS[theme_key(bool(dark))]
    role = QtGui.QPalette.ColorRole
    pal = QtGui.QPalette()
    for name, value in (
        (role.Window, t["bg"]),
        (role.WindowText, t["text"]),
        (role.Base, t["field_bg"]),
        (role.AlternateBase, t["bg"]),
        (role.Text, t["field_fg"]),
        (role.Button, t["btn_bg"]),
        (role.ButtonText, t["text"]),
        (role.BrightText, t["sel_fg"]),
        (role.Highlight, t["accent"]),
        (role.HighlightedText, t["sel_fg"]),
        (role.ToolTipBase, t["field_bg"]),
        (role.ToolTipText, t["field_fg"]),
        (role.PlaceholderText, t["text_muted"]),
        (role.Link, t["link"]),
        (role.LinkVisited, t["link_hover"]),
        (role.Mid, t["border"]),
        (role.Midlight, t["border_soft"]),
        (role.Dark, t["scrollbar_handle"]),
        (role.Light, t["field_bg"]),
    ):
        pal.setColor(name, QtGui.QColor(value))
    return pal


def repolish(widget: QtWidgets.QWidget) -> None:
    """动态属性（hint / primary / collapsible）改变后重新应用 QSS。

    属性选择器只在样式重算时生效，运行时 ``setProperty`` 后必须
    unpolish → polish，否则样式不会刷新。
    """
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_dynamic_property(widget: QtWidgets.QWidget, name: str, value: object) -> None:
    """设置动态属性并按需 repolish（值未变化时跳过）。"""
    if widget.property(name) == value:
        return
    widget.setProperty(name, value)
    repolish(widget)


# ----------------------------------------------------------------------
# 系统深色判定
# ----------------------------------------------------------------------
def is_dark_mode() -> bool:
    """判断当前系统环境是否处于深色模式（只看系统，不看用户偏好）。

    回退路径使用 ``QStyle.standardPalette()`` 而不是 ``QApplication.palette()``：
    后者会被 :func:`apply_theme` 写入的主题调色板覆盖，导致「自己判定自己」。
    """
    try:
        app = QtWidgets.QApplication.instance()
        if app is not None:
            scheme = app.styleHints().colorScheme()
            if scheme == QtCore.Qt.ColorScheme.Dark:
                return True
            if scheme == QtCore.Qt.ColorScheme.Light:
                return False
            # 回退：检查系统标准调色板背景亮度（不受 apply_theme 写入的调色板影响）
            window_color = app.style().standardPalette().color(
                QtGui.QPalette.ColorRole.Window
            )
            return window_color.lightness() < 128
    except Exception:  # noqa: BLE001 - 环境探测失败不应影响启动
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
    """读取六组折叠状态；无记录或内容异常时返回空字典（调用方取默认值）。

    同时处理一次性的布局迁移：预设从底部移到最上方后，旧版本保存的
    ``preset`` 折叠态（当时默认折叠）只丢弃一次，让老用户首次升级也能
    直接看到高频预设控件；之后仍按用户选择记忆。
    """
    state: dict[str, bool] = {}
    try:
        settings = _panel_settings()
        raw = settings.value(_KEY_PANEL_COLLAPSE, "")
    except Exception:  # noqa: BLE001
        return state
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "ignore")
    if raw:
        try:
            data = json.loads(str(raw))
        except (TypeError, ValueError):
            data = None
        if isinstance(data, dict):
            for key in PANEL_GROUPS:
                value = data.get(key)
                if isinstance(value, bool):
                    state[key] = value
                elif isinstance(value, (int, float)):
                    state[key] = bool(value)
    try:
        try:
            layout_version = int(settings.value(_KEY_PANEL_LAYOUT_VERSION, 1) or 1)
        except (TypeError, ValueError):
            layout_version = 1
        if layout_version < _PANEL_LAYOUT_VERSION:
            state.pop("preset", None)
            settings.setValue(_KEY_PANEL_LAYOUT_VERSION, _PANEL_LAYOUT_VERSION)
            settings.sync()
    except Exception:  # noqa: BLE001 - 偏好读写异常不应阻塞界面
        pass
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
    return build_qss(bool(dark))


# 兼容旧调用点与测试：模块级常量即两种主题的成品 QSS
_LIGHT_QSS = build_qss(False)
_DARK_QSS = build_qss(True)


def apply_theme(
    app_or_widget: QtWidgets.QWidget | QtWidgets.QApplication | None = None,
    dark: bool | None = None,
) -> None:
    """应用深色或浅色主题（调色板 + QSS）；未显式指定时优先用户偏好，其次系统。

    主题统一落在 ``QApplication`` 上（调色板 + 样式表），**不再给单个窗口写整份
    QSS 副本**：组件级样式表会遮蔽之后 app 级的主题更新，导致系统深浅色切换时
    已打开的主窗口不刷新。``app_or_widget`` 参数保留兼容旧调用点——若传入的
    窗口恰好持有旧的主题 QSS 副本，会清掉它使其重新继承 app 级主题。
    """
    if dark is None:
        dark = effective_dark()
    dark = bool(dark)
    qss = build_qss(dark)
    app = QtWidgets.QApplication.instance()
    if app is None and isinstance(app_or_widget, QtWidgets.QApplication):
        app = app_or_widget
    if app is not None:
        app.setPalette(build_palette(dark))
        app.setStyleSheet(qss)
    elif isinstance(app_or_widget, QtWidgets.QWidget):
        # 无 QApplication 的极端场景兜底（正常 GUI 不会走到）
        app_or_widget.setStyleSheet(qss)
        return
    if (
        app is not None
        and isinstance(app_or_widget, QtWidgets.QWidget)
        and app_or_widget is not app
        and app_or_widget.styleSheet() in (_LIGHT_QSS, _DARK_QSS)
    ):
        # 迁移旧调用留下的组件级主题副本，恢复"继承 app 样式表"
        app_or_widget.setStyleSheet("")


__all__ = [
    "PANEL_GROUPS",
    "THEME_PREFERENCES",
    "TOKENS",
    "apply_theme",
    "build_palette",
    "build_qss",
    "cycle_theme_preference",
    "effective_dark",
    "get_theme_preference",
    "get_theme_qss",
    "is_dark_mode",
    "load_panel_collapse_state",
    "repolish",
    "save_panel_collapse_state",
    "set_dynamic_property",
    "set_theme_preference",
    "template_text",
    "template_tokens",
    "theme_key",
    "theme_preference_label",
    "token",
]
