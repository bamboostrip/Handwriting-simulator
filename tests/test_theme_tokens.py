"""主题 token 完整性测试。

这两条断言是整套主题方案的安全网：原先两份 QSS 是复制粘贴，
新增一个控件样式必须记得两边都改，漏一侧就会在某个主题下露出
未配色的控件。现在颜色集中在 TOKENS，键集合一致性由测试强制。
"""

from __future__ import annotations

import re

import pytest

from handwritesim.gui.theme import (
    TOKENS,
    build_palette,
    build_qss,
    template_text,
    template_tokens,
)

_HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")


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
    primary = {"darwin": "Kaiti SC", "win32": "楷体"}.get(sys.platform, "Noto Sans CJK SC")
    assert qss.split("font-family:", 1)[1].lstrip().startswith(f'"{primary}"')
    # 不允许再用覆盖整个 font 的简写（会丢掉字体栈）
    assert 'font: 10pt "楷体"' not in qss


@pytest.mark.parametrize("dark", [False, True])
def test_build_qss_and_palette(dark: bool) -> None:
    """两套主题都能生成 QSS 与调色板，且 colors 来自 token。"""
    qss = build_qss(dark)
    assert "QPushButton[collapsible=\"true\"]" in qss
    assert "${" not in qss, "模板占位符未被完全替换"

    palette = build_palette(dark)
    from PyQt6.QtGui import QPalette

    window = palette.color(QPalette.ColorRole.Window).name()
    assert window == TOKENS["dark" if dark else "light"]["bg"]


def test_qss_diff_between_themes_is_only_colors() -> None:
    """两套主题的 QSS 结构应完全一致，只有颜色不同。"""
    def normalize(text: str) -> str:
        return _HEX.sub("<color>", text)

    light = normalize(build_qss(False))
    dark = normalize(build_qss(True))
    # 仅允许箭头 svg 路径不同（深色/浅色两枚图标）
    light = re.sub(r'url\("[^"]*"\)', 'url("<icon>")', light)
    dark = re.sub(r'url\("[^"]*"\)', 'url("<icon>")', dark)
    assert light == dark
