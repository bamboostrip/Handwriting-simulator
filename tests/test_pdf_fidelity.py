"""PDF 导出保真测试：墨迹层、矢量叠加、页面盒/旋转、回退与主窗口模板参数。"""

from __future__ import annotations

import os
import zlib
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pikepdf
import pytest
from PIL import Image
from pikepdf import Dictionary, Name, Pdf, Stream

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.models import HandwritingParams, TextRegion
from handwritesim.core.pdf_overlay import overlay_pdf

_FONT = Path(__file__).resolve().parents[1] / "fonts" / "云江体.ttf"


def _font() -> str:
    if not _FONT.is_file():
        pytest.skip("缺少仓库自带字体")
    return str(_FONT)


def _render_pdf_page(path: Path, index: int = 0, scale: float = 1.0) -> Image.Image:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    try:
        return doc[index].render(scale=scale).to_pil().convert("RGB")
    finally:
        doc.close()


def _make_pdf(
    path: Path,
    pages: int = 1,
    *,
    size: tuple[int, int] = (300, 400),
    rotate: int = 0,
    crop: list[int] | None = None,
) -> Path:
    """构造带矢量矩形的测试 PDF（每页颜色不同，便于核对页序）。"""
    colors = ("1 0 0", "0 0.6 0", "0 0 1", "0.8 0.5 0")
    pdf = Pdf.new()
    for i in range(pages):
        page = pdf.add_blank_page(page_size=size)
        color = colors[i % len(colors)]
        page.contents_add(
            Stream(pdf, f"q {color} rg 20 20 60 60 re f Q".encode("ascii"))
        )
        if rotate:
            page.obj[Name.Rotate] = rotate
        if crop:
            page.obj[Name.CropBox] = pikepdf.Array(crop)
    pdf.save(path)
    return path


def _layer_from_render(rendered: Image.Image, background: Image.Image) -> Image.Image:
    arr = np.asarray(rendered.convert("RGB"), dtype=np.uint8)
    bg = np.asarray(background.convert("RGB"), dtype=np.uint8)
    changed = np.any(arr != bg, axis=2)
    alpha = np.where(changed, 255, 0).astype(np.uint8)
    return Image.fromarray(np.dstack([arr, alpha]), "RGBA")


def _pdf_xobject_names(path: Path, page_index: int = 0) -> set[str]:
    with pikepdf.Pdf.open(path) as pdf:
        resources = pdf.pages[page_index].resources
        xobjects = resources.get("/XObject")
        return {str(k) for k in xobjects.keys()} if xobjects is not None else set()


# ---------------------------------------------------------------------------
# 墨迹层（引擎合成时直接累积：覆盖率 × 真实墨色，不再由渲染页与底图差集反推）
# ---------------------------------------------------------------------------
def _plain_params(tmp_path: Path, text: str, *, bg_rgb=(255, 255, 255), ink_rgb=(0, 0, 0),
                  size=(240, 120)) -> tuple[HandwritingParams, np.ndarray]:
    bg = tmp_path / "bg.png"
    Image.new("RGB", size, bg_rgb).save(bg)
    params = HandwritingParams(
        text=text,
        font_path=_font(),
        background_path=str(bg),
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
        red=ink_rgb[0], green=ink_rgb[1], blue=ink_rgb[2],
        left_margin=10, right_margin=10, top_margin=10, bottom_margin=10,
    )
    return params, np.asarray(Image.open(bg).convert("RGB"))


