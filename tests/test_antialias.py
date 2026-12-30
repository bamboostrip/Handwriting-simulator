"""笔画抗锯齿：8 位覆盖率掩码、ink.blend_alpha_at 混合、RGBA 墨迹层与 PDF 叠加的半透明边缘。

约定：
- ``HandwritingParams.antialias``（默认 True）开启时字形按 "L" 模式栅格化为 0..255 覆盖率，
  经 ``ink.blend_alpha_at`` 与底色按整数公式混合；关闭时回到 1-bit 二值掩码，输出逐像素等于旧引擎。
- 墨迹层由合成过程直接累积（覆盖率 × 真实墨色），``页面 == over(墨迹层, 底图)``（整数取整 ±1）。
"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.engine_fast import _layout_text, _paste_thickened_char
from handwritesim.core.grid import GridLayout
from handwritesim.core.models import HandwritingParams, InkParams, Paragraph, TextRegion, TextRun

_FONT = Path(__file__).resolve().parents[1] / "fonts" / "云江体.ttf"


def _font() -> str:
    if not _FONT.is_file():
        pytest.skip("缺少仓库自带字体")
    return str(_FONT)


def _params(tmp_path: Path, text: str = "永国中一", *, bg=(255, 255, 255), size=(240, 140), **overrides) -> tuple[HandwritingParams, np.ndarray]:
    bg_path = tmp_path / "paper.png"
    Image.new("RGB", size, bg).save(bg_path)
    fields = dict(
        text=text,
        font_path=_font(),
        background_path=str(bg_path),
        background_dpi=72.0,
        font_size=40,
        line_spacing=50,
        word_spacing=4,
        word_spacing_sigma=0,
        line_spacing_sigma=0,
        font_size_sigma=0,
        perturb_x_sigma=0,
        perturb_y_sigma=0,
        perturb_theta_sigma=0.0,
        left_margin=10,
        right_margin=10,
        top_margin=10,
        bottom_margin=10,
    )
    fields.update(overrides)
    return HandwritingParams(**fields), np.asarray(Image.open(bg_path).convert("RGB"))


def _is_binary_page(page: Image.Image, bg: np.ndarray, fill: tuple[int, int, int]) -> bool:
    arr = np.asarray(page.convert("RGB"))
    is_bg = np.all(arr == bg, axis=2)
    is_fill = np.all(arr == np.array(fill, dtype=np.uint8), axis=2)
    return bool(np.all(is_bg | is_fill)) and bool(is_fill.any())


def _has_partial(page: Image.Image, bg: np.ndarray, fill: tuple[int, int, int]) -> bool:
    arr = np.asarray(page.convert("RGB"))
    is_bg = np.all(arr == bg, axis=2)
    is_fill = np.all(arr == np.array(fill, dtype=np.uint8), axis=2)
    return bool((~is_bg & ~is_fill).any())


# ---------------------------------------------------------------------------
# 参数：默认开启、类型校验、不进预设、CLI 开关
# ---------------------------------------------------------------------------
def test_antialias_default_on_validated_and_excluded_from_preset(tmp_path: Path) -> None:
    assert HandwritingParams().antialias is True
    bg = tmp_path / "bg.png"
    Image.new("RGB", (20, 20), "white").save(bg)
    with pytest.raises(HandwritingParams.ValidationError, match="antialias"):
        HandwritingParams(background_path=str(bg), antialias="yes").validate(require_text=False)
    params = HandwritingParams(antialias=False)
    assert "antialias" not in params.to_preset_dict()
    # 完整序列化（内存往返 / 测试用）仍保留该字段
    assert HandwritingParams.from_dict(params.to_dict()).antialias is False
    # 旧 18 行文本预设不受新增字段影响
    assert len(HandwritingParams().to_lines()) == 18


def test_cli_no_antialias_flag(monkeypatch, tmp_path: Path) -> None:
    from handwritesim import cli

    args = cli._build_parser().parse_args(["--no-antialias"])
    assert args.no_antialias is True
    assert cli._build_parser().parse_args([]).no_antialias is False

    seen: dict[str, object] = {}

    def fake_save_all(self, params, out_dir, cancel_check=None):  # noqa: ANN001
        seen["antialias"] = params.antialias
        return []

    monkeypatch.setattr(cli.HandwritingEngine, "save_all", fake_save_all)
    bg = tmp_path / "bg.png"
    Image.new("RGB", (80, 60), "white").save(bg)
    out = tmp_path / "out"
    code = cli.main([
        "字", "--font", _font(), "--background", str(bg), "--out", str(out), "--no-antialias",
    ])
    assert code == 0 and seen["antialias"] is False
    code = cli.main(["字", "--font", _font(), "--background", str(bg), "--out", str(out)])
    assert code == 0 and seen["antialias"] is True


# ---------------------------------------------------------------------------
# 掩码：uint8 覆盖率
# ---------------------------------------------------------------------------
def test_layout_text_returns_uint8_coverage_with_partial_edges() -> None:
    params = HandwritingParams(font_path=_font(), font_size=40, word_spacing_sigma=0, line_spacing_sigma=0,
                               font_size_sigma=0, top_margin=10, bottom_margin=10, left_margin=10, right_margin=10)
    import random

    mask, consumed = _layout_text(params, random.Random(1), "永国", 0, 200, 120)
    assert consumed == 2
    assert mask.dtype == np.uint8 and mask.shape == (120, 200)
    partial = (mask > 0) & (mask < 255)
    assert partial.any(), "抗锯齿掩码应有 1..254 的边缘覆盖率"
    assert (mask == 255).any() and (mask == 0).any()
    assert mask.max() == 255

    params.antialias = False
    mask_bin, _ = _layout_text(params, random.Random(1), "永国", 0, 200, 120)
    assert mask_bin.dtype == np.uint8
    assert set(np.unique(mask_bin).tolist()) <= {0, 255}


def test_paste_thickened_char_keeps_partial_coverage_on_l_canvas() -> None:
    font = ImageFont.truetype(_font(), size=40)
    small = font.font_variant(size=24)
    canvas = Image.new("L", (200, 120), 0)
    draw = ImageDraw.Draw(canvas)
    _paste_thickened_char(draw, 40, 40, "工", small, font)
    arr = np.asarray(canvas)
    assert ((arr > 0) & (arr < 255)).any(), "灰度膨胀 + draw.bitmap 混合应保留边缘覆盖率"
    assert arr.max() == 255
    # "1" 模式目标仍走旧二值路径
    canvas1 = Image.new("1", (200, 120), 0)
    _paste_thickened_char(ImageDraw.Draw(canvas1), 40, 40, "工", small, font)
    assert set(np.unique(np.asarray(canvas1, dtype=np.uint8)).tolist()) <= {0, 1}


def test_antialias_mask_keeps_per_stroke_labels() -> None:
    """抗锯齿淡边不能把相邻笔画粘成一个连通域：笔画扰动必须仍按笔画独立。"""
    import random

    from scipy import ndimage

    from handwritesim.core.engine_fast import _CONNECTIVITY, _stroke_labels

    params = HandwritingParams(font_path=_font(), font_size=40, word_spacing_sigma=0,
                               line_spacing_sigma=0, font_size_sigma=0,
                               top_margin=10, bottom_margin=10, left_margin=10, right_margin=10)
    mask, _ = _layout_text(params, random.Random(1), "永国中一", 0, 400, 200)
    assert ((mask > 0) & (mask < 128)).any(), "前提：AA 掩码存在淡边像素"
    labels, n = _stroke_labels(mask)
    solid_n = ndimage.label(mask >= 128, structure=_CONNECTIVITY)[1]
    raw_n = ndimage.label(mask > 0, structure=_CONNECTIVITY)[1]
    assert n == solid_n > raw_n, "淡边不应合并笔画连通域"
    assert n > 4, "4 个字应保持多个笔画（而非整字一个标签）"
    # 所有前景像素（含淡边）都归属到某个笔画标签，覆盖率不会丢失
    assert np.array_equal(labels > 0, mask > 0)
    # 二值掩码走同一入口时与旧版 label 完全一致
    bin_params = HandwritingParams.from_dict({**params.to_dict(), "antialias": False})
    bin_mask, _ = _layout_text(bin_params, random.Random(1), "永国中一", 0, 400, 200)
    blabels, bn = _stroke_labels(bin_mask)
    assert np.array_equal(blabels, ndimage.label(bin_mask > 0, structure=_CONNECTIVITY)[0])


# ---------------------------------------------------------------------------
# 引擎：开关两种形态
# ---------------------------------------------------------------------------
def test_antialias_off_is_purely_binary_and_on_has_partial_edges(tmp_path: Path) -> None:
    for antialias, check in ((False, _is_binary_page), (True, _has_partial)):
        params, bg = _params(tmp_path, "永国中一", antialias=antialias)
        page = HandwritingEngine(seed=5).render_preview(params)
        assert check(page, bg, (0, 0, 0)), f"antialias={antialias}"
        # 段落 / 混排 / 格子 / 区域路径同样遵循开关
        para, _ = _params(tmp_path, "永国\n中一", antialias=antialias,
                          paragraphs=[Paragraph(text="永国\n中一")])
        assert check(HandwritingEngine(seed=5).render_preview(para), bg, (0, 0, 0))
        grid, _ = _params(tmp_path, "永国中一", antialias=antialias,
                          grid=GridLayout(x0=10, y0=10, cell_w=55, cell_h=55, row_step=55, cols=4, rows=2))
        assert check(HandwritingEngine(seed=5).render_preview(grid), bg, (0, 0, 0))
        region, _ = _params(tmp_path, "永国中一", antialias=antialias, regions=[
            TextRegion(x=10, y=10, w=200, h=110, text="永国中一", page=1),
        ])
        assert check(HandwritingEngine(seed=5).render_preview(region), bg, (0, 0, 0))
        mixed, _ = _params(tmp_path, "永国中一", antialias=antialias, paragraphs=[
            Paragraph(runs=[TextRun(text="永国", role_id=0, color="#cc0000"), TextRun(text="中一", role_id=0, color="#0044cc")]),
        ])
        page = HandwritingEngine(seed=5).render_preview(mixed)
        arr = np.asarray(page.convert("RGB"))
        red = np.all(arr == (204, 0, 0), axis=2)
        blue = np.all(arr == (0, 68, 204), axis=2)
        assert red.any() and blue.any()
        if antialias:
            # 半透明边缘是"墨色 × 覆盖率 + 底色"的混合，不会是纯墨色
            assert ((~np.all(arr == bg, axis=2)) & ~red & ~blue).any()
        else:
            assert np.all(np.all(arr == bg, axis=2) | red | blue)


def test_antialias_off_output_independent_of_toggle_wiring(tmp_path: Path) -> None:
    """关闭时页面与"显式二值掩码"语义一致：同一 seed 两次渲染逐像素相同，且不存在中间色。"""
    params, bg = _params(tmp_path, "永国中一永国", antialias=False)
    a = np.asarray(HandwritingEngine(seed=9).render_preview(params))
    b = np.asarray(HandwritingEngine(seed=9).render_preview(params))
    assert np.array_equal(a, b)
    assert _is_binary_page(Image.fromarray(a), bg, (0, 0, 0))


def test_printed_role_keeps_partial_edges_and_is_seed_independent(tmp_path: Path) -> None:
    from handwritesim.core.models import HandwritingRole

    params, bg = _params(tmp_path, "永国中一", roles=[HandwritingRole(id=1, color="#333333", printed=True)],
                         paragraphs=[Paragraph(text="", runs=[TextRun(text="永国中一", role_id=1)])],
                         perturb_x_sigma=5, perturb_y_sigma=5, perturb_theta_sigma=0.3)
    a = np.asarray(HandwritingEngine(seed=1).render_preview(params))
    b = np.asarray(HandwritingEngine(seed=2).render_preview(params))
    assert np.array_equal(a, b), "打印体零扰动：不同 seed 逐像素一致"
    arr = a
    solid = np.all(arr == (51, 51, 51), axis=2)
    partial = (~np.all(arr == bg, axis=2)) & ~solid
    assert solid.any() and partial.any(), "打印体也应保留抗锯齿边缘"
    # 边缘像素必须是 墨色 与 底色 的线性混合：对每个部分覆盖像素验证整数公式
    ys, xs = np.nonzero(partial)
    for y, x in zip(ys[:200], xs[:200]):
        px = arr[y, x]
        # 找出满足公式的覆盖率 a（0..254）
        ok = any(
            all((int(c) * a_ + int(bg[y, x, k]) * (255 - a_) + 127) // 255 == int(px[k]) for k, c in enumerate((51, 51, 51)))
            for a_ in range(1, 255)
        )
        assert ok, f"像素 ({y},{x})={px.tolist()} 不是墨色与底色的整数混合"


# ---------------------------------------------------------------------------
# 预览 / 导出一致性
# ---------------------------------------------------------------------------
def test_preview_equals_first_export_page_for_both_modes(tmp_path: Path) -> None:
    text = "永国中一永国中一永国中一永国中一"
    for antialias in (True, False):
        params, _ = _params(tmp_path, text, antialias=antialias, size=(200, 120))
        engine = HandwritingEngine(seed=21)
        preview = np.asarray(engine.render_preview(params))
        pages = [np.asarray(p) for p in HandwritingEngine(seed=21).generate(params)]
        assert len(pages) >= 2
        assert np.array_equal(preview, pages[0]), f"antialias={antialias} 预览应与导出首页逐像素一致"


def test_generate_with_ink_layers_pages_equal_generate_and_blank_pages_transparent(tmp_path: Path) -> None:
    # 多页底图：第 2 页无文字，墨迹层应全透明
    pages_bg = []
    for i in range(2):
        p = tmp_path / f"page{i}.png"
        Image.new("RGB", (160, 100), (250, 250, 250) if i else (255, 255, 255)).save(p)
        pages_bg.append(str(p))
    params, _ = _params(tmp_path, "永国", background_pages=pages_bg, background_path=pages_bg[0], size=(160, 100))
    engine = HandwritingEngine(seed=4)
    plain_pages = [np.asarray(p) for p in HandwritingEngine(seed=4).generate(params)]
    pairs = list(HandwritingEngine(seed=4).generate_with_ink_layers(params))
    assert len(pairs) == len(plain_pages) == 2
    for (page, layer), plain in zip(pairs, plain_pages):
        assert layer.mode == "RGBA" and layer.size == page.size
        assert np.array_equal(np.asarray(page), plain), "带墨迹层的渲染页应与普通生成逐像素一致"
    first = np.asarray(pairs[0][1])
    assert (first[..., 3] > 0).any()
    assert np.all(np.asarray(pairs[1][1])[..., 3] == 0), "无文字页的墨迹层应全透明"


def test_ink_effects_compose_with_antialias_deterministically(tmp_path: Path) -> None:
    params, bg = _params(tmp_path, "永国中一", ink=InkParams(
        enabled=True, elasticity=0.6, density_jitter=0.3, dry_brush_probability=0.5, dry_brush_min_opacity=0.5,
    ))
    a = np.asarray(HandwritingEngine(seed=3).render_preview(params))
    b = np.asarray(HandwritingEngine(seed=3).render_preview(params))
    c = np.asarray(HandwritingEngine(seed=8).render_preview(params))
    assert np.array_equal(a, b)
    assert not np.array_equal(a, c)
    assert _has_partial(Image.fromarray(a), bg, (0, 0, 0))
    page, layer = next(HandwritingEngine(seed=3).generate_with_ink_layers(params))
    arr = np.asarray(layer).astype(np.int32)
    al = arr[..., 3:4]
    over = (arr[..., :3] * al + bg.astype(np.int32) * (255 - al) + 127) // 255
    assert int(np.abs(over - np.asarray(page).astype(np.int32)).max()) <= 1


def test_gui_preview_downsample_preserves_antialias(tmp_path: Path, monkeypatch) -> None:
    """GUI 预览降采样用 copy.copy 重建参数，渲染选项不应丢失。"""
    from PySide6.QtWidgets import QApplication

    import handwritesim.gui.theme as theme_module
    from handwritesim.gui.main_window import MainWindow

    qapp = QApplication.instance() or QApplication([])
    ini = tmp_path / "panel-settings.ini"
    from PySide6.QtCore import QSettings

    monkeypatch.setattr(theme_module, "_panel_settings", lambda: QSettings(str(ini), QSettings.Format.IniFormat))
    win = MainWindow(out_dir=tmp_path / "out")
    try:
        params, _ = _params(tmp_path, "永国", size=(2000, 600), antialias=False)
        win._preview_max_width = 1000
        preview = win._downsample_preview(params)
        assert preview.antialias is False
        assert preview.font_size < params.font_size
        params.antialias = True
        assert win._downsample_preview(params).antialias is True
    finally:
        win.close()
        qapp.processEvents()


# ---------------------------------------------------------------------------
# PDF 模板叠加：SMask 含半透明边缘，RGB 为真实墨色
# ---------------------------------------------------------------------------
def _overlay_xobject_bytes(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """读出首页叠加层的 (RGB, alpha) 数组；必须在 Pdf 打开期间读出字节。"""
    import pikepdf

    with pikepdf.Pdf.open(path) as pdf:
        xobjects = pdf.pages[0].resources.get("/XObject")
        assert xobjects is not None
        name = next(k for k in xobjects.keys() if str(k).startswith("/HwOverlay"))
        xobj = xobjects[name]
        smask = xobj.SMask
        alpha = np.frombuffer(smask.read_bytes(), dtype=np.uint8).reshape(smask.Height, smask.Width)
        rgb = np.frombuffer(xobj.read_bytes(), dtype=np.uint8).reshape(xobj.Height, xobj.Width, 3)
    return rgb, alpha


def test_overlay_pdf_smask_has_semitransparent_edges_with_real_ink_color(tmp_path: Path) -> None:
    import pikepdf
    from pikepdf import Pdf, Stream

    from handwritesim.core.pdf_overlay import overlay_pdf

    src = tmp_path / "tpl.pdf"
    doc = Pdf.new()
    doc.add_blank_page(page_size=(240, 140))
    doc.save(src)
    params, bg = _params(tmp_path, "永国中一", red=20, green=40, blue=200)
    pages = list(HandwritingEngine(seed=2).generate_with_ink_layers(params))
    assert len(pages) == 1
    out = overlay_pdf(src, [0], [pages[0][1]], tmp_path / "out.pdf")
    rgb, alpha = _overlay_xobject_bytes(out)
    partial = (alpha > 0) & (alpha < 255)
    assert partial.any(), "叠加层 SMask 应含抗锯齿半透明边缘"
    assert np.all(rgb[partial] == np.array([20, 40, 200])), "半透明边缘的 RGB 应是真实墨色而非与底色混合后的颜色"
    solid = alpha == 255
    assert solid.any() and np.all(rgb[solid] == np.array([20, 40, 200]))
    assert np.all(rgb[alpha == 0] == 0)


# ---------------------------------------------------------------------------
# SDT 轨迹：胶囊按 1px 盒式滤波写覆盖率（uint8 覆盖层），antialias 关闭时仍为硬边 bool
# ---------------------------------------------------------------------------
_SDT_TEXT = "永国中一手写模拟"
_BUNDLED = Path(__file__).resolve().parents[1] / "assets" / "sdt_trajectories.zip"


def _sdt_params(tmp_path: Path, *, antialias: bool, **overrides) -> tuple[HandwritingParams, np.ndarray]:
    if not _BUNDLED.is_file():
        pytest.skip("缺少内置 SDT 轨迹包")
    from handwritesim.core.sdt import open_for_params

    params, bg = _params(tmp_path, _SDT_TEXT, antialias=antialias, sdt_enabled=True, sdt_pack_path="", **overrides)
    store = open_for_params(params)
    assert store is not None and all(store.contains(ch) for ch in _SDT_TEXT), "测试文字须全部被轨迹包覆盖"
    return params, bg


def test_sdt_strokes_get_partial_edges_only_with_antialias(tmp_path: Path) -> None:
    """SDT 笔画随 antialias 开关：关闭时整页只有底色与墨色，开启时有半透明边缘；同 seed 确定。"""
    for antialias, check in ((False, _is_binary_page), (True, _has_partial)):
        params, bg = _sdt_params(tmp_path, antialias=antialias)
        a = HandwritingEngine(seed=6).render_preview(params)
        b = HandwritingEngine(seed=6).render_preview(params)
        assert np.array_equal(np.asarray(a), np.asarray(b)), f"antialias={antialias} 同 seed 应确定"
        assert check(a, bg, (0, 0, 0)), f"antialias={antialias}"
        # 确实走了 SDT：关闭 SDT（字体回退）的渲染必须不同
        font_only, _ = _params(tmp_path, _SDT_TEXT, antialias=antialias, sdt_enabled=False)
        assert not np.array_equal(np.asarray(a), np.asarray(HandwritingEngine(seed=6).render_preview(font_only)))


def test_sdt_grid_and_mixed_paths_get_partial_edges(tmp_path: Path) -> None:
    """格子单层路径与混排分层路径的 SDT 覆盖层同样按 antialias 选 dtype（曾漏改格子路径）。"""
    from handwritesim.core.models import HandwritingRole

    for antialias, check in ((False, _is_binary_page), (True, _has_partial)):
        grid, bg = _sdt_params(tmp_path, antialias=antialias,
                               grid=GridLayout(x0=10, y0=10, cell_w=55, cell_h=55, row_step=55, cols=4, rows=2))
        page = HandwritingEngine(seed=6).render_preview(grid)
        assert check(page, bg, (0, 0, 0)), f"grid antialias={antialias}"
        mixed, _ = _sdt_params(tmp_path, antialias=antialias, paragraphs=[
            Paragraph(runs=[TextRun(text=_SDT_TEXT[:4], role_id=2)]),
        ], roles=[HandwritingRole(id=2, color="#cc0000")])
        arr = np.asarray(HandwritingEngine(seed=6).render_preview(mixed))
        solid = np.all(arr == (204, 0, 0), axis=2)
        other = ~np.all(arr == bg, axis=2) & ~solid
        assert solid.any()
        assert (other.any() if antialias else not other.any()), f"mixed antialias={antialias}"
