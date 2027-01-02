"""预览缩放/平移、首次引导、错误横幅与预设回退回归。"""

from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QFont, QPixmap, QWheelEvent
from PIL import Image
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton

from handwritesim.core import presets
from handwritesim.core.models import HandwritingParams, TextRegion
from handwritesim.core.paths import bundled_sdt_pack_path
from handwritesim.gui.main_window import MainWindow
from handwritesim.gui.theme import token
from handwritesim.gui.ui import PreviewLabel, apply_theme


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def window(qapp, tmp_path):
    apply_theme(qapp, dark=False)
    win = MainWindow(out_dir=tmp_path / "out")
    win.resize(1100, 720)
    win.show()
    qapp.processEvents()
    yield win
    win._preview_timer.stop()
    win.close()
    qapp.processEvents()


def _wheel(label: PreviewLabel, pos: QPointF, delta_y: int) -> QWheelEvent:
    return QWheelEvent(
        pos,
        pos,
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def _label(qapp, src=(800, 1000), size=(600, 500)) -> PreviewLabel:
    label = PreviewLabel()
    label.resize(*size)
    pm = QPixmap(*src)
    pm.fill(Qt.GlobalColor.white)
    label.setPixmap(pm)
    return label


def _preview_pixmap() -> QPixmap:
    pm = QPixmap(600, 800)
    pm.fill(Qt.GlobalColor.white)
    return pm


def test_wheel_zoom_keeps_anchor_and_respects_fit(qapp) -> None:
    label = _label(qapp)
    assert label.is_fit_view() and label.zoom_percent() == 50
    pos = QPointF(300, 250)
    before = label._map_to_source(pos.toPoint())
    # Qt 的 angleDelta.y() 向上滚为正：向上滚放大，向下滚缩小（与 Rust 版一致）
    label.wheelEvent(_wheel(label, pos, 240))
    assert label.zoom_percent() > 50
    after = label._map_to_source(pos.toPoint())
    assert abs(after.x() - before.x()) <= 2
    assert abs(after.y() - before.y()) <= 2

    # 连续缩小到适应窗口以下会回到 fit 模式
    for _ in range(12):
        label.wheelEvent(_wheel(label, pos, -240))
    assert label.is_fit_view()
    assert label.zoom_percent() == 50


def test_wheel_event_delivered_to_preview_zooms_and_updates_toolbar(window, qapp) -> None:
    """真实事件派发下，预览控件直接接收滚轮缩放（无需 Ctrl）并刷新缩放条。"""
    ui = window._ui
    ui.label_11.setPixmap(_preview_pixmap())
    ui.preview_stack.setCurrentWidget(ui.label_11)
    qapp.processEvents()
    label = ui.label_11
    before = label.zoom_percent()
    pos = QPointF(label.width() / 2.0, label.height() / 2.0)
    # 通过 QApplication.sendEvent 走真实事件派发，覆盖「事件被上层截获 / 控件透明」的回归
    # 向上滚（angleDelta.y() 为正）放大；从适应窗口反向滚轮缩回
    QApplication.sendEvent(label, _wheel(label, pos, 120))
    qapp.processEvents()
    assert label.zoom_percent() > before
    assert not label.is_fit_view()
    assert ui.label_zoom.text() == f"{label.zoom_percent()}%"
    assert ui.btn_zoom_fit.isEnabled()
    # 工具条上有滚轮缩放提示，用户能发现此能力
    assert ui.label_zoom_hint.text() == "滚轮缩放"
    assert "滚轮" in ui.label_zoom_hint.toolTip()
    # 反向滚轮可缩回适应窗口
    QApplication.sendEvent(label, _wheel(label, pos, -120 * 20))
    qapp.processEvents()
    assert label.is_fit_view()


def test_zoom_controls_pan_and_focus_region(qapp) -> None:
    label = _label(qapp)
    label.zoom_in()
    assert not label.is_fit_view() and label.can_pan()
    # 手动缩放后拖拽平移：累计位移改变图纸位置且不越界
    before = label._display_geometry()
    label._begin_pan(QPoint(100, 100), Qt.MouseButton.LeftButton)
    label._apply_pan(QPoint(150, 130))
    label._end_pan()
    after = label._display_geometry()
    assert after != before
    assert after is not None

    label.reset_view()
    assert label.is_fit_view()
    label.set_actual_zoom()
    assert label.zoom_percent() == 100

    # 聚焦区域：区域中心落在视口中央，比例不超过 200%
    region = QRect(200, 300, 160, 80)
    label.focus_region(region)
    assert label.zoom_percent() <= 200
    center = label._map_to_source(QPoint(label.width() // 2, label.height() // 2))
    assert abs(center.x() - 280) <= 3
    assert abs(center.y() - 340) <= 3


def test_zoom_toolbar_and_view_signal(window, qapp) -> None:
    ui = window._ui
    ui.label_11.setPixmap(_preview_pixmap())
    qapp.processEvents()
    pct0 = ui.label_11.zoom_percent()
    assert ui.label_zoom.text() == f"{pct0}%"
    assert not ui.btn_zoom_out.isEnabled()
    ui.btn_zoom_in.click()
    qapp.processEvents()
    assert ui.label_11.zoom_percent() > pct0
    assert ui.label_zoom.text().endswith("%")
    assert ui.btn_zoom_out.isEnabled() and ui.btn_zoom_fit.isEnabled()
    ui.btn_zoom_fit.click()
    qapp.processEvents()
    assert ui.label_11.is_fit_view()
    assert not ui.btn_zoom_fit.isEnabled()


def test_welcome_shown_when_empty_and_demo_starts(window) -> None:
    ui = window._ui
    assert ui.preview_stack.currentWidget() is ui.welcome_panel
    window._on_preview()
    window._preview_timer.stop()
    assert ui.error_banner.isVisible() or ui.label_error_message.text()
    assert "背景" in ui.label_error_message.text() or "字体" in ui.label_error_message.text()
    assert ui.btn_error_action.isVisible()
    ui.btn_error_close.click()
    assert not ui.error_banner.isVisible()

    window._use_demo_assets()
    window._preview_timer.stop()
    assert ui.preview_stack.currentWidget() is ui.label_11
    assert ui.textEdit.toPlainText().strip()
    assert ui.lineEdit.text().strip() and ui.lineEdit_2.text().strip()
    assert not ui.error_banner.isVisible()


def test_help_and_guide_entry(window, monkeypatch) -> None:
    from handwritesim.gui import guide_dialog as gd

    opened: list[object] = []

    class _FakeGuide:
        def __init__(self, parent=None) -> None:
            opened.append(parent)

        def exec(self) -> int:
            return 0

    monkeypatch.setattr(gd, "GuideDialog", _FakeGuide)
    window._show_guide()
    assert opened and opened[0] is window
    assert isinstance(window._ui.btn_guide, QPushButton)


def test_preset_missing_assets_falls_back_with_banner(window, tmp_path) -> None:
    ui = window._ui
    window._use_demo_assets()
    window._preview_timer.stop()
    current_font, current_bg = ui.lineEdit.text(), ui.lineEdit_2.text()
    bad = HandwritingParams(font_path="missing-font.ttf", background_path="missing-bg.png")
    path = tmp_path / "bad-preset.json"
    presets.save(path, bad)
    assert window._load_preset_with_fallback(str(path)) is True
    assert ui.lineEdit.text() == current_font
    assert ui.lineEdit_2.text() == current_bg
    assert ui.error_banner.isVisible()
    assert "回退" in ui.label_error_message.text() or "沿用" in ui.label_error_message.text()


def test_same_page_rerender_preserves_zoom_and_edit(window, qapp) -> None:
    """同页自动重渲染（如区域几何修改后）不得重置缩放/平移，也不得退出区域调整态。"""
    ui = window._ui
    ui.label_11.setPixmap(_preview_pixmap())
    window._preview_pages = [ui.label_11.pixmap()]
    window._show_page(0)
    window._regions = [TextRegion(x=20, y=20, w=120, h=80, text="字")]
    window._refresh_region_list()
    window._on_region_item_clicked(ui.region_list.item(0))
    qapp.processEvents()
    pct = ui.label_11.zoom_percent()
    assert ui.label_11.is_editing() and window._editing_row == 0

    window._on_preview_ready([Image.new("RGB", (600, 800), "white")])
    qapp.processEvents()
    assert ui.label_11.is_editing() and window._editing_row == 0
    assert ui.label_11.zoom_percent() == pct
    if pct > 50:
        assert not ui.label_11.is_fit_view()


def test_changing_page_resets_view(window, qapp) -> None:
    """同页保留视口，但真正换页必须回到适应窗口。"""
    ui = window._ui
    pm = _preview_pixmap()
    ui.label_11.setPixmap(pm)
    window._preview_pages = [pm, pm.copy()]
    window._show_page(0)
    ui.label_11.zoom_in()
    qapp.processEvents()
    assert not ui.label_11.is_fit_view()
    window._show_page(1)
    qapp.processEvents()
    assert ui.label_11.is_fit_view()


def test_auto_preview_missing_font_shows_actionable_banner(window, qapp) -> None:
    """输入正文但未选字体时，自动预览不静默：显示可操作错误横幅。"""
    ui = window._ui
    ui.textEdit.setPlainText("测试正文")
    qapp.processEvents()
    assert ui.preview_stack.currentWidget() is ui.label_11
    window._on_auto_preview()
    window._preview_timer.stop()
    assert not ui.error_banner.isHidden()
    assert "字体" in ui.label_error_message.text()
    assert ui.btn_error_action.isVisible()
    assert "选择字体" in ui.btn_error_action.text()


def test_background_first_keeps_welcome_until_preview(window, qapp, tmp_path) -> None:
    """首次引导先选背景时不立刻切到空画布；预览真正产出前保留欢迎页。"""
    ui = window._ui
    bg = tmp_path / "bg.png"
    Image.new("RGB", (300, 200), "white").save(bg)
    window._apply_simple_background([str(bg)], "测试背景", 300.0)
    window._preview_timer.stop()
    qapp.processEvents()
    assert ui.preview_stack.currentWidget() is ui.welcome_panel


def test_quiet_failure_does_not_overwrite_sticky_banner(window, qapp) -> None:
    """自动预览失败保持安静；预设回退的 sticky 横幅只能被用户关闭或明确导出失败替换。"""
    ui = window._ui
    window._show_error("预设部分资源已回退", sticky=True)
    window._worker_quiet = True
    window._on_failure("自动预览失败")
    assert ui.label_error_message.text() == "预设部分资源已回退"
    assert not ui.error_banner.isHidden()
    window._worker_quiet = False
    window._on_failure("导出失败")
    assert "导出失败" in ui.label_error_message.text()


def test_changing_background_resets_view_even_with_same_size(window, qapp, tmp_path) -> None:
    """同尺寸但更换背景（含预设换背景）后预览完成必须回到适应窗口，不能被关闭横幅误清标记。"""
    ui = window._ui
    pm = _preview_pixmap()
    ui.label_11.setPixmap(pm)
    window._preview_pages = [pm]
    window._show_page(0)
    ui.label_11.zoom_in()
    qapp.processEvents()
    assert not ui.label_11.is_fit_view()
    bg = tmp_path / "new-bg.png"
    Image.new("RGB", (300, 200), "white").save(bg)
    window._apply_simple_background([str(bg)], "新背景", 300.0)
    window._preview_timer.stop()
    window._hide_error()  # 模拟载入预设后关闭旧横幅，不应清掉待重置视口标记
    window._on_preview_ready([Image.new("RGB", (600, 800), "white")])
    qapp.processEvents()
    assert ui.label_11.is_fit_view()


def test_zoom_label_updates_after_welcome_switch_and_resize(window, qapp) -> None:
    """首次背景预览从欢迎页切到画布、以及窗口 resize 后，缩放百分比必须与真实比例一致。"""
    ui = window._ui
    window._preview_timer.stop()
    assert ui.preview_stack.currentWidget() is ui.welcome_panel
    window._on_preview_ready([Image.new("RGB", (600, 800), "white")])
    qapp.processEvents()
    assert ui.preview_stack.currentWidget() is ui.label_11
    assert ui.label_zoom.text() == f"{ui.label_11.zoom_percent()}%"

    window.resize(1500, 1000)
    for _ in range(4):
        qapp.processEvents()
    assert ui.label_zoom.text() == f"{ui.label_11.zoom_percent()}%"
    assert ui.label_11.zoom_percent() > 0


def test_malformed_preset_field_shows_banner_instead_of_raising(window, tmp_path) -> None:
    """预设字段类型错误时载入失败必须落到错误横幅，不能把异常直接抛给事件循环。"""
    ui = window._ui
    before_font, before_bg = ui.lineEdit.text(), ui.lineEdit_2.text()
    path = tmp_path / "malformed.json"
    path.write_text(
        json.dumps({"version": 3, "params": {"font_path": 123, "background_path": [1, 2]}}),
        encoding="utf-8",
    )
    assert window._load_preset_with_fallback(str(path)) is False
    assert ui.lineEdit.text() == before_font and ui.lineEdit_2.text() == before_bg
    assert not ui.error_banner.isHidden()
    assert "载入预设失败" in ui.label_error_message.text()


def test_demo_keeps_sticky_resource_fallback_banner(window, qapp, tmp_path, monkeypatch) -> None:
    """示例素材预设发生资源回退后，sticky 报告不能被 _use_demo_assets 无条件清掉。"""
    import handwritesim.gui.main_window as mw_mod

    root = tmp_path / "asset_root"
    (root / "fonts").mkdir(parents=True)
    (root / "backgrounds").mkdir()
    (root / "presets").mkdir()
    (root / "fonts" / "demo.ttf").write_bytes(b"demo")
    Image.new("RGB", (10, 10), "white").save(root / "backgrounds" / "bg.png")
    (root / "presets" / "华阳体 实线信纸.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mw_mod, "assets_root", lambda: str(root))

    ui = window._ui

    def fake_load(path):
        window._show_error("已载入预设；部分资源不可用，已自动沿用当前资产：\n1. [font_path] 已回退", sticky=True)
        return True

    monkeypatch.setattr(window, "_load_preset_with_fallback", fake_load)
    window._use_demo_assets()
    window._preview_timer.stop()
    qapp.processEvents()
    assert window._error_sticky is True
    assert not ui.error_banner.isHidden()
    assert "部分资源不可用" in ui.label_error_message.text()


def test_preset_sdt_fallback_uses_bundled_pack_as_current_asset(window, tmp_path) -> None:
    """输入框为空时实际生效的内置 SDT 包应作为资源回退的当前资产。"""
    pack = bundled_sdt_pack_path()
    if not pack or not Path(pack).is_file():
        pytest.skip("仓库未附带内置 SDT 轨迹包")
    fonts = sorted((Path(__file__).resolve().parent.parent / "fonts").glob("*.ttf"))
    if not fonts:
        pytest.skip("仓库未附带字体")
    bg = tmp_path / "bg.png"
    Image.new("RGB", (120, 160), "white").save(bg)
    ui = window._ui
    ui.lineEdit.setText(str(fonts[0]))
    ui.lineEdit_2.setText(str(bg))
    ui.lineEdit_sdt_pack.clear()
    ui.checkBox_sdt.setChecked(True)
    bad = HandwritingParams(
        font_path="missing-font.ttf",
        background_path="missing-bg.png",
        sdt_enabled=True,
        sdt_pack_path=str(tmp_path / "missing-pack.zip"),
    )
    path = tmp_path / "sdt-fallback.json"
    presets.save(path, bad)
    assert window._load_preset_with_fallback(str(path)) is True
    assert ui.checkBox_sdt.isChecked()
    assert Path(ui.lineEdit_sdt_pack.text()) == Path(pack)
    assert not ui.error_banner.isHidden()


def test_quiet_failure_without_sticky_shows_banner(window) -> None:
    """自动预览 worker 失败且没有 sticky 提示时，用横幅说明原因而不是只改状态栏。"""
    ui = window._ui
    window._hide_error()
    window._worker_quiet = True
    try:
        window._on_failure("字体文件损坏")
    finally:
        window._worker_quiet = False
    assert not ui.error_banner.isHidden()
    assert "字体文件损坏" in ui.label_error_message.text()


def test_preset_combo_resets_after_failed_load(window, qapp, tmp_path, monkeypatch) -> None:
    ui = window._ui
    path = tmp_path / "bad.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(window, "_load_preset_with_fallback", lambda p: False)
    ui.combo_preset.addItem("坏预设", userData=str(path))
    qapp.processEvents()
    ui.combo_preset.setCurrentIndex(ui.combo_preset.count() - 1)
    qapp.processEvents()
    assert ui.combo_preset.currentIndex() == 0


def test_preview_canvas_color_follows_light_and_dark_theme(qapp) -> None:
    """浅色主题预览画布必须使用浅色 preview_bg，不能因 QSS 覆盖控件调色板而误判为深色。"""
    try:
        apply_theme(qapp, dark=False)
        label = PreviewLabel()
        label.resize(400, 300)
        pm = QPixmap(200, 200)
        pm.fill(Qt.GlobalColor.white)
        label.setPixmap(pm)
        label.show()
        qapp.processEvents()
        image = label.grab().toImage()
        assert QColor(image.pixel(10, 150)).name() == token("preview_bg", False)
        assert token("preview_bg", False) == "#e8edf1"

        apply_theme(qapp, dark=True)
        qapp.processEvents()
        image = label.grab().toImage()
        assert QColor(image.pixel(10, 150)).name() == token("preview_bg", True)
        assert token("preview_bg", True) == "#070b10"
    finally:
        apply_theme(qapp, dark=False)


def test_welcome_panel_step_text_not_clipped_at_minimum_size(window, qapp) -> None:
    """最小窗口（960x640）与字体放大时，三步卡片说明文字必须完整显示且不与按钮行重叠。"""
    win = window
    win.resize(960, 640)
    for _ in range(6):
        qapp.processEvents()
    ui = win._ui
    wp = ui.welcome_panel
    cards = wp.findChildren(QFrame, "welcome_step")
    descs = wp.findChildren(QLabel, "welcome_step_desc")
    assert len(cards) == 3 and len(descs) == 3

    def assert_cards_fit() -> None:
        for card, desc in zip(cards, descs):
            # 说明标签自身高度要能容纳按当前宽度换行后的全部文字
            assert desc.height() >= desc.heightForWidth(desc.width())
            # 标签底部不能超出卡片
            assert desc.geometry().top() + desc.height() <= card.height()

    def assert_panel_fits() -> None:
        # 卡片底部不能压到下方的按钮行
        assert wp.btn_welcome_demo.geometry().top() >= max(
            card.geometry().bottom() for card in cards
        )
        # 引导面板底部内容不能超出内容容器（内容高于视口时由滚动条兜底）
        assert wp.btn_welcome_guide.geometry().bottom() <= wp._content.height()

    assert_cards_fit()
    assert_panel_fits()

    # 模拟系统字体放大：自动换行需要更多行，卡片高度应随 heightForWidth 增长而不是裁切
    for desc in descs:
        desc.setFont(QFont(desc.font().family(), 18))
        desc.updateGeometry()
    wp.resize(wp.width() + 1, wp.height())
    for _ in range(6):
        qapp.processEvents()
    assert_cards_fit()

    # 最小窗口下再叠加错误横幅（预览区更矮）：欢迎页进入滚动兜底，卡片与按钮行
    # 不能在内容坐标里重叠，说明文字仍要完整。
    window.resize(960, 640)
    qapp.processEvents()
    window._show_error("很长的错误提示。" * 30, action_text="选择字体…", action=lambda: None)
    for _ in range(6):
        qapp.processEvents()
    assert_cards_fit()
    assert_panel_fits()
    window._hide_error()