def test_ink_layer_preserves_light_ink_on_dark_background(tmp_path: Path) -> None:
    """墨迹层直接来自字形覆盖率：深底浅墨仍是原色、实心处不透明。"""
    params, bg = _plain_params(tmp_path, "永国", bg_rgb=(30, 30, 30), ink_rgb=(240, 240, 240))
    engine = HandwritingEngine(seed=3)
    pages = list(engine.generate_with_ink_layers(params))  # type: ignore[attr-defined]
    assert len(pages) == 1
    page, layer = pages[0]
    arr = np.asarray(layer)
    assert layer.mode == "RGBA" and arr.shape == bg.shape[:2] + (4,)
    solid = arr[..., 3] == 255
    # 细笔画手写体 40px 下每字约 50~60 个完全覆盖像素
    assert solid.sum() > 50, "浅色墨实心像素不应消失"
    assert np.all(arr[solid, :3] == np.array([240, 240, 240])), "实心处 RGB 应为真实墨色"
    # 无墨迹处完全透明，且 RGB 为 0（反预乘后不残留底色）
    empty = arr[..., 3] == 0
    assert empty.any() and np.all(arr[empty, :3] == 0)
    # 页面本身：实心处就是墨色，无墨迹处就是底色
    page_arr = np.asarray(page.convert("RGB"))
    assert np.all(page_arr[solid] == np.array([240, 240, 240]))
    assert np.all(page_arr[empty] == np.array([30, 30, 30]))


def test_ink_layer_over_background_matches_rendered_page(tmp_path: Path) -> None:
    """恒有 页面 == over(墨迹层, 底图)：叠加导出与位图导出视觉一致（整数取整 ±1）。"""
    params, bg = _plain_params(tmp_path, "手写墨迹层一致性测试文字。", ink_rgb=(20, 40, 200))
    page, layer = next(HandwritingEngine(seed=7).generate_with_ink_layers(params))  # type: ignore[attr-defined]
    arr = np.asarray(layer).astype(np.int32)
    a = arr[..., 3:4]
    over = (arr[..., :3] * a + bg.astype(np.int32) * (255 - a) + 127) // 255
    diff = np.abs(over - np.asarray(page.convert("RGB")).astype(np.int32))
    assert int(diff.max()) <= 1, f"over(墨迹层, 底图) 与渲染页最大偏差 {int(diff.max())}"
    # 抗锯齿：存在半透明边缘像素，且其 RGB 仍是墨色而非与底色混合后的颜色
    partial = (arr[..., 3] > 0) & (arr[..., 3] < 255)
    assert partial.sum() > 50, "抗锯齿开启时墨迹层应有半透明边缘"
    assert np.all(arr[partial, :3] == np.array([20, 40, 200])), "半透明边缘 RGB 应为纯墨色"


# ---------------------------------------------------------------------------
# 矢量叠加
# ---------------------------------------------------------------------------
def test_overlay_keeps_page_size_and_vector_content(tmp_path: Path) -> None:
    source = _make_pdf(tmp_path / "src.pdf")
    background = _render_pdf_page(source)
    rendered = background.copy()
    rendered.paste((0, 200, 0), (100, 80, 140, 110))
    layer = _layer_from_render(rendered, background)

    out = overlay_pdf(source, [0], [layer], tmp_path / "out.pdf")
    assert out.is_file()
    with pikepdf.Pdf.open(out) as pdf:
        page = pdf.pages[0]
        assert [float(v) for v in page.mediabox] == [0.0, 0.0, 300.0, 400.0]
        # 原有矢量矩形仍在内容流里
        content = b"".join(bytes(c.read_bytes()) for c in page.obj.Contents)
        assert b"20 20 60 60 re f" in content

    got = _render_pdf_page(out)
    assert got.size == background.size
    diff = np.abs(
        np.asarray(got, dtype=np.int16) - np.asarray(rendered, dtype=np.int16)
    )
    assert int(diff.max()) == 0, "叠加结果应与渲染页逐像素一致"


