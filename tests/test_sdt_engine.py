"""SDT 轨迹渲染引擎接入：只替换手写汉字、回退/打印体/区域/分页与确定性。"""

from __future__ import annotations

import io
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
from handwritesim.core.sdt import SdtError


def _npy(rows) -> bytes:
    buf = io.BytesIO()
    np.save(buf, np.asarray(rows, dtype=np.float32), allow_pickle=False)
    return buf.getvalue()


def _make_pack(tmp_path: Path) -> Path:
    """只含「一」的横线轨迹，以及一个故意给拉丁 A 的轨迹（应被引擎忽略）。"""
    pack = tmp_path / "sdt_pack"
    pack.mkdir(exist_ok=True)
    hi = [
        [0.0, 0.0, 0.0, 0.0, 0.0],
        [40.0, 0.0, 0.0, 0.0, 0.0],
        [40.0, 0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 0.0, 1.0],
    ]
    (pack / "4e00.npy").write_bytes(_npy(hi))
    latin = [
        [0.0, 0.0, 0.0, 0.0, 0.0],
        [30.0, 0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 0.0, 1.0],
    ]
    (pack / "0041.npy").write_bytes(_npy(latin))
    return pack


def _font() -> str:
    for p in (r"C:\Windows\Fonts\simkai.ttf", r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        if os.path.exists(p):
            return p
    pytest.skip("未找到系统 CJK 字体")


def _base(tmp_path: Path, text: str, *, size=(500, 400)) -> HandwritingParams:
    bg = tmp_path / "paper.png"
    Image.new("RGB", size, "white").save(bg)
    return HandwritingParams(
        font_path=_font(),
        background_path=str(bg),
        text=text,
        font_size=40,
        font_size_sigma=0,
        word_spacing=4,
        word_spacing_sigma=0,
        line_spacing=44,
        line_spacing_sigma=0,
        perturb_x_sigma=0,
        perturb_y_sigma=0,
        perturb_theta_sigma=0.0,
        red=10, green=10, blue=10,
        left_margin=20, right_margin=20, top_margin=20, bottom_margin=20,
    )


def _img(params: HandwritingParams, seed: int = 21) -> Image.Image:
    return HandwritingEngine(seed=seed).render_preview(params)


def _arr(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB"))


def test_sdt_disabled_or_uncovered_is_pixel_identical(tmp_path: Path) -> None:
    pack = _make_pack(tmp_path)
    base = _base(tmp_path, "A永")
    old = _arr(_img(base))
    # 关闭但填了轨迹包：输出与未启用逐像素一致
    p = _base(tmp_path, "A永")
    p.sdt_enabled = False
    p.sdt_pack_path = str(pack)
    assert np.array_equal(_arr(_img(p)), old)
    # 启用后没有覆盖字符（永不在包里、A 的轨迹因非汉字被忽略）→ 完全回退字体
    p2 = _base(tmp_path, "A永")
    p2.sdt_enabled = True
    p2.sdt_pack_path = str(pack)
    assert np.array_equal(_arr(_img(p2)), old)


def test_sdt_replaces_covered_hanzi_and_ascii_fallback_stays(tmp_path: Path) -> None:
    pack = _make_pack(tmp_path)
    base = _base(tmp_path, "A永")
    old = _arr(_img(base))
    p = _base(tmp_path, "一A永")
    p.sdt_enabled = True
    p.sdt_pack_path = str(pack)
    got = _arr(_img(p))
    # 新增的「一」有墨迹，且由轨迹（横线）替代字体轮廓；A/永 字样保持原样。
    assert got.shape == (400, 500, 3)
    assert (got < 128).any()
    # 为验证回退字符逐像素不变，用相同文本但关闭 SDT 对比（完整布局一致）。
    p_off = _base(tmp_path, "一A永")
    p_off.sdt_enabled = False
    off = _arr(_img(p_off))
    assert not np.array_equal(got, off), "覆盖的汉字应由轨迹绘制"
    # 渲染「一」后的 ASCII/未覆盖部分所在区域应从 x≈80 开始与关闭 SDT 一致
    # （用 mask 找出差异包围盒，限定在首个字符所在范围之外）
    diff = np.any(got != off, axis=2)
    ys, xs = np.nonzero(diff)
    assert xs.size and xs.max() < 120, "SDT 只应改变首个汉字区域，不应移动后续文字"
    # A（有被提供的轨迹但非汉字）必须仍由字体绘制（不在 SDT 改变范围内）
    latin_only = _arr(_img(_set_sdt(_base(tmp_path, "A"), pack)))
    latin_off = _arr(_img(_base(tmp_path, "A")))
    assert np.array_equal(latin_only, latin_off)


def _set_sdt(params: HandwritingParams, pack: Path) -> HandwritingParams:
    params.sdt_enabled = True
    params.sdt_pack_path = str(pack)
    return params


def test_sdt_grid_keeps_uncovered_and_ascii_cells_identical(tmp_path: Path) -> None:
    pack = _make_pack(tmp_path)
    grid = GridLayout(x0=10, y0=10, cell_w=90, row_step=100, cell_h=90, cols=3, rows=1, center=True)
    base = _base(tmp_path, "一A永", size=(300, 130))
    base.grid = grid
    old = _arr(_img(base))
    p = _base(tmp_path, "一A永", size=(300, 130))
    p.grid = grid
    p.sdt_enabled = True
    p.sdt_pack_path = str(pack)
    new = _arr(_img(p))
    assert not np.array_equal(new[0:110, 0:100], old[0:110, 0:100]), "覆盖字格格内应变为轨迹"
    assert np.array_equal(new[0:110, 100:200], old[0:110, 100:200]), "ASCII 格应回退字体且像素不变"
    assert np.array_equal(new[0:110, 200:300], old[0:110, 200:300]), "未覆盖汉字应回退字体"


def test_sdt_printed_role_and_region_are_excluded(tmp_path: Path) -> None:
    pack = _make_pack(tmp_path)
    grid = GridLayout(x0=10, y0=10, cell_w=90, row_step=100, cell_h=90, cols=2, rows=1, center=True)
    base = _base(tmp_path, "", size=(220, 130))
    base.grid = grid
    base.paragraphs = [
        Paragraph(runs=[TextRun(text="一", role_id=1, color="#cc0000"), TextRun(text="一", role_id=0, color="#0033cc")])
    ]
    old = _arr(_img(base))
    p = _base(tmp_path, "", size=(220, 130))
    p.grid = grid
    p.paragraphs = base.paragraphs
    p.sdt_enabled = True
    p.sdt_pack_path = str(pack)
    new = _arr(_img(p))
    assert np.array_equal(new[0:110, 0:100], old[0:110, 0:100]), "打印体角色不得走 SDT 轨迹"
    assert not np.array_equal(new[0:110, 100:200], old[0:110, 100:200]), "手写角色应走轨迹"

    # 区域：打印体区域不变，手写区域变化
    reg_printed = TextRegion(x=10, y=10, w=100, h=70, text="一", printed=True, font_size=40)
    reg_hand = TextRegion(x=130, y=10, w=100, h=70, text="一", printed=False, font_size=40)
    rb = _base(tmp_path, "", size=(260, 100))
    rb.regions = [reg_printed, reg_hand]
    rold = _arr(_img(rb))
    rp = _base(tmp_path, "", size=(260, 100))
    rp.regions = [reg_printed, reg_hand]
    rp.sdt_enabled = True
    rp.sdt_pack_path = str(pack)
    rnew = _arr(_img(rp))
    assert np.array_equal(rnew[:, 0:120], rold[:, 0:120]), "打印体区域不得走 SDT"
    assert not np.array_equal(rnew[:, 120:], rold[:, 120:]), "手写区域应走 SDT"


def test_sdt_and_ink_skip_printed_single_run_inside_region_paragraphs(tmp_path: Path) -> None:
    pack = _make_pack(tmp_path)
    reg = TextRegion(
        x=10,
        y=10,
        w=180,
        h=70,
        text="",
        printed=False,
        font_size=36,
        perturb_x_sigma=0,
        perturb_y_sigma=0,
        perturb_theta_sigma=0.0,
        font_size_sigma=0,
        paragraphs=[
            Paragraph(text="", runs=[TextRun(text="一", role_id=1, color="#cc0000")])
        ],
    )
    base = _base(tmp_path, "", size=(260, 100))
    base.left_margin = base.right_margin = 0
    base.top_margin = base.bottom_margin = 0
    base.word_spacing = 0
    base.line_spacing = 0
    base.regions = [reg]
    old = _arr(_img(base))
    p = _base(tmp_path, "", size=(260, 100))
    p.left_margin = p.right_margin = 0
    p.top_margin = p.bottom_margin = 0
    p.word_spacing = 0
    p.line_spacing = 0
    p.regions = [reg]
    p.sdt_enabled = True
    p.sdt_pack_path = str(pack)
    p.ink = InkParams(
        enabled=True,
        elasticity=0.0,
        density_jitter=0.5,
        dry_brush_probability=1.0,
        dry_brush_min_opacity=0.3,
    )
    new = _arr(_img(p))
    assert np.array_equal(new, old), "区域段落里的打印体 Run 不得进入 SDT/ink"


def test_sdt_does_not_change_page_count_layout_or_determinism(tmp_path: Path) -> None:
    pack = _make_pack(tmp_path)
    text = "一A永" * 120
    base = _base(tmp_path, text, size=(320, 240))
    base_pages = list(HandwritingEngine(seed=5).generate(base))
    p = _set_sdt(_base(tmp_path, text, size=(320, 240)), pack)
    pages1 = list(HandwritingEngine(seed=5).generate(p))
    pages2 = list(HandwritingEngine(seed=5).generate(p))
    assert len(pages1) == len(base_pages) >= 2
    assert all(a.size == b.size for a, b in zip(pages1, base_pages))
    assert all(np.array_equal(_arr(a), _arr(b)) for a, b in zip(pages1, pages2)), "同 seed 应确定"
    # 至少有一页因「一」走轨迹而与旧字体像素不同
    assert any(not np.array_equal(_arr(a), _arr(b)) for a, b in zip(pages1, base_pages))


def test_sdt_paragraph_flow_and_ink_combined(tmp_path: Path) -> None:
    pack = _make_pack(tmp_path)
    p = _base(tmp_path, "", size=(320, 200))
    p.paragraphs = [Paragraph(text="一A永"), Paragraph(text="国一")]
    p.sdt_enabled = True
    p.sdt_pack_path = str(pack)
    p.ink = InkParams(enabled=True, elasticity=0.5, density_jitter=0.3, dry_brush_probability=0.6, dry_brush_min_opacity=0.55)
    pages1 = list(HandwritingEngine(seed=9).generate(p))
    pages2 = list(HandwritingEngine(seed=9).generate(p))
    assert len(pages1) >= 1
    assert all(np.array_equal(_arr(a), _arr(b)) for a, b in zip(pages1, pages2))
    assert (np.asarray(pages1[0].convert("L")) < 250).any()


def test_sdt_corrupt_pack_raises_instead_of_silent_font_fallback(tmp_path: Path) -> None:
    bad = tmp_path / "broken.zip"
    bad.write_bytes(b"this is not a zip")
    p = _base(tmp_path, "一")
    p.sdt_enabled = True
    p.sdt_pack_path = str(bad)
    with pytest.raises(SdtError):
        _img(p)


def test_bundled_sdt_pack_is_used_when_path_empty(tmp_path: Path) -> None:
    """便携包/开发目录的内置轨迹包应可直接启用，无需手动填写路径。"""
    old = _arr(_img(_base(tmp_path, "永")))
    p = _base(tmp_path, "永")
    assert p.sdt_pack_path == ""
    p.sdt_enabled = True
    new = _arr(_img(p))
    assert not np.array_equal(new, old), "启用 SDT 后覆盖字应由内置轨迹包绘制"
