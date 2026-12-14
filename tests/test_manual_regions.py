"""手动框选：画布坐标换算、框 / 线生成、标注随模板保存与落地。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication

from handwritesim.core.models import TextRegion
from handwritesim.gui.background_dialog import BackgroundDialog, BackgroundRequest
from handwritesim.gui.manual_region_dialog import ManualRegionDialog, PageCanvas


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _page(path: Path, size: tuple[int, int] = (1000, 1400)) -> str:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for y in range(100, size[1] - 50, 100):
        draw.line([(60, y), (size[0] - 60, y)], fill=(120, 120, 120), width=3)
    image.save(path)
    return str(path)


def _mouse(
    kind: QMouseEvent.Type,
    x: float,
    y: float,
    *,
    pressed: bool,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> QMouseEvent:
    button = Qt.MouseButton.LeftButton
    return QMouseEvent(
        kind,
        QPointF(x, y),
        QPointF(x, y),
        button if pressed else Qt.MouseButton.NoButton,
        button if pressed else Qt.MouseButton.NoButton,
        modifiers,
    )


def _drag(
    canvas: PageCanvas,
    start: tuple[float, float],
    end: tuple[float, float],
    steps: int = 3,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    """在画布上模拟一次拖拽（控件坐标）。"""
    canvas.mousePressEvent(
        _mouse(
            QMouseEvent.Type.MouseButtonPress, *start, pressed=True, modifiers=modifiers
        )
    )
    for index in range(1, steps + 1):
        x = start[0] + (end[0] - start[0]) * index / steps
        y = start[1] + (end[1] - start[1]) * index / steps
        canvas.mouseMoveEvent(_mouse(QMouseEvent.Type.MouseMove, x, y, pressed=True))
    canvas.mouseReleaseEvent(_mouse(QMouseEvent.Type.MouseButtonRelease, *end, pressed=True))


@pytest.fixture()
def canvas(qapp, tmp_path) -> PageCanvas:
    widget = PageCanvas()
    widget.resize(500, 700)
    assert widget.load_page(_page(tmp_path / "page.png"))
    return widget


def test_canvas_page_size_is_original_pixels(canvas: PageCanvas) -> None:
    """画布内部记录的是背景原图尺寸，不是缩放后的显示尺寸。"""
    assert canvas._page_size == (1000, 1400)


def test_box_drag_uses_page_coordinates(canvas: PageCanvas) -> None:
    """拖出的矩形换算回原图像素，与点击位置的映射一致。"""
    view = canvas._view_rect()
    start = (view.x() + 40, view.y() + 50)
    end = (view.x() + 240, view.y() + 300)
    _drag(canvas, start, end)

    items = canvas.items()
    assert len(items) == 1
    item = items[0]
    assert item["kind"] == "box"

    top_left = canvas.to_page(QPointF(*start))
    bottom_right = canvas.to_page(QPointF(*end))
    assert item["x"] == pytest.approx(round(top_left.x()), abs=2)
    assert item["y"] == pytest.approx(round(top_left.y()), abs=2)
    assert item["w"] == pytest.approx(bottom_right.x() - top_left.x(), abs=3)
    assert item["h"] == pytest.approx(bottom_right.y() - top_left.y(), abs=3)


def test_line_drag_uses_baseline_and_height(canvas: PageCanvas) -> None:
    """横线：左右拖动决定跨度，纵向中点作为书写基线，高度取「行高」。"""
    canvas.set_mode("line")
    canvas.set_line_height(72)
    view = canvas._view_rect()
    y = view.y() + 200
    _drag(canvas, (view.x() + 30, y), (view.x() + 330, y))

    item = canvas.items()[0]
    baseline = canvas.to_page(QPointF(view.x() + 30, y)).y()
    assert item["kind"] == "line"
    assert item["h"] == 72
    assert item["y"] + item["h"] == pytest.approx(round(baseline), abs=2)
    assert item["w"] > 0


def test_drag_inside_item_moves_it(canvas: PageCanvas) -> None:
    """在已有标注上按下拖动 = 移动它，不会又叠一个新的。"""
    view = canvas._view_rect()
    _drag(canvas, (view.x() + 40, view.y() + 60), (view.x() + 240, view.y() + 260))
    item = canvas.items()[0]
    rect = canvas._map_rect(item["x"], item["y"], item["w"], item["h"])
    center = (rect.center().x(), rect.center().y())
    _drag(canvas, center, (center[0] + 30, center[1] + 40))

    moved = canvas.items()
    assert len(moved) == 1
    assert moved[0]["x"] > item["x"] and moved[0]["y"] > item["y"]
    assert (moved[0]["w"], moved[0]["h"]) == (item["w"], item["h"])


def test_shift_drag_inside_item_creates_new(canvas: PageCanvas) -> None:
    """按 Shift 在已有标注内部拖拽 = 强制新建（允许嵌套 / 覆盖）。"""
    view = canvas._view_rect()
    _drag(canvas, (view.x() + 20, view.y() + 20), (view.x() + 320, view.y() + 320))
    rect = canvas._map_rect(20, 20, 300, 300)
    _drag(
        canvas,
        (rect.center().x(), rect.center().y()),
        (rect.center().x() + 40, rect.center().y() + 40),
        modifiers=Qt.KeyboardModifier.ShiftModifier,
    )
    assert len(canvas.items()) == 2


def test_tiny_drag_is_ignored(canvas: PageCanvas) -> None:
    """误点 / 抖动不该生成标注。"""
    view = canvas._view_rect()
    _drag(canvas, (view.x() + 60, view.y() + 60), (view.x() + 61, view.y() + 61), steps=1)
    assert canvas.items() == []


def test_remove_selected_and_undo(canvas: PageCanvas) -> None:
    view = canvas._view_rect()
    _drag(canvas, (view.x() + 20, view.y() + 20), (view.x() + 200, view.y() + 200))
    _drag(canvas, (view.x() + 40, view.y() + 240), (view.x() + 260, view.y() + 420))
    assert len(canvas.items()) == 2
    assert canvas.selected_index() == 1  # 新画的自动选中

    canvas.remove_selected()
    assert len(canvas.items()) == 1
    canvas.undo()
    assert canvas.items() == []


def test_zoom_changes_size_and_mapping(canvas: PageCanvas) -> None:
    """缩放只改显示尺寸，坐标依旧换算回原图像素。"""
    canvas.set_zoom(0.5)
    assert canvas.width() == 500 and canvas.height() == 700
    assert canvas.to_page(QPointF(250, 350)) == QPointF(500, 700)
    canvas.set_zoom(0.25)
    assert canvas.width() == 250
    assert canvas.to_page(QPointF(50, 70)) == QPointF(200, 280)


def test_zoom_is_clamped(canvas: PageCanvas) -> None:
    canvas.set_zoom(99)
    assert canvas.zoom() == pytest.approx(4.0)
    canvas.set_zoom(0.001)
    assert canvas.zoom() == pytest.approx(0.05)


def test_dialog_fits_page_into_viewport(qapp, tmp_path) -> None:
    """打开窗口时整页正好塞进视口，放大按钮改变缩放并退出自适应。"""
    dialog = ManualRegionDialog(page_path=_page(tmp_path / "p.png", (600, 800)))
    dialog.resize(900, 700)
    dialog.show()
    qapp.processEvents()
    dialog._fit_to_view()
    viewport = dialog.scroll.viewport().size()
    assert dialog.canvas.width() <= viewport.width()
    assert dialog.canvas.height() <= viewport.height()
    assert dialog.label_zoom.text().endswith("%")

    before = dialog.canvas.zoom()
    dialog._zoom_by(1.25)
    assert dialog.canvas.zoom() > before
    assert dialog._auto_fit is False
    dialog.close()


def test_manual_dialog_roundtrip(qapp, tmp_path) -> None:
    """对话框把已有标注带进来，确认后原样带出。"""
    path = _page(tmp_path / "page.png")
    given = [{"kind": "box", "x": 100, "y": 120, "w": 300, "h": 200}]
    dialog = ManualRegionDialog(page_path=path, items=given, line_height=66)
    assert dialog.canvas.items() == given
    assert "1 处" in dialog.label_count.text()
    assert dialog.spin_line_height.value() == 66
    assert dialog.canvas.items() == dialog.items


def test_manual_regions_numbered_by_template_page(qapp, tmp_path) -> None:
    """两页都勾选时，手动标注的 page 取模板页序，而不是源页号。"""
    pages = [_page(tmp_path / f"p{i}.png", (600, 800)) for i in range(2)]
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    dlg = BackgroundDialog(paper_dir=tmp_path / "papers", cache_dir=tmp_path / "c")
    dlg.list_sources.setCurrentRow(2)
    dlg.edit_doc.setText(str(pdf))
    dlg._doc_load_timer.stop()
    dlg.populate_doc_pages(pages)
    for row, offset in ((0, 0), (1, 500)):
        dlg._set_manual_items(
            dlg.list_doc_pages.item(row),
            [{"kind": "line", "x": 50, "y": offset + 100, "w": 400, "h": 70}],
        )
    dlg._refresh_doc_items()

    regions = dlg._manual_regions()
    assert [(region.page, region.y) for region in regions] == [(1, 100), (2, 600)]
    assert "手动标注 2 处" in dlg.label_grid_summary.text()

    # 取消勾选第 2 页 → 只剩第 1 页的标注，且页号仍是 1
    dlg.list_doc_pages.item(1).setCheckState(Qt.CheckState.Unchecked)
    regions = dlg._manual_regions()
    assert [(region.page, region.y) for region in regions] == [(1, 100)]


def test_manual_regions_survive_copy_and_reopen(qapp, tmp_path) -> None:
    """复制页各自独立；再次打开窗口（current_template）能恢复标注。"""
    page = _page(tmp_path / "p.png", (600, 800))
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    manual = [{"kind": "box", "x": 40, "y": 60, "w": 200, "h": 160}]
    dlg = BackgroundDialog(paper_dir=tmp_path / "papers", cache_dir=tmp_path / "c")
    dlg.list_sources.setCurrentRow(2)
    dlg.edit_doc.setText(str(pdf))
    dlg._doc_load_timer.stop()
    dlg.populate_doc_pages([page])
    dlg._set_manual_items(dlg.list_doc_pages.item(0), manual)

    dlg._copy_doc_page()
    entries = dlg._doc_entries()
    assert [len(entry["manual"]) for entry in entries] == [1, 1]
    # 副本是独立副本：清空副本不影响原页
    dlg._set_manual_items(dlg.list_doc_pages.item(1), [])
    assert [len(entry["manual"]) for entry in dlg._doc_entries()] == [1, 0]

    request = dlg.current_request()
    assert request is not None
    # 两页都仍是模板页：第 1 页带标注、第 2 页已清空，区域只来自第 1 页
    assert request.manual_pages == [manual, []]
    assert [(r.page, r.x) for r in (request.regions or [])] == [(1, 40)]

    # 再次打开窗口：模板里带着标注
    reopened = BackgroundDialog(
        paper_dir=tmp_path / "papers2",
        cache_dir=tmp_path / "c2",
        current_document=str(pdf),
        current_template=[{"path": page, "source": 1, "manual": manual}],
    )
    reopened.list_sources.setCurrentRow(2)
    reopened.edit_doc.setText(str(pdf))
    reopened._doc_load_timer.stop()
    reopened.populate_doc_pages([page], [{"path": page, "source": 1, "manual": manual}])
    assert reopened._doc_entries()[0]["manual"] == manual


def test_main_window_applies_manual_regions(qapp, tmp_path) -> None:
    """手动标注（含「校准排版」模式）要落地成主窗口的文字区域。"""
    from handwritesim.gui.main_window import MainWindow

    page = _page(tmp_path / "p.png", (600, 800))
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    regions = [
        TextRegion(x=40, y=60, w=220, h=180, page=1),
        TextRegion(x=40, y=300, w=400, h=70, page=1),
    ]
    win = MainWindow(out_dir=tmp_path / "out")
    win._apply_background_request(
        BackgroundRequest(
            kind="document",
            path=str(pdf),
            pages=[page],
            page_sources=[1],
            label="doc.pdf（模板 1 页）",
            doc_mode="keep",
            regions=regions,
            manual_pages=[[{"kind": "box", "x": 40, "y": 60, "w": 220, "h": 180}]],
        )
    )
    assert [(r.x, r.y, r.w, r.h, r.page) for r in win._regions] == [
        (40, 60, 220, 180, 1),
        (40, 300, 400, 70, 1),
    ]
    assert win._ui.region_list.count() == 2
    # 标注写回模板，供下次打开对话框继续编辑
    assert win._doc_template[0]["manual"] == [
        {"kind": "box", "x": 40, "y": 60, "w": 220, "h": 180}
    ]


# ---------------------------------------------------------------------------
# 一个框一段文字 + 每个框一种颜色
# ---------------------------------------------------------------------------
def test_items_carry_text_and_color(qapp, tmp_path) -> None:
    """画框时自动分配颜色；右侧列表编辑的文字写回对应标注。"""
    from handwritesim.gui.manual_region_dialog import MANUAL_PALETTE

    dialog = ManualRegionDialog(page_path=_page(tmp_path / "p.png"), line_height=80)
    view = dialog.canvas._view_rect()
    _drag(dialog.canvas, (view.x() + 20, view.y() + 20), (view.x() + 200, view.y() + 140))
    dialog.canvas.set_mode("line")
    _drag(dialog.canvas, (view.x() + 20, view.y() + 260), (view.x() + 240, view.y() + 260))

    items = dialog.items
    assert [item["kind"] for item in items] == ["box", "line"]
    assert [item["color"] for item in items] == list(MANUAL_PALETTE[:2])
    assert items[0]["color"] != items[1]["color"], "不同框要用不同颜色区分"

    edits = dialog._row_edits()
    assert len(edits) == 2
    edits[0].setText("第一个框的内容")
    edits[0].textEdited.emit("第一个框的内容")
    edits[1].setText("第二条线的内容")
    edits[1].textEdited.emit("第二条线的内容")
    assert [item["text"] for item in dialog.items] == [
        "第一个框的内容",
        "第二条线的内容",
    ]


def test_manual_regions_keep_own_text_color_and_valign(qapp, tmp_path) -> None:
    """每个框 -> 一个区域：带自己的文字、墨色；横线区域贴底（坐在基线上）。"""
    page = _page(tmp_path / "p.png", (600, 800))
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    dlg = BackgroundDialog(paper_dir=tmp_path / "papers", cache_dir=tmp_path / "c")
    dlg.list_sources.setCurrentRow(2)
    dlg.edit_doc.setText(str(pdf))
    dlg._doc_load_timer.stop()
    dlg.populate_doc_pages([page])
    dlg._set_manual_items(
        dlg.list_doc_pages.item(0),
        [
            {"kind": "box", "x": 40, "y": 60, "w": 220, "h": 160,
             "text": "框一", "color": "#1f6feb"},
            {"kind": "line", "x": 40, "y": 300, "w": 400, "h": 70,
             "text": "线二", "color": "#c62828"},
        ],
    )
    regions = dlg._manual_regions()
    assert [(r.text, r.color, r.valign) for r in regions] == [
        ("框一", "#1f6feb", "top"),
        ("线二", "#c62828", "bottom"),
    ]

    request = dlg.current_request()
    assert [r.text for r in (request.regions or [])] == ["框一", "线二"]


def test_main_window_region_list_shows_text_and_color(qapp, tmp_path) -> None:
    """区域列表显示「文字预览」并按颜色给图标，一眼能分清哪个框是哪段。"""
    from handwritesim.gui.main_window import MainWindow

    page = _page(tmp_path / "p.png", (600, 800))
    win = MainWindow(out_dir=tmp_path / "out")
    win._apply_background_request(
        BackgroundRequest(
            kind="document",
            path=str(tmp_path / "doc.pdf"),
            pages=[page],
            page_sources=[1],
            label="doc.pdf（模板 1 页）",
            doc_mode="keep",
            regions=[
                TextRegion(x=40, y=60, w=220, h=160, page=1, text="第一段内容", color="#1f6feb"),
                TextRegion(x=40, y=300, w=400, h=70, page=1, text="第二段", color="#c62828",
                           valign="bottom"),
            ],
            manual_pages=[[{"kind": "box", "x": 40, "y": 60, "w": 220, "h": 160}]],
        )
    )
    texts = [win._ui.region_list.item(i).text() for i in range(2)]
    assert "「第一段内容」" in texts[0]
    assert "「第二段」" in texts[1]
    assert not win._ui.region_list.item(0).icon().isNull(), "带颜色的区域应有色块图标"
