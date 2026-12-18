"""格子对齐：模型校验、预设兼容、像素级落格与分页回归。"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from handwritesim.core import presets
from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.grid import GridLayout, grid_metrics
from handwritesim.core.models import HandwritingParams, InkParams, Paragraph, TextRegion, TextRun

_FONTS = (
    r"C:\Windows\Fonts\simkai.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
)


def _font() -> str:
    for path in _FONTS:
        if os.path.exists(path):
            return path
    pytest.skip("未找到系统 CJK 字体")


def _bg(tmp_path: Path, size: tuple[int, int] = (400, 300)) -> str:
    path = tmp_path / "paper.png"
    Image.new("RGB", size, "white").save(path)
    return str(path)


def _grid_params(
    tmp_path: Path,
    text: str = "",
    grid: GridLayout | None = None,
    *,
    size: tuple[int, int] = (400, 300),
    **kwargs,
) -> HandwritingParams:
    base = dict(
        font_path=_font(),
        background_path=_bg(tmp_path, size),
        text=text,
        font_size=40,
        font_size_sigma=0,
        word_spacing=5,
        word_spacing_sigma=0,
        line_spacing=48,
        line_spacing_sigma=0,
        perturb_x_sigma=0,
        perturb_y_sigma=0,
        perturb_theta_sigma=0.0,
        red=10,
        green=10,
        blue=10,
        grid=grid or GridLayout(x0=10, y0=10, cell_w=60, row_step=80, cell_h=60, cols=3, rows=2),
    )
    base.update(kwargs)
    return HandwritingParams(**base)


def _ink(image: Image.Image) -> np.ndarray:
    """纯白背景 + 墨色（非纯黑亦可）的墨迹布尔图：不是纯白就算墨迹。"""
    arr = np.asarray(image.convert("RGB"))
    return np.any(arr < 245, axis=2)


def _cell_ink(image: Image.Image, grid: GridLayout, row: int, col: int) -> int:
    arr = _ink(image)
    left = int(round(grid.x0 + col * grid.cell_w))
    right = int(round(left + grid.cell_w))
    top = int(round(grid.y0 + row * grid.row_step))
    bottom = int(round(top + grid.cell_h))
    return int(arr[max(0, top) : bottom, max(0, left) : right].sum())


def _render(params: HandwritingParams, seed: int = 7) -> list[Image.Image]:
    return list(HandwritingEngine(backend="fast", seed=seed).generate(params))


# ---------------------------------------------------------------------------
# 数据模型 / 校验 / 预设
# ---------------------------------------------------------------------------


def test_grid_defaults_and_validity() -> None:
    grid = GridLayout()
    assert (grid.x0, grid.y0, grid.cell_w, grid.row_step, grid.cell_h) == (0.0, 0.0, 0.0, 0.0, 0.0)
    assert grid.cols == grid.rows == 0 and grid.center is True
    assert not grid.is_valid()
    valid = GridLayout(x0=1, y0=2, cell_w=30, row_step=40, cell_h=30, cols=2, rows=3)
    assert valid.is_valid()
    assert valid.validation_error() is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"x0": -1.0},
        {"y0": -0.1},
        {"x0": float("nan")},
        {"cell_w": float("inf")},
        {"cell_w": 1.0},  # 必须 > 1
        {"cell_w": 30.0, "row_step": 0.0, "cell_h": 1.0},
        {"cell_h": -2.0},
        {"cols": 501},
        {"rows": -1},
        {"cols": True},
        {"center": 1},
    ],
)
def test_invalid_grid_param_is_rejected(tmp_path: Path, kwargs) -> None:
    grid = GridLayout(**{"x0": 0, "y0": 0, "cell_w": 30, "row_step": 40, "cell_h": 30, **kwargs})
    assert not grid.is_valid()
    params = HandwritingParams(
        font_path=_font(), background_path=_bg(tmp_path), grid=grid
    )
    with pytest.raises(HandwritingParams.ValidationError, match="格子对齐参数无效"):
        params.validate(require_text=False)


def test_cell_h_zero_falls_back_to_row_step() -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=30, row_step=40, cell_h=0, cols=2, rows=2)
    metrics = grid_metrics(grid, 200, 200)
    assert metrics is not None
    assert metrics.cell_h == 40 and metrics.row_step == 40


def test_old_preset_without_grid_loads_none(tmp_path: Path) -> None:
    old = tmp_path / "old.json"
    old.write_text('{"version": 2, "params": {"font_size": 36, "font_path": "a.ttf"}}', encoding="utf-8")
    loaded = presets.load(old)
    assert loaded.grid is None
    assert loaded.sdt_enabled is False and loaded.sdt_pack_path == ""
    assert loaded.ink is None
    assert loaded.font_size == 36
    rebuilt = HandwritingParams.from_lines(loaded.to_lines())
    assert rebuilt.grid is None and rebuilt.ink is None


def test_grid_and_experimental_fields_preset_roundtrip(tmp_path: Path) -> None:
    grid = GridLayout(x0=10.5, y0=20.25, cell_w=33.3, row_step=44.4, cell_h=30.5, cols=12, rows=7, center=False)
    params = HandwritingParams(
        font_path="a.ttf",
        grid=grid,
        sdt_enabled=False,
        sdt_pack_path="",
        ink=InkParams(enabled=True, elasticity=0.5, density_jitter=0.2, dry_brush_probability=0.3, dry_brush_min_opacity=0.7),
    )
    path = tmp_path / "p.json"
    presets.save(path, params)
    loaded = presets.load(path)
    assert loaded.grid == grid
    assert loaded.grid.x0 == 10.5 and loaded.grid.cell_w == 33.3  # 不取整
    assert loaded.ink == params.ink
    # to_dict/from_dict 完整往返
    rebuilt = HandwritingParams.from_dict(params.to_dict())
    assert rebuilt.grid == grid and rebuilt.ink == params.ink


def test_ink_ranges_and_defaults() -> None:
    ink = InkParams()
    assert ink.enabled is False and ink.is_active() is False
    assert (ink.elasticity, ink.density_jitter, ink.dry_brush_probability, ink.dry_brush_min_opacity) == (
        1.0, 0.30, 0.60, 0.55
    )
    assert InkParams(enabled=True).is_active()
    for field, value in (
        ("elasticity", 1.1),
        ("density_jitter", -0.01),
        ("dry_brush_probability", 2.0),
        ("dry_brush_min_opacity", float("nan")),
    ):
        bad = InkParams(**{field: value})
        with pytest.raises(HandwritingParams.ValidationError):
            HandwritingParams(ink=bad).validate(require_text=False)


def test_bad_grid_dict_in_preset_raises_validation_error() -> None:
    with pytest.raises(HandwritingParams.ValidationError):
        HandwritingParams.from_dict({"grid": "not-an-object"})
    with pytest.raises(HandwritingParams.ValidationError):
        HandwritingParams.from_dict({"ink": {"elasticity": 0.2, "unknown": 1}})


def test_sdt_empty_pack_uses_bundled_or_rejects_when_missing(tmp_path: Path, monkeypatch) -> None:
    # 便携包/开发目录随附内置轨迹包：空路径自动使用；未携带 assets/ 时才明确拒绝。
    params = HandwritingParams(
        font_path=_font(), background_path=_bg(tmp_path), sdt_enabled=True, sdt_pack_path=""
    )
    params.validate(require_text=False)
    monkeypatch.setattr("handwritesim.core.paths.bundled_sdt_pack_path", lambda: "")
    with pytest.raises(HandwritingParams.ValidationError, match="未找到内置 SDT 轨迹包"):
        params.validate(require_text=False)


def test_sdt_field_types_are_validated_without_attribute_error(tmp_path: Path) -> None:
    base = dict(font_path=_font(), background_path=_bg(tmp_path))
    for field, value, match in (
        ("sdt_enabled", "yes", "sdt_enabled"),
        ("sdt_enabled", 1, "sdt_enabled"),
        ("sdt_pack_path", 123, "sdt_pack_path"),
        ("sdt_pack_path", None, "sdt_pack_path"),
    ):
        params = HandwritingParams(**{**base, field: value})
        with pytest.raises(HandwritingParams.ValidationError, match=match):
            params.validate(require_text=False)


# ---------------------------------------------------------------------------
# 纯文本格子排版
# ---------------------------------------------------------------------------


def test_every_character_lands_in_its_own_cell(tmp_path: Path) -> None:
    grid = GridLayout(x0=20, y0=20, cell_w=60, row_step=90, cell_h=60, cols=6, rows=4)
    params = _grid_params(
        tmp_path,
        "永国中一" * 6,
        grid,
        size=(420, 440),
        font_size=46,
        perturb_x_sigma=1.5,
        perturb_y_sigma=1.5,
        perturb_theta_sigma=0.02,
    )
    pages = _render(params)
    assert len(pages) == 1
    page = pages[0]
    assert page.size == (420, 440)
    # 每个格有墨，且扰动容忍 4px 内不越出；格子交点区域只由格线构成（本测试背景纯白）。
    ink = _ink(page)
    assert ink.any()
    for r in range(4):
        for c in range(6):
            assert _cell_ink(page, grid, r, c) > 50, (r, c)
    # 第 6 字开始另一页（此文本只有 6 字）之外不应有墨迹。
    stray = ink.copy()
    for r in range(4):
        for c in range(6):
            left = int(grid.x0 + c * grid.cell_w) - 5
            top = int(grid.y0 + r * grid.row_step) - 5
            right = left + int(grid.cell_w) + 10
            bottom = top + int(grid.cell_h) + 10
            stray[max(0, top) : bottom, max(0, left) : right] = False
    assert int(stray.sum()) == 0


def test_plain_text_paginates_at_rows_and_continues_first_cell(tmp_path: Path) -> None:
    # 6 列 x 4 行 = 24 格/页，25 字分两页，第 25 字在第二页第一格。
    grid = GridLayout(x0=20, y0=20, cell_w=60, row_step=90, cell_h=60, cols=6, rows=4)
    params = _grid_params(tmp_path, "永" * 25, grid, size=(420, 440), font_size=46)
    pages = _render(params)
    assert len(pages) == 2
    assert _cell_ink(pages[0], grid, 3, 5) > 0
    assert _cell_ink(pages[1], grid, 0, 0) > 0
    assert _cell_ink(pages[1], grid, 0, 1) == 0
    assert _cell_ink(pages[1], grid, 1, 0) == 0


def test_newline_after_exactly_full_row_does_not_skip_row(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=40, cell_h=40, cols=3, rows=3)
    params = _grid_params(tmp_path, "永国中\n一", grid, size=(160, 160), font_size=30)
    page = _render(params)[0]
    assert _cell_ink(page, grid, 1, 0) > 0
    assert _cell_ink(page, grid, 1, 1) == 0 and _cell_ink(page, grid, 1, 2) == 0
    assert _cell_ink(page, grid, 2, 0) == 0 and _cell_ink(page, grid, 2, 1) == 0


def test_crlf_does_not_consume_cells_or_extra_rows(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=40, cell_h=40, cols=3, rows=2)
    params = _grid_params(tmp_path, "永国中\r\n一", grid, size=(160, 120), font_size=30)
    page = _render(params)[0]
    assert _cell_ink(page, grid, 0, 0) > 0
    assert _cell_ink(page, grid, 0, 1) > 0
    assert _cell_ink(page, grid, 0, 2) > 0
    assert _cell_ink(page, grid, 1, 0) > 0
    assert _cell_ink(page, grid, 1, 1) == 0 and _cell_ink(page, grid, 1, 2) == 0


def test_newline_after_squeezed_punctuation_only_moves_one_row(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=40, cell_h=40, cols=2, rows=3)
    params = _grid_params(tmp_path, "永国，\n一", grid, size=(160, 160), font_size=30)
    page = _render(params)[0]
    assert _cell_ink(page, grid, 0, 1) > 0
    assert _cell_ink(page, grid, 1, 0) > 0
    assert _cell_ink(page, grid, 1, 1) == 0
    # 第三行整行为空（换行只消耗一行）。
    assert sum(_cell_ink(page, grid, 2, c) for c in range(2)) == 0


def test_closing_punctuation_squeezes_into_last_cell(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=40, cell_h=40, cols=2, rows=2)
    params = _grid_params(tmp_path, "一二，三", grid, size=(120, 120), font_size=30)
    page = _render(params)[0]
    # 若未挤格，第二行第二格会出现墨迹；挤格后第二行只有第一格的「三」。
    assert _cell_ink(page, grid, 0, 1) > 0
    assert _cell_ink(page, grid, 1, 0) > 0
    assert _cell_ink(page, grid, 1, 1) == 0
    # 末格右半应出现标点墨迹（比较该格左右两半）。
    ink = _ink(page)
    cell_left = 40
    cell_right = 80
    mid = (cell_left + cell_right) // 2
    left_ink = int(ink[0:40, cell_left:mid].sum())
    right_ink = int(ink[0:40, mid:cell_right].sum())
    assert right_ink > 0
    assert right_ink > left_ink, f"标点应挤在末格右半：left={left_ink} right={right_ink}"


def test_second_consecutive_closing_punctuation_starts_new_row(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=40, cell_h=40, cols=2, rows=2)
    params = _grid_params(tmp_path, "一二，，三", grid, size=(120, 120), font_size=30)
    pages = _render(params)
    assert len(pages) == 1  # 3 个正常字 + 挤入 1 个标点 + 第二个标点另起一行，共 2 行
    page = pages[0]
    assert _cell_ink(page, grid, 1, 0) > 0
    assert _cell_ink(page, grid, 1, 1) > 0


def test_custom_end_chars_union_with_common_punctuation(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=40, cell_h=40, cols=2, rows=2)
    # '~' 不在固定集合中，但由 end_chars 指定，满行时同样挤进末格。
    params = _grid_params(tmp_path, "一二~三", grid, size=(120, 120), font_size=30, end_chars="~")
    page = _render(params)[0]
    assert _cell_ink(page, grid, 1, 0) > 0
    assert _cell_ink(page, grid, 1, 1) == 0


def test_auto_and_explicit_rows_are_clamped_to_canvas(tmp_path: Path) -> None:
    auto = GridLayout(x0=0, y0=0, cell_w=40, row_step=80, cell_h=50, cols=2, rows=0, center=True)
    params = _grid_params(tmp_path, "永" * 7, auto, size=(200, 210), font_size=26)
    pages = _render(params)
    assert len(pages) == 2
    assert _cell_ink(pages[0], auto, 2, 1) > 0
    assert _cell_ink(pages[1], auto, 0, 0) > 0

    explicit = GridLayout(x0=0, y0=0, cell_w=40, row_step=50, cell_h=40, cols=2, rows=10, center=True)
    params = _grid_params(tmp_path, "永" * 5, explicit, size=(200, 130), font_size=26)
    pages = _render(params)
    assert len(pages) == 2
    assert _cell_ink(pages[0], explicit, 1, 1) > 0
    assert _cell_ink(pages[1], explicit, 0, 0) > 0


def test_non_integer_grid_geometry_is_not_truncated(tmp_path: Path) -> None:
    # 100px 宽、10.8px 步进：浮点应容得下 9 列；若截断为 10px 会误算 10 列导致少一页。
    grid = GridLayout(x0=0, y0=0, cell_w=10.8, row_step=12.8, cell_h=12.8, cols=0, rows=1, center=True)
    metrics = grid_metrics(grid, 100, 20)
    assert metrics is not None and metrics.cols == 9 and metrics.rows == 1
    assert grid.scaled(0.37).cell_w == pytest.approx(10.8 * 0.37)
    params = _grid_params(tmp_path, "永" * 10, grid, size=(100, 20), font_size=9, perturb_x_sigma=0, perturb_y_sigma=0)
    pages = _render(params)
    assert len(pages) == 2  # 前 9 字第一页，第 10 字进第二页第一格
    assert _cell_ink(pages[1], grid, 0, 0) > 0


def test_word_and_line_spacing_and_margins_do_not_affect_grid(tmp_path: Path) -> None:
    grid = GridLayout(x0=15, y0=20, cell_w=50, row_step=70, cell_h=50, cols=3, rows=2)
    a = _grid_params(
        tmp_path, "永国中一永国", grid, size=(300, 200), font_size=34,
        word_spacing=0, line_spacing=0, word_spacing_sigma=0, line_spacing_sigma=0,
        left_margin=0, right_margin=0, top_margin=0, bottom_margin=0,
    )
    b = _grid_params(
        tmp_path, "永国中一永国", grid, size=(300, 200), font_size=34,
        word_spacing=99, line_spacing=99, word_spacing_sigma=12, line_spacing_sigma=15,
        left_margin=80, right_margin=70, top_margin=60, bottom_margin=50,
    )
    pa = _render(a)[0]
    pb = _render(b)[0]
    assert np.array_equal(np.asarray(pa), np.asarray(pb))


def test_miswrite_rewrite_correct_char_survives_page_boundary(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=40, cell_h=40, cols=1, rows=1, center=True)
    params = _grid_params(
        tmp_path, "永", grid, size=(60, 60), font_size=26,
        miswrite_rate=1.0, miswrite_rewrite_mode="rewrite",
    )
    pages = _render(params, seed=11)
    # 第 1 页画错字，第 2 页首格画正字：正字不能因为跨页而被丢掉。
    assert len(pages) == 2
    assert _cell_ink(pages[0], grid, 0, 0) > 0
    assert _cell_ink(pages[1], grid, 0, 0) > 0
    # 对照：above 模式只占一格，仍是一页。
    above = _grid_params(
        tmp_path, "永", grid, size=(60, 60), font_size=26,
        miswrite_rate=1.0, miswrite_rewrite_mode="above",
    )
    assert len(_render(above, seed=11)) == 1


def test_miswrite_rewrite_advances_following_char_to_next_cell(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=40, cell_h=40, cols=2, rows=1, center=True)
    params = _grid_params(
        tmp_path, "永国", grid, size=(100, 60), font_size=26,
        miswrite_rate=1.0, miswrite_rewrite_mode="rewrite",
    )
    pages = _render(params, seed=11)
    # 每个错字占原格，正字占下一格；两字共 4 格 → 2 页，每页 2 格都有墨。
    assert len(pages) == 2
    for page in pages:
        assert _cell_ink(page, grid, 0, 0) > 0
        assert _cell_ink(page, grid, 0, 1) > 0


def test_grid_paragraphs_wrap_start_new_rows_and_paginate(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=50, cell_h=40, cols=2, rows=2, center=True)
    params = _grid_params(
        tmp_path, "", grid, size=(160, 120), font_size=30,
        paragraphs=[Paragraph(text="永国中"), Paragraph(text="一")],
    )
    pages = _render(params, seed=3)
    assert len(pages) == 2
    assert _cell_ink(pages[0], grid, 0, 0) > 0 and _cell_ink(pages[0], grid, 0, 1) > 0
    assert _cell_ink(pages[0], grid, 1, 0) > 0
    assert _cell_ink(pages[0], grid, 1, 1) == 0
    assert _cell_ink(pages[1], grid, 0, 0) > 0
    assert _cell_ink(pages[1], grid, 0, 1) == 0


def test_grid_paragraphs_align_indent_ignored_but_runs_style_preserved(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=50, row_step=60, cell_h=50, cols=3, rows=2, center=True)
    params = _grid_params(
        tmp_path, "", grid, size=(180, 140), font_size=34,
        paragraphs=[
            Paragraph(
                text="永国",
                align="center",
                first_line_indent=40,
                runs=[
                    TextRun(text="永", role_id=1, color="#cc0000"),
                    TextRun(text="国", role_id=0, color="#0044cc"),
                ],
            )
        ],
    )
    page = _render(params, seed=4)[0]
    arr = np.asarray(page.convert("RGB"))
    # 两个 Run 的字形/颜色都保留；格子对齐与首行缩进不参与，首字仍在第 1 格。
    cell0 = arr[0:50, 0:50]
    cell1 = arr[0:50, 50:100]
    red = (cell0[:, :, 0] > 100) & (cell0[:, :, 1] < 100) & (cell0[:, :, 2] < 100)
    blue = (cell1[:, :, 2] > 100) & (cell1[:, :, 0] < 100)
    assert int(red.sum()) > 20
    assert int(blue.sum()) > 20
    assert _cell_ink(page, grid, 0, 2) == 0


def test_grid_printed_run_stays_zero_perturbation(tmp_path: Path) -> None:
    grid = GridLayout(x0=0, y0=0, cell_w=80, row_step=80, cell_h=80, cols=2, rows=1)
    params = _grid_params(
        tmp_path, "", grid, size=(180, 100), font_size=40,
        perturb_x_sigma=3, perturb_y_sigma=3, perturb_theta_sigma=0.1,
        paragraphs=[
            Paragraph(runs=[TextRun(text="永", role_id=1, color="#333333")]),
            Paragraph(text="国"),
        ],
    )
    # 第二段被分到下一页（第一段在 row0），改成一个段落两个 Run 才能同页比较。
    params.paragraphs = [
        Paragraph(runs=[TextRun(text="永", role_id=1, color="#333333"), TextRun(text="国", role_id=0)])
    ]
    pages = _render(params, seed=8)
    assert len(pages) == 1
    page = pages[0]
    assert _cell_ink(page, grid, 0, 0) > 0
    assert _cell_ink(page, grid, 0, 1) > 0
    # 打印体层零扰动：重复同参数同 seed，打印格像素完全不变；手写格允许随 seed 变化。
    page2 = _render(params, seed=9)[0]
    a0 = np.asarray(page.convert("RGB"))[0:80, 0:80]
    b0 = np.asarray(page2.convert("RGB"))[0:80, 0:80]
    assert np.array_equal(a0, b0)
    a1 = np.asarray(page.convert("RGB"))[0:80, 80:160]
    b1 = np.asarray(page2.convert("RGB"))[0:80, 80:160]
    assert not np.array_equal(a1, b1)


def test_region_layout_does_not_inherit_main_grid(tmp_path: Path) -> None:
    grid = GridLayout(x0=300, y0=300, cell_w=60, row_step=80, cell_h=60, cols=2, rows=2)
    params = _grid_params(
        tmp_path, "", grid, size=(400, 300), font_size=30,
        regions=[TextRegion(x=0, y=0, w=160, h=70, text="永国")],
    )
    pages = _render(params)
    assert len(pages) == 1
    ink = _ink(pages[0])
    # 区域文字应留在左上角的框内，而不是飞到主文档 grid 的 (300,300)。
    assert int(ink[0:70, 0:160].sum()) > 50
    assert int(ink[250:300, 250:400].sum()) == 0


def test_grid_plain_text_and_default_no_grid_differ(tmp_path: Path) -> None:
    text = "永国中一"
    grid = GridLayout(x0=10, y0=10, cell_w=60, row_step=80, cell_h=60, cols=2, rows=2)
    with_grid = _render(_grid_params(tmp_path, text, grid, size=(200, 220)))[0]
    no_grid = _render(_grid_params(tmp_path, text, None, size=(200, 220)))[0]
    no_grid.grid = None
    assert not np.array_equal(np.asarray(with_grid), np.asarray(no_grid))
    # 默认 grid=None 时旧渲染结果可重复。
    again = _render(_grid_params(tmp_path, text, None, size=(200, 220)))[0]
    again.grid = None
    assert np.array_equal(np.asarray(no_grid), np.asarray(again))


def test_grid_preview_is_lazy_and_matches_full_render_first_page(tmp_path: Path, monkeypatch) -> None:
    """多页格子预览只栅格化第一张掩码，不先为全文分配所有整页画布。"""
    import handwritesim.core.engine_fast as engine_fast

    original = engine_fast._grid_rasterize_pages
    rasterized: list[object] = []

    def counting_rasterize(*args, **kwargs):
        for mask in original(*args, **kwargs):
            rasterized.append(mask)
            yield mask

    monkeypatch.setattr(engine_fast, "_grid_rasterize_pages", counting_rasterize)
    params = _grid_params(tmp_path, "永" * 24)  # 3 列 × 2 行，共 4 页
    preview = HandwritingEngine(backend="fast", seed=7).render_preview(params)
    assert len(rasterized) == 1
    pages = list(HandwritingEngine(backend="fast", seed=7).generate(params))
    assert len(pages) == 4
    assert len(rasterized) == 5
    assert np.array_equal(np.asarray(preview), np.asarray(pages[0]))


def test_handright_backend_rejects_grid_explicitly(tmp_path: Path) -> None:
    from handwritesim.core.engine_handright import HandrightEngine

    grid = GridLayout(x0=0, y0=0, cell_w=40, row_step=40, cell_h=40, cols=2, rows=2)
    params = _grid_params(tmp_path, "永", grid, size=(100, 100))
    with pytest.raises(HandwritingParams.ValidationError, match="handright"):
        HandrightEngine(seed=1).render_preview(params)
