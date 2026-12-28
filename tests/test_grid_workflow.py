"""格子链路补全回归：逐页上边距、校准排版与批量生成文字区域。"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.grid import (
    GridDetection,
    GridLayout,
    calibrate_grid,
    grid_metrics,
    grid_region_count,
    recommended_grid_font_size,
    regions_from_grid,
)
from handwritesim.core.models import HandwritingParams, Paragraph, TextRegion, TextRun
from handwritesim.gui.main_window import MainWindow

_FONTS = (
    r"C:\Windows\Fonts\simkai.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
)


def _font() -> str:
    for path in _FONTS:
        if os.path.exists(path):
            return path
    pytest.skip("未找到系统 CJK 字体")


def _bg(tmp_path: Path, size: tuple[int, int] = (300, 300), name: str = "paper.png") -> str:
    path = tmp_path / name
    Image.new("RGB", size, "white").save(path)
    return str(path)


def _paper_image(
    w: int,
    h: int,
    *,
    x0: int = 20,
    y0: int = 20,
    cell_w: int = 50,
    row_step: int = 80,
    cell_h: int = 50,
    cols: int = 10,
    rows: int = 4,
) -> Image.Image:
    img = Image.new("RGB", (w, h), (252, 252, 248))
    draw = ImageDraw.Draw(img)
    red = (180, 60, 60)
    for r in range(rows):
        top = y0 + r * row_step
        for c in range(cols + 1):
            x = x0 + c * cell_w
            draw.line([(x, top), (x, top + cell_h)], fill=red, width=1)
        for y in (top, top + cell_h):
            if 0 <= y < h:
                draw.line([(x0, y), (x0 + cols * cell_w, y)], fill=red, width=1)
    return img


def _base_params(tmp_path: Path, **kwargs) -> HandwritingParams:
    base = dict(
        font_path=_font(),
        font_size=20,
        font_size_sigma=0,
        word_spacing=2,
        word_spacing_sigma=0,
        line_spacing=10,
        line_spacing_sigma=0,
        perturb_x_sigma=0,
        perturb_y_sigma=0,
        perturb_theta_sigma=0.0,
        red=10,
        green=10,
        blue=10,
    )
    base.update(kwargs)
    if "background_path" not in base:
        base["background_path"] = _bg(tmp_path)
    return HandwritingParams(**base)


def _render(params: HandwritingParams, seed: int = 7) -> list[Image.Image]:
    return list(HandwritingEngine(backend="fast", seed=seed).generate(params))


def _ink(image: Image.Image) -> np.ndarray:
    arr = np.asarray(image.convert("RGB"))
    return np.any(arr < 245, axis=2)


def _first_ink_row(image: Image.Image) -> int:
    rows = np.flatnonzero(_ink(image).any(axis=1))
    assert rows.size > 0, "应渲染出墨迹"
    return int(rows[0])


# ---------------------------------------------------------------------------
# 数据模型 / 校验
# ---------------------------------------------------------------------------


def test_page_top_margins_default_and_validation(tmp_path: Path) -> None:
    params = _base_params(tmp_path)
    assert HandwritingParams().page_top_margins is None
    params.page_top_margins = [80, 20.5]
    params.validate(require_text=False)
    for bad in ("80", [True], [-1], [float("nan")], [float("inf")], [None], [1] * 2001):
        params.page_top_margins = bad  # type: ignore[assignment]
        with pytest.raises(HandwritingParams.ValidationError):
            params.validate(require_text=False)


def test_page_top_margins_dict_roundtrip_but_not_in_preset(tmp_path: Path) -> None:
    params = _base_params(tmp_path, text="永国", page_top_margins=[80, 20])
    rebuilt = HandwritingParams.from_dict(params.to_dict())
    assert rebuilt.page_top_margins == [80, 20]
    # 模板状态与 background_pages 一样不进预设，旧预设缺字段仍为 None。
    preset = params.to_preset_dict()
    assert "page_top_margins" not in preset
    assert HandwritingParams.from_dict(preset).page_top_margins is None


# ---------------------------------------------------------------------------
# 纯文本 / 段落 / 混排：按页取上边距
# ---------------------------------------------------------------------------


def test_plain_text_uses_per_page_top_margins(tmp_path: Path) -> None:
    # 每行 30px（字号 20 + 行距 10），高 150、下边距 20 => 首行基线可用上限 110。
    # top_margin=20：页 0 行在 y≈30/60/90/120（第 4 行起页）...
    text = "永" * 20
    base = _base_params(
        tmp_path, text=text, background_path=_bg(tmp_path, (120, 150)),
        left_margin=0, right_margin=0, bottom_margin=20, top_margin=20,
    )
    ref = _render(base)
    assert len(ref) >= 2
    # 仅第 2 页上边距改为 60：第 1 页与基准一致，第 2 页首行下移约 40px。
    shifted = _base_params(
        tmp_path, text=text, background_path=_bg(tmp_path, (120, 150)),
        left_margin=0, right_margin=0, bottom_margin=20, top_margin=20,
        page_top_margins=[20, 60],
    )
    pages = _render(shifted)
    assert len(pages) == len(ref)
    assert np.array_equal(np.asarray(pages[0]), np.asarray(ref[0]))
    assert _first_ink_row(pages[1]) - _first_ink_row(ref[1]) == pytest.approx(40, abs=3)


def test_paragraph_plain_uses_per_page_top_margins(tmp_path: Path) -> None:
    # 高 150、字号 20、行距 10：limit = 110；top=20 时每页 4 行（30/60/90/120）。
    paras = [Paragraph(text="永") for _ in range(9)]
    base = _base_params(
        tmp_path, text="", paragraphs=paras, background_path=_bg(tmp_path, (120, 150)),
        left_margin=0, right_margin=0, bottom_margin=20, top_margin=20,
    )
    ref = _render(base)
    assert len(ref) >= 2
    shifted = _base_params(
        tmp_path, text="", paragraphs=paras, background_path=_bg(tmp_path, (120, 150)),
        left_margin=0, right_margin=0, bottom_margin=20, top_margin=20,
        page_top_margins=[20, 60],
    )
    pages = _render(shifted)
    assert np.array_equal(np.asarray(pages[0]), np.asarray(ref[0]))
    assert _first_ink_row(pages[1]) - _first_ink_row(ref[1]) == pytest.approx(40, abs=3)


def test_paragraph_mixed_uses_per_page_top_margins(tmp_path: Path) -> None:
    paras = [
        Paragraph(runs=[TextRun(text="永", role_id=0, color="#cc0000")]) for _ in range(9)
    ]
    base = _base_params(
        tmp_path, text="", paragraphs=paras, background_path=_bg(tmp_path, (120, 150)),
        left_margin=0, right_margin=0, bottom_margin=20, top_margin=20,
    )
    ref = _render(base)
    assert len(ref) >= 2
    shifted = _base_params(
        tmp_path, text="", paragraphs=paras, background_path=_bg(tmp_path, (120, 150)),
        left_margin=0, right_margin=0, bottom_margin=20, top_margin=20,
        page_top_margins=[20, 60],
    )
    pages = _render(shifted)
    assert np.array_equal(np.asarray(pages[0]), np.asarray(ref[0]))
    assert _first_ink_row(pages[1]) - _first_ink_row(ref[1]) == pytest.approx(40, abs=3)


def test_empty_grid_regions_keep_lazy_preview_and_same_output(tmp_path: Path, monkeypatch) -> None:
    """空占位区域不应把格子预览拖进全页物化的区域合成路径。"""
    import handwritesim.core.engine_fast as ef

    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=50, cell_h=40, cols=2, rows=2)
    kwargs = dict(
        text="永" * 12, background_path=_bg(tmp_path, (160, 120)),
        font_size=26, grid=grid,
    )
    base = _base_params(tmp_path, **kwargs)
    with_empty = _base_params(
        tmp_path, regions=[TextRegion(x=0, y=0, w=40, h=40, text="")], **kwargs
    )
    a = _render(base)
    b = _render(with_empty)
    assert len(a) == len(b) == 3
    for x, y in zip(a, b):
        assert np.array_equal(np.asarray(x), np.asarray(y))

    original = ef._grid_rasterize_pages
    rasterized: list[object] = []

    def counting(*args, **kwargs):
        for mask in original(*args, **kwargs):
            rasterized.append(mask)
            yield mask

    monkeypatch.setattr(ef, "_grid_rasterize_pages", counting)
    preview = HandwritingEngine(backend="fast", seed=7).render_preview(with_empty)
    assert len(rasterized) == 1, "空区域不应触发全部页面的提前栅格化"
    assert np.array_equal(np.asarray(preview), np.asarray(a[0]))


def test_region_layout_does_not_inherit_page_top_margins(tmp_path: Path) -> None:
    params = _base_params(
        tmp_path,
        text="",
        background_path=_bg(tmp_path, (300, 300)),
        page_top_margins=[200, 200],
        regions=[TextRegion(x=10, y=10, w=160, h=70, text="永国")],
    )
    page = _render(params)[0]
    assert int(_ink(page)[0:80, 0:180].sum()) > 50
    assert int(_ink(page)[200:, :].sum()) == 0


# ---------------------------------------------------------------------------
# 格子模式：逐页 y0 与逐页容量
# ---------------------------------------------------------------------------


def test_grid_uses_per_page_y0_and_capacity(tmp_path: Path) -> None:
    # 画布 200x220；grid y0=20, cell_w=50, row_step=60, cell_h=50, cols=2, rows=0（自动）
    # 页 0 上边距 60：可用 2 行（60/120）=> 4 格；页 1 上边距 20：可用 3 行（20/80/140）=> 6 格。
    grid = GridLayout(x0=0, y0=20, cell_w=50, row_step=60, cell_h=50, cols=2, rows=0)
    params = _base_params(
        tmp_path, text="永" * 7, background_path=_bg(tmp_path, (200, 220)),
        font_size=28, grid=grid, page_top_margins=[60, 20],
    )
    pages = _render(params)
    assert len(pages) == 2

    def cell_ink(page: Image.Image, x: int, y: int) -> int:
        ink = _ink(page)
        return int(ink[y : y + 50, x : x + 50].sum())

    # 页 0：4 字落在 (0,60)(50,60)(0,120)(50,120)，y=20 行不应有墨。
    assert cell_ink(pages[0], 0, 60) > 0 and cell_ink(pages[0], 50, 60) > 0
    assert cell_ink(pages[0], 0, 120) > 0 and cell_ink(pages[0], 50, 120) > 0
    assert cell_ink(pages[0], 0, 20) == 0
    # 页 1：剩余 3 字从 y=20 行开始，而不是继续按 grid.y0=20 之后的 3 行排。
    assert cell_ink(pages[1], 0, 20) > 0 and cell_ink(pages[1], 50, 20) > 0
    assert cell_ink(pages[1], 0, 80) > 0
    assert cell_ink(pages[1], 50, 80) == 0


def test_grid_without_page_margins_is_unchanged(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=20, cell_w=50, row_step=60, cell_h=50, cols=2, rows=2)
    base = _base_params(
        tmp_path, text="永国中一", background_path=_bg(tmp_path, (200, 220)),
        font_size=28, grid=grid,
    )
    same = _base_params(
        tmp_path, text="永国中一", background_path=_bg(tmp_path, (200, 220)),
        font_size=28, grid=grid, page_top_margins=[20, 20],
    )
    a = _render(base)[0]
    b = _render(same)[0]
    assert np.array_equal(np.asarray(a), np.asarray(b))


def test_grid_page_margins_with_blank_lines_keeps_page_mapping(tmp_path: Path) -> None:
    """跨页空行 + 逐页容量不同：中间空页保留，后续字符落在正确页与行。"""
    grid = GridLayout(x0=0, y0=20, cell_w=50, row_step=60, cell_h=50, cols=2, rows=0)
    # 页 0 上边距 60（2 行：全局行 0/1），页 1 上边距 20（3 行：全局行 2/3/4）。
    # 「永」在全局行 0；5 个换行把「国」推到全局行 5 => 第 3 页（页 2）首行。
    params = _base_params(
        tmp_path, text="永\n\n\n\n\n国", background_path=_bg(tmp_path, (200, 220)),
        font_size=28, grid=grid, page_top_margins=[60, 20],
    )
    pages = _render(params)
    assert len(pages) == 3
    assert int(_ink(pages[0])[60:110, 0:50].sum()) > 0
    assert int(_ink(pages[1]).sum()) == 0, "中间空页应为空白"
    assert int(_ink(pages[2])[20:70, 0:50].sum()) > 0


def test_grid_paragraphs_layered_use_per_page_y0(tmp_path: Path) -> None:
    """多 Run 分层（split_layers）路径同样按页取 y0 与容量。"""
    grid = GridLayout(x0=0, y0=20, cell_w=50, row_step=60, cell_h=50, cols=2, rows=0)
    paras = [
        Paragraph(runs=[
            TextRun(text="永", role_id=0, color="#cc0000"),
            TextRun(text="国", role_id=0, color="#0000cc"),
        ])
        for _ in range(4)
    ]
    params = _base_params(
        tmp_path, text="", paragraphs=paras, background_path=_bg(tmp_path, (200, 220)),
        font_size=28, grid=grid, page_top_margins=[60, 20],
    )
    pages = _render(params)
    assert len(pages) == 2
    # 页 0 容量 2 行（y=60/120）共 4 字；页 1 从 y=20 开始排剩余 4 字。
    assert int(_ink(pages[0])[60:110, 0:100].sum()) > 0
    assert int(_ink(pages[0])[20:60, 0:100].sum()) == 0
    assert int(_ink(pages[1])[20:70, 0:100].sum()) > 0
    assert int(_ink(pages[1])[80:130, 0:100].sum()) > 0
    assert int(_ink(pages[1])[140:190, 0:100].sum()) == 0


def test_grid_page_with_no_usable_row_raises_clear_error(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=20, cell_w=50, row_step=60, cell_h=50, cols=2, rows=0)
    params = _base_params(
        tmp_path, text="永" * 12, background_path=_bg(tmp_path, (200, 220)),
        font_size=28, grid=grid, page_top_margins=[20, 500],
    )
    with pytest.raises(HandwritingParams.ValidationError, match="第 2 页上边距过大"):
        _render(params)


# ---------------------------------------------------------------------------
# 校准排版（纯逻辑）
# ---------------------------------------------------------------------------


def _det(grid: GridLayout, conf: float = 0.9) -> GridDetection:
    return GridDetection(
        grid=grid, vertical_lines=10, horizontal_lines=5,
        confidence=conf, image_size=(520, 500),
    )


def test_recommended_font_size_follows_cell() -> None:
    assert recommended_grid_font_size(GridLayout(cell_w=60, row_step=80, cell_h=60)) == 45
    # cell_h=0 时回退行步进
    assert recommended_grid_font_size(GridLayout(cell_w=100, row_step=40, cell_h=0)) == 30
    assert recommended_grid_font_size(GridLayout()) == 0


def test_calibrate_single_page_sets_font_and_no_page_margins() -> None:
    grid = GridLayout(x0=20, y0=80, cell_w=50, row_step=80, cell_h=50, cols=10, rows=4)
    cal = calibrate_grid([_det(grid)])
    assert cal is not None
    assert cal.font_size == 38  # round(50 * 0.75)
    assert cal.page_top_margins is None
    assert cal.grid == grid
    assert cal.notes == []
    assert calibrate_grid([]) is None
    assert calibrate_grid([None]) is None


def test_calibrate_multipage_different_y0_enables_page_margins_and_auto_rows() -> None:
    g0 = GridLayout(x0=20, y0=80, cell_w=50, row_step=80, cell_h=50, cols=10, rows=4)
    g1 = GridLayout(x0=20, y0=20, cell_w=50, row_step=80, cell_h=50, cols=10, rows=4)
    cal = calibrate_grid([_det(g0), _det(g1), _det(g1)])
    assert cal is not None
    assert cal.page_top_margins == [80.0, 20.0, 20.0]
    assert cal.grid.y0 == 80 and cal.grid.rows == 0  # 自动行数，逐页按各自起点算容量
    assert cal.grid.cols == 10
    assert cal.font_size == 38
    assert any("逐页上边距" in note for note in cal.notes)


def test_calibrate_multipage_same_y0_keeps_single_value() -> None:
    g = GridLayout(x0=20, y0=20, cell_w=50, row_step=80, cell_h=50, cols=10, rows=4)
    cal = calibrate_grid([_det(g), _det(g)])
    assert cal is not None
    assert cal.page_top_margins is None
    assert cal.grid.rows == 4


def test_calibrate_multipage_inconsistent_or_failed_falls_back_with_note() -> None:
    g0 = GridLayout(x0=20, y0=20, cell_w=50, row_step=80, cell_h=50, cols=10, rows=4)
    g1 = GridLayout(x0=20, y0=20, cell_w=90, row_step=80, cell_h=50, cols=10, rows=4)
    cal = calibrate_grid([_det(g0), _det(g1)])
    assert cal is not None
    assert cal.page_top_margins is None
    assert cal.grid == g0
    assert any("未启用逐页上边距" in note for note in cal.notes)
    failed = calibrate_grid([_det(g0), None])
    assert failed is not None and failed.page_top_margins is None
    assert any("未启用逐页上边距" in note for note in failed.notes)
    # 页面尺寸不同（分辨率不一致）时逐页 y0 不可比，同样回退不启用逐页上边距
    other_size = GridDetection(
        grid=GridLayout(x0=20, y0=80, cell_w=50, row_step=80, cell_h=50, cols=10, rows=4),
        vertical_lines=10, horizontal_lines=5, confidence=0.9, image_size=(300, 300),
    )
    resized = calibrate_grid([_det(g0), other_size])
    assert resized is not None and resized.page_top_margins is None
    assert any("未启用逐页上边距" in note for note in resized.notes)


# ---------------------------------------------------------------------------
# 生成文字区域（纯逻辑）
# ---------------------------------------------------------------------------


def test_regions_from_grid_per_cell() -> None:
    grid = GridLayout(x0=10, y0=20, cell_w=60, row_step=80, cell_h=50, cols=3, rows=2)
    regions = regions_from_grid(grid, 300, 250, page=2)
    assert len(regions) == 6
    assert grid_region_count(grid, 300, 250) == 6
    first = regions[0]
    assert (first.x, first.y, first.w, first.h) == (10, 20, 60, 50)
    assert first.page == 2 and first.align == "center" and first.valign == "top"
    assert first.text == "" and first.font_size == 0
    last = regions[-1]
    assert (last.x, last.y, last.w, last.h) == (130, 100, 60, 50)
    # 区域不越界
    for r in regions:
        assert r.x >= 0 and r.y >= 0 and r.x + r.w <= 300 and r.y + r.h <= 250


def test_regions_from_grid_per_row() -> None:
    grid = GridLayout(x0=10, y0=20, cell_w=60, row_step=80, cell_h=50, cols=3, rows=2)
    regions = regions_from_grid(grid, 300, 250, per_row=True)
    assert len(regions) == 2
    assert grid_region_count(grid, 300, 250, per_row=True) == 2
    r0, r1 = regions
    assert (r0.x, r0.y, r0.w, r0.h) == (10, 20, 180, 50)
    assert (r1.x, r1.y, r1.w, r1.h) == (10, 100, 180, 50)
    assert r0.valign == "bottom" and r0.align == "left"


def test_regions_from_grid_respects_page_y0_auto_rows_and_limit() -> None:
    # rows=0 自动：y0=20 高 220 -> 3 行；y0=100 -> 2 行（100/160）。
    grid = GridLayout(x0=0, y0=20, cell_w=50, row_step=60, cell_h=50, cols=2, rows=0)
    assert grid_region_count(grid, 200, 220, y0=20) == 6
    assert grid_region_count(grid, 200, 220, y0=100) == 4
    regions = regions_from_grid(grid, 200, 220, y0=100, page=2)
    assert len(regions) == 4
    assert [r.y for r in regions] == [100, 100, 160, 160]
    assert all(r.page == 2 for r in regions)
    # limit 截断
    assert len(regions_from_grid(grid, 200, 220, limit=2)) == 2
    # 无效/放不下
    assert regions_from_grid(GridLayout(), 200, 220) == []
    assert regions_from_grid(grid, 200, 220, y0=400) == []


# ---------------------------------------------------------------------------
# GUI 接入
# ---------------------------------------------------------------------------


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
    win._ui.lineEdit_2.setText(_bg(tmp_path))
    win._ui.textEdit.setPlainText("永国中一")
    yield win
    win.close()


def _set_valid_grid(ui, *, x0=10.0, y0=20.0, w=60.0, h=50.0, step=80.0, cols=2, rows=2):
    ui.checkBox_grid.setChecked(True)
    ui.doubleSpinBox_grid_x0.setValue(x0)
    ui.doubleSpinBox_grid_y0.setValue(y0)
    ui.doubleSpinBox_grid_cell_w.setValue(w)
    ui.doubleSpinBox_grid_cell_h.setValue(h)
    ui.doubleSpinBox_grid_row_step.setValue(step)
    ui.spinBox_grid_cols.setValue(cols)
    ui.spinBox_grid_rows.setValue(rows)


def test_calibrate_button_sets_font_grid_and_page_margins(window, tmp_path: Path) -> None:
    ui = window._ui
    p1 = tmp_path / "p1.png"
    p2 = tmp_path / "p2.png"
    _paper_image(520, 500, y0=80).save(p1)
    _paper_image(520, 500, y0=20).save(p2)
    ui.lineEdit_2.setText(str(p1))
    window._doc_pages = [str(p1), str(p2)]
    dialogs: list[tuple] = []
    orig_info = QMessageBox.information
    orig_warn = QMessageBox.warning
    QMessageBox.information = staticmethod(lambda *a, **k: dialogs.append(a) or QMessageBox.StandardButton.Ok)
    QMessageBox.warning = staticmethod(lambda *a, **k: dialogs.append(a) or QMessageBox.StandardButton.Ok)
    try:
        ui.btn_calibrate_grid.click()
    finally:
        QMessageBox.information = orig_info
        QMessageBox.warning = orig_warn
    assert dialogs == [], f"校准成功不应弹窗：{dialogs}"
    assert ui.checkBox_grid.isChecked() is True
    params = window.collect_params()
    assert params.grid is not None and params.grid.is_valid()
    assert params.grid.y0 == pytest.approx(80.0, abs=2.0)
    assert params.grid.rows == 0  # 逐页起点不同 -> 自动行数
    assert params.page_top_margins is not None
    assert params.page_top_margins[0] == pytest.approx(80.0, abs=2.0)
    assert params.page_top_margins[1] == pytest.approx(20.0, abs=2.0)
    assert ui.lineEdit_9.text() == str(recommended_grid_font_size(params.grid))
    assert ui.lineEdit_3.text() == "80"
    assert "逐页上边距" in ui.label_grid_info.text()
    assert "逐页上边距" in ui.lineEdit_3.toolTip()
    assert "逐页上边距" in ui.doubleSpinBox_grid_y0.toolTip()
    # 手动改上边距 -> 退回单值
    ui.lineEdit_3.setText("30")
    assert window.collect_params().page_top_margins is None
    assert ui.lineEdit_3.toolTip() == ""


def test_calibrate_manual_grid_edit_clears_page_margins(window, tmp_path: Path) -> None:
    ui = window._ui
    p1 = tmp_path / "p1.png"
    p2 = tmp_path / "p2.png"
    _paper_image(520, 500, y0=80).save(p1)
    _paper_image(520, 500, y0=20).save(p2)
    ui.lineEdit_2.setText(str(p1))
    window._doc_pages = [str(p1), str(p2)]
    ui.btn_calibrate_grid.click()
    assert window.collect_params().page_top_margins is not None
    ui.doubleSpinBox_grid_y0.setValue(30.0)
    assert window.collect_params().page_top_margins is None
    assert ui.doubleSpinBox_grid_y0.toolTip() == "第 1 行格子顶边（背景原图像素，可为小数）"


def test_calibrate_failure_prompts_and_changing_background_clears_page_margins(window, tmp_path: Path) -> None:
    ui = window._ui
    shown: list[tuple] = []
    monkeypatch_info = staticmethod(lambda *a, **k: shown.append(a) or QMessageBox.StandardButton.Ok)
    orig = QMessageBox.information
    QMessageBox.information = monkeypatch_info
    try:
        ui.btn_calibrate_grid.click()  # 当前白底：识别失败
    finally:
        QMessageBox.information = orig
    assert shown and "未能在当前背景中识别" in str(shown[0])
    # 成功校准后再换背景：逐页上边距与格子一起失效
    p1 = tmp_path / "p1.png"
    p2 = tmp_path / "p2.png"
    _paper_image(520, 500, y0=80).save(p1)
    _paper_image(520, 500, y0=20).save(p2)
    ui.lineEdit_2.setText(str(p1))
    window._doc_pages = [str(p1), str(p2)]
    ui.btn_calibrate_grid.click()
    assert window.collect_params().page_top_margins is not None
    ui.lineEdit_2.setText(_bg(tmp_path, name="other.png"))
    assert ui.checkBox_grid.isChecked() is False
    assert window.collect_params().page_top_margins is None
    assert ui.lineEdit_3.toolTip() == ""


def test_downsample_scales_page_top_margins(window, tmp_path: Path) -> None:
    big = tmp_path / "big.png"
    Image.new("RGB", (1500, 400), "white").save(big)
    window._ui.lineEdit_2.setText(str(big))
    params = window.collect_params()
    params.page_top_margins = [80.0, 20.0]
    window._preview_max_width = 1000  # scale = 2/3
    preview = window._downsample_preview(params)
    assert preview.page_top_margins == pytest.approx([80.0 * 1000 / 1500, 20.0 * 1000 / 1500])
    assert params.page_top_margins == [80.0, 20.0]  # 原始参数不被缩放污染


def test_generate_regions_button_per_cell_and_replace_only_generated(window, tmp_path: Path) -> None:
    ui = window._ui
    ui.lineEdit_2.setText(_bg(tmp_path, (400, 300)))
    _set_valid_grid(ui, x0=10, y0=20, w=60, h=50, step=80, cols=2, rows=2)
    manual = TextRegion(x=300, y=200, w=80, h=60, text="手")
    window._regions.append(manual)
    window._refresh_region_list()
    ui.combo_grid_granularity.setCurrentIndex(0)
    ui.btn_generate_grid_regions.click()
    assert len(window._regions) == 1 + 4
    assert window._regions[0] is manual
    generated = window._regions[1:]
    assert all(r.text == "" and r.align == "center" for r in generated)
    assert [r.page for r in generated] == [1, 1, 1, 1]
    assert "已生成 4 个文字区域" in ui.label_grid_info.text()
    assert ui.region_list.count() == 5
    # 改用每行一个重新生成：只替换上次生成的 4 个，手动区域保留
    ui.combo_grid_granularity.setCurrentIndex(1)
    ui.btn_generate_grid_regions.click()
    assert len(window._regions) == 1 + 2
    assert window._regions[0] is manual
    assert all(r.valign == "bottom" for r in window._regions[1:])
    # 清空区域同时清掉跟踪
    window._clear_regions()
    assert window._regions == []
    assert not window._grid_regions


def test_apply_params_roundtrips_page_top_margins_and_tooltip(window, tmp_path: Path) -> None:
    ui = window._ui
    _set_valid_grid(ui, x0=10, y0=80, w=60, h=50, step=80, cols=2, rows=0)
    params = window.collect_params()
    params.page_top_margins = [80.0, 20.0]
    params.top_margin = 80
    window.apply_params(params)
    got = window.collect_params()
    assert got.page_top_margins == [80.0, 20.0]
    assert ui.lineEdit_3.text() == "80"
    assert "逐页上边距" in ui.lineEdit_3.toolTip()
    # 回填不带 page_top_margins 的旧参数：逐页状态与 tooltip 清空
    plain = HandwritingParams(
        font_path=_font(), background_path=ui.lineEdit_2.text(), font_size=20,
        top_margin=30,
    )
    window.apply_params(plain)
    assert window.collect_params().page_top_margins is None
    assert ui.lineEdit_3.text() == "30"
    assert ui.lineEdit_3.toolTip() == ""
    assert ui.doubleSpinBox_grid_y0.toolTip() == "第 1 行格子顶边（背景原图像素，可为小数）"


def test_editing_grid_geometry_drops_generated_regions_only(window, tmp_path: Path) -> None:
    ui = window._ui
    ui.lineEdit_2.setText(_bg(tmp_path, (400, 300)))
    _set_valid_grid(ui, x0=10, y0=20, w=60, h=50, step=80, cols=2, rows=2)
    manual = TextRegion(x=300, y=200, w=80, h=60, text="手")
    window._regions.append(manual)
    window._refresh_region_list()
    ui.btn_generate_grid_regions.click()
    assert len(window._regions) == 5
    # 手动改格宽：批量生成的 4 个区域失效，手动区域保留
    ui.doubleSpinBox_grid_cell_w.setValue(58.0)
    assert window._regions == [manual]
    assert not window._grid_regions


def test_generate_regions_uses_page_margins_and_limit(window, tmp_path: Path, monkeypatch) -> None:
    import handwritesim.gui.main_window as mw

    ui = window._ui
    p1 = tmp_path / "p1.png"
    p2 = tmp_path / "p2.png"
    _paper_image(520, 500, y0=80).save(p1)
    _paper_image(520, 500, y0=20).save(p2)
    ui.lineEdit_2.setText(str(p1))
    window._doc_pages = [str(p1), str(p2)]
    _set_valid_grid(ui, x0=20, y0=80, w=50, h=50, step=80, cols=10, rows=0)
    window._set_page_top_margins([80.0, 20.0])
    ui.combo_grid_granularity.setCurrentIndex(1)  # 每行一个
    ui.btn_generate_grid_regions.click()
    # 页 1（y0=80，高 500）：行 80/160/240/320/400 -> 5 行（400+50=450<=500）
    # 页 2（y0=20）：行 20/100/180/260/340/420? 420+50=470<=500 -> 6 行
    page1 = [r for r in window._regions if r.page == 1]
    page2 = [r for r in window._regions if r.page == 2]
    assert len(page1) == 5 and page1[0].y == 80
    assert len(page2) == 6 and page2[0].y == 20
    # 数量上限：只生成前 N 个并提示
    shown: list[tuple] = []
    monkeypatch.setattr(mw, "GRID_REGION_LIMIT", 3)
    orig = QMessageBox.information
    QMessageBox.information = staticmethod(lambda *a, **k: shown.append(a) or QMessageBox.StandardButton.Ok)
    try:
        ui.btn_generate_grid_regions.click()
    finally:
        QMessageBox.information = orig
    assert len(window._regions) == 3
    assert shown and "仅生成前 3 个" in str(shown[0])
    assert "仅生成前 3 个" in ui.label_grid_info.text()


def test_filled_generated_regions_are_protected(window, tmp_path: Path) -> None:
    ui = window._ui
    ui.lineEdit_2.setText(_bg(tmp_path, (400, 300)))
    _set_valid_grid(ui, x0=10, y0=20, w=60, h=50, step=80, cols=2, rows=2)
    ui.btn_generate_grid_regions.click()
    assert len(window._regions) == 4
    window._regions[0].text = "已填"
    # 改格距：已填内容的区域保留，其余空占位清掉
    ui.doubleSpinBox_grid_cell_w.setValue(58.0)
    assert len(window._regions) == 1
    assert window._regions[0].text == "已填"
    # 重新生成前先询问；取消则原样保留
    asked: list[tuple] = []
    orig = QMessageBox.question
    QMessageBox.question = staticmethod(
        lambda *a, **k: asked.append(a) or QMessageBox.StandardButton.No
    )
    try:
        ui.btn_generate_grid_regions.click()
    finally:
        QMessageBox.question = orig
    assert asked and "1 个已填写文字" in str(asked[0])
    assert len(window._regions) == 1 and window._regions[0].text == "已填"
    # 确认后整批替换为新的空区域
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    try:
        ui.btn_generate_grid_regions.click()
    finally:
        QMessageBox.question = orig
    assert len(window._regions) == 4
    assert all(r.text == "" for r in window._regions)


def test_apply_params_rejects_invalid_page_top_margins_atomically(window) -> None:
    before = window.collect_params()
    bad = window.collect_params()
    bad.page_top_margins = [-1.0]
    with pytest.raises(HandwritingParams.ValidationError, match="page_top_margins"):
        window.apply_params(bad)
    assert window._applying_params is False
    after = window.collect_params()
    assert after.page_top_margins is None
    assert after.grid == before.grid and after.font_size == before.font_size


def test_generate_regions_invalid_grid_prompts_without_adding(window) -> None:
    ui = window._ui
    _set_valid_grid(ui)
    ui.doubleSpinBox_grid_cell_w.setValue(0.5)  # 非法
    shown: list[tuple] = []
    orig = QMessageBox.information
    QMessageBox.information = staticmethod(lambda *a, **k: shown.append(a) or QMessageBox.StandardButton.Ok)
    try:
        ui.btn_generate_grid_regions.click()
    finally:
        QMessageBox.information = orig
    assert shown and "格子参数不可用" in str(shown[0])
    assert window._regions == []