def test_overlay_outputs_only_selected_pages_in_order(tmp_path: Path) -> None:
    source = _make_pdf(tmp_path / "src.pdf", pages=3)
    backgrounds = [_render_pdf_page(source, i) for i in range(3)]
    # 选择顺序：源第 3 页、第 1 页、第 3 页（重复页）
    indices = [2, 0, 2]
    layers = []
    for position, source_index in enumerate(indices):
        rendered = backgrounds[source_index].copy()
        rendered.paste((0, 200, 0), (100, 60 + position * 10, 140, 80 + position * 10))
        layers.append(_layer_from_render(rendered, backgrounds[source_index]))

    out = overlay_pdf(source, indices, layers, tmp_path / "picked.pdf")
    with pikepdf.Pdf.open(out) as pdf:
        assert len(pdf.pages) == 3
    for position, source_index in enumerate(indices):
        got = np.asarray(_render_pdf_page(out, position))
        src = np.asarray(backgrounds[source_index])
        # 页面底色/矢量内容来自对应的源页（左上角红/绿/蓝矩形区域）
        assert np.array_equal(got[330:370, 30:70], src[330:370, 30:70])
        # 叠加的墨迹块落在该页对应位置
        assert tuple(got[62 + position * 10, 110]) == (0, 200, 0)


def test_overlay_skips_fully_transparent_layer(tmp_path: Path) -> None:
    source = _make_pdf(tmp_path / "src.pdf")
    transparent = Image.new("RGBA", (300, 400), (0, 0, 0, 0))
    out = overlay_pdf(source, [0], [transparent], tmp_path / "out.pdf")
    assert not any(name.startswith("/HwOverlay") for name in _pdf_xobject_names(out))
    assert np.array_equal(
        np.asarray(_render_pdf_page(out)), np.asarray(_render_pdf_page(source))
    )


@pytest.mark.parametrize(
    ("rotate", "crop"),
    [
        (0, None),
        (90, None),
        (180, None),
        (270, None),
        (90, [30, 40, 230, 340]),
        (270, [10, 20, 250, 380]),
    ],
)
def test_overlay_handles_rotation_and_cropbox(
    tmp_path: Path, rotate: int, crop: list[int] | None
) -> None:
    source = _make_pdf(tmp_path / f"src_{rotate}_{bool(crop)}.pdf", rotate=rotate, crop=crop)
    background = _render_pdf_page(source)
    rendered = background.copy()
    rendered.paste((0, 200, 0), (10, 5, 40, 20))
    layer = _layer_from_render(rendered, background)

    out = overlay_pdf(source, [0], [layer], tmp_path / "out.pdf")
    got = _render_pdf_page(out)
    assert got.size == background.size
    diff = np.abs(
        np.asarray(got, dtype=np.int16) - np.asarray(rendered, dtype=np.int16)
    )
    assert int(diff.max()) == 0, f"rotate={rotate} crop={crop} 叠加位置偏移"


def test_overlay_avoids_resource_name_collision(tmp_path: Path) -> None:
    source = _make_pdf(tmp_path / "src.pdf")
    background = _render_pdf_page(source)
    rendered = background.copy()
    rendered.paste((0, 200, 0), (10, 5, 40, 20))
    layer = _layer_from_render(rendered, background)

    # 源页面已有 /HwOverlay0 资源名
    with pikepdf.Pdf.open(source) as pdf:
        page = pdf.pages[0]
        dummy = Stream(pdf, zlib.compress(bytes([255] * 3)))
        dummy.Type = Name.XObject
        dummy.Subtype = Name.Image
        dummy.Width = dummy.Height = 1
        dummy.ColorSpace = Name.DeviceRGB
        dummy.BitsPerComponent = 8
        dummy.Filter = Name.FlateDecode
        if Name.XObject not in page.resources:
            page.resources[Name.XObject] = Dictionary()
        page.resources[Name.XObject][Name("/HwOverlay0")] = dummy
        pdf.save(tmp_path / "src_collision.pdf")
    collision = tmp_path / "src_collision.pdf"
    out = overlay_pdf(collision, [0], [layer], tmp_path / "out.pdf")
    names = _pdf_xobject_names(out)
    assert "/HwOverlay0" in names, "原有资源必须保留"
    assert "/HwOverlay0_1" in names, "叠加图层应避开同名资源"


