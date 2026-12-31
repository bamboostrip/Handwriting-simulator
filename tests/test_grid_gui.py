"""GUI 接入：格子控件、识别、换背景失效、预设回填与预览缩放。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QRect, QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from handwritesim.core.grid import GridLayout
from handwritesim.core.models import (
    HandwritingParams,
    HandwritingRole,
    InkParams,
    Paragraph,
    TextRegion,
    TextRun,
)
from handwritesim.gui.main_window import MainWindow

_FONTS = (
    r"C:\Windows\Fonts\simkai.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
)
_BG = Path(__file__).resolve().parent.parent / "backgrounds" / "红作文 格子.webp"


def _font() -> str:
    for font in _FONTS:
        if os.path.exists(font):
            return font
    pytest.skip("未找到系统 CJK 字体")


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def panel_settings(tmp_path: Path, monkeypatch) -> Path:
    import handwritesim.gui.theme as theme_module

    ini = tmp_path / "panel-settings.ini"
    monkeypatch.setattr(
        theme_module,
        "_panel_settings",
        lambda: QSettings(str(ini), QSettings.Format.IniFormat),
    )
    return ini


@pytest.fixture()
def window(qapp, tmp_path: Path):
    win = MainWindow(out_dir=tmp_path / "out")
    win._ui.lineEdit.setText(_font())
    bg = tmp_path / "bg.png"
    Image.new("RGB", (400, 300), "white").save(bg)
    win._ui.lineEdit_2.setText(str(bg))
    win._ui.textEdit.setPlainText("永国中一")
    yield win
    win.close()


def _set_valid_grid(ui, *, x0=10.0, y0=20.0, w=60.0, h=60.0, step=80.0, cols=2, rows=2, center=True):
    ui.checkBox_grid.setChecked(True)
    ui.doubleSpinBox_grid_x0.setValue(x0)
    ui.doubleSpinBox_grid_y0.setValue(y0)
    ui.doubleSpinBox_grid_cell_w.setValue(w)
    ui.doubleSpinBox_grid_cell_h.setValue(h)
    ui.doubleSpinBox_grid_row_step.setValue(step)
    ui.spinBox_grid_cols.setValue(cols)
    ui.spinBox_grid_rows.setValue(rows)
    ui.checkBox_grid_center.setChecked(center)


def test_grid_controls_default_off_and_present_in_sim_section(window) -> None:
    ui = window._ui
    assert ui.checkBox_grid.isChecked() is False
    assert ui.checkBox_grid.text().startswith("启用格子对齐")
    assert ui.group_grid.isAncestorOf(ui.btn_detect_grid)
    assert ui.sections["sim"].body.isAncestorOf(ui.group_grid)
    for widget in (
        ui.doubleSpinBox_grid_x0,
        ui.doubleSpinBox_grid_y0,
        ui.doubleSpinBox_grid_cell_w,
        ui.doubleSpinBox_grid_row_step,
        ui.doubleSpinBox_grid_cell_h,
        ui.spinBox_grid_cols,
        ui.spinBox_grid_rows,
        ui.checkBox_grid_center,
    ):
        assert ui.group_grid.isAncestorOf(widget)
        assert widget.isEnabled() is False  # 未启用时不可误改
    assert window.collect_params().grid is None
    # 工具提示说明原图坐标/含义
    assert "背景原图像素" in ui.doubleSpinBox_grid_x0.toolTip()
    assert "背景原图像素" in ui.doubleSpinBox_grid_cell_w.toolTip()
    assert ui.spinBox_grid_cols.specialValueText() == "自动"


def test_grid_controls_roundtrip_to_params_and_preset(window, tmp_path: Path) -> None:
    ui = window._ui
    _set_valid_grid(ui, x0=12.5, y0=20.25, w=33.3, h=30.5, step=44.4, cols=0, rows=0, center=False)
    params = window.collect_params()
    assert params.grid is not None
    g = params.grid
    assert (g.x0, g.y0, g.cell_w, g.cell_h, g.row_step, g.cols, g.rows, g.center) == (
        12.5, 20.25, 33.3, 30.5, 44.4, 0, 0, False
    )
    # apply_params 回填到另一窗口：已启用并用 New grid 覆盖旧值
    win2 = MainWindow(out_dir=tmp_path / "out2")
    win2._ui.lineEdit_2.setText(ui.lineEdit_2.text())
    win2.apply_params(params)
    g2 = win2.collect_params().grid
    assert g2 == g
    assert win2._ui.checkBox_grid.isChecked() is True
    assert win2._ui.spinBox_grid_cols.value() == 0
    # 无 grid 的旧预设/参数必须取消启用，旧 grid 不残留
    win2.apply_params(HandwritingParams(font_path=_font(), background_path=ui.lineEdit_2.text()))
    assert win2._ui.checkBox_grid.isChecked() is False
    assert win2.collect_params().grid is None
    win2.close()


def test_detect_grid_button_populates_controls(window, monkeypatch) -> None:
    if not _BG.is_file():
        pytest.skip("缺少真实稿纸背景")
    ui = window._ui
    # 当前白底上启用了一个手工格子；切换到真实稿纸后旧格子必须先被作废。
    _set_valid_grid(ui, w=10.1, step=10.1, cols=1, rows=1)
    ui.lineEdit_2.setText(str(_BG))
    assert ui.checkBox_grid.isChecked() is False
    ui.btn_detect_grid.click()
    assert ui.checkBox_grid.isChecked() is True
    g = window.collect_params().grid
    assert g is not None and g.is_valid()
    assert (g.cols, g.rows) == (20, 20)
    assert abs(g.cell_w - 178.3) < 2.0
    assert abs(g.row_step - 292.7) < 2.0
    assert "20 列 × 20 行" in ui.label_grid_info.text()
    assert "置信度" in ui.label_grid_info.text()
    assert g.center is True


def test_enabling_grid_automatically_detects_background(window, monkeypatch) -> None:
    """首次勾选启用时直接识别当前稿纸，不需要再点“按背景识别格子”。"""
    if not _BG.is_file():
        pytest.skip("缺少真实稿纸背景")
    ui = window._ui
    ui.lineEdit_2.setText(str(_BG))
    dialogs: list[tuple] = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: dialogs.append(a)))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: dialogs.append(a)))
    assert ui.checkBox_grid.isChecked() is False
    ui.checkBox_grid.click()
    assert ui.checkBox_grid.isChecked() is True
    g = window.collect_params().grid
    assert g is not None and g.is_valid()
    assert (g.cols, g.rows) == (20, 20)
    assert abs(g.cell_w - 178.3) < 2.0
    assert "已识别" in ui.label_grid_info.text() and "置信度" in ui.label_grid_info.text()
    assert dialogs == []  # 自动识别成功不弹模态框


def test_enabling_grid_auto_detection_failure_is_silent_and_allows_manual_entry(window, monkeypatch) -> None:
    """白纸/横线纸自动识别失败只在状态行提示，不弹模态框；控件保持可手填。"""
    ui = window._ui
    dialogs: list[tuple] = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: dialogs.append(a)))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: dialogs.append(a)))
    ui.checkBox_grid.click()
    assert ui.checkBox_grid.isChecked() is True
    g = window.collect_params().grid
    assert g is not None and not g.is_valid()
    assert "手动填写" in ui.label_grid_info.text() or "未识别" in ui.label_grid_info.text()
    assert dialogs == []
    assert ui.doubleSpinBox_grid_x0.isEnabled()


def test_detect_grid_failure_prompts_manual_without_crashing(window, monkeypatch) -> None:
    ui = window._ui
    shown: list[tuple] = []
    monkeypatch.setattr(
        QMessageBox, "information", lambda *args, **kwargs: shown.append(args) or QMessageBox.StandardButton.Ok
    )
    ui.btn_detect_grid.click()  # 当前背景纯白
    assert shown, "识别失败应给出可操作提示"
    assert "手动填写" in ui.label_grid_info.text()
    assert window.collect_params().grid is None
    # 无有效背景时：提示先选背景，不抛异常
    ui.lineEdit_2.setText("")
    ui.btn_detect_grid.click()
    assert "未找到背景图片" in ui.label_grid_info.text()


def test_changing_background_invalidates_enabled_grid(window, tmp_path: Path) -> None:
    ui = window._ui
    _set_valid_grid(ui)
    assert ui.checkBox_grid.isChecked() is True
    new_bg = tmp_path / "new_paper.png"
    Image.new("RGB", (400, 300), "white").save(new_bg)
    ui.lineEdit_2.setText(str(new_bg))
    assert ui.checkBox_grid.isChecked() is False
    assert window.collect_params().grid is None
    assert "失效" in ui.label_grid_info.text() or "重新识别" in ui.label_grid_info.text()


def test_disabled_grid_is_still_cleared_on_background_change(window, tmp_path: Path) -> None:
    """旧格距不能通过“关掉再换纸再打开”绕过失效逻辑。"""
    ui = window._ui
    _set_valid_grid(ui, x0=10.0, y0=20.0, w=60.0, h=60.0, step=80.0, cols=2, rows=2)
    ui.checkBox_grid.setChecked(False)  # 手动关闭，旧几何仍在控件里
    new_bg = tmp_path / "new_paper.png"
    Image.new("RGB", (400, 300), "white").save(new_bg)
    ui.lineEdit_2.setText(str(new_bg))
    assert "失效" in ui.label_grid_info.text()
    # 重新勾选也不能套用上一张纸的格距：几何已清空 -> 待完善，校验拒绝
    ui.checkBox_grid.setChecked(True)
    params = window.collect_params()
    assert params.grid is not None and not params.grid.is_valid()
    with pytest.raises(HandwritingParams.ValidationError, match="格子对齐参数无效"):
        params.validate(require_text=False)


def test_loading_preset_without_grid_clears_previous_grid_controls(window, tmp_path: Path) -> None:
    ui = window._ui
    _set_valid_grid(ui, x0=10.0, y0=20.0, w=60.0, h=60.0, step=80.0, cols=2, rows=2)
    old = window.collect_params()
    old.font_path = _font()
    old.background_path = ui.lineEdit_2.text()
    window.apply_params(old)
    assert window.collect_params().grid is not None
    # 载入无 grid 的旧版预设
    plain = HandwritingParams(font_path=_font(), background_path=old.background_path)
    window.apply_params(plain)
    assert ui.checkBox_grid.isChecked() is False
    assert window.collect_params().grid is None
    assert ui.doubleSpinBox_grid_cell_w.value() == 0.0
    assert ui.spinBox_grid_cols.value() == 0
    # 再次勾选不会复用旧格距
    ui.checkBox_grid.setChecked(True)
    g = window.collect_params().grid
    assert g is not None and not g.is_valid()


def test_apply_params_rejects_invalid_ink_without_stuck_flags(window) -> None:
    bad = HandwritingParams(
        font_path=_font(),
        background_path=window._ui.lineEdit_2.text(),
        ink=InkParams(elasticity=5.0),
    )
    before = window.collect_params()
    with pytest.raises(HandwritingParams.ValidationError, match="墨迹参数无效"):
        window.apply_params(bad)
    assert window._applying_params is False
    assert window._applying_grid is False
    # 非法预设被拒绝且不会把非法值截断后悄悄应用到界面
    assert window.collect_params().ink == before.ink
    # 合法回填后可正常再次应用
    window.apply_params(before)
    assert window._applying_params is False
    bad_sdt = HandwritingParams(
        font_path=_font(),
        background_path=window._ui.lineEdit_2.text(),
        sdt_enabled="yes",  # type: ignore[arg-type]
    )
    with pytest.raises(HandwritingParams.ValidationError, match="sdt_enabled"):
        window.apply_params(bad_sdt)
    assert window._applying_params is False
    bad_path = HandwritingParams(
        font_path=_font(),
        background_path=window._ui.lineEdit_2.text(),
        sdt_pack_path=123,  # type: ignore[arg-type]
    )
    with pytest.raises(HandwritingParams.ValidationError, match="sdt_pack_path"):
        window.apply_params(bad_path)
    assert window._applying_params is False


def test_manual_grid_edit_updates_info_and_invalid_blocks_preview(window, monkeypatch) -> None:
    ui = window._ui
    _set_valid_grid(ui)
    ui.doubleSpinBox_grid_cell_w.setValue(0.5)  # 非法：格宽 <= 1
    assert "待完善" in ui.label_grid_info.text()
    raw = window.collect_params()
    with pytest.raises(HandwritingParams.ValidationError, match="格子对齐参数无效"):
        raw.validate(require_text=False)
    started: list[object] = []
    monkeypatch.setattr(window, "_start_worker", lambda *a, **k: started.append((a, k)) or True)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: QMessageBox.StandardButton.Ok)
    window._on_preview()
    assert started == [], "非法 grid 不能进入渲染线程"


def test_toggling_grid_off_and_on_refreshes_info_label(window) -> None:
    ui = window._ui
    _set_valid_grid(ui, x0=10.0, y0=20.0, w=60.0, h=60.0, step=80.0, cols=2, rows=2)
    ui.checkBox_grid.setChecked(False)
    assert "未启用" in ui.label_grid_info.text()
    ui.checkBox_grid.setChecked(True)
    assert "未启用" not in ui.label_grid_info.text()
    assert "格宽 60.00" in ui.label_grid_info.text()


def test_downsample_preserves_grid_floats_and_new_fields(window, tmp_path: Path) -> None:
    ui = window._ui
    big = tmp_path / "big.png"
    Image.new("RGB", (1500, 400), "white").save(big)
    ui.lineEdit_2.setText(str(big))
    p = window.collect_params()
    p.grid = GridLayout(x0=100.7, y0=10.3, cell_w=33.3, row_step=44.4, cell_h=30.2, cols=7, rows=5, center=False)
    p.sdt_enabled = False
    p.sdt_pack_path = str(tmp_path / "pack.zip")
    p.ink = InkParams(enabled=True, elasticity=0.4)
    p.paragraphs = [Paragraph(runs=[TextRun(text="永", no_math=True)])]
    p.regions = [
        TextRegion(
            x=10, y=20, w=100, h=80,
            paragraphs=[
                Paragraph(
                    runs=[TextRun(text="国", role_id=0, font_size=36, no_math=True)]
                )
            ],
            table_index=2,
        )
    ]
    window._preview_max_width = 1000  # scale = 2/3
    preview = window._downsample_preview(p)
    scale = 1000 / 1500
    assert preview.grid is not None and p.grid is not None
    assert preview.grid.x0 == pytest.approx(100.7 * scale)
    assert preview.grid.cell_w == pytest.approx(33.3 * scale)
    assert preview.grid.x0 != round(preview.grid.x0)  # 未整数截断
    assert (preview.grid.cols, preview.grid.rows, preview.grid.center) == (7, 5, False)
    # 原始参数不被缩放污染
    assert p.grid.x0 == 100.7 and p.grid.cell_w == 33.3
    assert preview.sdt_pack_path == p.sdt_pack_path
    assert preview.ink == p.ink
    assert preview.paragraphs[0].runs[0].no_math is True
    preview_region = preview.regions[0]
    assert preview_region.table_index == 2
    assert preview_region.paragraphs[0].runs[0].no_math is True
    assert preview_region.paragraphs[0].runs[0].font_size == pytest.approx(36 * scale, abs=0.1)
    assert p.regions[0].table_index == 2 and p.regions[0].paragraphs[0].runs[0].font_size == 36


def test_sdt_and_ink_controls_default_off_and_roundtrip(window, tmp_path: Path) -> None:
    from handwritesim.core.paths import bundled_sdt_pack_path

    ui = window._ui
    assert ui.checkBox_sdt.isChecked() is False
    assert ui.checkBox_ink.isChecked() is False
    assert window.collect_params().sdt_enabled is False
    assert window.collect_params().ink is None
    bundled = Path(bundled_sdt_pack_path())
    assert bundled.is_file() and bundled.name == "sdt_trajectories.zip"
    assert ui.lineEdit_sdt_pack.text() == str(bundled)
    assert window.collect_params().sdt_pack_path == str(bundled)
    assert "实验" in ui.group_sdt.title() and "实验" in ui.group_ink.title()
    pack = tmp_path / "custom.zip"
    pack.write_bytes(b"not-empty")
    p = window.collect_params()
    p.sdt_enabled = True
    p.sdt_pack_path = str(pack)
    p.ink = InkParams(
        enabled=True, elasticity=0.5, density_jitter=0.25,
        dry_brush_probability=0.75, dry_brush_min_opacity=0.4,
    )
    window.apply_params(p)
    assert ui.checkBox_sdt.isChecked() is True
    assert ui.lineEdit_sdt_pack.text() == str(pack)
    assert ui.checkBox_ink.isChecked() is True
    got = window.collect_params()
    assert got.sdt_enabled is True and got.sdt_pack_path == str(pack)
    assert got.ink is not None and got.ink.enabled is True
    assert got.ink.elasticity == pytest.approx(0.5)
    assert got.ink.density_jitter == pytest.approx(0.25)
    assert got.ink.dry_brush_probability == pytest.approx(0.75)
    assert got.ink.dry_brush_min_opacity == pytest.approx(0.4)
    # 关闭后回到 None / 旧行为
    ui.checkBox_ink.setChecked(False)
    ui.checkBox_sdt.setChecked(False)
    got = window.collect_params()
    assert got.ink is None and got.sdt_enabled is False
    # 旧预设/空路径回填时显示实际生效的内置包，而不是留下空白输入框。
    p.sdt_pack_path = ""
    window.apply_params(p)
    assert ui.lineEdit_sdt_pack.text() == str(bundled)


def test_markdown_button_present_in_import_group(window) -> None:
    ui = window._ui
    assert ui.btn_import_markdown.text() == "导入 Markdown 正文文本 (.md)"
    assert ui.sections["import"].body.isAncestorOf(ui.btn_import_markdown)
    # 显式点击入口连接到导入处理
    called: list[bool] = []
    ui.btn_import_markdown.clicked.disconnect()
    ui.btn_import_markdown.clicked.connect(lambda: called.append(True))
    ui.btn_import_markdown.click()
    assert called == [True]


def test_fresh_window_sigma_defaults_match_legacy_rendering(window) -> None:
    """首启时界面显示值就是实际采集值，并保留基线的默认扰动（2/2/2/4/4）。"""
    ui = window._ui
    assert (
        ui.spinBox.value(),
        ui.spinBox_2.value(),
        ui.spinBox_3.value(),
        ui.spinBox_4.value(),
        ui.spinBox_5.value(),
    ) == (2.0, 2.0, 2.0, 4.0, 4.0)
    got = window.collect_params()
    assert (
        got.word_spacing_sigma,
        got.line_spacing_sigma,
        got.font_size_sigma,
        got.perturb_x_sigma,
        got.perturb_y_sigma,
    ) == (2.0, 2.0, 2.0, 4.0, 4.0)


def test_gui_preserves_large_sigma_and_miswrite_rate_and_rejects_bad_enum_atomically(window) -> None:
    params = window.collect_params()
    params.miswrite_rate = 0.5
    params.line_spacing_sigma = 150
    params.word_spacing_sigma = 120
    params.font_size_sigma = 110
    params.perturb_x_sigma = 140
    params.perturb_y_sigma = 130
    window.apply_params(params)
    got = window.collect_params()
    assert got.miswrite_rate == pytest.approx(0.5)
    assert (got.line_spacing_sigma, got.word_spacing_sigma, got.font_size_sigma,
            got.perturb_x_sigma, got.perturb_y_sigma) == (150, 120, 110, 140, 130)

    before_font = window._ui.lineEdit.text()
    before_size = window._ui.lineEdit_9.text()
    bad = window.collect_params()
    bad.font_path = "C:/Windows/Fonts/simsun.ttc"
    bad.font_size = 77
    bad.miswrite_strikeout_style = "bogus"
    with pytest.raises(HandwritingParams.ValidationError, match="涂改方式"):
        window.apply_params(bad)
    assert window._ui.lineEdit.text() == before_font
    assert window._ui.lineEdit_9.text() == before_size


def test_downsample_scales_multipage_backgrounds_role_spacing_and_tiny_region_font(window, tmp_path: Path) -> None:
    big1 = tmp_path / "page1.png"
    big2 = tmp_path / "page2.png"
    Image.new("RGB", (5000, 200), "white").save(big1)
    Image.new("RGB", (5000, 200), "white").save(big2)
    params = window.collect_params()
    params.background_path = str(big1)
    params.background_pages = [str(big1), str(big2)]
    params.font_size = 100
    params.roles = [HandwritingRole(
        id=2, word_spacing=40, line_spacing=60,
        word_spacing_sigma=8, line_spacing_sigma=10,
    )]
    params.regions = [TextRegion(x=5, y=5, w=50, h=40, text="永", font_size=1, role_id=2)]
    params.paragraphs = [Paragraph(runs=[TextRun(text="永", role_id=2)])]
    window._preview_max_width = 1000
    preview = window._downsample_preview(params)
    scale = 1000 / 5000
    assert preview.background_pages and len(preview.background_pages) == 2
    for thumb in preview.background_pages:
        assert Path(thumb).is_file()
        with Image.open(thumb) as im:
            assert im.size == (1000, 40)
    role = preview.roles[0]
    assert role.word_spacing == pytest.approx(40 * scale)
    assert role.line_spacing == pytest.approx(60 * scale)
    assert role.word_spacing_sigma == pytest.approx(8 * scale)
    assert role.line_spacing_sigma == pytest.approx(10 * scale)
    assert preview.regions[0].font_size == 1


def test_gui_preserves_valid_fractional_precision_without_silent_quantization(window) -> None:
    params = window.collect_params()
    params.perturb_theta_sigma = 0.004
    params.miswrite_rate = 0.12345
    params.word_spacing_sigma = 2.5
    params.ink = InkParams(
        enabled=True, elasticity=0.125, density_jitter=0.123,
        dry_brush_probability=0.125, dry_brush_min_opacity=0.555,
    )
    params.grid = GridLayout(
        x0=1.23456, y0=2.34567, cell_w=30.12345, row_step=30.54321, cell_h=20.98765, cols=2, rows=2,
    )
    window.apply_params(params)
    got = window.collect_params()
    assert got.perturb_theta_sigma == pytest.approx(0.004)
    assert got.miswrite_rate == pytest.approx(0.12345)
    assert got.word_spacing_sigma == pytest.approx(2.5)
    assert got.ink is not None
    assert got.ink.elasticity == pytest.approx(0.125)
    assert got.ink.density_jitter == pytest.approx(0.123)
    assert got.ink.dry_brush_probability == pytest.approx(0.125)
    assert got.ink.dry_brush_min_opacity == pytest.approx(0.555)
    assert got.grid is not None
    for field, expected in (
        ("x0", 1.23456), ("y0", 2.34567), ("cell_w", 30.12345),
        ("row_step", 30.54321), ("cell_h", 20.98765),
    ):
        assert getattr(got.grid, field) == pytest.approx(expected)


def test_role_dialog_preserves_hidden_fields_and_bad_role_is_atomic(window) -> None:
    from handwritesim.gui.role_manager import RoleEditDialog

    role = HandwritingRole(
        id=2, name="角色2", highlight="yellow", word_spacing=17, line_spacing=61,
        word_spacing_sigma=6, line_spacing_sigma=9,
    )
    dlg = RoleEditDialog(None, role)
    dlg.edit_name.setText("改名")
    result = dlg.result_role
    assert result.name == "改名"
    assert result.highlight == "yellow"
    assert (result.word_spacing, result.line_spacing,
            result.word_spacing_sigma, result.line_spacing_sigma) == (17, 61, 6, 9)
    dlg.deleteLater()

    before = [(r.id, r.name) for r in window._roles]
    bad = window.collect_params()
    bad.roles = [HandwritingRole(id=0, name="NEW ROLE", font_path=123)]
    with pytest.raises(HandwritingParams.ValidationError):
        window.apply_params(bad)
    assert [(r.id, r.name) for r in window._roles] == before


def test_failure_warning_uses_current_worker_quiet_flag_and_page_mismatch_is_rejected(window, monkeypatch) -> None:
    calls: list[tuple] = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: calls.append(a)))
    window._auto = True             # 上次自动预览残留的旧标志
    window._worker_quiet = False    # 本次是导出/手动任务，失败必须在横幅提示
    window._on_failure("导出失败")
    assert calls == []  # 统一走错误横幅，不再弹模态框
    assert not window._ui.error_banner.isHidden()
    assert "导出失败" in window._ui.label_error_message.text()

    window._regions = [TextRegion(x=100, y=100, w=200, h=120, text="永", page=1)]
    window._editing_row = 0
    window._preview_index = 1
    window._on_region_geometry_changed(QRect(10, 10, 30, 30))
    region = window._regions[0]
    assert (region.x, region.y, region.w, region.h) == (100, 100, 200, 120)
    assert window._editing_row is None


def test_detect_grid_corrupt_file_reports_failure_not_no_grid(window, tmp_path: Path, monkeypatch) -> None:
    bad = tmp_path / "broken.png"
    bad.write_bytes(b"not an image")
    warnings: list[tuple] = []
    infos: list[tuple] = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warnings.append(a)))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: infos.append(a)))
    window._ui.lineEdit_2.setText(str(bad))
    window._detect_grid_from_background()
    assert "识别失败" in window._ui.label_grid_info.text()
    assert warnings and not infos
