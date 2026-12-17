"""Markdown IR → FastEngine 端到端回归（标题字号、代码、表格、公式保留原文）。"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.grid import GridLayout
from handwritesim.core.markdown_io import parse_markdown
from handwritesim.core.models import HandwritingParams, Paragraph, TextRun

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


def _params(tmp_path: Path, bg_size=(900, 1200)) -> HandwritingParams:
    bg = tmp_path / "paper.png"
    Image.new("RGB", bg_size, (253, 253, 250)).save(bg)
    return HandwritingParams(
        font_path=_font(),
        background_path=str(bg),
        font_size=36,
        word_spacing=3,
        line_spacing=30,
        left_margin=40,
        right_margin=40,
        top_margin=40,
        bottom_margin=30,
        font_size_sigma=0,
        perturb_x_sigma=0,
        perturb_y_sigma=0,
        perturb_theta_sigma=0.0,
    )


def test_markdown_example_renders_to_ink_and_preserves_formula_source(tmp_path: Path) -> None:
    md = (
        "# 实验报告\n\n"
        "## 一、实验原理\n\n"
        "单摆周期满足 $T=2\\pi\\sqrt{l/g}$，因此：\n\n"
        "行内代码里的 `$\\frac{$` 不应触发公式诊断。\n\n"
        "$$\ng=\\frac{4\\pi^2 l}{T^2}\n$$\n\n"
        "> 注意事项：摆角要小。\n\n"
        "1. 第一项\n2. 第二项\n   - 嵌套项\n\n"
        "- [x] 已完成\n- [ ] 未完成\n\n"
        "| 次数 | 摆长 | 周期 |\n| ---: | ---: | ---: |\n| 1 | 0.500 | 1.421 |\n| 12 | 0.55 | 1.49 |\n\n"
        "```rust\nfn main() {\n    println!(\"hi\");\n    println!(\"$\\frac{$\");\n}\n```\n\n"
        "![实验装置](figures/device.png)\n"
    )
    imported = parse_markdown(md, 36.0)
    assert imported.warnings, "本轮未接公式排版，应保留源码并给出 warning"
    assert any("公式" in w for w in imported.warnings)
    assert any("$\\frac{$" in p.plain_text() for p in imported.paragraphs) or any(
        "$\\\\frac{$" in p.plain_text() for p in imported.paragraphs
    )
    # 代码块 run 带 no_math
    code_paras = [p for p in imported.paragraphs if p.runs and all(r.no_math for r in p.runs)]
    assert code_paras and "fn main()" in code_paras[0].text

    params = _params(tmp_path)
    params.paragraphs = imported.paragraphs
    pages = list(HandwritingEngine(seed=9).generate(params))
    assert pages
    ink = sum(int((np.asarray(pg.convert("L")) < 128).sum()) for pg in pages)
    assert ink > 3000, ink


def test_markdown_heading_keeps_larger_glyph_in_normal_flow(tmp_path: Path) -> None:
    """手写体 Run 的 font_size 覆盖也应生效（v0.6.3 标题字号）。"""
    params = _params(tmp_path, (900, 400))
    params.paragraphs = [
        Paragraph(
            text="永国",
            runs=[
                TextRun(text="永", role_id=0, font_size=18),
                TextRun(text="国", role_id=0, font_size=64),
            ],
        )
    ]
    image = HandwritingEngine(seed=5).render_preview(params)
    mask = np.asarray(image.convert("L")) < 128
    cols = np.where(mask.any(axis=0))[0]
    assert cols.size > 0
    # 第一字 18px 与第二字 64px 的字形在列投影上分成两组（word_spacing=3）。
    groups = []
    start = prev = int(cols[0])
    for c in cols[1:]:
        c = int(c)
        if c > prev + 1:
            groups.append((start, prev))
            start = c
        prev = c
    groups.append((start, prev))
    assert len(groups) == 2, groups
    heights = []
    for x0, x1 in groups:
        ys = np.where(mask[:, x0 : x1 + 1].any(axis=1))[0]
        heights.append(int(ys.max() - ys.min() + 1))
    assert heights[1] > heights[0] * 2, heights


def test_markdown_paragraphs_render_in_grid_mode_with_styles(tmp_path: Path) -> None:
    grid = GridLayout(x0=20, y0=20, cell_w=80, row_step=100, cell_h=80, cols=4, rows=3)
    imported = parse_markdown("# 标题\n\n正文 `code` 与 $x$\n", 36)
    params = _params(tmp_path, (400, 400))
    params.grid = grid
    params.font_size = 36
    params.paragraphs = imported.paragraphs
    pages = list(HandwritingEngine(seed=6).generate(params))
    assert pages
    # 至少标题与正文都有墨迹；代码无 no_math 不会破坏格子路径。
    arr = np.asarray(pages[0].convert("L"))
    assert int((arr < 128).sum()) > 500


def test_markdown_math_block_stays_single_source_paragraph(tmp_path: Path) -> None:
    imported = parse_markdown("前文\n\n$$\n\\frac{a}{b}\n$$\n\n后文\n", 32)
    assert [p.text for p in imported.paragraphs] == ["前文", "\\[\\frac{a}{b}\\]", "后文"]
    params = _params(tmp_path, (600, 500))
    params.paragraphs = imported.paragraphs
    image = HandwritingEngine(seed=1).render_preview(params)
    assert image.size == (600, 500)
    # 没有崩溃，且公式源码按普通字符渲染出了墨迹
    assert (np.asarray(image.convert("L")) < 128).any()
