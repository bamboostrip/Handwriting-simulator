"""逐页上边距：多页模板首页带页眉时，文字不应压到页眉上。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtWidgets import QApplication

from handwritesim.core import engine_fast
from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.grid_detect import GridResult
from handwritesim.core.models import HandwritingParams, Paragraph
from handwritesim.gui.background_dialog import BackgroundDialog

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

FONT = Path("fonts/我爱万伟伟手写体.ttf")


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def pages(tmp_path_factory) -> list[str]:
    root = tmp_path_factory.mktemp("pages")
    paths = []
    for index in range(3):
        path = root / f"p{index}.png"
        Image.new("RGB", (1240, 1754), "white").save(path)
        paths.append(str(path))
    return paths


def _params(pages: list[str], tops: list[int] | None) -> HandwritingParams:
    params = HandwritingParams()
    params.paragraphs = [Paragraph(text="古往今来，智者对“说”的发展脉络充满张力。" * 60)]
    params.font_path = str(FONT)
    params.background_path = pages[0]
    params.background_pages = pages
    params.font_size = 58
    params.line_spacing = 47
    params.fixed_advance = 75
    params.word_spacing = 17
    params.left_margin = 125
    params.right_margin = 120
    params.bottom_margin = 157
    params.top_margin = 363
    params.page_top_margins = tops
    for attr in (
        "word_spacing_sigma",
        "line_spacing_sigma",
        "font_size_sigma",
        "perturb_x_sigma",
        "perturb_y_sigma",
        "perturb_theta_sigma",
    ):
        setattr(params, attr, 0)
    return params


def _ink_rows(image: Image.Image) -> tuple[int, int]:
    mask = np.asarray(image.convert("L")) < 128
    rows = np.where(mask.any(axis=1))[0]
    return int(rows.min()), int(rows.max())


def test_page_top_margin_helper() -> None:
    params = HandwritingParams()
    params.top_margin = 363
    assert engine_fast._page_top_margin(params, 0) == 363
    params.page_top_margins = [363, 154]
    assert engine_fast._page_top_margin(params, 0) == 363
    assert engine_fast._page_top_margin(params, 1) == 154
    # 越界回落到全局上边距，而不是抛错
    assert engine_fast._page_top_margin(params, 5) == 363


def test_first_page_uses_its_own_top_margin(pages) -> None:
    """首页带页眉（格线更低）时，首页文字从自己的上边距起，第二页不受影响。"""
    params = _params(pages[:2], [363, 154])
    first, second = list(HandwritingEngine(seed=3).generate(params))[:2]

    # 引擎首行墨迹 ≈ top + 行距 = 363+47 / 154+47
    assert _ink_rows(first)[0] == pytest.approx(410, abs=6)
    assert _ink_rows(second)[0] == pytest.approx(201, abs=6)


def test_single_top_margin_keeps_old_behaviour(pages) -> None:
    """没有逐页覆盖时两页仍用同一个上边距（不改变既有行为）。"""
    params = _params(pages[:2], None)
    first, second = list(HandwritingEngine(seed=3).generate(params))[:2]
    assert _ink_rows(first)[0] == _ink_rows(second)[0]
    assert _ink_rows(first)[0] == pytest.approx(410, abs=6)


def test_checked_layout_hint_reports_per_page_tops(qapp, tmp_path) -> None:
    """识别结果里各页上边距不同时，hint 带上逐页列表；相同时不带。"""
    dialog = BackgroundDialog(paper_dir=tmp_path / "papers", cache_dir=tmp_path / "c")
    pages = [str(tmp_path / f"p{i}.png") for i in range(3)]
    for path in pages:
        Image.new("RGB", (600, 800), "white").save(path)
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    dialog.list_sources.setCurrentRow(2)
    dialog.edit_doc.setText(str(pdf))
    dialog._doc_load_timer.stop()
    dialog.populate_doc_pages(pages)

    def grid(top: int) -> GridResult:
        return GridResult(
            kind="grid",
            size=(600, 800),
            horizontal=[top, top + 100, top + 200],
            vertical=[100, 200, 300],
            bands=[(top, top + 80), (top + 100, top + 180)],
            left=100,
            right=300,
            top=top,
            bottom=top + 200,
            cell_w=100,
            cell_h=80,
            row_pitch=100,
        )

    # 首页格线更低（页眉），后两页一致
    for row, top in enumerate((300, 120, 120)):
        dialog._grid_results[pages[row]] = grid(top)
    hint = dialog._checked_layout_hint()
    tops = hint["page_top_margins"]
    assert len(tops) == 3 and tops[1] == tops[2] and tops[0] > tops[1]
    assert hint["top_margin"] == tops[0]

    # 三页一致 → 不带逐页列表
    for row in range(3):
        dialog._grid_results[pages[row]] = grid(120)
    hint = dialog._checked_layout_hint()
    assert "page_top_margins" not in hint


def test_main_window_keeps_and_drops_per_page_tops(qapp, tmp_path) -> None:
    """主窗口：应用 hint 后收集到逐页上边距；手动改上边距则退回单值。"""
    from handwritesim.gui.main_window import MainWindow

    win = MainWindow(out_dir=tmp_path / "out")
    hint = {
        "font_size": 58,
        "line_spacing": 47,
        "word_spacing": 17,
        "fixed_advance": 75,
        "left_margin": 125,
        "right_margin": 120,
        "bottom_margin": 157,
        "top_margin": 363,
        "page_top_margins": [363, 154, 154],
    }
    win._apply_layout_hint(hint)
    assert win._ui.lineEdit_3.text() == "363"
    assert win.collect_params().page_top_margins == [363, 154, 154]

    # 手动把上边距改掉 → 逐页列表失效（避免"改了没反应"）
    win._ui.lineEdit_3.setText("300")
    assert win.collect_params().page_top_margins is None

    # 改回去又恢复
    win._ui.lineEdit_3.setText("363")
    assert win.collect_params().page_top_margins == [363, 154, 154]


def test_preview_downsample_scales_per_page_tops(qapp, tmp_path) -> None:
    """超大背景预览降采样时，逐页上边距也要按比例缩放，否则预览不落格。"""
    from handwritesim.gui.main_window import MainWindow

    big = tmp_path / "big.png"
    Image.new("RGB", (4000, 2000), "white").save(big)
    win = MainWindow(out_dir=tmp_path / "out")
    win._preview_max_width = 2000  # 4000 宽 → 缩放 0.5
    params = HandwritingParams()
    params.background_path = str(big)
    params.font_size = 100
    params.line_spacing = 50
    params.word_spacing = 10
    params.left_margin = 200
    params.right_margin = 200
    params.top_margin = 400
    params.bottom_margin = 200
    params.page_top_margins = [400, 300]

    preview = win._downsample_preview(params)
    assert preview.background_path != params.background_path
    assert preview.page_top_margins == pytest.approx([200, 150], abs=2)
    assert params.page_top_margins == [400, 300]  # 不改原参数


def test_region_paragraphs_ignore_page_top_margins(pages, qapp) -> None:
    """逐页上边距只作用于整页文字；区域框内文字仍从框顶开始。"""
    from handwritesim.core.models import TextRegion

    params = _params(pages[:1], [363])
    params.paragraphs = None
    params.regions = [
        TextRegion(x=100, y=600, w=900, h=300, page=1,
                   paragraphs=[Paragraph(text="区域里的一段文字，用来检查它是否从框顶开始。")])
    ]
    image = next(HandwritingEngine(seed=1).generate(params))
    top, _bottom = _ink_rows(image)
    assert top == pytest.approx(600, abs=40)  # 贴着框顶，而不是 363+47
