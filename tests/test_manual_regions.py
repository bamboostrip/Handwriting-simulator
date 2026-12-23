"""手动框选增强：整页画布、一框一段分色、基线贴底与自动区域共存回归。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QContextMenuEvent, QMouseEvent
from PySide6 import QtWidgets
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QScrollArea

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.engine_fast import _bottom_align_shift, _shift_mask_down
from handwritesim.core.models import (
    HandwritingParams,
    HandwritingRole,
    InkParams,
    Paragraph,
    TextRegion,
    TextRun,
)
from handwritesim.gui import manual_region_dialog as mrd
from handwritesim.gui.main_window import MainWindow

_FONTS = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
)


def _font() -> str:
    for font in _FONTS:
        if os.path.exists(font):
            return font
    pytest.skip("未找到系统 CJK 字体")


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _page(path, size: tuple[int, int] = (1000, 1400)) -> str:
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
    pos = QPointF(x, y)
    return QMouseEvent(kind, pos, pos, button if pressed else Qt.MouseButton.NoButton,
                       button if pressed else Qt.MouseButton.NoButton, modifiers)


def _drag(
    canvas: mrd.PageCanvas,
    start: tuple[float, float],
    end: tuple[float, float],
    steps: int = 3,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    canvas.mousePressEvent(
        _mouse(QMouseEvent.Type.MouseButtonPress, *start, pressed=True, modifiers=modifiers)
    )
    for index in range(1, steps + 1):
        x = start[0] + (end[0] - start[0]) * index / steps
        y = start[1] + (end[1] - start[1]) * index / steps
        canvas.mouseMoveEvent(_mouse(QMouseEvent.Type.MouseMove, x, y, pressed=True))
    canvas.mouseReleaseEvent(
        _mouse(QMouseEvent.Type.MouseButtonRelease, *end, pressed=True, modifiers=modifiers)
    )


@pytest.fixture()
def canvas(qapp, tmp_path) -> mrd.PageCanvas:
    widget = mrd.PageCanvas()
    widget.resize(500, 700)
    assert widget.load_page(_page(tmp_path / "page.png"))
    return widget


# ----------------------------------------------------------------------
# 模型 / 引擎：valign 语义与兼容
# ----------------------------------------------------------------------
def test_valign_default_and_serialization(tmp_path) -> None:
    """旧预设/旧构造缺省 valign='top'，非法值被校验拒绝。"""
    assert TextRegion(x=0, y=0, w=10, h=10, text="字").valign == "top"
    old = {"x": 0, "y": 0, "w": 10, "h": 10, "text": "字"}
    assert TextRegion(**old).valign == "top"

    params = HandwritingParams(
        font_path=_font(),
        background_path=_page(tmp_path / "bg.png"),
        text="正文",
        regions=[TextRegion(x=1, y=2, w=30, h=30, text="签名", valign="bottom")],
    )
    params.validate()
    restored = HandwritingParams.from_dict(params.to_dict())
    assert restored.regions[0].valign == "bottom"

    bad = HandwritingParams.from_dict(params.to_dict())
    bad.regions[0].valign = "middle"
    with pytest.raises(HandwritingParams.ValidationError, match="纵向对齐方式"):
        bad.validate()


def test_bottom_align_helpers() -> None:
    """贴底偏移只下移不裁首行；空掩码不产生位移。"""
    mask = np.zeros((50, 20), dtype=bool)
    assert _bottom_align_shift(mask, 40) == 0
    mask[10:15, :] = True
    assert _bottom_align_shift(mask, 40) == 25  # 14 -> 39
    assert _bottom_align_shift(mask, 10) == 0   # 首行已超过框高，不再下移

    shifted = _shift_mask_down(mask, 25, 40)
    assert shifted.shape == (40, 20)
    assert np.array_equal(np.flatnonzero(shifted.any(axis=1)), np.array([35, 36, 37, 38, 39]))
    assert _shift_mask_down(mask, 0, 10).shape == (10, 20)


def test_baseline_region_ink_sticks_to_bottom(tmp_path) -> None:
    """横线区域（valign=bottom）的墨迹底边贴住框底，默认区域仍从框顶起笔。"""
    bg = _page(tmp_path / "bg.png", (400, 300))
    box = (40, 40, 220, 90)
    base = HandwritingParams(
        font_path=_font(),
        background_path=bg,
        font_size=30,
        line_spacing=40,
        word_spacing=5,
    )
    top_region = TextRegion(x=box[0], y=box[1], w=box[2], h=box[3],
                            text="手写基线测试", printed=True)
    bottom_region = TextRegion(x=box[0], y=box[1], w=box[2], h=box[3],
                               text="手写基线测试", printed=True, valign="bottom")
    engine = HandwritingEngine(backend="fast", seed=11)

    p_top = HandwritingParams(**{**base.to_dict(), "regions": [top_region]})
    p_top.validate(require_text=False)
    p_bottom = HandwritingParams(**{**base.to_dict(), "regions": [bottom_region]})
    p_bottom.validate(require_text=False)
    img_top = engine.render_preview(p_top)
    img_bottom = engine.render_preview(p_bottom)

    ink_top = np.asarray(img_top.convert("L")) < 128
    ink_bottom = np.asarray(img_bottom.convert("L")) < 128
    assert ink_top.any() and ink_bottom.any()
    y_top = np.nonzero(ink_top[box[1]:box[1] + box[3], box[0]:box[0] + box[2]])[0].max() + box[1]
    y_bottom = (
        np.nonzero(ink_bottom[box[1]:box[1] + box[3], box[0]:box[0] + box[2]])[0].max()
        + box[1]
    )
    assert y_bottom > y_top + 20
    assert abs(y_bottom - (box[1] + box[3] - 1)) <= 4


# ----------------------------------------------------------------------
# PageCanvas：坐标、交互与调色板
# ----------------------------------------------------------------------
def test_canvas_page_size_is_original_pixels(canvas: mrd.PageCanvas) -> None:
    assert canvas._page_size == (1000, 1400)


def test_box_drag_uses_page_coordinates(canvas: mrd.PageCanvas) -> None:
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
    assert item["color"] == mrd.MANUAL_PALETTE[0]


def test_line_drag_uses_baseline_and_height(canvas: mrd.PageCanvas) -> None:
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


def test_drag_inside_item_moves_it(canvas: mrd.PageCanvas) -> None:
    view = canvas._view_rect()
    _drag(canvas, (view.x() + 40, view.y() + 50), (view.x() + 240, view.y() + 250))
    before = canvas.items()[0]
    _drag(canvas, (view.x() + 100, view.y() + 100), (view.x() + 140, view.y() + 130))
    after = canvas.items()[0]
    assert len(canvas.items()) == 1
    assert after["w"] == before["w"] and after["h"] == before["h"]
    assert after["x"] > before["x"] and after["y"] > before["y"]


def test_shift_drag_inside_item_creates_new(canvas: mrd.PageCanvas) -> None:
    view = canvas._view_rect()
    _drag(canvas, (view.x() + 40, view.y() + 50), (view.x() + 240, view.y() + 250))
    _drag(canvas, (view.x() + 100, view.y() + 100), (view.x() + 180, view.y() + 180),
          modifiers=Qt.KeyboardModifier.ShiftModifier)
    assert len(canvas.items()) == 2
    assert canvas.items()[0]["color"] != canvas.items()[1]["color"]


def test_color_not_reused_after_deleting_middle_item(canvas: mrd.PageCanvas) -> None:
    """删掉中间的框后再画，颜色应取尚未使用的颜色，避免撞色。"""
    view = canvas._view_rect()
    for i in range(3):
        x = 10 + i * 90
        _drag(canvas, (view.x() + x, view.y() + 40), (view.x() + x + 60, view.y() + 140))
    colors = [item["color"] for item in canvas.items()]
    assert len(set(colors)) == 3

    canvas.select(1)
    canvas.remove_selected()
    _drag(canvas, (view.x() + 270, view.y() + 40), (view.x() + 330, view.y() + 140))
    final_colors = [item["color"] for item in canvas.items()]
    assert len(final_colors) == 3
    assert len(set(final_colors)) == 3


def test_tiny_drag_is_ignored(canvas: mrd.PageCanvas) -> None:
    view = canvas._view_rect()
    _drag(canvas, (view.x() + 40, view.y() + 40), (view.x() + 41, view.y() + 41))
    assert canvas.items() == []


def test_remove_selected_and_undo(canvas: mrd.PageCanvas) -> None:
    view = canvas._view_rect()
    _drag(canvas, (view.x() + 40, view.y() + 50), (view.x() + 240, view.y() + 250))
    _drag(canvas, (view.x() + 260, view.y() + 50), (view.x() + 400, view.y() + 250))
    canvas.undo()
    assert len(canvas.items()) == 1
    canvas.select(0)
    canvas.remove_selected()
    assert canvas.items() == []


def test_zoom_changes_size_and_mapping(canvas: mrd.PageCanvas) -> None:
    before = canvas.to_page(QPointF(100, 100))
    canvas.set_zoom(canvas.zoom() * 2)
    assert canvas.width() > 500
    after = canvas.to_page(QPointF(100, 100))
    assert after.x() == pytest.approx(before.x() / 2, abs=2)
    canvas.set_zoom(100.0)  # 超大底图也受最大边长钳制
    assert canvas.width() <= mrd._MAX_CANVAS_SIDE
    assert canvas.height() <= mrd._MAX_CANVAS_SIDE


# ----------------------------------------------------------------------
# ManualRegionDialog：适应窗口、一框一段、行与标注同步
# ----------------------------------------------------------------------
def test_manual_dialog_roundtrip(qapp, tmp_path) -> None:
    path = _page(tmp_path / "page.png")
    dlg = mrd.ManualRegionDialog(page_path=path, line_height=72)
    dlg.resize(980, 780)
    dlg.show()
    qapp.processEvents()
    view = dlg.canvas._view_rect()
    _drag(dlg.canvas, (view.x() + 40, view.y() + 50), (view.x() + 240, view.y() + 200))
    dlg.btn_line.click()
    _drag(dlg.canvas, (view.x() + 40, view.y() + 300), (view.x() + 300, view.y() + 300))
    assert len(dlg._row_edits()) == 2
    dlg._row_edits()[0].setText("第一段文字")
    dlg._row_edits()[1].setText("签名")
    qapp.processEvents()

    items = dlg.items
    assert [item["text"] for item in items] == ["第一段文字", "签名"]
    assert [item["kind"] for item in items] == ["box", "line"]
    assert items[0]["color"] != items[1]["color"]
    assert items[1]["h"] == 72
    dlg.close()


def test_dialog_refresh_rows_after_delete(qapp, tmp_path) -> None:
    """删除框后右侧输入行与 items 一一对应，不会写到错误的行。"""
    dlg = mrd.ManualRegionDialog(page_path=_page(tmp_path / "page.png"))
    view = dlg.canvas._view_rect()
    _drag(dlg.canvas, (view.x() + 40, view.y() + 50), (view.x() + 240, view.y() + 200))
    _drag(dlg.canvas, (view.x() + 260, view.y() + 50), (view.x() + 400, view.y() + 200))
    dlg._row_edits()[0].setText("第一框")
    dlg._row_edits()[1].setText("第二框")
    dlg.canvas.select(0)
    dlg.canvas.remove_selected()
    qapp.processEvents()
    assert len(dlg._row_edits()) == 1
    assert dlg._row_edits()[0].text() == "第二框"
    dlg._row_edits()[0].setText("修改后的第二框")
    assert dlg.items[0]["text"] == "修改后的第二框"
    dlg.close()


# ----------------------------------------------------------------------
# MainWindow 集成：替换语义、自动区域共存、色块、状态清理
# ----------------------------------------------------------------------
@pytest.fixture()
def window(qapp, tmp_path) -> MainWindow:
    win = MainWindow(out_dir=tmp_path / "out")
    bg = tmp_path / "bg.png"
    Image.new("RGB", (600, 400), "white").save(bg)
    win._ui.lineEdit.setText(_font())
    win._ui.lineEdit_2.setText(str(bg))
    win._win_tmp = tmp_path
    return win


class _FakeDialog:
    """替换对话框但不绕过主窗口的落地逻辑。"""

    last_instance: "_FakeDialog | None" = None
    next_items: list[dict] | None = []

    result = QDialog.DialogCode.Accepted

    def __init__(self, parent=None, **kwargs) -> None:
        self.kwargs = kwargs
        _FakeDialog.last_instance = self

    def exec(self):
        return self.result

    @property
    def items(self) -> list[dict]:
        # next_items=None 表示「不改动直接确定」：回传打开时收到的 items
        if _FakeDialog.next_items is None:
            return list(self.kwargs.get("items") or [])
        return list(_FakeDialog.next_items)


def _plain_items(items: list[dict]) -> list[dict]:
    """去掉仅供主窗口继承字段的 _source 引用，便于断言对话框可见字段。"""
    return [{k: v for k, v in item.items() if k != "_source"} for item in items]


@pytest.fixture()
def fake_dialog(monkeypatch):
    _FakeDialog.next_items = []
    _FakeDialog.result = QDialog.DialogCode.Accepted
    _FakeDialog.last_instance = None
    monkeypatch.setattr(mrd, "ManualRegionDialog", _FakeDialog)
    return _FakeDialog


def test_main_window_applies_manual_regions(window, fake_dialog) -> None:
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
         "text": "第一框", "color": "#1f6feb"},
        {"kind": "line", "x": 20, "y": 150, "w": 220, "h": 60,
         "text": "签名", "color": "#c62828"},
    ]
    window._ui.btn_manual_regions.click()
    assert len(window._regions) == 2
    first, second = window._regions
    assert (first.text, first.color, first.valign, first.page) == ("第一框", "#1f6feb", "top", 1)
    assert (second.text, second.color, second.valign, second.page) == ("签名", "#c62828", "bottom", 1)
    assert fake_dialog.last_instance.kwargs["items"] == []
    assert fake_dialog.last_instance.kwargs["line_height"] >= 24
    assert window._ui.region_list.item(0).icon().isNull() is False
    assert "#1f6feb" in window._ui.region_list.item(0).toolTip()
    assert "横线" in window._ui.region_list.item(1).toolTip()


def test_manual_edit_replaces_only_manual_regions(window, fake_dialog) -> None:
    """再次打开恢复上次手动标注；替换时保留文档自动识别出的区域。"""
    auto = TextRegion(x=300, y=20, w=100, h=60, text="自动识别", role_id=2, highlight="yellow")
    window._regions.append(auto)
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
         "text": "旧手动", "color": "#1f6feb"},
    ]
    window._ui.btn_manual_regions.click()
    assert fake_dialog.last_instance.kwargs["items"] == []

    fake_dialog.next_items = [
        {"kind": "line", "x": 40, "y": 90, "w": 180, "h": 60,
         "text": "新手动", "color": "#2e7d32"},
    ]
    window._ui.btn_manual_regions.click()
    restored = fake_dialog.last_instance.kwargs["items"]
    assert _plain_items(restored) == [{
        "kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
        "text": "旧手动", "color": "#1f6feb",
    }]
    assert [r.text for r in window._regions] == ["自动识别", "新手动"]
    assert window._regions[0] is auto
    assert window._regions[1].valign == "bottom"

    # 清空本页手动标注也不应影响自动区域
    fake_dialog.next_items = []
    window._ui.btn_manual_regions.click()
    assert window._regions == [auto]


def test_manual_state_reset_on_clear_and_background_change(window, fake_dialog, monkeypatch) -> None:
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
         "text": "手写", "color": "#1f6feb"},
    ]
    window._ui.btn_manual_regions.click()
    assert len(window._manual_regions) == 1
    window._clear_regions()
    assert len(window._manual_regions) == 0

    window._ui.btn_manual_regions.click()
    assert len(window._manual_regions) == 1
    other = window._win_tmp / "other.png"
    Image.new("RGB", (300, 200), "white").save(other)
    # 通过统一背景请求切换背景：旧手动标注应失效
    from handwritesim.gui.background_dialog import BackgroundRequest
    window._apply_background_request(
        BackgroundRequest(kind="image", path=str(other), label="other.png")
    )
    assert len(window._manual_regions) == 0


def test_manual_regions_use_current_doc_page_background(window, fake_dialog) -> None:
    """多页文档底图翻到第 2 页时，手动框选必须显示第 2 页而不是首页。"""
    page1 = window._win_tmp / "p1.png"
    page2 = window._win_tmp / "p2.png"
    Image.new("RGB", (600, 400), "white").save(page1)
    Image.new("RGB", (600, 400), "#eeeeee").save(page2)
    window._doc_pages = [str(page1), str(page2)]
    window._preview_index = 1
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
         "text": "第二页手写", "color": "#1f6feb"},
    ]
    window._ui.btn_manual_regions.click()
    assert fake_dialog.last_instance.kwargs["page_path"] == str(page2)
    assert len(window._regions) == 1
    assert window._regions[0].page == 2


def test_downsample_preview_preserves_valign(window) -> None:
    """大背景降采样重建 TextRegion 时必须保留 valign，否则预览与导出不一致。"""
    window._preview_max_width = 100  # 强制进入降采样路径（当前背景宽 600）
    params = HandwritingParams(
        font_path=_font(),
        background_path=window._ui.lineEdit_2.text(),
        regions=[TextRegion(x=20, y=30, w=200, h=60, text="签名",
                            color="#c62828", valign="bottom")],
    )
    preview = window._downsample_preview(params)
    assert len(preview.regions) == 1
    assert preview.regions[0].valign == "bottom"
    assert preview.regions[0].color == "#c62828"


def test_main_window_baseline_region_renders(window, fake_dialog) -> None:
    """主窗口落地 → collect_params → 引擎渲染全链路：横线墨迹贴住框底基线。"""
    fake_dialog.next_items = [
        {"kind": "line", "x": 40, "y": 100, "w": 220, "h": 70,
         "text": "手写基线", "color": "#c62828"},
    ]
    window._ui.btn_manual_regions.click()
    params = window.collect_params()
    params.validate(require_text=False)
    img = HandwritingEngine(backend="fast", seed=5).render_preview(params)
    # #c62828 的红墨：R 明显高于 B；取该色墨迹的纵坐标范围
    arr = np.asarray(img.convert("RGB"))
    red_ink = (arr[:, :, 0].astype(int) - arr[:, :, 2].astype(int) > 60) & (arr[:, :, 0] < 230)
    assert red_ink.any()
    ys, xs = np.nonzero(red_ink)
    assert 40 <= xs.min() and xs.max() <= 260 + 20
    assert abs(ys.max() - (100 + 70 - 1)) <= 12


def test_empty_text_items_do_not_replace_existing(window, fake_dialog, monkeypatch) -> None:
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
         "text": "已有", "color": "#1f6feb"},
    ]
    window._ui.btn_manual_regions.click()
    info_calls: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: info_calls.append(str(a[-1])))
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80, "text": "", "color": "#1f6feb"},
    ]
    window._ui.btn_manual_regions.click()
    assert [r.text for r in window._regions] == ["已有"]
    assert info_calls


# ----------------------------------------------------------------------
# 独立复核补测：混排分层、墨迹后处理、状态一致性与 Qt 边界
# ----------------------------------------------------------------------
def test_baseline_mixed_layers_stay_aligned(tmp_path) -> None:
    """混排多 Run 分层时，所有层共用同一贴底偏移，不会发生层间错位。"""
    bg = _page(tmp_path / "bg.png", (400, 300))
    params = HandwritingParams(
        font_path=_font(),
        background_path=bg,
        font_size=28,
        line_spacing=40,
        word_spacing=4,
        roles=[
            HandwritingRole(id=0),
            HandwritingRole(id=1, name="打印体", printed=True, color="#1f6feb"),
            HandwritingRole(id=2, name="手写角色1", color="#c62828"),
        ],
        regions=[
            TextRegion(
                x=40, y=40, w=280, h=90, valign="bottom",
                paragraphs=[Paragraph(runs=[
                    TextRun(text="打印", role_id=1),
                    TextRun(text="手写", role_id=2),
                ])],
            )
        ],
    )
    params.validate(require_text=False)
    img = HandwritingEngine(backend="fast", seed=13).render_preview(params)
    arr = np.asarray(img.convert("RGB")).astype(int)
    blue_ink = (arr[:, :, 2] - arr[:, :, 0] > 60) & (arr[:, :, 2] < 250)
    red_ink = (arr[:, :, 0] - arr[:, :, 2] > 60) & (arr[:, :, 0] < 230)
    assert blue_ink.any() and red_ink.any()
    y_blue = np.nonzero(blue_ink)[0].max()
    y_red = np.nonzero(red_ink)[0].max()
    baseline = 40 + 90 - 1
    assert abs(y_blue - baseline) <= 6
    assert abs(y_red - baseline) <= 6
    assert abs(y_blue - y_red) <= 6


def test_baseline_with_ink_effects(tmp_path) -> None:
    """开启墨迹后处理时基线区域仍贴底，alpha 窗口不越界。"""
    bg = _page(tmp_path / "bg.png", (400, 300))
    params = HandwritingParams(
        font_path=_font(),
        background_path=bg,
        font_size=30,
        line_spacing=40,
        ink=InkParams(enabled=True, elasticity=0.5, density_jitter=0.2,
                      dry_brush_probability=0.4, dry_brush_min_opacity=0.6),
        regions=[TextRegion(x=40, y=40, w=220, h=90, text="飞白基线",
                            printed=True, valign="bottom")],
    )
    params.validate(require_text=False)
    img = HandwritingEngine(backend="fast", seed=17).render_preview(params)
    ink = np.asarray(img.convert("L")) < 170
    assert ink.any()
    ys = np.nonzero(ink[40:130, 40:260])[0]
    assert ys.size
    assert abs((ys.max() + 40) - (40 + 90 - 1)) <= 8


def test_dialog_cancel_does_not_change_regions(window, fake_dialog) -> None:
    """取消手动框选窗口不应留下任何区域或跟踪状态。"""
    fake_dialog.result = QDialog.DialogCode.Rejected
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
         "text": "取消", "color": "#1f6feb"},
    ]
    window._ui.btn_manual_regions.click()
    assert window._regions == []
    assert len(window._manual_regions) == 0


def test_delete_and_edit_single_manual_region_reflects_on_reopen(
    window, fake_dialog, monkeypatch
) -> None:
    """列表里单独删除 / 双击编辑手动区域后，再次打开对话框的状态同步。"""
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
         "text": "甲", "color": "#1f6feb"},
        {"kind": "box", "x": 20, "y": 130, "w": 200, "h": 80,
         "text": "乙", "color": "#c62828"},
    ]
    window._ui.btn_manual_regions.click()
    assert [r.text for r in window._regions] == ["甲", "乙"]

    # 单独删除第一个区域（弱引用应随之失效，不会在重开时复活）
    window._ui.region_list.setCurrentRow(0)
    window._delete_selected_region()
    assert [r.text for r in window._regions] == ["乙"]
    assert len(window._manual_regions) == 1
    fake_dialog.next_items = []
    window._ui.btn_manual_regions.click()
    assert _plain_items(fake_dialog.last_instance.kwargs["items"]) == [
        {"kind": "box", "x": 20, "y": 130, "w": 200, "h": 80,
         "text": "乙", "color": "#c62828"},
    ]

    # 双击编辑保留颜色与文字，并重开同步
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 130, "w": 200, "h": 80,
         "text": "乙改", "color": "#c62828"},
    ]
    window._ui.btn_manual_regions.click()
    captured: dict = {}

    class _EditDialog:
        def __init__(self, parent=None, **kwargs) -> None:
            captured.update(kwargs)

        def exec(self):
            return QDialog.DialogCode.Accepted

        region_text = "乙编辑后"
        region_role_id = 0
        region_printed = False
        region_font_path = ""
        region_font_size = 0
        region_page = 1
        region_align = "left"
        region_indent_em = 0.0
        region_paragraphs = None
        region_word_spacing = None
        region_line_spacing = None
        region_font_size_sigma = None
        region_word_spacing_sigma = None
        region_line_spacing_sigma = None
        region_perturb_x_sigma = None
        region_perturb_y_sigma = None
        region_perturb_theta_sigma = None
        region_miswrite_rate = None
        region_miswrite_strikeout_style = None
        region_color = "#2e7d32"
        region_margin_top = None
        region_margin_bottom = None
        region_margin_left = None
        region_margin_right = None

    monkeypatch.setattr("handwritesim.gui.main_window.RegionDialog", _EditDialog)
    window._edit_region(window._ui.region_list.item(0))
    assert captured["color"] == "#c62828"
    assert window._regions[0].text == "乙编辑后"
    assert window._regions[0].color == "#2e7d32"
    fake_dialog.next_items = []
    window._ui.btn_manual_regions.click()
    assert fake_dialog.last_instance.kwargs["items"][0]["text"] == "乙编辑后"
    assert fake_dialog.last_instance.kwargs["items"][0]["color"] == "#2e7d32"


def test_manual_reopen_inherits_per_region_overrides(window, fake_dialog) -> None:
    """重开手动框选直接确定 / 移动 / 删除后，逐区域参数不得丢失或错配。"""
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
         "text": "甲", "color": "#1f6feb"},
        {"kind": "line", "x": 20, "y": 130, "w": 200, "h": 60,
         "text": "乙", "color": "#c62828"},
    ]
    window._ui.btn_manual_regions.click()
    first, second = window._regions
    first.font_size = 48
    first.margin_top = 12
    first.margin_bottom = 8
    first.margin_left = 6
    first.margin_right = 7
    first.role_id = 1
    first.printed = True
    first.font_path = r"C:\Windows\Fonts\simsun.ttc"
    first.word_spacing = 9
    first.line_spacing = 52
    first.font_size_sigma = 3
    first.word_spacing_sigma = 1
    first.line_spacing_sigma = 2
    first.perturb_x_sigma = 4
    first.perturb_y_sigma = 5
    first.perturb_theta_sigma = 1.5
    first.miswrite_rate = 0.2
    first.miswrite_strikeout_style = "slash"
    first.align = "center"
    first.indent_em = 2.0
    first.paragraphs = [Paragraph(text="甲", align="center", first_line_indent=10)]
    second.font_size = 20
    second.role_id = 2
    second.margin_left = 4

    # 重开对话框不改动直接确定：字段必须原样继承
    fake_dialog.next_items = None
    window._ui.btn_manual_regions.click()
    assert [r.text for r in window._regions] == ["甲", "乙"]
    reopened, reopened_line = window._regions
    assert (reopened.font_size, reopened.margin_top, reopened.margin_bottom) == (48, 12, 8)
    assert (reopened.margin_left, reopened.margin_right, reopened.role_id) == (6, 7, 1)
    assert reopened.printed is True
    assert reopened.font_path == r"C:\Windows\Fonts\simsun.ttc"
    assert (reopened.word_spacing, reopened.line_spacing) == (9, 52)
    assert (reopened.font_size_sigma, reopened.word_spacing_sigma, reopened.line_spacing_sigma) == (3, 1, 2)
    assert (reopened.perturb_x_sigma, reopened.perturb_y_sigma, reopened.perturb_theta_sigma) == (4, 5, 1.5)
    assert (reopened.miswrite_rate, reopened.miswrite_strikeout_style) == (0.2, "slash")
    assert (reopened.align, reopened.indent_em) == ("center", 2.0)
    assert reopened.paragraphs == first.paragraphs
    assert reopened.paragraphs is not first.paragraphs
    assert reopened_line.valign == "bottom"
    assert (reopened_line.font_size, reopened_line.role_id, reopened_line.margin_left) == (20, 2, 4)

    # 移动第一个框并改字：坐标/文字更新，逐区域参数仍随该框继承
    restored = fake_dialog.last_instance.kwargs["items"]
    moved = []
    for item in restored:
        item = dict(item)
        if item["text"] == "甲":
            item.update({"x": 80, "y": 60, "text": "甲改"})
        moved.append(item)
    fake_dialog.next_items = moved
    window._ui.btn_manual_regions.click()
    moved_region = window._regions[0]
    assert (moved_region.x, moved_region.y, moved_region.text) == (80, 60, "甲改")
    assert (moved_region.font_size, moved_region.margin_top, moved_region.role_id) == (48, 12, 1)

    # 删除第一个框：剩下的框继承自己的字段，不能按序号错拿到被删框的 48/1
    restored = fake_dialog.last_instance.kwargs["items"]
    fake_dialog.next_items = [dict(item) for item in restored if item["text"] == "乙"]
    window._ui.btn_manual_regions.click()
    assert [r.text for r in window._regions] == ["乙"]
    kept = window._regions[0]
    assert (kept.font_size, kept.role_id, kept.margin_left) == (20, 2, 4)
    assert kept.valign == "bottom"

    # 新增框（无 _source）：走默认值，不继承任何旧框参数
    restored = fake_dialog.last_instance.kwargs["items"]
    fake_dialog.next_items = [dict(item) for item in restored] + [
        {"kind": "box", "x": 10, "y": 10, "w": 60, "h": 40,
         "text": "新", "color": "#ef6c00"},
    ]
    window._ui.btn_manual_regions.click()
    fresh = window._regions[-1]
    assert fresh.text == "新"
    assert (fresh.font_size, fresh.margin_top, fresh.role_id) == (0, None, 0)
    assert fresh.printed is False
    assert fresh.paragraphs is None


def test_real_dialog_preserves_source_on_move(qapp, tmp_path) -> None:
    """真实对话框移动已有标注后 _source 仍在，主窗口可据此继承逐区域参数。"""
    source = TextRegion(
        x=100, y=100, w=200, h=80, text="甲", color="#1f6feb",
        font_size=48, margin_top=12, role_id=1,
    )
    dlg = mrd.ManualRegionDialog(
        page_path=_page(tmp_path / "page.png"),
        items=[{
            "kind": "box", "x": 100, "y": 100, "w": 200, "h": 80,
            "text": "甲", "color": "#1f6feb", "_source": source,
        }],
    )
    dlg.resize(980, 780)
    dlg.show()
    qapp.processEvents()
    rect = dlg.canvas._map_rect(100, 100, 200, 80)
    cx, cy = rect.center().x(), rect.center().y()
    _drag(dlg.canvas, (cx, cy), (cx + 40, cy + 30))
    qapp.processEvents()
    items = dlg.items
    assert len(items) == 1
    assert items[0]["_source"] is source
    assert (items[0]["x"], items[0]["y"]) != (100, 100)
    assert items[0]["text"] == "甲"
    dlg.close()


def test_preset_background_switch_drops_manual_regions(window, fake_dialog, tmp_path) -> None:
    """预设回填换背景时旧手动标注必须失效，自动识别区域保留；同背景不清。"""
    auto = TextRegion(x=300, y=20, w=100, h=60, text="自动识别", role_id=2, highlight="yellow")
    window._regions.append(auto)
    fake_dialog.next_items = [
        {"kind": "box", "x": 20, "y": 30, "w": 200, "h": 80,
         "text": "旧手动", "color": "#1f6feb"},
    ]
    window._ui.btn_manual_regions.click()
    assert len(window._manual_regions) == 1
    assert [r.text for r in window._regions] == ["自动识别", "旧手动"]

    # 预设回填到新背景：旧手动标注移除并清空跟踪，自动区域原样保留
    bg2 = tmp_path / "bg2.png"
    Image.new("RGB", (800, 500), "white").save(bg2)
    window.apply_params(HandwritingParams(background_path=str(bg2), background_dpi=200))
    assert window._ui.lineEdit_2.text() == str(bg2)
    assert len(window._manual_regions) == 0
    assert window._regions == [auto]
    assert window._ui.region_list.count() == 1

    # 重开手动框选不会带回旧背景坐标
    fake_dialog.next_items = None
    window._ui.btn_manual_regions.click()
    assert fake_dialog.last_instance.kwargs["items"] == []
    assert window._regions == [auto]

    # 预设背景与当前相同：不得误清手动标注
    fake_dialog.next_items = [
        {"kind": "box", "x": 30, "y": 40, "w": 150, "h": 70,
         "text": "保留", "color": "#2e7d32"},
    ]
    window._ui.btn_manual_regions.click()
    window.apply_params(HandwritingParams(background_path=str(bg2), background_dpi=200))
    assert len(window._manual_regions) == 1
    assert [r.text for r in window._regions] == ["自动识别", "保留"]


def test_context_menu_delete_uses_qt6_coords(canvas: mrd.PageCanvas, monkeypatch) -> None:
    """右键删除走 Qt6 坐标接口，不抛异常且只删命中的标注。"""
    view = canvas._view_rect()
    _drag(canvas, (view.x() + 40, view.y() + 50), (view.x() + 240, view.y() + 200))
    _drag(canvas, (view.x() + 260, view.y() + 50), (view.x() + 400, view.y() + 200))
    class _FakeMenu:
        def __init__(self, parent=None) -> None:
            self._actions: list[object] = []

        def addAction(self, text: str) -> object:
            action = object()
            self._actions.append(action)
            return action

        def exec(self, pos) -> object:
            assert isinstance(pos, QPoint)
            return self._actions[0]

    monkeypatch.setattr(QtWidgets, "QMenu", _FakeMenu)
    event = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse,
        QPoint(round(view.x() + 100), round(view.y() + 100)),
        QPoint(round(view.x() + 100), round(view.y() + 100)),
    )
    canvas.contextMenuEvent(event)
    assert len(canvas.items()) == 1
    assert canvas.items()[0]["x"] > 200


def test_scroll_viewport_does_not_shift_canvas_mapping(qapp, tmp_path) -> None:
    """画布放进 QScrollArea 滚动后，局部鼠标坐标到原图像素的映射保持不变。"""
    canvas = mrd.PageCanvas()
    canvas.resize(500, 700)
    assert canvas.load_page(_page(tmp_path / "page.png"))
    scroll = QScrollArea()
    scroll.setWidget(canvas)
    scroll.resize(300, 400)
    scroll.show()
    qapp.processEvents()
    before = canvas.to_page(QPointF(100, 100))
    scroll.horizontalScrollBar().setValue(80)
    scroll.verticalScrollBar().setValue(60)
    qapp.processEvents()
    after = canvas.to_page(QPointF(100, 100))
    assert after == before
    scroll.close()


def test_malformed_items_are_clamped_safely(window, fake_dialog) -> None:
    """外部传入的越界坐标 / 非法颜色不会导致崩溃或非法参数。"""
    fake_dialog.next_items = [
        {"kind": "box", "x": 9999, "y": -50, "w": 9999, "h": 0,
         "text": "越界", "color": "not-a-color"},
        {"kind": "line", "x": "oops", "y": None, "w": "bad", "h": [],
         "text": "畸形", "color": None},
    ]
    window._ui.btn_manual_regions.click()
    assert len(window._regions) == 2
    region = window._regions[0]
    assert 0 <= region.x <= 600 and 0 <= region.y <= 400
    assert region.w >= 8 and region.h >= 8
    assert region.x + region.w <= 600 and region.y + region.h <= 400
    params = window.collect_params()
    params.validate(require_text=False)