def test_overlay_rejects_out_of_range_page(tmp_path: Path) -> None:
    source = _make_pdf(tmp_path / "src.pdf", pages=2)
    layer = Image.new("RGBA", (300, 400), (0, 0, 0, 0))
    with pytest.raises(ValueError):
        overlay_pdf(source, [2], [layer], tmp_path / "out.pdf")


def test_overlay_rejects_layer_count_mismatch(tmp_path: Path) -> None:
    source = _make_pdf(tmp_path / "src.pdf", pages=2)
    layer = Image.new("RGBA", (300, 400), (0, 0, 0, 0))
    with pytest.raises(ValueError):
        overlay_pdf(source, [0, 1], [layer], tmp_path / "out.pdf")


def test_overlay_can_overwrite_source_in_place(tmp_path: Path) -> None:
    """另存为覆盖模板源文件时也应得到完整叠加结果（临时文件原子替换）。"""
    source = _make_pdf(tmp_path / "src.pdf")
    background = _render_pdf_page(source)
    rendered = background.copy()
    rendered.paste((0, 200, 0), (100, 80, 140, 110))
    layer = _layer_from_render(rendered, background)
    overlay_pdf(source, [0], [layer], source)
    got = _render_pdf_page(source)
    diff = np.abs(
        np.asarray(got, dtype=np.int16) - np.asarray(rendered, dtype=np.int16)
    )
    assert int(diff.max()) == 0


# ---------------------------------------------------------------------------
# 引擎集成：模板叠加与回退
# ---------------------------------------------------------------------------
def _template_params(tmp_path: Path, pdf: Path, pages: list[Path], text: str) -> HandwritingParams:
    return HandwritingParams(
        text=text,
        font_path=_font(),
        background_path=str(pages[0]),
        background_pages=[str(p) for p in pages],
        background_dpi=72.0,
        font_size=40,
        line_spacing=55,
        word_spacing=6,
        perturb_theta_sigma=0.05,
    )


def _pdf_to_pngs(pdf: Path, out_dir: Path, pages: int) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for index in range(pages):
        target = out_dir / f"page_{index}.png"
        _render_pdf_page(pdf, index, scale=1.0).save(target)
        paths.append(target)
    return paths


def test_save_pdf_with_template_uses_overlay(tmp_path: Path) -> None:
    pdf = _make_pdf(tmp_path / "template.pdf", pages=2)
    page_pngs = _pdf_to_pngs(pdf, tmp_path / "pages", 2)
    params = _template_params(tmp_path, pdf, page_pngs, "手写叠加")

    expected = list(HandwritingEngine(seed=11).generate(params))
    assert len(expected) == 2

    out = tmp_path / "overlay.pdf"
    HandwritingEngine(seed=11).save_pdf(params, out, template=(str(pdf), [0, 1]))

    with pikepdf.Pdf.open(out) as out_pdf:
        assert len(out_pdf.pages) == 2
        assert [float(v) for v in out_pdf.pages[0].mediabox] == [0.0, 0.0, 300.0, 400.0]
        content0 = b"".join(bytes(c.read_bytes()) for c in out_pdf.pages[0].obj.Contents)
        assert b"HwOverlay0" in content0
        # 原矢量矩形仍保留（不是位图整页替换）
        assert b"20 20 60 60 re f" in content0
    assert "/HwOverlay0" in _pdf_xobject_names(out, 0)
    # 第 2 页没有文字：整页透明，不添加无用图层
    assert not any(name.startswith("/HwOverlay") for name in _pdf_xobject_names(out, 1))

    for index, page in enumerate(expected):
        got = np.asarray(_render_pdf_page(out, index))
        want = np.asarray(page.convert("RGB"))
        assert np.array_equal(got, want), f"第 {index + 1} 页叠加结果与渲染页不一致"


