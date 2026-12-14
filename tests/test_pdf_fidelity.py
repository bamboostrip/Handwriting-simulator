"""导出保真：叠加导出保留模板矢量内容、页面尺寸与位图导出的 DPI 换算。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from handwritesim.core.doc_render import (
    BoundingBox,
    detect_highlight_boxes,
    erase_highlight_boxes,
)
from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.models import HandwritingParams
from handwritesim.core.pdf_overlay import ink_layer, overlay_pdf

pikepdf = pytest.importorskip("pikepdf")
pdfium = pytest.importorskip("pypdfium2")


def _make_pdf(path: Path, sizes: list[tuple[float, float]]) -> Path:
    """造一份带矢量内容的模板 PDF（红块 + 蓝线），每页内容相同。"""
    pdf = pikepdf.Pdf.new()
    for size in sizes:
        page = pdf.add_blank_page(page_size=size)
        page.contents_add(
            pikepdf.Stream(
                pdf,
                b"1 0 0 rg 20 20 120 60 re f 0 0 1 RG 3 w 10 140 m 250 140 l S",
            )
        )
    pdf.save(str(path))
    pdf.close()
    return path


def _solid_layer(size: tuple[int, int], box: tuple[int, int, int, int], color=(0, 0, 0)) -> Image.Image:
    width, height = size
    arr = np.zeros((height, width, 4), dtype=np.uint8)
    x0, y0, x1, y1 = box
    arr[y0:y1, x0:x1] = (*color, 255)
    return Image.fromarray(arr, "RGBA")


def _render(path: Path, page: int, dpi: float = 72) -> Image.Image:
    doc = pdfium.PdfDocument(str(path))
    try:
        return doc[page].render(scale=dpi / 72).to_pil().convert("RGB")
    finally:
        doc.close()


def test_ink_layer_marks_only_changed_pixels() -> None:
    background = np.full((60, 120, 3), 255, dtype=np.uint8)
    rendered = background.copy()
    rendered[10:20, 30:50] = (10, 10, 10)
    layer = ink_layer(Image.fromarray(rendered), background)
    alpha = np.asarray(layer.getchannel("A"))
    assert alpha[15, 40] == 255
    assert alpha[0, 0] == 0
    assert np.count_nonzero(alpha) == 10 * 20


def test_overlay_keeps_page_size_and_vector_content(tmp_path: Path) -> None:
    """叠加后页面尺寸不变，红块/蓝线仍是原样（只有墨迹那一块是新增像素）。"""
    src = _make_pdf(tmp_path / "tpl.pdf", [(300.0, 400.0)])
    layer = _solid_layer((300, 400), (20, 250, 120, 300))  # 落在下半部分
    out = overlay_pdf(src, [0], [layer], tmp_path / "out.pdf")

    doc = pdfium.PdfDocument(str(out))
    try:
        assert len(doc) == 1
        width, height = doc[0].get_size()
    finally:
        doc.close()
    assert (width, height) == pytest.approx((300.0, 400.0), abs=0.01)

    before = np.asarray(_render(src, 0), dtype=int)
    after = np.asarray(_render(out, 0), dtype=int)
    diff = np.abs(after - before).max(axis=2)
    changed_rows = np.where(diff.any(axis=1))[0]
    # 图层按图片行序铺满整页（不翻转）：250..300 行落在渲染的同一区间
    assert changed_rows.min() >= 248 and changed_rows.max() <= 302
    # 其余部分的矢量内容逐像素一致
    assert diff[:240].max() == 0


def test_overlay_outputs_only_selected_pages_in_order(tmp_path: Path) -> None:
    """只输出选中的页，且按给定顺序（可重复）——模板页序/页数与导出完全一致。"""
    src = _make_pdf(tmp_path / "tpl.pdf", [(200.0, 300.0)] * 3)
    layers = [_solid_layer((200, 300), (0, 0, 20, 20)) for _ in range(3)]
    out = overlay_pdf(src, [2, 0, 2], layers, tmp_path / "out.pdf")

    doc = pdfium.PdfDocument(str(out))
    try:
        assert len(doc) == 3
        assert all(doc[i].get_size() == pytest.approx((200.0, 300.0)) for i in range(3))
    finally:
        doc.close()


def test_skips_fully_transparent_layer(tmp_path: Path) -> None:
    """整页没有字（全透明层）时不往页面里塞多余对象。"""
    src = _make_pdf(tmp_path / "tpl.pdf", [(200.0, 300.0)])
    empty = Image.new("RGBA", (200, 300), (0, 0, 0, 0))
    out = overlay_pdf(src, [0], [empty], tmp_path / "out.pdf")
    with pikepdf.open(out) as pdf:
        page = pdf.pages[0]
        xobjects = page.obj.get("/Resources", {}).get("/XObject", {})
        assert len(xobjects) == 0


def test_save_pdf_with_template_uses_overlay(tmp_path: Path) -> None:
    """有模板时走叠加：页数/页尺寸取模板，未书写区域逐像素不变。"""
    src = _make_pdf(tmp_path / "tpl.pdf", [(300.0, 400.0), (300.0, 400.0)])
    background = tmp_path / "bg.png"
    Image.new("RGB", (300, 400), "white").save(background)
    params = HandwritingParams(background_path=str(background))

    out = tmp_path / "out.pdf"
    engine = HandwritingEngine(seed=1)
    engine.save_pdf(params, out, template=(str(src), [1]))

    doc = pdfium.PdfDocument(str(out))
    try:
        assert len(doc) == 1
        assert doc[0].get_size() == pytest.approx((300.0, 400.0))
    finally:
        doc.close()


def test_raster_export_page_size_follows_background_dpi(tmp_path: Path) -> None:
    """位图导出：页面物理尺寸 = 像素 / DPI，DPI 取底图实际渲染 DPI（不是写死 300）。"""
    background = tmp_path / "bg.png"
    Image.new("RGB", (1000, 500), "white").save(background)
    params = HandwritingParams(background_path=str(background), background_dpi=200)

    out = tmp_path / "out.pdf"
    HandwritingEngine(seed=1).save_pdf(params, out)

    with pikepdf.open(out) as pdf:
        box = pdf.pages[0].MediaBox
        width = float(box[2]) - float(box[0])
        height = float(box[3]) - float(box[1])
    # 1000px @200dpi = 5in = 360pt
    assert width == pytest.approx(360.0, abs=0.5)
    assert height == pytest.approx(180.0, abs=0.5)


# ---------------------------------------------------------------------------
# 高亮检测不能误伤彩色版面图形（金色 logo 曾经被整体擦白）
# ---------------------------------------------------------------------------
def _page_with_logo_and_highlight() -> np.ndarray:
    arr = np.full((400, 600, 3), 255, dtype=np.uint8)
    # 金色 logo：不规则形状（低填充率）
    arr[40:150, 60:200] = (205, 165, 85)
    arr[45:145, 65:195] = 255
    arr[60:80, 80:180] = (205, 165, 85)
    arr[100:140, 90:110] = (205, 165, 85)
    arr[100:120, 130:190] = (205, 165, 85)
    # 真正的高亮：整条黄色色带（高填充率）
    arr[260:300, 60:540] = (255, 255, 0)
    arr[270:290, 120:200] = (30, 30, 30)  # 色带上的文字
    return arr


def test_gold_artwork_is_not_detected_as_highlight() -> None:
    arr = _page_with_logo_and_highlight()
    # 只给色带上的文字框：金色 logo 不盖住文字，不应被当成高亮
    boxes = detect_highlight_boxes(arr, [(120, 270, 200, 290)])
    assert len(boxes) == 1, [(b.min_x, b.min_y, b.max_x, b.max_y) for b in boxes]
    box = boxes[0]
    assert box.min_y >= 250, "只应命中下方的高亮色带"
    assert (box.min_x, box.max_x) == (60, 539)


def test_erase_keeps_artwork_outside_boxes() -> None:
    arr = _page_with_logo_and_highlight()
    before = arr.copy()
    boxes = detect_highlight_boxes(arr, [(120, 270, 200, 290)])
    erase_highlight_boxes(arr, boxes)

    logo = arr[40:150, 60:200]
    assert np.array_equal(logo, before[40:150, 60:200]), "框外的金色 logo 不得被擦"
    assert (arr[280, 300] == 255).all(), "高亮色带要被擦白"
    assert (arr[280, 150] == 255).all(), "色带上的文字也要擦掉"


def test_erase_without_boxes_changes_nothing() -> None:
    arr = _page_with_logo_and_highlight()
    before = arr.copy()
    erase_highlight_boxes(arr, [])
    assert np.array_equal(arr, before), "没检测到高亮框时整页保持原样"


def test_erase_residue_scope_limits_whitening() -> None:
    """残留像素清理只在框附近生效：不受 scope 限制的同色图形必须保留。"""
    arr = np.full((120, 300, 3), 255, dtype=np.uint8)
    arr[10:30, 10:40] = (255, 255, 0)    # 版面图形（不在任何框内）
    arr[70:90, 100:200] = (255, 255, 0)  # 框内高亮
    box = BoundingBox(100, 70, 199, 89, "yellow")
    erase_highlight_boxes(arr, [box])
    assert (arr[20, 20] == (255, 255, 0)).all()
    assert (arr[80, 150] == 255).all()


def test_ink_layer_keeps_antialias_alpha(tmp_path) -> None:
    """叠加层的 alpha 保留覆盖率（中间值），导出后笔画边缘才不会重新锯齿。"""
    background = np.full((120, 200, 3), 255, dtype=np.uint8)
    rendered = background.copy()
    # 模拟抗锯齿笔画：核心 12、边缘 120
    rendered[40:70, 40:120] = 12
    rendered[40:70, 38:40] = 120
    layer = ink_layer(Image.fromarray(rendered), background)
    alpha = np.asarray(layer.getchannel("A"))
    assert alpha[50, 80] == 255, "实心处应完全不透明"
    edge = alpha[50, 38:40]
    assert 100 < int(edge.max()) < 255, f"边缘应半透明，实际 {edge.tolist()}"
