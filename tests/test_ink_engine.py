"""墨迹级后处理引擎接入：默认关闭回归、打印体隔离、确定性与分页不变。"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.grid import GridLayout
from handwritesim.core.models import (
    HandwritingParams,
    InkParams,
    Paragraph,
    TextRegion,
    TextRun,
)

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


def _params(tmp_path: Path, text: str = "永国中一永国中一", *, size=(420, 300)) -> HandwritingParams:
    bg = tmp_path / "paper.png"
    Image.new("RGB", size, "white").save(bg)
    return HandwritingParams(
        font_path=_font(),
        background_path=str(bg),
        text=text,
        font_size=40,
        font_size_sigma=0,
        word_spacing=5,
        word_spacing_sigma=0,
        line_spacing=40,
        line_spacing_sigma=0,
        perturb_x_sigma=1.0,
        perturb_y_sigma=1.0,
        perturb_theta_sigma=0.03,
        red=10,
        green=10,
        blue=10,
        left_margin=20,
        right_margin=20,
        top_margin=20,
        bottom_margin=20,
    )


def _img(params: HandwritingParams, seed: int = 11) -> Image.Image:
    return HandwritingEngine(seed=seed).render_preview(params)


def _arr(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("RGB"))


def test_ink_disabled_or_inactive_is_pixel_identical(tmp_path: Path) -> None:
    base = _params(tmp_path)
    a = _arr(_img(base))
    for ink in (
        InkParams(enabled=False),
        InkParams(enabled=False, elasticity=1.0, density_jitter=0.5, dry_brush_probability=1.0),
        InkParams(enabled=True, elasticity=0.0, density_jitter=0.0, dry_brush_probability=0.0, dry_brush_min_opacity=0.5),
    ):
        p = _params(tmp_path)
        p.ink = ink
        assert np.array_equal(_arr(_img(p)), a), "关闭/无效果时必须逐像素保持旧输出"


def test_ink_active_changes_output_deterministic_and_keeps_page_size(tmp_path: Path) -> None:
    base = _params(tmp_path)
    old = _arr(_img(base))
    p1 = _params(tmp_path)
    p1.ink = InkParams(enabled=True, elasticity=1.0, density_jitter=0.45, dry_brush_probability=1.0, dry_brush_min_opacity=0.45)
    out1 = _img(p1, seed=11)
    out2 = _img(p1, seed=11)
    assert out1.size == (420, 300)
    assert np.array_equal(_arr(out1), _arr(out2)), "同 seed 固定可复现"
    arr1 = _arr(out1)
    assert not np.array_equal(arr1, old)
    # 出现半透明墨色（非背景也非纯 fill 色）
    dark = arr1[..., 0] < 250
    assert dark.any()
    assert np.any((arr1[..., 0] > 10) & (arr1[..., 0] < 245)), "应产生 0<a<255 的覆盖率"


def test_ink_different_seed_can_vary_but_layout_unchanged(tmp_path: Path) -> None:
    p = _params(tmp_path)
    p.ink = InkParams(enabled=True, elasticity=1.0, density_jitter=0.3, dry_brush_probability=0.6, dry_brush_min_opacity=0.55)
    a = _arr(_img(p, seed=1))
    b = _arr(_img(p, seed=999))
    assert a.shape == b.shape
    assert not np.array_equal(a, b)
    # 墨色只出现在原旧墨迹的包围范围附近；页面四角空白保持纯白。
    assert a[0, 0].tolist() == [255, 255, 255] and a[-1, -1].tolist() == [255, 255, 255]


def test_ink_preserves_page_count_for_long_text_and_paragraphs(tmp_path: Path) -> None:
    for mode in ("text", "paragraphs"):
        base = _params(tmp_path, "永国中一" * 80, size=(300, 240))
        if mode == "paragraphs":
            base.paragraphs = [Paragraph(text="永国中一" * 40), Paragraph(text="永国中一" * 20)]
            base.text = ""
        plain_pages = list(HandwritingEngine(seed=5).generate(base))
        p = _params(tmp_path, "永国中一" * 80, size=(300, 240))
        if mode == "paragraphs":
            p.paragraphs = [Paragraph(text="永国中一" * 40), Paragraph(text="永国中一" * 20)]
            p.text = ""
        p.ink = InkParams(enabled=True, elasticity=0.5, density_jitter=0.3, dry_brush_probability=0.5, dry_brush_min_opacity=0.6)
        ink_pages = list(HandwritingEngine(seed=5).generate(p))
        assert len(ink_pages) == len(plain_pages) >= 2, mode
        assert all(a.size == b.size for a, b in zip(ink_pages, plain_pages))


def test_printed_role_excluded_from_ink_while_handwriting_changes(tmp_path: Path) -> None:
    grid = GridLayout(x0=10, y0=10, cell_w=90, row_step=100, cell_h=90, cols=2, rows=1, center=True)
    base = _params(tmp_path, "", size=(220, 130))
    base.grid = grid
    base.paragraphs = [
        Paragraph(
            runs=[
                TextRun(text="永", role_id=1, color="#cc0000"),
                TextRun(text="国", role_id=0, color="#0033cc"),
            ]
        )
    ]
    old = _arr(_img(base, seed=8))
    p = _params(tmp_path, "", size=(220, 130))
    p.grid = grid
    p.paragraphs = base.paragraphs
    p.ink = InkParams(enabled=True, elasticity=0.0, density_jitter=0.45, dry_brush_probability=1.0, dry_brush_min_opacity=0.45)
    new = _arr(_img(p, seed=8))
    # 打印体第 1 格像素完全不变
    assert np.array_equal(new[5:105, 5:105], old[5:105, 5:105])
    # 手写第 2 格发生墨迹级变化
    assert not np.array_equal(new[5:105, 100:200], old[5:105, 100:200])
    assert new.shape == old.shape


def test_printed_region_excluded_and_handwritten_region_changes(tmp_path: Path) -> None:
    reg_printed = TextRegion(x=10, y=10, w=120, h=60, text="永国", printed=True, font_size=30)
    reg_hand = TextRegion(x=150, y=10, w=120, h=60, text="永国", printed=False, font_size=30, perturb_x_sigma=0, perturb_y_sigma=0, perturb_theta_sigma=0.0, font_size_sigma=0)
    base = _params(tmp_path, "", size=(320, 100))
    base.regions = [reg_printed, reg_hand]
    old = _arr(_img(base, seed=3))
    p = _params(tmp_path, "", size=(320, 100))
    p.regions = [reg_printed, reg_hand]
    p.ink = InkParams(enabled=True, elasticity=0.0, density_jitter=0.5, dry_brush_probability=1.0, dry_brush_min_opacity=0.4)
    new = _arr(_img(p, seed=3))
    assert np.array_equal(new[0:90, 0:140], old[0:90, 0:140]), "打印体区域不得参与墨迹后处理"
    assert not np.array_equal(new[0:90, 140:280], old[0:90, 140:280]), "手写区域应进入 alpha 后处理"


def test_printed_run_inside_mixed_paragraph_region_stays_out_of_ink(tmp_path: Path) -> None:
    reg = TextRegion(
        x=10,
        y=10,
        w=250,
        h=80,
        text="",
        printed=False,
        font_size=40,
        perturb_x_sigma=0,
        perturb_y_sigma=0,
        perturb_theta_sigma=0.0,
        font_size_sigma=0,
        paragraphs=[
            Paragraph(
                runs=[
                    TextRun(text="永", role_id=1, color="#000000"),
                    TextRun(text="国", role_id=0, color="#000000"),
                ]
            )
        ],
    )
    base = _params(tmp_path, "", size=(300, 120))
    base.red = base.green = base.blue = 0
    base.left_margin = base.right_margin = 0
    base.top_margin = base.bottom_margin = 0
    base.perturb_x_sigma = base.perturb_y_sigma = 0
    base.perturb_theta_sigma = 0.0
    # 只保留区域参与：避免主文字段落干扰比较
    base.regions = [reg]
    old = _arr(_img(base, seed=4))
    p = _params(tmp_path, "", size=(300, 120))
    p.red = p.green = p.blue = 0
    p.left_margin = p.right_margin = 0
    p.top_margin = p.bottom_margin = 0
    p.perturb_x_sigma = p.perturb_y_sigma = 0
    p.perturb_theta_sigma = 0.0
    p.regions = [reg]
    p.ink = InkParams(
        enabled=True,
        elasticity=0.0,
        density_jitter=0.5,
        dry_brush_probability=1.0,
        dry_brush_min_opacity=0.4,
    )
    new = _arr(_img(p, seed=4))
    # 第 1 个打印体 run（左侧）完全不参与墨迹后处理
    assert np.array_equal(new[0:100, 0:58], old[0:100, 0:58])
    # 第 2 个手写 run（右侧）发生墨迹级变化
    assert not np.array_equal(new[0:100, 58:160], old[0:100, 58:160])


def test_multi_line_density_differs_per_line_with_ink(tmp_path: Path) -> None:
    grid = GridLayout(x0=10, y0=10, cell_w=100, row_step=100, cell_h=100, cols=1, rows=2, center=True)
    p = _params(tmp_path, "永永", size=(140, 230))
    p.grid = grid
    p.font_size = 50
    p.perturb_x_sigma = 0
    p.perturb_y_sigma = 0
    p.perturb_theta_sigma = 0
    p.ink = InkParams(enabled=True, elasticity=0.0, density_jitter=0.5, dry_brush_probability=0.0, dry_brush_min_opacity=0.5)
    image = _img(p, seed=4)
    arr = np.asarray(image.convert("L")).astype(np.int32)
    ink_amount = (255 - arr).sum()
    top = (255 - arr[0:110, :]).sum()
    bottom = (255 - arr[120:230, :]).sum()
    assert top > 0 and bottom > 0 and ink_amount > 0
    assert top != bottom, "不同行带应独立施加浓淡"


def test_ink_with_grid_and_paragraph_styles_does_not_change_cells(tmp_path: Path) -> None:
    # 带墨迹后处理的格子排版仍应保证每个字在各自格内（不因后处理丢格）。
    grid = GridLayout(x0=10, y0=10, cell_w=70, row_step=80, cell_h=70, cols=3, rows=2, center=True)
    p = _params(tmp_path, "永国中一永国", size=(240, 180))
    p.grid = grid
    p.font_size = 38
    p.ink = InkParams(enabled=True, elasticity=0.5, density_jitter=0.35, dry_brush_probability=0.8, dry_brush_min_opacity=0.55)
    image = _img(p, seed=12)
    arr = np.asarray(image.convert("RGB"))
    ink = np.any(arr < 240, axis=2)
    for r in range(2):
        for c in range(3):
            x0 = int(grid.x0 + c * grid.cell_w)
            y0 = int(grid.y0 + r * grid.row_step)
            assert ink[y0 : y0 + int(grid.cell_h), x0 : x0 + int(grid.cell_w)].sum() > 20, (r, c)
