"""主题 token 完整性测试。

原先两份 QSS 是复制粘贴，新增一个控件样式必须记得两边都改，漏一侧就会在
某个主题下露出未配色的控件。现在颜色集中在 ``theme.TOKENS``，结构只写一份
``base.qss.tmpl``，键集合一致性与模板占位符完整性由本文件守护。
"""

from __future__ import annotations

import os
import re

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6 import QtGui, QtWidgets

from handwritesim.gui import theme
from handwritesim.gui.theme import (
    TOKENS,
    build_palette,
    build_qss,
    template_text,
    template_tokens,
)

_HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_tokens_symmetric() -> None:
    """浅色与深色必须定义完全相同的 token 键，防止只加了一边。"""
    light = set(TOKENS["light"])
    dark = set(TOKENS["dark"])
    assert light == dark, f"两主题 token 不一致：仅浅色 {light - dark}，仅深色 {dark - light}"


def test_template_tokens_defined() -> None:
    """模板里引用的每个 ${token} 都必须在色表里存在。"""
    used = template_tokens()
    missing = used - set(TOKENS["light"])
    assert not missing, f"模板引用了未定义的 token：{sorted(missing)}"


def test_template_has_no_hardcoded_colors() -> None:
    """模板本身不允许出现颜色字面量（必须走 token）。"""
    literals = _HEX.findall(template_text())
    assert not literals, f"模板里仍有硬编码颜色：{sorted(set(literals))}"


def test_font_family_has_platform_fallbacks() -> None:
    """界面字体必须是跨平台字体栈，且本平台字体排在首位。

    「楷体」是 Windows 字体名，macOS 对应 Kaiti SC / STKaiti；若把缺失的
    字体排在首位，macOS 会回退成宋体（笔画发细、与设计不符）。
    """
    import sys

    qss = build_qss(False)
    assert "font-family:" in qss
    primary = {
        "darwin": "PingFang SC",
        "win32": "Microsoft YaHei UI",
    }.get(sys.platform, "Noto Sans CJK SC")
    assert qss.split("font-family:", 1)[1].lstrip().startswith(f'"{primary}"')
    # 不允许再用覆盖整个 font 的简写（会丢掉字体栈）
    assert 'font: 10pt "楷体"' not in qss


@pytest.mark.parametrize("dark", [False, True])
def test_build_qss_and_palette(qapp, dark: bool) -> None:
    """两套主题都能生成 QSS 与调色板，且颜色来自 token。"""
    qss = build_qss(dark)
    assert 'QPushButton[collapsible="true"]' in qss
    assert 'QLabel[accent="true"]' in qss
    assert "QMainWindow, QDialog, QMessageBox" in qss
    assert "${" not in qss, "模板占位符未被完全替换"

    palette = build_palette(dark)
    key = "dark" if dark else "light"
    role = QtGui.QPalette.ColorRole
    assert palette.color(role.Window).name() == TOKENS[key]["bg"]
    assert palette.color(role.Base).name() == TOKENS[key]["field_bg"]
    assert palette.color(role.Text).name() == TOKENS[key]["field_fg"]
    assert palette.color(role.Highlight).name() == TOKENS[key]["accent"]
    assert palette.color(role.HighlightedText).name() == TOKENS[key]["sel_fg"]


def test_qss_diff_between_themes_is_only_colors() -> None:
    """两套主题的 QSS 结构应完全一致，只有颜色与箭头图标不同。"""

    def normalize(text: str) -> str:
        text = _HEX.sub("<color>", text)
        return re.sub(r'url\("[^"]*"\)', 'url("<icon>")', text)

    assert normalize(build_qss(False)) == normalize(build_qss(True))


def test_theme_module_reexport_from_ui() -> None:
    """ui.py 按原路径重新导出主题 API，既有调用方与测试无需改导入。"""
    from handwritesim.gui import ui as ui_module

    for name in (
        "_LIGHT_QSS",
        "_DARK_QSS",
        "apply_theme",
        "get_theme_qss",
        "is_dark_mode",
        "effective_dark",
        "get_theme_preference",
        "set_theme_preference",
        "cycle_theme_preference",
        "theme_preference_label",
        "load_panel_collapse_state",
        "save_panel_collapse_state",
    ):
        assert getattr(ui_module, name) is getattr(theme, name), name


def test_apply_theme_writes_palette_without_polluting_system_detection(qapp) -> None:
    """apply_theme 写入主题调色板后，is_dark_mode() 仍只反映系统判定。"""
    original_palette = QtGui.QPalette(qapp.palette())
    original_qss = qapp.styleSheet()
    try:
        before = theme.is_dark_mode()
        theme.apply_theme(qapp, dark=True)
        assert qapp.palette().color(QtGui.QPalette.ColorRole.Window).name() == TOKENS["dark"]["bg"]
        assert qapp.styleSheet() == theme._DARK_QSS
        # 主题调色板不应反过来改变"系统是否深色"的判定
        assert theme.is_dark_mode() is before
    finally:
        qapp.setPalette(original_palette)
        qapp.setStyleSheet(original_qss)


def test_apply_theme_with_widget_argument_is_app_level(qapp) -> None:
    """apply_theme(窗口) 也只在 QApplication 层生效，并清掉旧调用留下的组件级主题副本。"""
    original_palette = QtGui.QPalette(qapp.palette())
    original_qss = qapp.styleSheet()
    widget = QtWidgets.QWidget()
    try:
        theme.apply_theme(widget, dark=True)
        assert widget.styleSheet() == ""
        assert qapp.styleSheet() == theme._DARK_QSS

        # 模拟旧调用留下的组件级主题 QSS：再次 apply_theme 时应清除，恢复继承 app 样式表
        widget.setStyleSheet(theme._DARK_QSS)
        theme.apply_theme(widget, dark=True)
        assert widget.styleSheet() == ""
    finally:
        widget.close()
        qapp.setPalette(original_palette)
        qapp.setStyleSheet(original_qss)


def test_set_dynamic_property_repolishes_only_on_change(qapp) -> None:
    """动态属性值变化才触发 repolish；相同值重复设置应跳过。"""
    widget = QtWidgets.QWidget()
    theme.set_dynamic_property(widget, "primary", True)
    assert widget.property("primary") is True
    # 值未变化时不抛错、不改变属性
    theme.set_dynamic_property(widget, "primary", True)
    assert widget.property("primary") is True
    theme.set_dynamic_property(widget, "primary", False)
    assert widget.property("primary") is False
    widget.close()