def test_save_pdf_template_overlay_at_200dpi_a4(tmp_path: Path) -> None:
    """常见场景：A4 PDF 模板按 200 DPI 渲染后叠加导出，页面尺寸与像素都保真。"""
    import pypdfium2 as pdfium

    pdf = tmp_path / "a4.pdf"
    doc = Pdf.new()
    page = doc.add_blank_page(page_size=(595.276, 841.89))
    page.contents_add(Stream(doc, b"q 0.9 0.9 0.9 rg 50 50 495 740 re f Q"))
    doc.save(pdf)

    rendered_doc = pdfium.PdfDocument(str(pdf))
    try:
        bg = rendered_doc[0].render(scale=200 / 72).to_pil().convert("RGB")
    finally:
        rendered_doc.close()
    assert bg.size == (1654, 2339)
    png = tmp_path / "page.png"
    bg.save(png)
    params = HandwritingParams(
        text="手写矢量叠加测试文字。",
        font_path=_font(),
        background_path=str(png),
        background_pages=[str(png)],
        background_dpi=200.0,
        font_size=40,
        line_spacing=60,
        word_spacing=6,
    )
    expected = list(HandwritingEngine(seed=9).generate(params))
    assert len(expected) == 1

    out = tmp_path / "out.pdf"
    HandwritingEngine(seed=9).save_pdf(params, out, template=(str(pdf), [0]))
    with pikepdf.Pdf.open(out) as out_pdf:
        assert [round(float(v), 3) for v in out_pdf.pages[0].mediabox] == [
            0.0, 0.0, 595.276, 841.89,
        ]
    out_doc = pdfium.PdfDocument(str(out))
    try:
        got = out_doc[0].render(scale=200 / 72).to_pil().convert("RGB")
    finally:
        out_doc.close()
    assert got.size == bg.size
    assert np.array_equal(np.asarray(got), np.asarray(expected[0].convert("RGB")))


def test_save_pdf_template_falls_back_when_text_overflows(tmp_path: Path) -> None:
    """文字超出模板页数时退回位图，且不能因二次渲染导致随机序列漂移。"""
    pdf = _make_pdf(tmp_path / "template.pdf", pages=1)
    page_pngs = _pdf_to_pngs(pdf, tmp_path / "pages", 1)
    params = _template_params(tmp_path, pdf, page_pngs, "满页测试文字。" * 120)

    expected = list(HandwritingEngine(seed=23).generate(params))
    assert len(expected) > 1

    out = tmp_path / "fallback.pdf"
    HandwritingEngine(seed=23).save_pdf(params, out, template=(str(pdf), [0]))
    with pikepdf.Pdf.open(out) as out_pdf:
        assert len(out_pdf.pages) == len(expected)
        for page in out_pdf.pages:
            resources = page.resources
            xobjects = resources.get("/XObject")
            assert xobjects is None or not any(
                str(key).startswith("/HwOverlay") for key in xobjects.keys()
            )
    for index, page in enumerate(expected):
        got = np.asarray(_render_pdf_page(out, index))
        want = np.asarray(page.convert("RGB"))
        assert np.array_equal(got, want), f"回退位图第 {index + 1} 页与预览不一致"


def test_save_pdf_template_missing_or_invalid_source_falls_back(tmp_path: Path) -> None:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (300, 400), "white").save(bg)
    params = HandwritingParams(
        text="回退",
        font_path=_font(),
        background_path=str(bg),
        background_dpi=72.0,
        font_size=40,
    )
    out = tmp_path / "out.pdf"
    # 源文件不存在：直接走位图，不抛错
    HandwritingEngine(seed=3).save_pdf(
        params, out, template=(str(tmp_path / "missing.pdf"), [0])
    )
    assert out.is_file() and out.read_bytes().startswith(b"%PDF-")
    # 源文件损坏：同样回退位图
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    out2 = tmp_path / "out2.pdf"
    HandwritingEngine(seed=3).save_pdf(params, out2, template=(str(bad), [0]))
    assert out2.is_file() and out2.read_bytes().startswith(b"%PDF-")


