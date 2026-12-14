"""方格 / 横线识别（core/grid_detect.py，无 Qt 依赖）。"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageDraw

from handwritesim.core import grid_detect
from handwritesim.core.grid_detect import GridParams, detect_grid, regions_from_grid


def _page(
    size: tuple[int, int] = (900, 700),
    gap: int = 100,
    margin: int = 50,
    grid: bool = True,
    rule_width: int = 2,
) -> Image.Image:
    """合成一页"印刷"格线（白底灰线）。"""
    width, height = size
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    color = (110, 110, 110)
    for y in range(margin, height - margin, gap):
        draw.line([(margin, y), (width - margin, y)], fill=color, width=rule_width)
    if grid:
        for x in range(margin, width - margin, gap):
            draw.line([(x, margin), (x, height - margin)], fill=color, width=rule_width)
    return image


def test_detect_grid_cell_size_and_counts() -> None:
    """方格纸：格宽 / 格高接近绘制间距，行列数对得上。"""
    result = detect_grid(_page(), GridParams())
    assert result.kind == "grid"
    assert result.cell_w == pytest.approx(100, abs=4)
    assert result.cell_h == pytest.approx(100, abs=4)
    # 900x700、边距 50、间距 100 → 竖线 8 条（50..850）、横线 6 条（50..650）
    assert len(result.vertical) == 8
    assert len(result.horizontal) == 6
    assert result.cols == 7 and result.rows == 5
    assert result.left == pytest.approx(50, abs=4)
    assert result.top == pytest.approx(50, abs=4)


def test_detect_lines_only_page() -> None:
    """只有横线的信纸：判为横线，并给出线数与行距。"""
    result = detect_grid(_page(grid=False))
    assert result.kind == "lines"
    assert len(result.horizontal) == 6
    assert result.cell_h == pytest.approx(100, abs=4)
    assert result.vertical == []
    assert result.cell_count == 6


def test_blank_page_returns_none() -> None:
    """空白页不应误判出格线。"""
    blank = Image.new("RGB", (800, 600), "white")
    result = detect_grid(blank)
    assert result.kind == "none"
    assert result.ok is False
    assert result.layout_hint() == {}
    assert regions_from_grid(result, 1) == []


def test_mode_forced_grid_rejects_lines_page() -> None:
    """指定「方格」时，只有横线的页面不应被当成方格。"""
    page = _page(grid=False)
    assert detect_grid(page, GridParams()).kind == "lines"
    assert detect_grid(page, GridParams(mode="grid")).kind == "none"


def test_text_does_not_become_grid() -> None:
    """满页文字不应被识别成格线（长核开运算滤掉短笔画）。"""
    image = Image.new("RGB", (800, 1000), "white")
    draw = ImageDraw.Draw(image)
    for row in range(60, 940, 40):
        for col in range(60, 740, 24):
            draw.rectangle([col, row, col + 18, row + 26], fill=(40, 40, 40))
    assert detect_grid(image, GridParams()).kind == "none"


def test_limit_small_lines_are_ignored() -> None:
    """极短线段（远小于最短线段比例）不参与识别。"""
    image = Image.new("RGB", (800, 600), "white")
    draw = ImageDraw.Draw(image)
    for y in range(100, 500, 100):
        draw.line([(100, y), (300, y)], fill=(120, 120, 120), width=2)
    result = detect_grid(image, GridParams(min_segment_ratio=0.8, peak_ratio=0.2))
    assert result.kind == "none"


def test_grid_regions_cover_every_cell() -> None:
    """方格 → 每格一个区域，页号沿用调用方给定值。"""
    result = detect_grid(_page())
    regions = regions_from_grid(result, 3)
    assert len(regions) == result.cols * result.rows
    assert all(region.page == 3 for region in regions)
    assert regions[0].x > result.vertical[0]
    assert all(region.w > 0 and region.h > 0 for region in regions)
    # 行主序：前 cols 个区域在同一行（y 相同）
    row_y = {region.y for region in regions[: result.cols]}
    assert len(row_y) == 1


def test_line_regions_span_full_width() -> None:
    """横线 → 每条线之间一个区域，横向铺满线区。"""
    result = detect_grid(_page(grid=False))
    regions = regions_from_grid(result, 2)
    assert len(regions) == len(result.horizontal)
    assert all(region.page == 2 for region in regions)
    widths = {region.w for region in regions}
    assert len(widths) == 1 and widths.pop() > 0


def test_regions_respect_limit() -> None:
    """区域数量受上限约束（防止整页格纸刷出上千个区域）。"""
    result = detect_grid(_page())
    assert len(regions_from_grid(result, 1, limit=5)) == 5


def test_layout_hint_for_grid_and_lines() -> None:
    """排版建议：字号按格高换算，行距使整行步进等于格高。"""
    grid = detect_grid(_page())
    hint = grid.layout_hint()
    assert hint["font_size"] == pytest.approx(round(grid.cell_h * 0.78), abs=1)
    assert hint["font_size"] + hint["line_spacing"] == pytest.approx(
        round(grid.cell_h), abs=1
    )
    # 边距做了补偿：首行要抵消引擎多走的一个行距，左右内缩半格让字居中
    assert hint["top_margin"] < grid.top
    assert hint["left_margin"] > grid.left
    assert hint["top_margin"] + hint["line_spacing"] == pytest.approx(
        grid.bands[0][0] + round((grid.cell_h - hint["font_size"]) / 2), abs=2
    )
    assert hint["word_spacing"] >= 0
    # 等距落格：每字固定推进一格宽，标点不会把后面挤偏
    assert hint["fixed_advance"] == pytest.approx(round(grid.cell_w), abs=1)

    lines = detect_grid(_page(grid=False))
    line_hint = lines.layout_hint()
    assert line_hint["font_size"] < grid.layout_hint()["font_size"]
    # 横线是基线：首行文字在第一条线上方，上边距要小于线的 y
    assert line_hint["top_margin"] < lines.top
    assert "word_spacing" not in line_hint


def test_params_are_clamped() -> None:
    """非法参数被夹取（手输也不至于把内存吃满 / 逻辑失效）。"""
    params = GridParams(
        mode="unknown", block_size=2, threshold_c=-5, min_segment_ratio=3,
        peak_ratio=0, merge_tol=-1, min_gap=1, max_regions=0,
    ).normalized()
    assert params.mode == "auto"
    assert params.block_size % 2 == 1 and 3 <= params.block_size <= 199
    assert params.threshold_c == 0
    assert params.min_segment_ratio <= 0.95
    assert params.peak_ratio >= 0.05
    assert params.merge_tol == 0
    assert params.min_gap >= 5
    assert params.max_regions >= 1


def test_ui_percent_conversion() -> None:
    """界面百分比 → 0~1 比例。"""
    params = grid_detect.grid_params_from_ui(
        mode="grid",
        block_size=31,
        threshold_c=12,
        segment_percent=60,
        peak_percent=40,
        merge_tol=6,
        min_gap=30,
    )
    assert params.min_segment_ratio == pytest.approx(0.6)
    assert params.peak_ratio == pytest.approx(0.4)
    assert params.mode == "grid"


def test_detection_handles_gray_and_noise() -> None:
    """带噪点 / 浅灰线的页面仍能识别（形态学开运算的鲁棒性）。"""
    page = _page(rule_width=1)
    arr = np.asarray(page).astype(np.int16)
    rng = np.random.default_rng(0)
    noise = rng.integers(-12, 12, arr.shape, dtype=np.int16)
    noisy = Image.fromarray(np.clip(arr + noise, 0, 255).astype(np.uint8))
    result = detect_grid(noisy, GridParams(threshold_c=8))
    assert result.kind in ("grid", "lines")
    assert result.cell_h == pytest.approx(100, abs=6)


def _banded_page(
    size: tuple[int, int] = (800, 700),
    cell: int = 80,
    gap: int = 30,
    left: int = 50,
    top: int = 60,
    cols: int = 8,
    rows: int = 5,
) -> Image.Image:
    """合成「行带式稿纸」：一行格子高 cell，行与行之间留 gap 空隙。

    真实稿纸（如 A4 19×17 作文纸）就是这种版式：竖线只有一个行带高，
    不能按页宽取核，否则竖线会被整段抹掉。
    """
    width, height = size
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    color = (100, 100, 100)
    for row in range(rows):
        y0 = top + row * (cell + gap)
        y1 = y0 + cell
        draw.line([(left, y0), (left + cols * cell, y0)], fill=color, width=2)
        draw.line([(left, y1), (left + cols * cell, y1)], fill=color, width=2)
        for col in range(cols + 1):
            x = left + col * cell
            draw.line([(x, y0), (x, y1)], fill=color, width=2)
    return image


def test_detect_banded_grid_paper() -> None:
    """行带式稿纸：竖线只有一行高也能识别，格高取行带高度、行距含行间空隙。"""
    page = _banded_page()
    result = detect_grid(page)
    assert result.kind == "grid"
    assert result.cell_w == pytest.approx(80, abs=4)
    assert result.cell_h == pytest.approx(80, abs=4)      # 格高 = 行带高度
    assert result.row_pitch == pytest.approx(110, abs=4)  # 行距 = 格高 + 空隙
    assert result.cols == 8
    assert result.rows == 5
    assert result.cell_count == 40

    hint = result.layout_hint()
    # 字号按格高换算，行距要让整行步进等于「格高 + 空隙」
    assert hint["font_size"] == pytest.approx(round(80 * 0.78), abs=1)
    assert hint["font_size"] + hint["line_spacing"] == pytest.approx(110, abs=2)
    assert hint["word_spacing"] + hint["font_size"] == pytest.approx(80, abs=2)
    assert hint["fixed_advance"] == pytest.approx(80, abs=1)
    # 上边距补偿后应小于行带顶边（引擎首行会多走一个行距）
    assert hint["top_margin"] < result.bands[0][0]


def test_banded_grid_regions_follow_bands() -> None:
    """生成的区域只落在行带内，不会跨过行间空隙。"""
    result = detect_grid(_banded_page())
    regions = regions_from_grid(result, 1)
    assert len(regions) == 40
    band_tops = [y0 for y0, _y1 in result.bands]
    for region in regions:
        # 每个区域的纵向范围必须落在某个行带内
        assert any(
            y0 <= region.y and region.y + region.h <= y1
            for y0, y1 in result.bands
        )
    # 行主序：前 8 个区域在同一行带
    assert len({region.y for region in regions[:8]}) == 1
    assert regions[0].y >= band_tops[0]


def test_banded_grid_regions_per_row() -> None:
    """「每行一个区域」：区域数 = 行带数，横向铺满左右边界。"""
    result = detect_grid(_banded_page())
    regions = regions_from_grid(result, 1, per_row=True)
    assert len(regions) == result.rows == 5
    assert all(region.w == pytest.approx(result.right - result.left, abs=4) for region in regions)
    assert all(region.page == 1 for region in regions)
    # 每行一个区域不应出现同 y 的重复区域
    assert len({region.y for region in regions}) == 5
