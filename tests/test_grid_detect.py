"""背景格子识别回归：真实稿纸 + 合成漏线/贴边/裁剪/非等距拒绝。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from handwritesim.core.grid import detect_grid

_ROOT = Path(__file__).resolve().parent.parent
_BG = _ROOT / "backgrounds"


def _paper(
    w: int,
    h: int,
    *,
    x0: int = 20,
    y0: int = 20,
    cell_w: int = 60,
    row_step: int = 90,
    cell_h: int = 60,
    cols: int = 6,
    rows: int = 4,
    missing_vertical: int | None = None,
    full_vertical: bool = False,
) -> Image.Image:
    img = Image.new("RGB", (w, h), (252, 252, 248))
    draw = ImageDraw.Draw(img)
    red = (180, 60, 60)
    for r in range(rows):
        top = y0 + r * row_step
        for c in range(cols + 1):
            if missing_vertical is not None and c == missing_vertical:
                continue
            x = x0 + c * cell_w
            bottom = h - 1 if full_vertical else top + cell_h
            draw.line([(x, top if not full_vertical else 0), (x, min(bottom, h - 1))], fill=red, width=1)
        for y in (top, top + cell_h):
            if 0 <= y < h:
                draw.line([(x0, y), (x0 + cols * cell_w, y)], fill=red, width=1)
    return img


def test_detects_builtin_red_essay_papers() -> None:
    cases = [
        ("红作文格子.webp", 334.5, 178.3, 175.6, 292.7),
        ("红作文 格子.webp", 330.8, 178.3, 179.4, 292.7),
    ]
    checked = 0
    for name, exp_x0, exp_w, exp_h, exp_step in cases:
        path = _BG / name
        if not path.is_file():
            continue
        checked += 1
        det = detect_grid(path)
        assert det is not None, f"{name} 应识别出格子"
        g = det.grid
        assert g.is_valid()
        assert abs(g.cell_w - exp_w) < 2.0, (name, g.cell_w)
        assert abs(g.cell_h - exp_h) < 4.0, (name, g.cell_h)
        assert abs(g.row_step - exp_step) < 2.0, (name, g.row_step)
        assert abs(g.x0 - exp_x0) < 4.0, (name, g.x0)
        assert (g.cols, g.rows) == (20, 20), (name, g.cols, g.rows)
        assert det.confidence > 0.5
        assert det.image_size == Image.open(path).size
        assert det.vertical_lines >= 20 and det.horizontal_lines >= 20
    assert checked > 0, "仓库应至少带一张作文纸背景"


def test_builtin_irregular_and_lined_papers_are_rejected() -> None:
    irregular = _BG / "作文 格子.webp"
    if irregular.is_file():
        assert detect_grid(irregular) is None, "横线不等距的稿纸必须拒绝"
    lined = _BG / "实线信纸.webp"
    if lined.is_file():
        assert detect_grid(lined) is None, "只有横线的信纸不能当作方格纸"


def test_synthetic_grid_missing_vertical_line_keeps_pitch() -> None:
    # 12 根竖线去掉第 5 根；漏线不能把格宽拉大或列数少一。
    img = _paper(620, 500, x0=20, y0=20, cell_w=50, row_step=80, cell_h=50, cols=11, rows=5, missing_vertical=5)
    det = detect_grid(img)
    assert det is not None
    g = det.grid
    assert abs(g.cell_w - 50.0) < 1.5, g.cell_w
    assert abs(g.x0 - 20.0) < 2.0, g.x0
    assert g.cols == 11, g.cols
    assert det.vertical_lines == 11  # 实际检测到的根数（少 1 根）
    assert g.is_valid()


def test_edge_to_edge_full_bleed_grid_returns_non_negative_origin() -> None:
    # 满版方格纸，紧贴画布左上角；拟合截距可能为 -0.x，必须夹回 0。
    cell, step, cols, rows = 100, 140, 24, 25
    img = Image.new("RGB", (2480, 3508), (252, 252, 248))
    draw = ImageDraw.Draw(img)
    line = (60, 60, 60)
    for r in range(rows):
        top = r * step
        for c in range(cols + 1):
            draw.line([(c * cell, top), (c * cell, top + cell)], fill=line, width=1)
        for y in (top, top + cell):
            draw.line([(0, y), (cols * cell, y)], fill=line, width=1)
    det = detect_grid(img)
    assert det is not None, "满版贴边方格纸应识别成功"
    g = det.grid
    assert g.x0 >= 0.0 and g.y0 >= 0.0
    assert g.is_valid()
    assert g.cols == cols, g.cols
    assert g.rows == rows, g.rows
    assert abs(g.cell_w - cell) < 2.0
    assert abs(g.row_step - step) < 2.0


def test_uneven_horizontal_spacing_is_rejected() -> None:
    w, h = 620, 460
    img = Image.new("RGB", (w, h), (252, 252, 248))
    draw = ImageDraw.Draw(img)
    line = (160, 60, 60)
    for c in range(11):
        draw.line([(20 + c * 50, 0), (20 + c * 50, h - 1)], fill=line, width=1)
    for y in (20, 70, 130, 200, 260, 340, 400):
        draw.line([(20, y), (520, y)], fill=line, width=1)
    assert detect_grid(img) is None, "横向不等距的网格不得返回可用布局"


def test_partial_bottom_row_is_clipped_from_result() -> None:
    # 高 250：最后一行顶边 230、格高 50 只露出半格，不能算作完整可用行。
    img = _paper(420, 250, x0=20, y0=20, cell_w=60, row_step=70, cell_h=50, cols=6, rows=4)
    det = detect_grid(img)
    assert det is not None
    g = det.grid
    assert g.rows == 3, f"只应保留 3 个完整格行，实际 {g.rows}"
    assert g.y0 + (g.rows - 1) * g.row_step + g.cell_h <= 250 + 1.0
    assert g.is_valid()


def test_pure_square_grid_is_detected_without_gaps() -> None:
    img = _paper(420, 300, x0=20, y0=20, cell_w=60, row_step=60, cell_h=60, cols=6, rows=4)
    det = detect_grid(img)
    assert det is not None, "纯方格纸（无行间空隙）也应识别"
    g = det.grid
    assert (g.cols, g.rows) == (6, 4)
    assert abs(g.cell_h - 60) < 2.0 and abs(g.row_step - 60) < 2.0
    assert g.is_valid()


def test_blank_or_tiny_images_are_rejected() -> None:
    assert detect_grid(Image.new("RGB", (400, 300), "white")) is None
    assert detect_grid(Image.new("RGB", (39, 100), "white")) is None
    # 可接受 ndarray 输入
    arr = np.asarray(_paper(420, 300, x0=20, y0=20, cell_w=60, row_step=70, cell_h=50, cols=6, rows=4))
    assert detect_grid(arr) is not None


def test_detect_grid_is_deterministic() -> None:
    img = _paper(420, 300, x0=20, y0=20, cell_w=60, row_step=70, cell_h=50, cols=6, rows=4)
    a = detect_grid(img)
    b = detect_grid(img)
    assert a is not None and b is not None
    assert a.grid == b.grid
    assert a.confidence == b.confidence


def test_corrupt_image_or_bad_array_raises_instead_of_claiming_no_grid(tmp_path: Path) -> None:
    """不可读输入是错误，不能伪装成“这张纸没有等距格子”。"""
    from PIL import UnidentifiedImageError

    bad = tmp_path / "broken.png"
    bad.write_bytes(b"not an image")
    with pytest.raises(UnidentifiedImageError):
        detect_grid(bad)
    with pytest.raises(FileNotFoundError):
        detect_grid(tmp_path / "missing.png")
    with pytest.raises(ValueError, match="二维灰度或三维 RGB"):
        detect_grid(np.zeros((2, 2, 3, 4), dtype=np.uint8))