def test_save_pdf_overlay_honors_cancel_check(tmp_path: Path) -> None:
    pdf = _make_pdf(tmp_path / "template.pdf", pages=2)
    page_pngs = _pdf_to_pngs(pdf, tmp_path / "pages", 2)
    params = _template_params(tmp_path, pdf, page_pngs, "取消测试")
    out = tmp_path / "cancel.pdf"
    calls = {"n": 0}

    def cancel() -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    with pytest.raises(InterruptedError):
        HandwritingEngine(seed=5).save_pdf(
            params, out, cancel_check=cancel, template=(str(pdf), [0, 1])
        )
    assert not out.exists()


# ---------------------------------------------------------------------------
# 主窗口：叠加参数判定与导出传参
# ---------------------------------------------------------------------------
def test_overlay_template_for_modes(tmp_path: Path) -> None:
    from handwritesim.gui.background_dialog import BackgroundRequest, DocTemplate
    from handwritesim.gui.main_window import MainWindow

    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    docx = tmp_path / "doc.docx"
    docx.write_bytes(b"PK")
    region = TextRegion(x=0, y=0, w=10, h=10, text="字", page=1)

    def _request(path: Path, mode: str, sources: list[int], regions=None):
        template = DocTemplate(
            source=str(path),
            pages=["p1.png", "p2.png"],
            raw_pages=["r1.png", "r2.png"],
            regions=[],
            selected=list(sources),
            mode=mode,
            dpi=200.0,
        )
        return BackgroundRequest(
            kind="document",
            path=str(path),
            pages=["p1.png", "p2.png"],
            doc_mode=mode,
            page_sources=list(sources),
            regions=list(regions or []),
            template=template,
        )

    # keep：可叠加，1 基源页转 0 基，保留重复页与顺序
    req = _request(pdf, "keep", [2, 1, 2])
    assert MainWindow._overlay_template_for(req, []) == (str(pdf), [1, 0, 1])

    # extract 且有自动区域：底图被改写，必须退回位图
    req_extract = _request(pdf, "extract", [2, 1, 2])
    assert MainWindow._overlay_template_for(req_extract, [region]) is None
    # extract 但没有擦除任何区域：底图未变，仍可叠加
    req_extract_clean = _request(pdf, "extract", [1])
    assert MainWindow._overlay_template_for(req_extract_clean, []) == (str(pdf), [0])

    # DOCX 源文件不支持叠加；不存在的文件也不支持
    assert MainWindow._overlay_template_for(_request(docx, "keep", [1]), []) is None
    assert (
        MainWindow._overlay_template_for(_request(tmp_path / "no.pdf", "keep", [1]), [])
        is None
    )


def test_save_pdf_template_with_duplicate_pages(tmp_path: Path) -> None:
    """模板选页可重复 / 乱序：输出页序与模板一致，页内容对应正确源页。"""
    pdf = _make_pdf(tmp_path / "template.pdf", pages=2)
    all_pngs = _pdf_to_pngs(pdf, tmp_path / "pages", 2)
    # 模板页序：源第 2 页、第 1 页、第 1 页
    selected_pngs = [all_pngs[1], all_pngs[0], all_pngs[0]]
    params = _template_params(tmp_path, pdf, selected_pngs, "重复页")
    expected = list(HandwritingEngine(seed=17).generate(params))
    assert len(expected) == 3

    out = tmp_path / "dup.pdf"
    HandwritingEngine(seed=17).save_pdf(
        params, out, template=(str(pdf), [1, 0, 0])
    )
    with pikepdf.Pdf.open(out) as out_pdf:
        assert len(out_pdf.pages) == 3
    for index, page in enumerate(expected):
        got = np.asarray(_render_pdf_page(out, index))
        assert np.array_equal(got, np.asarray(page.convert("RGB")))


