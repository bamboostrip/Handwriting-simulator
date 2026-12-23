"""空白纸张生成与背景 DPI 传递测试。"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest
from PIL import Image

from handwritesim.core import presets
from handwritesim.core.models import HandwritingParams
from handwritesim.core.paper import (
    PAPER_SIZES,
    PaperStyle,
    render_paper,
    with_size,
    write_paper,
)


def test_paper_sizes_match_nominal_dpi() -> None:
    """A4 / B5 预设的像素尺寸与名义 DPI 对应标准物理尺寸。"""
    mm_per_inch = 25.4
    for _label, width, height, dpi in PAPER_SIZES:
        if "A4" in _label:
            expected = (210.0, 297.0)
        elif "B5" in _label:
            expected = (176.0, 250.0)
        else:
            continue
        assert abs(width / dpi * mm_per_inch - expected[0]) < 1.5
        assert abs(height / dpi * mm_per_inch - expected[1]) < 1.5


def test_render_paper_rules() -> None:
    base = dict(width=300, height=300, dpi=200, margin=30, rule_gap=50,
                rule_width=2, color="#ffffff", rule_color="#a8c6e0")
    plain = np.asarray(render_paper(PaperStyle(**base, rule="none")))
    assert (plain == 255).all()

    tinted = np.asarray(render_paper(PaperStyle(**{**base, "color": "#fdfaf1"}, rule="none")))
    assert (tinted == (253, 250, 241)).all()

    horizontal = np.asarray(render_paper(PaperStyle(**base, rule="line")))
    assert (horizontal[80, 150] == (168, 198, 224)).all()
    assert (horizontal[90, 150] == 255).all()

    vertical = np.asarray(render_paper(PaperStyle(**base, rule="vertical")))
    assert (vertical[150, 80] == (168, 198, 224)).all()
    assert (vertical[150, 90] == 255).all()

    grid = np.asarray(render_paper(PaperStyle(**base, rule="grid")))
    assert (grid[80, 150] == (168, 198, 224)).all()
    assert (grid[150, 80] == (168, 198, 224)).all()

    dot = np.asarray(render_paper(PaperStyle(**base, rule="dot")))
    assert (dot[80, 80] == (168, 198, 224)).all()
    assert (dot[85, 85] == 255).all()


def test_paper_style_normalization_and_fingerprint() -> None:
    s = PaperStyle(
        width=10, height=99999, dpi=5000, color="#BAD",
        rule="unknown", rule_color="xyz", rule_gap=1, rule_width=99, margin=-5,
    ).normalized()
    assert s.width == 200 and s.height == 20000
    assert s.dpi == 1200
    assert s.color == "#ffffff" and s.rule_color == "#a8c6e0"
    assert s.rule == "none" and s.rule_gap == 20 and s.rule_width == 20 and s.margin == 0

    assert PaperStyle(width=1654, height=2339, dpi=200).fingerprint() == (
        PaperStyle(width=1654, height=2339, dpi=200).fingerprint()
    )
    assert PaperStyle(width=1654, height=2339, dpi=200).fingerprint() != (
        PaperStyle(width=1654, height=2339, dpi=150).fingerprint()
    )
    assert "200 DPI" in PaperStyle(width=1654, height=2339, dpi=200).describe()
    assert with_size(PaperStyle(dpi=150), 1240, 1754).width == 1240


def test_write_paper_reuses_file_and_records_dpi(tmp_path) -> None:
    style = PaperStyle(width=400, height=500, dpi=150, rule="line", rule_gap=60)
    first = write_paper(style, tmp_path)
    assert first.is_file()
    assert first.stat().st_mtime_ns == write_paper(style, tmp_path).stat().st_mtime_ns
    assert first == write_paper(style, tmp_path)

    with Image.open(first) as img:
        assert img.size == (400, 500)
        dpi = img.info.get("dpi")
        assert dpi is not None
        assert math.isclose(dpi[0], 150.0, rel_tol=1e-3)
        assert math.isclose(dpi[1], 150.0, rel_tol=1e-3)


def test_background_dpi_preset_roundtrip_and_validation(tmp_path) -> None:
    p = HandwritingParams()
    assert p.background_dpi == 300.0

    p.background_dpi = 200.0
    path = tmp_path / "paper_preset.json"
    presets.save(path, p)
    loaded = presets.load(path)
    assert loaded.background_dpi == 200.0

    # 旧预设无该字段时按 300 处理
    old_data = loaded.to_preset_dict()
    old_data.pop("background_dpi")
    path.write_text(json.dumps({"version": 3, "params": old_data}), encoding="utf-8")
    assert presets.load(path).background_dpi == 300.0

    for bad in (0.0, 2000.0, float("nan"), float("inf"), True, "200"):
        p.background_dpi = bad
        with pytest.raises(HandwritingParams.ValidationError):
            p.validate(require_text=False)


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_blank_paper_dialog_and_gui_dpi(qapp, tmp_path) -> None:
    from handwritesim.gui.background_dialog import BackgroundDialog, BackgroundRequest
    from handwritesim.gui.main_window import MainWindow
    from handwritesim.gui.paper_dialog import BlankPaperDialog

    dlg = BlankPaperDialog()
    dlg.combo_size.setCurrentIndex(1)  # A4 · 200 DPI
    style = dlg.get_style()
    assert (style.width, style.height, style.dpi) == (1654, 2339, 200.0)

    win = MainWindow(out_dir=tmp_path / "out")

    # 统一背景窗口的「空白纸张」页：选 A4 · 200 DPI 后应用
    picker = BackgroundDialog(out_dir=tmp_path / "out")
    picker.source_list.setCurrentRow(4)  # 空白纸张
    picker.paper_editor.combo_size.setCurrentIndex(1)
    request = picker.current_request()
    assert request is not None and request.kind == "paper"
    assert request.dpi == 200.0
    win._apply_background_request(request)

    bg_path = win._ui.lineEdit_2.text().strip()
    assert win.collect_params().background_dpi == 200.0
    assert bg_path.startswith(str(tmp_path / "out" / ".preview_cache" / "papers"))
    assert "空白纸张" in win._ui.lineEdit_14.text()
    with Image.open(bg_path) as img:
        assert img.size == (1654, 2339)
        assert math.isclose(img.info["dpi"][0], 200.0, rel_tol=1e-3)

    # 同参数重复生成复用同一文件
    win._apply_background_request(request)
    assert win._ui.lineEdit_2.text().strip() == bg_path
    assert win.collect_params().background_dpi == 200.0

    # 手动改选普通背景图片后 DPI 回到 300
    plain_png = tmp_path / "plain.png"
    Image.new("RGB", (400, 500), "white").save(plain_png)
    win._apply_background_request(
        BackgroundRequest(kind="image", path=str(plain_png), label="plain.png")
    )
    assert win.collect_params().background_dpi == 300.0
    assert win._ui.lineEdit_14.text() == "plain.png"

    # 从预设回填 150 DPI；回填期间的 textChanged 不得把 DPI 覆盖回 300
    p = win.collect_params()
    p.background_dpi = 150.0
    win.apply_params(p)
    assert win.collect_params().background_dpi == 150.0
    win._applying_params = True
    win._background_dpi = 150.0
    win._sync_doc_state()
    assert win._background_dpi == 150.0
    win._applying_params = False


def test_gui_document_import_sets_200_dpi(qapp, tmp_path, monkeypatch) -> None:
    """文档底图按 200 DPI 渲染，导出链路应同步使用 200 DPI。"""
    import img2pdf
    from PySide6.QtWidgets import QMessageBox

    from handwritesim.gui.main_window import MainWindow

    src = tmp_path / "page.png"
    Image.new("RGB", (400, 300), "white").save(src)
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(img2pdf.convert([str(src)]))

    win = MainWindow(out_dir=tmp_path / "out")
    monkeypatch.setattr(
        "handwritesim.gui.main_window.QFileDialog.getOpenFileName",
        staticmethod(lambda *a, **k: (str(pdf), "")),
    )
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes),
    )
    win._import_document()
    assert win._doc_pages is not None
    assert win.collect_params().background_dpi == 200.0
