"""空白纸张生成（core/paper.py，无 Qt 依赖）。"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from handwritesim.core import paper
from handwritesim.core.paper import PaperStyle, render_paper, write_paper


def test_render_plain_paper_uses_fill_color() -> None:
    """无纹路时整张纸就是底色。"""
    image = render_paper(PaperStyle(width=300, height=200, color="#fdfaf1"))
    assert image.size == (300, 200)
    assert image.mode == "RGB"
    assert image.getpixel((10, 10)) == (253, 250, 241)
    assert image.getpixel((150, 100)) == (253, 250, 241)


def test_render_line_paper_draws_horizontal_rules() -> None:
    """横线：预期行位置出现线色，行间仍是底色。"""
    style = PaperStyle(
        width=400,
        height=400,
        color="#ffffff",
        rule="line",
        rule_color="#a8c6e0",
        rule_gap=100,
        rule_width=2,
        margin=50,
    )
    image = render_paper(style)
    rule = (168, 198, 224)
    # margin + gap = 150、250 处有线；350 正好落在下边距上，不画（避免压边）
    for y in (150, 250):
        assert image.getpixel((200, y)) == rule, f"第 {y} 行缺少横线"
    assert image.getpixel((200, 350)) == (255, 255, 255)
    # 线间距中部与边距内（margin 之前）保持空白
    assert image.getpixel((200, 200)) == (255, 255, 255)
    assert image.getpixel((200, 20)) == (255, 255, 255)


def test_render_grid_paper_draws_vertical_rules_too() -> None:
    """方格 = 横线 + 竖线；竖线样式只有竖线。"""
    grid = render_paper(
        PaperStyle(width=400, height=400, rule="grid", rule_gap=100, margin=50)
    )
    assert grid.getpixel((150, 200)) != (255, 255, 255)  # 竖线
    assert grid.getpixel((200, 150)) != (255, 255, 255)  # 横线

    vertical = render_paper(
        PaperStyle(width=400, height=400, rule="vertical", rule_gap=100, margin=50)
    )
    assert vertical.getpixel((150, 200)) != (255, 255, 255)
    assert vertical.getpixel((200, 150)) == (255, 255, 255)


def test_render_dot_paper_marks_intersections() -> None:
    """点阵只在交点画点，其它位置留白。"""
    image = render_paper(
        PaperStyle(width=400, height=400, rule="dot", rule_gap=100, margin=50)
    )
    assert image.getpixel((150, 150)) != (255, 255, 255)
    assert image.getpixel((175, 175)) == (255, 255, 255)


def test_style_normalized_clamps_and_falls_back() -> None:
    """越界尺寸 / 非法色值 / 未知纹路都被收敛到安全值。"""
    style = PaperStyle(
        width=10, height=999999, color="not-a-color", rule="zigzag", rule_gap=0
    ).normalized()
    assert style.width == 200
    assert style.height == 20000
    assert style.color == "#ffffff"
    assert style.rule == "none"
    assert style.rule_gap == 20


def test_fingerprint_tracks_content() -> None:
    """同参数同指纹，改任一项则指纹变化。"""
    base = PaperStyle(width=800, height=600, rule="grid")
    assert base.fingerprint() == PaperStyle(width=800, height=600, rule="grid").fingerprint()
    assert base.fingerprint() != PaperStyle(width=800, height=600, rule="line").fingerprint()


def test_write_paper_reuses_same_file(tmp_path: Path) -> None:
    """同参数重复生成命中同一文件（不堆重复素材）。"""
    style = PaperStyle(width=300, height=200, rule="line")
    first = write_paper(style, tmp_path)
    assert first.is_file()
    stamp = first.stat().st_mtime_ns
    second = write_paper(style, tmp_path)
    assert second == first
    assert second.stat().st_mtime_ns == stamp
    with Image.open(second) as img:
        assert img.size == (300, 200)


def test_presets_cover_all_rule_styles() -> None:
    """界面下拉的纹路值必须都是合法值，避免选了却没效果。"""
    assert {value for _name, value in paper.RULE_STYLES} == set(paper.VALID_RULES)
    assert all(value for _name, value in paper.PAPER_COLORS)