def test_main_window_apply_document_tracks_overlay_template(
    tmp_path: Path, monkeypatch
) -> None:
    from PySide6 import QtWidgets

    from handwritesim.gui import main_window as mw_mod
    from handwritesim.gui.background_dialog import DocTemplate, document_request

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    try:
        pdf = _make_pdf(tmp_path / "doc.pdf", pages=2)
        page_pngs = _pdf_to_pngs(pdf, tmp_path / "pages", 2)
        template = DocTemplate(
            source=str(pdf),
            pages=[str(p) for p in page_pngs],
            raw_pages=[str(p) for p in page_pngs],
            regions=[],
            selected=[2, 1, 2],
            mode="keep",
            dpi=72.0,
        )
        win._preview_params = HandwritingParams()
        win._preview_seed = 123
        win._apply_background_request(document_request(template))
        assert win._pdf_template == (str(pdf), [1, 0, 1])
        assert win._preview_params is None and win._preview_seed is None

        # 换成普通图片背景：叠加参数必须清空
        bg = tmp_path / "bg.png"
        Image.new("RGB", (60, 80), "white").save(bg)
        win._apply_background_request(
            mw_mod.BackgroundRequest(kind="image", path=str(bg), label="bg.png")
        )
        assert win._pdf_template is None

        # extract 模式带自动区域：不能叠加（底图已擦除印刷内容）
        template_extract = DocTemplate(
            source=str(pdf),
            pages=[str(p) for p in page_pngs],
            raw_pages=[str(p) for p in page_pngs],
            regions=[TextRegion(x=0, y=0, w=10, h=10, text="字", page=1)],
            selected=[1],
            mode="extract",
            dpi=72.0,
        )
        win._apply_background_request(document_request(template_extract))
        assert win._doc_template is not None
        assert win._pdf_template is None
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_main_window_export_pdf_passes_template(tmp_path: Path, monkeypatch) -> None:
    from PySide6 import QtWidgets

    from handwritesim.gui import main_window as mw_mod

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    try:
        bg = tmp_path / "bg.png"
        Image.new("RGB", (300, 400), "white").save(bg)
        pdf = _make_pdf(tmp_path / "doc.pdf")
        params = HandwritingParams(
            text="导出传参",
            font_path=_font(),
            background_path=str(bg),
            font_size=40,
        )
        win._preview_params = params
        win._pdf_template = (str(pdf), [0])

        captured: dict = {}

        def fake_start(*args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return True

        monkeypatch.setattr(win, "_start_worker", fake_start)
        monkeypatch.setattr(
            mw_mod.QFileDialog,
            "getSaveFileName",
            lambda *a, **k: (str(tmp_path / "out.pdf"), "PDF (*.pdf)"),
        )
        win._on_export_pdf()
        app.processEvents()
        assert captured["args"][1] == "pdf"
        assert captured["kwargs"]["pdf_template"] == (str(pdf), [0])

        # 无模板时传 None
        win._pdf_template = None
        captured.clear()
        win._on_export_pdf()
        assert captured["kwargs"]["pdf_template"] is None
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_render_worker_passes_pdf_template(monkeypatch, tmp_path: Path) -> None:
    from handwritesim.gui import workers as workers_mod

    captured: dict = {}

    class _FakeEngine:
        def __init__(self, seed=None):
            self.seed = seed

        def save_pdf(self, params, out_pdf, cancel_check=None, template=None):
            captured["template"] = template
            Path(out_pdf).write_bytes(b"%PDF-1.4")
            return Path(out_pdf)

    monkeypatch.setattr(workers_mod, "HandwritingEngine", _FakeEngine)
    worker = workers_mod.RenderWorker(
        HandwritingParams(),
        "pdf",
        out_pdf=tmp_path / "x.pdf",
        pdf_template=("src.pdf", [0, 2]),
    )
    worker.run()
    assert captured["template"] == ("src.pdf", [0, 2])
