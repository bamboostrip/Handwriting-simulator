"""背景与底图对话框：按文件类型自动分流、结果请求与主窗口落地。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from handwritesim.gui.background_dialog import BackgroundDialog, BackgroundRequest


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def images(tmp_path: Path) -> list[str]:
    paths = []
    for i, color in enumerate(("#ffffff", "#f5f5f5", "#eeeeee")):
        path = tmp_path / f"bg_{i}.png"
        Image.new("RGB", (320, 200), color).save(path)
        paths.append(str(path))
    return paths


def _grid_page(path: Path, *, grid: bool = True, gap: int = 100) -> str:
    """合成一页"渲染好的文档页"（白底灰格线）。"""
    image = Image.new("RGB", (1240, 1754), "white")
    draw = ImageDraw.Draw(image)
    color = (115, 115, 115)
    for y in range(120, 1650, gap):
        draw.line([(120, y), (1120, y)], fill=color, width=3)
    if grid:
        for x in range(120, 1130, gap):
            draw.line([(x, 120), (x, 1650)], fill=color, width=3)
    image.save(path)
    return str(path)


def _prepare_document(dlg: BackgroundDialog, pdf: Path, pages: list[str]) -> None:
    """跳过异步渲染，直接把页面塞进模板列表（测试不依赖后台线程）。"""
    dlg.list_sources.setCurrentRow(2)
    dlg.edit_doc.setText(str(pdf))
    dlg._doc_load_timer.stop()
    dlg.populate_doc_pages(pages)


def _dialog(tmp_path: Path, **kwargs) -> BackgroundDialog:
    return BackgroundDialog(
        paper_dir=tmp_path / "papers", cache_dir=tmp_path / "cache", **kwargs
    )


def test_single_image_routes_to_image_source(qapp, tmp_path, images) -> None:
    """选 1 张图片 → 本地图片页。"""
    dlg = _dialog(tmp_path)
    dlg.route_files([images[0]])
    assert dlg._source_key() == "image"
    assert dlg.edit_image.text() == images[0]
    request = dlg.current_request()
    assert request is not None
    assert request.kind == "image" and request.path == images[0]
    assert "320×200" in request.label


def test_multiple_images_route_to_pages_source(qapp, tmp_path, images) -> None:
    """多选图片 → 多页图片（逐页背景），顺序即页序。"""
    dlg = _dialog(tmp_path)
    dlg.route_files(images)
    assert dlg._source_key() == "pages"
    assert dlg.list_pages.count() == 3
    request = dlg.current_request()
    assert request is not None
    assert request.kind == "pages"
    assert request.pages == images
    assert request.path == images[0]


def test_document_routes_to_document_source(qapp, tmp_path) -> None:
    """PDF / Word → 文档底图页；页面未载入前不可应用，载入后带模板页信息。"""
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    dlg = _dialog(tmp_path)
    dlg.route_files([str(pdf)])
    assert dlg._source_key() == "document"
    assert dlg.edit_doc.text() == str(pdf)
    dlg._doc_load_timer.stop()
    # 还没渲染出页面 → 不能应用（避免点了没反应）
    assert dlg.current_request() is None

    page = _grid_page(tmp_path / "page0.png")
    dlg.populate_doc_pages([page])
    request = dlg.current_request()
    assert request is not None
    assert request.kind == "document"
    assert request.page_sources == [1]
    assert request.pages == [page]
    assert request.doc_mode == "extract"

    dlg.radio_keep.setChecked(True)
    assert dlg.current_request().doc_mode == "keep"


def test_document_template_check_order_copy_delete(qapp, tmp_path) -> None:
    """模板页：勾选决定入选、列表顺序即页序，复制 / 删除 / 上移下移即时生效。"""
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    pages = [_grid_page(tmp_path / f"p{i}.png") for i in range(3)]
    dlg = _dialog(tmp_path)
    _prepare_document(dlg, pdf, pages)

    assert [e["source"] for e in dlg._doc_entries()] == [1, 2, 3]
    assert dlg._doc_entries()[0]["checked"] is True

    # 取消第 2 页勾选 → 不参与模板
    dlg.list_doc_pages.item(1).setCheckState(Qt.CheckState.Unchecked)
    request = dlg.current_request()
    assert request.page_sources == [1, 3]
    assert request.pages == [pages[0], pages[2]]
    assert "已选部分页" in request.label

    # 复制第 1 页到其后 → 源页 1 出现两次，顺序 1,1,3
    dlg._select_only(0)
    dlg._copy_doc_page()
    assert [e["source"] for e in dlg._doc_entries()] == [1, 1, 2, 3]

    # 下移复制出来的那页（第 2 行）→ 1,2,1,3
    dlg._select_only(1)
    dlg._move_doc_page(1)
    assert [e["source"] for e in dlg._doc_entries()] == [1, 2, 1, 3]

    # 删除当前页（刚下移的复制页，源第 1 页）→ 1,2,3
    dlg._delete_doc_page()
    assert [e["source"] for e in dlg._doc_entries()] == [1, 2, 3]

    # 全不选 / 全选
    dlg._set_all_doc_pages(False)
    assert dlg.current_request() is None
    dlg._set_all_doc_pages(True)
    assert dlg.current_request().page_sources == [1, 2, 3]


def test_document_template_restores_previous_order(qapp, tmp_path) -> None:
    """再次打开窗口时按上次的勾选与顺序恢复（source 映射到重新渲染的页面）。"""
    pages = [_grid_page(tmp_path / f"p{i}.png") for i in range(3)]
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    dlg = _dialog(
        tmp_path,
        current_document=str(pdf),
        current_template=[
            {"path": pages[2], "source": 3},
            {"path": pages[0], "source": 1},
        ],
    )
    dlg._doc_load_timer.stop()
    dlg.populate_doc_pages(pages, dlg._initial_template)
    assert [e["source"] for e in dlg._doc_entries()] == [3, 1, 2]
    assert [e["checked"] for e in dlg._doc_entries()] == [True, True, False]
    assert dlg.current_request().page_sources == [3, 1]


def test_grid_detection_drives_layout_and_regions(qapp, tmp_path) -> None:
    """识别方格 → 排版建议（字号 / 行距 / 边距）与逐格区域两套结果。"""
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    page = _grid_page(tmp_path / "grid.png", grid=True)
    dlg = _dialog(tmp_path)
    _prepare_document(dlg, pdf, [page])

    dlg._select_only(0)
    dlg._detect_current_page()
    result = dlg._grid_results[page]
    assert result.kind == "grid"
    assert result.cell_w == pytest.approx(100, abs=6)

    # 默认用途：校准排版
    request = dlg.current_request()
    assert request.layout is not None
    assert request.layout["font_size"] > 0
    assert "left_margin" in request.layout
    assert request.doc_mode == "extract"

    # 切到「生成文字区域」：强制保留完整底图，区域数与格数一致
    dlg.radio_use_regions.setChecked(True)
    assert dlg.radio_keep.isChecked() is True
    assert dlg.radio_extract.isEnabled() is False
    request = dlg.current_request()
    assert request.doc_mode == "keep"
    assert len(request.regions) == result.cell_count
    assert all(region.page == 1 for region in request.regions)
    summary = dlg.label_grid_summary.text()
    assert "区域" in summary and "每格一个" in summary


def test_grid_param_change_invalidates_results(qapp, tmp_path) -> None:
    """调参数后旧识别结果作废，需重新识别。"""
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    page = _grid_page(tmp_path / "grid.png")
    dlg = _dialog(tmp_path)
    _prepare_document(dlg, pdf, [page])
    dlg._detect_current_page()
    assert dlg._grid_results

    dlg.spin_grid_gap.setValue(60)
    assert dlg._grid_results == {}
    assert "重新识别" in dlg.label_grid_summary.text()

    dlg._detect_current_page()
    assert dlg._grid_results


def test_regions_mode_requires_detection(qapp, tmp_path, monkeypatch) -> None:
    """选「生成文字区域」但没识别过 → 应用时拦下并提示。"""
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    page = _grid_page(tmp_path / "grid.png")
    dlg = _dialog(tmp_path)
    _prepare_document(dlg, pdf, [page])
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *args, **kwargs: warnings.append(str(args[2]))),
    )
    dlg.radio_use_regions.setChecked(True)
    dlg._on_accept()
    assert warnings and "识别" in warnings[0]
    assert dlg._request.kind == "image"  # 未接受，仍为空请求


def test_unsupported_file_warns_without_state_change(qapp, tmp_path, monkeypatch) -> None:
    """不支持的扩展名：提示且不改变当前来源。"""
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *args, **kwargs: warnings.append(str(args[2]))),
    )
    dlg = _dialog(tmp_path)
    before = dlg._source_key()
    dlg.route_files([str(tmp_path / "notes.txt")])
    assert warnings and "notes.txt" in warnings[0]
    assert dlg._source_key() == before


def test_empty_selection_disables_apply(qapp, tmp_path) -> None:
    """没有可用背景时「应用」禁用，避免把空背景写回主窗口。"""
    dlg = _dialog(tmp_path)
    dlg.list_sources.setCurrentRow(0)  # 本地图片，路径为空
    assert dlg.current_request() is None
    assert dlg._btn_ok.isEnabled() is False


def test_paper_source_writes_generated_image(qapp, tmp_path) -> None:
    """空白纸张：应用时按设置生成 PNG，并返回图片请求。"""
    dlg = _dialog(tmp_path)
    dlg.list_sources.setCurrentRow(4)
    dlg.spin_width.setValue(600)
    dlg.spin_height.setValue(400)
    dlg.spin_gap.setValue(60)
    dlg._apply_paper_template("grid", 80, 40)
    dlg._on_accept()

    assert dlg.result() == int(QDialog.DialogCode.Accepted)
    request = dlg.request
    assert request.kind == "image"
    assert Path(request.path).is_file()
    with Image.open(request.path) as img:
        assert img.size == (600, 400)
    assert "空白纸张" in request.label
    assert "方格" in request.label
    # 同设置再次生成命中同一文件
    out_dir = Path(request.path).parent
    assert len(list(out_dir.glob("*.png"))) == 1


def test_gallery_lists_bundled_backgrounds(qapp, tmp_path) -> None:
    """内置素材页能扫描到仓库自带的 backgrounds/。"""
    dlg = _dialog(tmp_path)
    dlg.list_sources.setCurrentRow(3)
    assert dlg.gallery.count() > 0
    first = dlg.gallery.item(0)
    dlg.gallery.setCurrentItem(first)
    request = dlg.current_request()
    assert request is not None and Path(request.path).is_file()


# ---------------------------------------------------------------------------
# 主窗口落地：一次「应用」改变背景 / 多页底图状态
# ---------------------------------------------------------------------------
def test_main_window_applies_single_image(qapp, tmp_path, images, monkeypatch) -> None:
    from handwritesim.gui.main_window import MainWindow

    win = MainWindow(out_dir=tmp_path / "out")
    win._doc_pages = [images[0], images[1]]
    win._doc_summary = "2 页"
    win._ui.lineEdit_2.setText(images[0])

    win._apply_background_request(
        BackgroundRequest(kind="image", path=images[2], label="bg_2.png")
    )
    assert win._doc_pages is None
    assert win._ui.lineEdit_2.text() == images[2]
    assert "bg_2.png" in win._ui.lineEdit_14.text()
    assert "320×200" in win._ui.lineEdit_14.text()


def test_main_window_applies_page_sequence(qapp, tmp_path, images) -> None:
    """多页图片：写入 _doc_pages，摘要显示页数。"""
    from handwritesim.gui.main_window import MainWindow

    win = MainWindow(out_dir=tmp_path / "out")
    win._apply_background_request(
        BackgroundRequest(
            kind="pages", path=images[0], pages=images, label="3 张图片逐页 · bg_0.png"
        )
    )
    assert win._doc_pages == images
    assert win._ui.lineEdit_2.text() == images[0]
    assert "3 张图片逐页" in win._ui.lineEdit_14.text()
    # 多页状态参与渲染参数
    params = win.collect_params()
    assert params.background_pages == images


def test_main_window_manual_path_change_drops_page_sequence(qapp, tmp_path, images) -> None:
    """手动把背景改成别的路径时，多页底图状态失效（避免页序错位）。"""
    from handwritesim.gui.main_window import MainWindow

    win = MainWindow(out_dir=tmp_path / "out")
    win._apply_background_request(
        BackgroundRequest(kind="pages", path=images[0], pages=images, label="3 页")
    )
    win._ui.lineEdit_2.setText(images[2])
    assert win._doc_pages is None
    assert win.collect_params().background_pages is None


def test_main_window_applies_page_template(qapp, tmp_path) -> None:
    """模板页 + 识别区域 + 排版建议一次性落地到主窗口。"""
    from handwritesim.core import grid_detect
    from handwritesim.core.grid_detect import GridResult
    from handwritesim.gui.main_window import MainWindow

    pages = [_grid_page(tmp_path / f"t{i}.png") for i in range(2)]
    result = GridResult(
        kind="grid",
        size=(1240, 1754),
        horizontal=[120, 220, 320],
        vertical=[120, 220, 320],
        left=120,
        right=320,
        top=120,
        bottom=320,
        cell_w=100,
        cell_h=100,
    )
    regions = grid_detect.regions_from_grid(result, 1)
    win = MainWindow(out_dir=tmp_path / "out")
    request = BackgroundRequest(
        kind="document",
        path=str(tmp_path / "report.pdf"),
        pages=[pages[1], pages[0]],
        page_sources=[2, 1],
        label="report.pdf（模板 2 页）",
        doc_mode="keep",
        regions=regions,
        layout=result.layout_hint(),
    )
    win._apply_background_request(request)

    assert win._doc_pages == [pages[1], pages[0]]
    assert win._ui.lineEdit_2.text() == pages[1]
    assert "模板 2 页" in win._ui.lineEdit_14.text()
    assert [entry["source"] for entry in win._doc_template] == [2, 1]
    assert len(win._regions) == 4
    assert win._ui.region_list.count() == 4

    hint = result.layout_hint()
    assert win._ui.lineEdit_9.text() == str(hint["font_size"])
    assert win._ui.lineEdit_8.text() == str(hint["line_spacing"])
    assert win._ui.lineEdit_5.text() == str(hint["left_margin"])
    assert win.collect_params().background_pages == [pages[1], pages[0]]

    # 手动改背景路径 → 模板状态失效
    win._ui.lineEdit_2.setText(pages[0])
    assert win._doc_pages is None
    assert win._doc_template is None
