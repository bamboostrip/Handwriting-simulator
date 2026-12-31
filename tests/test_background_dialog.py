"""背景与底图窗口 + 页面模板：分流、勾选/排序/复制/删除/恢复、异步与主窗口落地。"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import QSettings

from handwritesim.core.models import TextRegion
from handwritesim.gui import background_dialog as bg_mod
from handwritesim.gui.background_dialog import (
    BackgroundDialog,
    BackgroundRequest,
    DocTemplate,
    document_request,
    raw_page_path,
    scan_backgrounds,
)

_CHECKED = QtCore.Qt.CheckState.Checked
_UNCHECKED = QtCore.Qt.CheckState.Unchecked
_USER = QtCore.Qt.ItemDataRole.UserRole


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def panel_settings(tmp_path: Path, monkeypatch) -> Path:
    import handwritesim.gui.theme as theme_module

    ini = tmp_path / "panel-settings.ini"
    monkeypatch.setattr(
        theme_module,
        "_panel_settings",
        lambda: QSettings(str(ini), QSettings.Format.IniFormat),
    )
    return ini


def _image(path: Path, color: str = "white", size=(60, 80)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return str(path)


def _region(page: int, text: str = "字", **kwargs) -> TextRegion:
    return TextRegion(x=5, y=6, w=40, h=20, text=text, page=page, **kwargs)


def _wait_until(app, condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return bool(condition())


def _items(dlg: BackgroundDialog) -> list[tuple[int, bool]]:
    result = []
    for row in range(dlg.list_doc_pages.count()):
        item = dlg.list_doc_pages.item(row)
        result.append(
            (int(item.data(_USER) or 0), item.checkState() == _CHECKED)
        )
    return result


# ---------------------------------------------------------------------------
# 纯函数：模板 → 请求
# ---------------------------------------------------------------------------
def test_document_request_remaps_pages_and_regions() -> None:
    template = DocTemplate(
        source="doc.pdf",
        pages=["p1.png", "p2.png"],
        raw_pages=["r1.png", "r2.png"],
        regions=[_region(1, "一"), _region(2, "二"), _region(2, "三")],
        selected=[2, 1, 2],
        mode="extract",
    )
    request = document_request(template)
    assert request.kind == "document"
    assert request.path == "doc.pdf"
    assert request.pages == ["p2.png", "p1.png", "p2.png"]
    assert request.page_sources == [2, 1, 2]
    # 源第 2 页在模板里出现两次：该页的两个区域各复制一份（页号 1 与 3）
    assert [r.text for r in request.regions] == ["二", "三", "一", "二", "三"]
    assert [r.page for r in request.regions] == [1, 1, 2, 3, 3]
    # 区域必须深拷贝，改请求不影响模板缓存
    assert request.regions[0] is not template.regions[1]
    assert request.dpi == 200.0
    assert "模板 3 页" in request.label
    assert request.template is not template
    assert request.template.selected == [2, 1, 2]


def test_document_request_keep_uses_raw_pages_without_regions() -> None:
    template = DocTemplate(
        source="doc.docx",
        pages=["p1.png", "p2.png"],
        raw_pages=["r1.png", "r2.png"],
        regions=[_region(1)],
        selected=[2, 1],
        mode="keep",
    )
    request = document_request(template)
    assert request.doc_mode == "keep"
    assert request.pages == ["r2.png", "r1.png"]
    assert request.regions == []
    assert "完整底图" in request.label
    assert request.template.mode == "keep"


def test_document_request_skips_out_of_range_selection() -> None:
    template = DocTemplate(
        source="doc.pdf",
        pages=["p1.png"],
        raw_pages=["r1.png"],
        regions=[],
        selected=[0, 5, 1],
    )
    request = document_request(template)
    assert request.pages == ["p1.png"]
    assert request.page_sources == [1]


def test_raw_page_path_derives_raw_sibling() -> None:
    assert raw_page_path("out/doc_0.png") == Path("out/doc_0_raw.png")


def test_scan_backgrounds_recursive_sorted_and_filters(tmp_path: Path) -> None:
    root = tmp_path / "backgrounds"
    (root / "sub").mkdir(parents=True)
    _image(root / "x.png")
    _image(root / "sub" / "y.webp")
    (root / "note.txt").write_text("x", encoding="utf-8")
    _image(root / ".hidden.png")
    found = scan_backgrounds(root)
    assert [p.relative_to(root).as_posix() for p in found] == [
        "sub/y.webp",
        "x.png",
    ]
    assert scan_backgrounds(tmp_path / "missing") == []


# ---------------------------------------------------------------------------
# 对话框：文件分流
# ---------------------------------------------------------------------------
def test_route_files_single_multi_document_and_warnings(qapp, tmp_path, monkeypatch) -> None:
    img1 = _image(tmp_path / "a.png")
    img2 = _image(tmp_path / "b.png")
    doc = tmp_path / "d.pdf"
    doc.write_bytes(b"%PDF")
    doc2 = tmp_path / "e.pdf"
    doc2.write_bytes(b"%PDF")
    other = tmp_path / "n.txt"
    other.write_text("x", encoding="utf-8")

    warnings: list[tuple] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        staticmethod(lambda *a, **k: warnings.append(a) or QtWidgets.QMessageBox.StandardButton.Ok),
    )

    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    loaded: list[str] = []
    monkeypatch.setattr(dlg, "_load_document", lambda path: loaded.append(str(path)))

    # 单张图片 → 本地图片
    dlg.route_files([img1])
    assert dlg.source_list.currentRow() == 0
    assert dlg.edit_image.text() == img1
    req = dlg.current_request()
    assert req is not None and req.kind == "image" and req.path == img1

    # 多张图片 → 多页图片（顺序即页序）
    dlg.route_files([img2, img1])
    assert dlg.source_list.currentRow() == 1
    assert dlg._page_paths() == [img2, img1]
    assert dlg.list_pages.currentRow() == 0
    assert dlg.btn_pages_remove.isEnabled() is True
    req = dlg.current_request()
    assert req is not None and req.kind == "pages" and req.pages == [img2, img1]

    # 单个文档 → 文档底图并触发加载
    dlg.route_files([str(doc)])
    assert dlg.source_list.currentRow() == 2
    assert dlg.edit_doc.text() == str(doc)
    assert loaded == [str(doc)]

    # 混合 / 多文档 / 不支持类型：只提示，不改状态
    before = (dlg.source_list.currentRow(), dlg.edit_doc.text(), dlg.edit_image.text())
    dlg.route_files([str(doc), img1])
    dlg.route_files([str(doc), str(doc2)])
    dlg.route_files([str(other)])
    dlg.route_files([])
    assert len(warnings) == 3
    assert (dlg.source_list.currentRow(), dlg.edit_doc.text(), dlg.edit_image.text()) == before
    assert loaded == [str(doc)]


# ---------------------------------------------------------------------------
# 对话框：页面模板勾选 / 排序 / 复制 / 删除 / 重置
# ---------------------------------------------------------------------------
def test_document_template_check_reorder_copy_delete_and_request(qapp, tmp_path) -> None:
    pages = [_image(tmp_path / f"p{i}.png") for i in range(1, 4)]
    raws = [_image(tmp_path / f"r{i}.png", "gray") for i in range(1, 4)]
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF")
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.set_document_pages(
        str(doc),
        pages,
        raw_pages=raws,
        regions=[_region(1, "一"), _region(3, "三")],
    )

    # 默认全选、按源页序
    assert _items(dlg) == [(1, True), (2, True), (3, True)]
    assert dlg.list_doc_pages.item(0).text() == "模板 1 · 源第 1 页"
    req = dlg.current_request()
    assert req is not None
    assert req.page_sources == [1, 2, 3]
    assert req.pages == pages
    assert [r.page for r in req.regions] == [1, 3]

    # 取消勾选第 2 页：条目保留但不再进入模板，模板编号顺延
    dlg.list_doc_pages.item(1).setCheckState(_UNCHECKED)
    assert _items(dlg) == [(1, True), (2, False), (3, True)]
    assert dlg.list_doc_pages.item(1).text() == "源第 2 页（未勾选）"
    assert dlg.list_doc_pages.item(2).text() == "模板 2 · 源第 3 页"
    req = dlg.current_request()
    assert req.page_sources == [1, 3]
    assert [r.page for r in req.regions] == [1, 2]

    # 重置：恢复全部源页按源页序勾选
    dlg._reset_doc_template()
    assert _items(dlg) == [(1, True), (2, True), (3, True)]

    # 上移 / 下移：列表顺序即模板页序
    dlg.list_doc_pages.setCurrentRow(2)
    dlg._move_doc_row(-1)
    assert _items(dlg) == [(1, True), (3, True), (2, True)]
    req = dlg.current_request()
    assert req.page_sources == [1, 3, 2]
    assert req.pages == [pages[0], pages[2], pages[1]]
    assert [r.page for r in req.regions] == [1, 2]

    # 复制：同一源页可重复使用，区域各得一份
    dlg.list_doc_pages.setCurrentRow(0)
    dlg._copy_doc_row()
    assert _items(dlg) == [(1, True), (1, True), (3, True), (2, True)]
    assert dlg.list_doc_pages.item(1).text() == "模板 2 · 源第 1 页"
    req = dlg.current_request()
    assert req.page_sources == [1, 1, 3, 2]
    assert req.pages == [pages[0], pages[0], pages[2], pages[1]]
    assert [r.page for r in req.regions] == [1, 2, 3]

    # 删除复制出来的那一项：同源页仍有勾选行时保留一条，不重复
    dlg.list_doc_pages.setCurrentRow(1)
    dlg._delete_doc_row()
    assert _items(dlg) == [(1, True), (3, True), (2, True)]

    # 编辑后的模板状态写回缓存：切走再切回仍恢复当前页序
    other_doc = tmp_path / "other.pdf"
    other_doc.write_bytes(b"%PDF")
    dlg.set_document_pages(str(other_doc), pages[:1])
    dlg.edit_doc.setText(str(doc))
    req = dlg.current_request()
    assert req is not None and req.page_sources == [1, 3, 2]

    # 全不选：不可应用；全选恢复
    dlg._set_all_doc_checked(False)
    assert dlg.current_request() is None
    assert dlg.btn_apply.isEnabled() is False
    dlg._set_all_doc_checked(True)
    assert dlg.current_request().page_sources == [1, 3, 2]

    # 预览：选中行后显示对应页面缩略图
    dlg.list_doc_pages.setCurrentRow(0)
    assert not dlg.label_doc_preview.pixmap().isNull()

    # 保留完整底图：使用原始页面、不生成区域
    dlg.radio_keep.setChecked(True)
    req = dlg.current_request()
    assert req.doc_mode == "keep"
    assert req.pages == [raws[0], raws[2], raws[1]]
    assert req.regions == []
    assert "完整底图" in req.label


def test_dialog_restores_template_selection_order_and_mode(qapp, tmp_path) -> None:
    pages = [_image(tmp_path / f"p{i}.png") for i in range(1, 4)]
    raws = [_image(tmp_path / f"r{i}.png", "gray") for i in range(1, 4)]
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF")
    template = DocTemplate(
        source=str(doc),
        pages=pages,
        raw_pages=raws,
        regions=[_region(1, "一"), _region(2, "二")],
        selected=[2, 2, 1],
        mode="keep",
        dpi=200.0,
    )
    dlg = BackgroundDialog(out_dir=tmp_path / "out", initial_template=template)
    assert dlg.source_list.currentRow() == 2
    assert dlg.edit_doc.text() == str(doc)
    assert dlg.radio_keep.isChecked() is True
    # 已选页按模板页序在前（含重复），未选源页在后
    assert _items(dlg) == [(2, True), (2, True), (1, True), (3, False)]
    assert [dlg.list_doc_pages.item(i).text() for i in range(3)] == [
        "模板 1 · 源第 2 页",
        "模板 2 · 源第 2 页",
        "模板 3 · 源第 1 页",
    ]
    req = dlg.current_request()
    assert req is not None and req.doc_mode == "keep"
    assert req.page_sources == [2, 2, 1]
    assert req.pages == [raws[1], raws[1], raws[0]]
    assert req.regions == []

    # 切回提取填空框：按模板页序重映射自动区域（源 2 → 模板 1、2；源 1 → 模板 3）
    dlg.radio_extract.setChecked(True)
    req = dlg.current_request()
    assert req.doc_mode == "extract"
    assert req.pages == [pages[1], pages[1], pages[0]]
    assert [(r.text, r.page) for r in req.regions] == [
        ("二", 1),
        ("二", 2),
        ("一", 3),
    ]


def test_restore_initial_pages_and_image(qapp, tmp_path) -> None:
    pages = [_image(tmp_path / f"m{i}.png") for i in range(1, 3)]
    dlg = BackgroundDialog(out_dir=tmp_path / "out", initial_pages=pages)
    assert dlg.source_list.currentRow() == 1
    assert dlg._page_paths() == pages

    img = _image(tmp_path / "only.png")
    dlg2 = BackgroundDialog(out_dir=tmp_path / "out", initial_path=img)
    assert dlg2.source_list.currentRow() == 0
    assert dlg2.edit_image.text() == img


# ---------------------------------------------------------------------------
# 对话框：空白纸张 / 内置素材 / 应用
# ---------------------------------------------------------------------------
def test_paper_page_request_and_apply(qapp, tmp_path) -> None:
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.source_list.setCurrentRow(4)  # 空白纸张
    dlg.paper_editor.combo_size.setCurrentIndex(1)  # A4 · 200 DPI
    req = dlg.current_request()
    assert req is not None and req.kind == "paper"
    assert req.dpi == 200.0
    assert req.paper_style is not None
    assert (req.paper_style.width, req.paper_style.height) == (1654, 2339)
    assert "空白纸张" in req.label
    assert dlg.btn_apply.isEnabled()

    dlg._on_apply()
    assert dlg.result() == QtWidgets.QDialog.DialogCode.Accepted
    assert dlg.request() is not None and dlg.request().kind == "paper"


def test_gallery_page_lists_assets_and_double_click_applies(
    qapp, tmp_path, monkeypatch
) -> None:
    root = tmp_path / "assets"
    backgrounds = root / "backgrounds"
    img1 = _image(backgrounds / "a.png")
    img2 = _image(backgrounds / "sub" / "b.png")
    monkeypatch.setattr(bg_mod, "assets_root", lambda: str(root))

    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.source_list.setCurrentRow(3)  # 内置素材：首次显示时懒加载
    assert dlg.list_gallery.count() == 2
    assert dlg.list_gallery.item(0).text() == "a"
    assert dlg.list_gallery.item(1).text() == "sub/b"
    dlg._fill_gallery_icons()
    assert not dlg.list_gallery.item(0).icon().isNull()

    dlg.list_gallery.setCurrentRow(0)
    req = dlg.current_request()
    assert req is not None and req.kind == "image" and req.path == img1
    assert "内置素材" in req.label

    dlg.list_gallery.setCurrentRow(1)
    assert dlg.current_request().path == img2

    dlg._on_gallery_double_clicked(dlg.list_gallery.item(0))
    assert dlg.result() == QtWidgets.QDialog.DialogCode.Accepted
    assert dlg.request().path == img1


def test_image_page_apply_and_invalid_path(qapp, tmp_path) -> None:
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.edit_image.setText(str(tmp_path / "missing.png"))
    assert dlg.current_request() is None
    assert dlg.btn_apply.isEnabled() is False

    img = _image(tmp_path / "ok.png")
    dlg.edit_image.setText(img)
    assert dlg.btn_apply.isEnabled() is True
    dlg._on_apply()
    assert dlg.result() == QtWidgets.QDialog.DialogCode.Accepted
    assert dlg.request().kind == "image" and dlg.request().path == img


# ---------------------------------------------------------------------------
# 异步渲染：代际 token / 过期结果 / 关闭安全
# ---------------------------------------------------------------------------
def test_async_render_discards_stale_and_close_is_non_blocking(
    qapp, tmp_path, monkeypatch
) -> None:
    page_a = _image(tmp_path / "page_a.png")
    page_b = _image(tmp_path / "page_b.png")
    page_c = _image(tmp_path / "page_c.png")
    doc_a = tmp_path / "a.pdf"
    doc_b = tmp_path / "b.pdf"
    doc_c = tmp_path / "c.pdf"
    for doc in (doc_a, doc_b, doc_c):
        doc.write_bytes(b"%PDF")

    gates = {
        "a.pdf": threading.Event(),
        "b.pdf": threading.Event(),
        "c.pdf": threading.Event(),
    }
    pages_by_name = {
        "a.pdf": [Path(page_a)],
        "b.pdf": [Path(page_b)],
        "c.pdf": [Path(page_c)],
    }

    def fake_render(path, out_dir, dpi=200, **_kwargs):
        name = Path(path).name
        assert gates[name].wait(5.0), f"{name} gate 未释放"
        return pages_by_name[name], []

    monkeypatch.setattr(
        bg_mod.doc_render, "document_to_page_images_with_regions", fake_render
    )

    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.show()

    # 开始渲染 A（阻塞）
    dlg._load_document(str(doc_a))
    worker_a = dlg._doc_worker
    assert worker_a is not None and worker_a.isRunning()
    assert dlg._doc_loading is True
    assert dlg.btn_apply.isEnabled() is False
    assert "正在渲染" in dlg.label_doc_status.text()

    # 渲染途中切到 B：A 被放弃，B 先完成
    dlg._load_document(str(doc_b))
    worker_b = dlg._doc_worker
    assert worker_b is not None and worker_b is not worker_a
    gates["b.pdf"].set()
    assert worker_b.wait(5000)
    assert _wait_until(qapp, lambda: dlg.list_doc_pages.count() == 1)
    assert dlg._doc_loading is False
    assert dlg._active_doc_template().source == str(doc_b)
    assert dlg.current_request().pages == [page_b]

    # A 的迟到结果必须被丢弃，不能覆盖 B
    gates["a.pdf"].set()
    assert worker_a.wait(5000)
    qapp.processEvents()
    time.sleep(0.05)
    qapp.processEvents()
    assert dlg._active_doc_template().source == str(doc_b)
    assert dlg.current_request().pages == [page_b]

    # 渲染 C 途中关闭窗口：不阻塞、不崩溃；线程结束后由存活集合收尾
    dlg._load_document(str(doc_c))
    worker_c = dlg._doc_worker
    assert worker_c is not None and worker_c.isRunning()
    started = time.monotonic()
    dlg.reject()
    assert time.monotonic() - started < 1.0
    assert dlg._doc_worker is None
    assert dlg._closed is True

    gates["c.pdf"].set()
    assert worker_c.wait(5000)
    assert _wait_until(qapp, lambda: worker_c not in bg_mod._ACTIVE_WORKERS)
    qapp.processEvents()
    # 关闭后的结果不再写入界面：列表仍是 B 的一页，C 未进入缓存 / 当前模板
    assert dlg.list_doc_pages.count() == 1
    key_b = dlg._source_key(str(doc_b))
    assert dlg._templates[key_b].source == str(doc_b)
    assert dlg._active_doc_template() is None


def test_async_render_failure_reports_status(qapp, tmp_path, monkeypatch) -> None:
    doc = tmp_path / "bad.pdf"
    doc.write_bytes(b"%PDF")
    warnings: list[tuple] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        staticmethod(lambda *a, **k: warnings.append(a) or QtWidgets.QMessageBox.StandardButton.Ok),
    )

    def fake_render(path, out_dir, dpi=200, **_kwargs):
        raise RuntimeError("文档损坏")

    monkeypatch.setattr(
        bg_mod.doc_render, "document_to_page_images_with_regions", fake_render
    )
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg._load_document(str(doc))
    worker = dlg._doc_worker
    assert worker is not None
    assert worker.wait(5000)
    assert _wait_until(qapp, lambda: dlg._doc_loading is False)
    assert "渲染失败" in dlg.label_doc_status.text()
    assert "文档损坏" in dlg.label_doc_status.text()
    assert len(warnings) == 1
    assert dlg.current_request() is None


def test_source_file_change_invalidates_cached_template(
    qapp, tmp_path, monkeypatch
) -> None:
    page = _image(tmp_path / "page.png")
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF-1")
    calls: list[str] = []

    def fake_render(path, out_dir, dpi=200, **_kwargs):
        calls.append(str(path))
        return [Path(page)], []

    monkeypatch.setattr(
        bg_mod.doc_render, "document_to_page_images_with_regions", fake_render
    )
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg._load_document(str(doc))
    worker = dlg._doc_worker
    assert worker is not None and worker.wait(5000)
    assert _wait_until(qapp, lambda: dlg.list_doc_pages.count() == 1)
    assert len(calls) == 1

    # 同一路径再次加载：命中缓存，不重新渲染
    dlg._load_document(str(doc))
    qapp.processEvents()
    assert len(calls) == 1

    # 源文件变化（大小 / mtime）后再次加载：重新渲染
    doc.write_bytes(b"%PDF-2-longer")
    dlg._load_document(str(doc))
    worker2 = dlg._doc_worker
    assert worker2 is not None and worker2.wait(5000)
    assert _wait_until(qapp, lambda: len(calls) == 2)


def test_editing_path_back_to_cached_template_restores_list(qapp, tmp_path) -> None:
    pages = [_image(tmp_path / f"c{i}.png") for i in range(1, 3)]
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF")
    other = tmp_path / "other.pdf"
    other.write_bytes(b"%PDF")
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.set_document_pages(str(doc), pages)
    assert dlg.list_doc_pages.count() == 2

    dlg.edit_doc.setText(str(other))
    assert dlg.list_doc_pages.count() == 0
    assert dlg.current_request() is None

    dlg.edit_doc.setText(str(doc))
    assert dlg.list_doc_pages.count() == 2
    assert dlg.current_request().pages == pages


def test_editing_doc_path_while_loading_abandons_result(
    qapp, tmp_path, monkeypatch
) -> None:
    page = _image(tmp_path / "p.png")
    doc_a = tmp_path / "a.pdf"
    doc_a.write_bytes(b"%PDF")
    other = tmp_path / "other.pdf"
    other.write_bytes(b"%PDF")
    gate = threading.Event()

    def fake_render(path, out_dir, dpi=200, **_kwargs):
        gate.wait(5.0)
        return [Path(page)], []

    monkeypatch.setattr(
        bg_mod.doc_render, "document_to_page_images_with_regions", fake_render
    )
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg._load_document(str(doc_a))
    worker = dlg._doc_worker
    assert worker is not None
    dlg.edit_doc.setText(str(other))  # 渲染途中改路径
    assert dlg._doc_loading is False
    assert dlg._doc_worker is None
    gate.set()
    assert worker.wait(5000)
    qapp.processEvents()
    time.sleep(0.05)
    qapp.processEvents()
    # 迟到结果只入缓存，不覆盖当前界面
    assert dlg.list_doc_pages.count() == 0
    assert dlg._active_doc_template() is None
    assert dlg.current_request() is None


# ---------------------------------------------------------------------------
# 主窗口落地与模板恢复
# ---------------------------------------------------------------------------
def test_main_window_applies_requests_and_restores_template(
    qapp, tmp_path, monkeypatch
) -> None:
    from handwritesim.gui import main_window as mw_mod

    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    p1 = _image(tmp_path / "p1.png")
    p2 = _image(tmp_path / "p2.png")
    r1 = _image(tmp_path / "r1.png", "gray")
    r2 = _image(tmp_path / "r2.png", "gray")
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF")

    # 普通图片：清空旧区域 / 模板，DPI 300
    bg = _image(tmp_path / "bg.png")
    win._regions = [_region(1)]
    win._apply_background_request(
        BackgroundRequest(kind="image", path=bg, label="bg.png")
    )
    assert win._ui.lineEdit_2.text() == bg
    assert win._ui.lineEdit_14.text() == "bg.png"
    assert win._doc_pages is None and win._doc_template is None
    assert win._regions == []
    assert win.collect_params().background_dpi == 300.0

    # 多页图片：_doc_pages 与 background_pages 同步
    win._apply_background_request(
        BackgroundRequest(
            kind="pages", path=p1, pages=[p1, p2], label="2 页逐页背景"
        )
    )
    assert win._doc_pages == [p1, p2]
    assert win.collect_params().background_pages == [p1, p2]
    assert win._doc_template is None
    assert win._background_dpi == 300.0

    # 文档模板（提取填空框）：页序 / 区域重映射 / 模板状态 / DPI 200
    template = DocTemplate(
        source=str(doc),
        pages=[p1, p2],
        raw_pages=[r1, r2],
        regions=[
            _region(1, "甲", role_id=2, highlight="yellow"),
            _region(2, "乙"),
        ],
        selected=[2, 1, 2],
        mode="extract",
        dpi=200.0,
    )
    win._apply_background_request(document_request(template))
    assert win._doc_pages == [p2, p1, p2]
    assert win._doc_template is not None
    assert win._doc_template.selected == [2, 1, 2]
    assert win._doc_template.pages == [p1, p2]
    assert win.collect_params().background_pages == [p2, p1, p2]
    assert win.collect_params().background_dpi == 200.0
    assert [r.page for r in win._regions] == [1, 2, 3]
    assert win._ui.lineEdit_2.text() == p2
    assert "模板 3 页" in win._ui.lineEdit_14.text()
    assert any(role.id == 2 for role in win._roles)

    # 再次打开窗口：传入当前模板状态与多页背景，供恢复勾选 / 页序
    opened: list[dict] = []

    class _FakeDialog:
        def __init__(self, parent=None, **kwargs):
            opened.append(kwargs)

        def exec(self):
            return 0  # Rejected

        def request(self):
            return None

    monkeypatch.setattr(mw_mod, "BackgroundDialog", _FakeDialog)
    win._choose_background_dialog()
    assert len(opened) == 1
    assert opened[0]["initial_template"] is win._doc_template
    assert opened[0]["initial_pages"] == [p2, p1, p2]
    assert opened[0]["initial_path"] == p2

    # 手动改背景路径：多页状态 / 模板 / 摘要一起失效
    win._ui.lineEdit_2.setText(p1)
    assert win._doc_pages is None
    assert win._doc_template is None
    assert win._ui.lineEdit_14.text() == ""

    # 单页文档模板换成同路径普通图片：仍清掉自动区域并退出模板态
    single_doc = DocTemplate(
        source=str(doc),
        pages=[p1],
        raw_pages=[r1],
        regions=[_region(1, "丙")],
        selected=[1],
        mode="extract",
        dpi=200.0,
    )
    win._apply_background_request(document_request(single_doc))
    assert len(win._regions) == 1 and win._doc_template is not None
    win._apply_background_request(
        BackgroundRequest(kind="image", path=p1, label="p1.png")
    )
    assert win._regions == []
    assert win._doc_template is None
    assert win._doc_pages is None
    win.close()


def test_legacy_import_document_populates_template_and_modes(
    qapp, tmp_path, monkeypatch
) -> None:
    from handwritesim.gui import main_window as mw_mod

    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    page1 = _image(tmp_path / "d_0.png")
    page2 = _image(tmp_path / "d_1.png")
    raw1 = _image(tmp_path / "d_0_raw.png", "gray")
    raw2 = _image(tmp_path / "d_1_raw.png", "gray")
    region = _region(2, "填空", role_id=2, highlight="yellow")
    monkeypatch.setattr(
        mw_mod.doc_render,
        "document_to_page_images_with_regions",
        lambda path, out_dir, dpi=200: ([Path(page1), Path(page2)], [region]),
    )

    # 提取填空框：处理后页面 + 区域重映射 + 模板记录全部源页
    win._import_document(str(tmp_path / "doc.pdf"), "extract")
    assert win._doc_pages == [page1, page2]
    assert win._doc_template is not None
    assert win._doc_template.selected == [1, 2]
    assert win._doc_template.raw_pages == [raw1, raw2]
    assert win._doc_template.mode == "extract"
    assert [r.page for r in win._regions] == [2]
    assert win._background_dpi == 200.0

    # 保留完整底图：原始页面、无区域
    win._import_document(str(tmp_path / "doc.pdf"), "keep")
    assert win._doc_pages == [raw1, raw2]
    assert win._regions == []
    assert win._doc_template is not None and win._doc_template.mode == "keep"
    assert "完整底图" in win._ui.lineEdit_14.text()

    # 无自动区域时显式要求 keep：模板仍保持 keep，不退化成 extract
    monkeypatch.setattr(
        mw_mod.doc_render,
        "document_to_page_images_with_regions",
        lambda path, out_dir, dpi=200: ([Path(page1)], []),
    )
    win._import_document(str(tmp_path / "doc.pdf"), "keep")
    assert win._doc_pages == [raw1]
    assert win._doc_template is not None and win._doc_template.mode == "keep"
    assert win._regions == []

    # 预设换背景：模板状态随背景切换清除
    other = _image(tmp_path / "other.png")
    p = win.collect_params()
    p.background_path = other
    win.apply_params(p)
    assert win._doc_template is None
    assert win._doc_pages is None
    assert win._ui.lineEdit_14.text() == ""
    win.close()


# ---------------------------------------------------------------------------
# 回归：删除副本 / 空白纸张恢复 / 模板页序列变化 / 失败后旧模板失效 / 协作取消
# ---------------------------------------------------------------------------
def test_delete_copy_keeps_other_checked_copies(qapp, tmp_path) -> None:
    pages = [_image(tmp_path / f"p{i}.png") for i in range(1, 4)]
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF")
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.set_document_pages(str(doc), pages, regions=[_region(1, "字")])

    # 复制成 3 份勾选副本后删除其中一条：其余两份必须保持勾选
    dlg.list_doc_pages.setCurrentRow(0)
    dlg._copy_doc_row()
    dlg._copy_doc_row()
    assert _items(dlg) == [(1, True), (1, True), (1, True), (2, True), (3, True)]
    dlg.list_doc_pages.setCurrentRow(1)
    dlg._delete_doc_row()
    assert _items(dlg) == [(1, True), (1, True), (2, True), (3, True)]
    req = dlg.current_request()
    assert req is not None and req.page_sources == [1, 1, 2, 3]

    # 删除一条「未勾选」副本，不得连带取消同源页已勾选副本
    dlg.list_doc_pages.setCurrentRow(0)
    dlg._copy_doc_row()
    assert _items(dlg) == [
        (1, True), (1, True), (1, True), (2, True), (3, True),
    ]
    dlg.list_doc_pages.item(1).setCheckState(_UNCHECKED)
    assert _items(dlg)[1] == (1, False)
    dlg.list_doc_pages.setCurrentRow(1)
    dlg._delete_doc_row()
    assert _items(dlg) == [(1, True), (1, True), (2, True), (3, True)]
    assert dlg.current_request().page_sources == [1, 1, 2, 3]
    assert [r.page for r in dlg.current_request().regions] == [1, 2]


def test_blank_paper_restores_editor_and_dpi_after_reopen(
    qapp, tmp_path, monkeypatch
) -> None:
    from handwritesim.gui import main_window as mw_mod

    monkeypatch.setattr(mw_mod, "assets_root", lambda: str(tmp_path / "assets"))
    (tmp_path / "assets" / "presets").mkdir(parents=True)
    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.source_list.setCurrentRow(4)  # 空白纸张
    dlg.paper_editor.combo_size.setCurrentIndex(1)  # A4 · 200 DPI
    style = dlg.paper_editor.get_style()
    req = dlg.current_request()
    assert req is not None and req.kind == "paper" and req.dpi == 200.0
    win._apply_background_request(req)
    assert win._background_dpi == 200.0
    assert win._paper_style == style
    paper_path = win._ui.lineEdit_2.text().strip()

    # 重开窗口：恢复「空白纸张」页与上次参数，再次应用仍是 200 DPI
    dlg2 = BackgroundDialog(
        out_dir=tmp_path / "out",
        initial_path=paper_path,
        initial_pages=win._doc_pages,
        initial_template=win._doc_template,
        initial_paper=win._paper_style,
    )
    assert dlg2.source_list.currentRow() == 4
    assert dlg2.paper_editor.get_style() == style
    req2 = dlg2.current_request()
    assert req2 is not None and req2.kind == "paper" and req2.dpi == 200.0
    win._apply_background_request(req2)
    assert win._background_dpi == 200.0
    assert "空白纸张" in win._ui.lineEdit_14.text()

    # 主窗口打开统一窗口时确实传入上次纸张样式
    opened: list[dict] = []

    class _FakeDialog:
        def __init__(self, parent=None, **kwargs):
            opened.append(kwargs)

        def exec(self):
            return 0

        def request(self):
            return None

    monkeypatch.setattr(mw_mod, "BackgroundDialog", _FakeDialog)
    win._choose_background_dialog()
    assert opened[0]["initial_paper"] == style

    # 即便只按普通图片路径重应用同一文件（如预设载入后无样式缓存），也保留当前 DPI
    win._apply_background_request(
        BackgroundRequest(kind="image", path=paper_path, label=paper_path, dpi=300.0)
    )
    assert win._background_dpi == 200.0
    assert win._paper_style is None

    # 换成其它普通图片：DPI 回到 300
    other = _image(tmp_path / "other.png")
    win._apply_background_request(
        BackgroundRequest(kind="image", path=other, label="other.png", dpi=300.0)
    )
    assert win._background_dpi == 300.0
    win.close()


def test_template_page_list_change_invalidates_grid_and_page_margins(
    qapp, tmp_path
) -> None:
    from handwritesim.gui import main_window as mw_mod

    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    p1, p2, p3 = [_image(tmp_path / f"p{i}.png") for i in range(1, 4)]
    source = str(tmp_path / "doc.pdf")

    def _template(selected: list[int]) -> DocTemplate:
        return DocTemplate(
            source=source,
            pages=[p1, p2, p3],
            raw_pages=[p1, p2, p3],
            regions=[],
            selected=selected,
            mode="extract",
            dpi=200.0,
        )

    win._apply_background_request(document_request(_template([1, 2, 3])))
    win._set_page_top_margins([100.0, 120.0, 140.0])
    win._grid_background_path = win._ui.lineEdit_2.text().strip()

    # 原样重新应用同一模板：校准结果保留
    win._apply_background_request(document_request(_template([1, 2, 3])))
    assert win._page_top_margins == [100.0, 120.0, 140.0]
    assert win._grid_background_path is not None

    # 取消勾选第 2 页：首页仍是 p1（不触发 textChanged），但页序列已变 → 必须失效
    win._apply_background_request(document_request(_template([1, 3])))
    assert win._doc_pages == [p1, p3]
    assert win._page_top_margins is None
    assert win._grid_background_path is None
    win.close()


def test_reapplying_same_template_keeps_manual_grid_and_user_regions(
    qapp, tmp_path
) -> None:
    """重新应用同一文档模板不再清空区域；页序 / 处理方式变化时手动区域按源页跟随。"""
    from dataclasses import replace

    from handwritesim.gui import main_window as mw_mod

    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    p1, p2, p3 = [_image(tmp_path / f"p{i}.png") for i in range(1, 4)]
    # 独立的原始页（与处理后页面路径不同）：切「保留完整底图」时页面路径随之变化，
    # 才会走 _invalidate_background_grid_state 的真实失效路径
    r1, r2, r3 = [_image(tmp_path / f"r{i}.png", "gray") for i in range(1, 4)]
    source = str(tmp_path / "doc.pdf")

    def _template(
        selected: list[int],
        *,
        mode: str = "extract",
        src: str = source,
        dpi: float = 200.0,
    ) -> DocTemplate:
        return DocTemplate(
            source=src,
            pages=[p1, p2, p3],
            raw_pages=[r1, r2, r3],
            regions=[_region(1, "自动1"), _region(2, "自动2"), _region(3, "自动3")],
            selected=selected,
            mode=mode,
            dpi=dpi,
        )

    def _manual_regions() -> list[TextRegion]:
        return [r for r in win._regions if win._manual_regions.get(id(r)) is r]

    def _auto_regions() -> list[tuple[int, str]]:
        return [
            (r.page, r.text)
            for r in win._regions
            if win._manual_regions.get(id(r)) is not r
        ]

    # 首次应用：只有自动区域，手动 / 格线跟踪为空
    win._apply_background_request(document_request(_template([1, 2, 3])))
    assert _auto_regions() == [(1, "自动1"), (2, "自动2"), (3, "自动3")]
    assert len(win._manual_regions) == 0 and len(win._grid_regions) == 0
    auto_first = win._regions[0]
    role_count = len(win._roles)

    manual_p1 = TextRegion(x=1, y=2, w=30, h=12, text="手动一", page=1, color="#1f6feb")
    manual_p2 = TextRegion(x=3, y=4, w=30, h=12, text="手动二", page=2, color="#c62828")
    for region in (manual_p1, manual_p2):
        win._regions.append(region)
        win._manual_regions[id(region)] = region
    grid_r = TextRegion(x=0, y=0, w=20, h=20, text="", page=1)
    win._regions.append(grid_r)
    win._grid_regions[id(grid_r)] = grid_r
    # 预览图上框选的区域不进入 _manual_regions 跟踪
    preview_r = TextRegion(x=5, y=5, w=20, h=20, text="预览框选", page=3)
    win._regions.append(preview_r)
    # 旧模板页越界的手动区域（防御分支：状态不一致时才出现）
    stray_r = TextRegion(x=9, y=9, w=10, h=10, text="越界", page=7)
    win._regions.append(stray_r)
    win._manual_regions[id(stray_r)] = stray_r
    # 记住格子基准：页序变化时由既有失效逻辑清掉格线区域
    win._grid_background_path = win._ui.lineEdit_2.text().strip()
    # 用户对自动区域的改动：改文字、删条目
    auto_first.text = "用户改字"
    win._regions.remove(win._regions[2])
    before = list(win._regions)

    # a) 什么都不改直接「应用」：四类区域对象身份全部不变
    win._apply_background_request(document_request(_template([1, 2, 3])))
    assert len(win._regions) == len(before)
    assert all(a is b for a, b in zip(win._regions, before))
    assert win._regions[0] is auto_first and auto_first.text == "用户改字"
    assert any(r is manual_p2 for r in win._regions)
    assert any(r is grid_r for r in win._regions)
    assert any(r is preview_r for r in win._regions)
    assert any(r is stray_r for r in win._regions)
    assert len(win._manual_regions) == 3 and len(win._grid_regions) == 1
    assert win._grid_background_path is not None
    assert len(win._roles) == role_count  # 角色同步重复调用幂等

    # b) 取消勾选第 2 页：自动区域按请求重映射；手动区域按源页跟随（页 2 的丢弃）；
    #    格线区域随格子基准失效；preview_r 绕过了 _on_region_selected 的登记（未跟踪区域），在此分支仍丢弃
    win._apply_background_request(document_request(_template([1, 3])))
    assert _auto_regions() == [(1, "自动1"), (2, "自动3")]
    assert len(win._manual_regions) == 1
    assert _manual_regions()[0] is manual_p1 and manual_p1.page == 1
    assert len(win._grid_regions) == 0 and win._grid_background_path is None
    assert not any(
        r is manual_p2 or r is grid_r or r is preview_r or r is stray_r
        for r in win._regions
    )

    # d) 调序 [2, 1]：源页 1 成为模板页 2，原页 1 的手动区域 page 跟着变 2
    win._apply_background_request(document_request(_template([2, 1])))
    assert _auto_regions() == [(1, "自动2"), (2, "自动1")]
    assert _manual_regions()[0] is manual_p1 and manual_p1.page == 2

    # c) 复制页 [1, 1]：源页 1 占模板页 1 和 2，第一个沿用原对象，第二个是深拷贝
    win._apply_background_request(document_request(_template([1, 1])))
    assert _auto_regions() == [(1, "自动1"), (2, "自动1")]
    manuals = _manual_regions()
    assert len(manuals) == 2 and len(win._manual_regions) == 2
    assert manuals[0] is manual_p1 and manual_p1.page == 1
    clone = manuals[1]
    assert clone is not manual_p1 and clone.page == 2
    assert clone == replace(manual_p1, page=2)

    # e) 同页序只切换处理方式 extract → keep：页面换成原始页（路径变化）→ 格子基准与
    #    逐页上边距经真实失效路径清空；自动区域清空，手动区域（含复制页）原样保留且
    #    不翻倍；切回 extract 同样只重建自动区域
    win._grid_background_path = win._ui.lineEdit_2.text().strip()
    win._set_page_top_margins([10.0, 20.0])
    win._apply_background_request(document_request(_template([1, 1], mode="keep")))
    assert win._doc_pages == [r1, r1]
    assert win._grid_background_path is None and win._page_top_margins is None
    assert _auto_regions() == []
    manuals = _manual_regions()
    assert len(manuals) == 2 and len(win._manual_regions) == 2
    assert manuals[0] is manual_p1 and manuals[1] is clone
    assert (manual_p1.page, clone.page) == (1, 2)
    win._apply_background_request(document_request(_template([1, 1])))
    assert win._doc_pages == [p1, p1]
    assert _auto_regions() == [(1, "自动1"), (2, "自动1")]
    manuals = _manual_regions()
    assert len(manuals) == 2 and len(win._manual_regions) == 2
    assert manuals[0] is manual_p1 and manuals[1] is clone
    assert (manual_p1.page, clone.page) == (1, 2)
    # 复制页减少为单页 [1]：源页 1 只剩模板页 1，第一个副本沿用原对象，多余副本丢弃
    win._apply_background_request(document_request(_template([1])))
    assert _auto_regions() == [(1, "自动1")]
    manuals = _manual_regions()
    assert len(manuals) == 1 and len(win._manual_regions) == 1
    assert manuals[0] is manual_p1 and manual_p1.page == 1
    assert not any(r is clone for r in win._regions)

    # f) 换成另一个源文档：手动区域清空（旧行为）
    other_source = str(tmp_path / "other.pdf")
    win._apply_background_request(
        document_request(_template([1, 2, 3], src=other_source))
    )
    assert _auto_regions() == [(1, "自动1"), (2, "自动2"), (3, "自动3")]
    assert len(win._manual_regions) == 0
    assert not any(r is manual_p1 or r is clone for r in win._regions)

    # g) 同一源文档但 DPI 不同（200 → 300）：视为不同文档，手动区域清空
    manual_other = TextRegion(x=6, y=7, w=30, h=12, text="另一文档手动", page=2)
    win._regions.append(manual_other)
    win._manual_regions[id(manual_other)] = manual_other
    assert len(win._manual_regions) == 1
    win._apply_background_request(
        document_request(_template([1, 2, 3], src=other_source, dpi=300.0))
    )
    assert _auto_regions() == [(1, "自动1"), (2, "自动2"), (3, "自动3")]
    assert len(win._manual_regions) == 0
    assert not any(r is manual_other for r in win._regions)
    assert win._background_dpi == 300.0
    win.close()


def test_reapply_restores_auto_regions_and_carries_preview_regions(
    qapp, tmp_path
) -> None:
    """清空后原样重应用恢复自动区域（P1）；预览框选区域按源页跟随 / 复制 / 丢弃并提示（P3 / P2）；
    自动区域上的改字只在原样重应用时保留（V3）。"""
    from dataclasses import replace

    from handwritesim.gui import main_window as mw_mod

    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    p1, p2, p3 = [_image(tmp_path / f"p{i}.png") for i in range(1, 4)]
    # 原始页与处理后页面用不同文件：切 keep 时页面路径变化，走真实的格子基准失效路径
    r1, r2, r3 = [_image(tmp_path / f"r{i}.png", "gray") for i in range(1, 4)]
    source = str(tmp_path / "doc.pdf")

    def _template(selected: list[int], *, mode: str = "extract") -> DocTemplate:
        return DocTemplate(
            source=source,
            pages=[p1, p2, p3],
            raw_pages=[r1, r2, r3],
            regions=[_region(1, "自动1"), _region(2, "自动2"), _region(3, "自动3")],
            selected=selected,
            mode=mode,
            dpi=200.0,
        )

    def _apply(selected: list[int], *, mode: str = "extract") -> None:
        win._apply_background_request(document_request(_template(selected, mode=mode)))

    def _pages_texts() -> list[tuple[int, str]]:
        return [(r.page, r.text) for r in win._regions]

    def _in_list(region: TextRegion) -> bool:
        return any(r is region for r in win._regions)

    def _user_regions() -> list[TextRegion]:
        return [r for r in win._regions if win._user_regions.get(id(r)) is r]

    # a) P1 恢复：清空区域后原样重应用 → 模板自动区域回来
    _apply([1, 2, 3])
    win._clear_regions()
    assert win._regions == []
    _apply([1, 2, 3])
    assert _pages_texts() == [(1, "自动1"), (2, "自动2"), (3, "自动3")]

    # b) P1 启发式边界：清空后画了 1 个手动框 → 列表非空，自动区域不恢复、手动框身份不变
    win._clear_regions()
    manual_only = TextRegion(
        x=1, y=2, w=30, h=12, text="清空后手画", page=1, color="#1f6feb"
    )
    win._regions.append(manual_only)
    win._manual_regions[id(manual_only)] = manual_only
    _apply([1, 2, 3])
    assert _pages_texts() == [(1, "清空后手画")]
    assert _in_list(manual_only)
    assert win._manual_regions.get(id(manual_only)) is manual_only

    # c) P3 跟随：预览框选（页 2 空文本无颜色、页 3 带字）在调序 [2, 1, 3] 后身份不变、
    #    page 变 1 / 3；不进 _manual_regions，也不进手动框选对话框（g）
    win._clear_regions()
    _apply([1, 2, 3])  # 再次命中 P1：自动区域恢复
    assert _pages_texts() == [(1, "自动1"), (2, "自动2"), (3, "自动3")]
    blank_p2 = TextRegion(x=7, y=8, w=20, h=20, text="", page=2)
    typed_p3 = TextRegion(x=9, y=10, w=20, h=20, text="预览框选", page=3)
    for region in (blank_p2, typed_p3):
        win._regions.append(region)
        win._user_regions[id(region)] = region
    assert win._manual_items_for_page(2) == []
    assert win._manual_items_for_page(3) == []
    _apply([2, 1, 3])
    assert _pages_texts() == [
        (1, "自动2"), (2, "自动1"), (3, "自动3"), (1, ""), (3, "预览框选"),
    ]
    assert _in_list(blank_p2) and _in_list(typed_p3)
    assert blank_p2.page == 1 and typed_p3.page == 3
    assert win._user_regions.get(id(blank_p2)) is blank_p2
    assert win._user_regions.get(id(typed_p3)) is typed_p3
    assert len(win._manual_regions) == 0 and len(win._user_regions) == 2
    assert win._manual_items_for_page(1) == []

    # d) P3 复制页 [2, 2, 3]：源页 2 占模板页 1 / 2，原对象沿用（page 1）、多出的模板页 2
    #    得到一份深拷贝，登记在 _user_regions、不进 _manual_regions
    _apply([2, 2, 3])
    users = _user_regions()
    assert len(users) == 3 and len(win._user_regions) == 3
    assert _in_list(blank_p2) and blank_p2.page == 1
    assert _in_list(typed_p3) and typed_p3.page == 3
    clone = next(r for r in users if r is not blank_p2 and r is not typed_p3)
    assert clone is not blank_p2 and clone.page == 2
    assert clone == replace(blank_p2, page=2)
    assert win._user_regions.get(id(clone)) is clone
    assert len(win._manual_regions) == 0
    assert _pages_texts() == [
        (1, "自动2"), (2, "自动2"), (3, "自动3"), (1, ""), (3, "预览框选"), (2, ""),
    ]

    # e) P3 取消勾选源页 2：该页的预览框选（原对象 + 副本）丢弃，源页 3 的保留 page == 2
    _apply([1, 3])
    assert not _in_list(blank_p2) and not _in_list(clone)
    assert _in_list(typed_p3) and typed_p3.page == 2
    assert win._user_regions.get(id(typed_p3)) is typed_p3
    assert len(win._user_regions) == 1 and len(win._manual_regions) == 0
    assert _pages_texts() == [(1, "自动1"), (2, "自动3"), (2, "预览框选")]

    # f) P2 提示：丢弃 2 处（原对象 + 副本）→ 摘要以「· 已移除 2 处框选区域」结尾；
    #    原样重应用不丢 → 摘要不含「已移除」
    assert win._ui.lineEdit_14.text().endswith("· 已移除 2 处框选区域")
    _apply([1, 3])
    assert "已移除" not in win._ui.lineEdit_14.text()
    assert _pages_texts() == [(1, "自动1"), (2, "自动3"), (2, "预览框选")]

    # h) V3：自动区域上改字只在原样重应用时保留；切 keep 再切回 extract 后按模板重建
    auto_first = next(r for r in win._regions if r.text == "自动1")
    auto_first.text = "用户改字"
    _apply([1, 3])
    assert any(r is auto_first and r.text == "用户改字" for r in win._regions)
    _apply([1, 3], mode="keep")
    assert _pages_texts() == [(2, "预览框选")]
    _apply([1, 3])
    assert _pages_texts() == [(1, "自动1"), (2, "自动3"), (2, "预览框选")]
    assert not any(r is auto_first for r in win._regions)
    win.close()


def test_carry_user_regions_moves_all_regions_of_a_page(qapp, tmp_path) -> None:
    """同一页多个框按页整体迁移：调序不丢框、复制页复制整页、取消页按框数计数。"""
    from handwritesim.gui import main_window as mw_mod

    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    p1, p2, p3 = [_image(tmp_path / f"p{i}.png") for i in range(1, 4)]
    r1, r2, r3 = [_image(tmp_path / f"r{i}.png", "gray") for i in range(1, 4)]
    source = str(tmp_path / "doc.pdf")

    def _template(selected: list[int], *, mode: str = "extract") -> DocTemplate:
        return DocTemplate(
            source=source,
            pages=[p1, p2, p3],
            raw_pages=[r1, r2, r3],
            regions=[],
            selected=selected,
            mode=mode,
            dpi=200.0,
        )

    def _apply(selected: list[int], *, mode: str = "extract") -> None:
        win._apply_background_request(document_request(_template(selected, mode=mode)))

    def _add(page: int, text: str, *, preview: bool = False) -> TextRegion:
        region = TextRegion(
            x=2, y=3, w=20, h=20, text=text, page=page,
            color="" if preview else "#1f6feb",
        )
        win._regions.append(region)
        trackers = win._user_regions if preview else win._manual_regions
        trackers[id(region)] = region
        return region

    def _state() -> list[tuple[str, int]]:
        return [(region.text, region.page) for region in win._regions]

    _apply([1, 2, 3])
    m1 = _add(1, "页1手动A")
    m2 = _add(1, "页1手动B")
    u1 = _add(1, "页1预览", preview=True)
    m3 = _add(2, "页2手动")
    u2 = _add(3, "页3预览", preview=True)
    before = list(win._regions)

    # 调序：页 1 的三个框整体跟随到模板页 2，不被逐个分配 / 丢弃
    _apply([2, 1, 3])
    assert _state() == [
        ("页1手动A", 2), ("页1手动B", 2), ("页1预览", 2),
        ("页2手动", 1), ("页3预览", 3),
    ]
    assert all(a is b for a, b in zip(win._regions, before))
    assert "已移除" not in win._ui.lineEdit_14.text()
    assert len(win._manual_regions) == 3 and len(win._user_regions) == 2

    # 仅切换处理方式：所有框原样保留，不复制、不丢失
    _apply([2, 1, 3], mode="keep")
    assert _state() == [
        ("页1手动A", 2), ("页1手动B", 2), ("页1预览", 2),
        ("页2手动", 1), ("页3预览", 3),
    ]
    assert all(a is b for a, b in zip(win._regions, before))
    assert "已移除" not in win._ui.lineEdit_14.text()

    # 复制源页 1（含两个手动 + 一个预览框）：新副本得到整页三个克隆
    _apply([2, 1, 1, 3])
    assert _state() == [
        ("页1手动A", 2), ("页1手动B", 2), ("页1预览", 2),
        ("页2手动", 1), ("页3预览", 4),
        ("页1手动A", 3), ("页1手动B", 3), ("页1预览", 3),
    ]
    clone_m1, clone_m2, clone_u1 = win._regions[5:]
    assert all(clone is not source for clone, source in (
        (clone_m1, m1), (clone_m2, m2), (clone_u1, u1),
    ))
    assert win._manual_regions.get(id(clone_m1)) is clone_m1
    assert win._manual_regions.get(id(clone_m2)) is clone_m2
    assert win._user_regions.get(id(clone_u1)) is clone_u1
    assert len(win._manual_regions) == 5 and len(win._user_regions) == 3

    # 取消源页 1：该源页两个模板副本上的 6 个框全部丢弃，摘要按框数而非页数提示
    _apply([2, 2, 3])
    assert _state() == [
        ("页2手动", 1), ("页3预览", 3), ("页2手动", 2),
    ]
    assert win._ui.lineEdit_14.text().endswith("· 已移除 6 处框选区域")
    assert len(win._manual_regions) == 2 and len(win._user_regions) == 1
    assert not any(
        r is m1 or r is m2 or r is u1 or r is clone_m1 or r is clone_m2 or r is clone_u1
        for r in win._regions
    )

    # 副本减少：只丢掉多余副本上的框，并正确计数
    _apply([2, 3])
    assert _state() == [("页2手动", 1), ("页3预览", 2)]
    assert win._ui.lineEdit_14.text().endswith("· 已移除 1 处框选区域")
    assert win._manual_regions.get(id(m3)) is m3
    assert win._user_regions.get(id(u2)) is u2
    win.close()


def test_carry_user_regions_clone_base_and_order(qapp, tmp_path) -> None:
    """新增复制页要从有框的已配对旧页取克隆源，且克隆按新模板页序追加。"""
    from handwritesim.gui import main_window as mw_mod

    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    p1, p2 = [_image(tmp_path / f"p{i}.png") for i in (1, 2)]
    r1, r2 = [_image(tmp_path / f"r{i}.png", "gray") for i in (1, 2)]
    source = str(tmp_path / "doc.pdf")

    def _apply(selected: list[int]) -> None:
        template = DocTemplate(
            source=source,
            pages=[p1, p2],
            raw_pages=[r1, r2],
            regions=[],
            selected=selected,
            mode="extract",
            dpi=200.0,
        )
        win._apply_background_request(document_request(template))

    def _add(page: int, text: str) -> TextRegion:
        region = TextRegion(
            x=2, y=3, w=20, h=20, text=text, page=page, color="#1f6feb"
        )
        win._regions.append(region)
        win._manual_regions[id(region)] = region
        return region

    def _state() -> list[tuple[str, int]]:
        return [(region.text, region.page) for region in win._regions]

    # 两个源页各有两个旧副本，只在旧模板页 2 / 4（各自最后一个副本）加框：
    # 新页序多出的复制页都要克隆，并按新页序（5 → 6）追加。
    _apply([1, 1, 2, 2])
    _add(2, "A")
    _add(4, "B")
    _apply([1, 2, 1, 2, 2, 1])
    assert _state() == [("A", 3), ("B", 4), ("B", 5), ("A", 6)]

    # 旧模板 [1,1] 只有第一个副本有框、第二个空；新增第三个副本仍要继承该框，
    # 原来的空副本保持无框。
    win._clear_regions()
    _apply([1, 1])
    _add(1, "C")
    _apply([1, 1, 1])
    assert _state() == [("C", 1), ("C", 3)]
    assert win._regions[1] is not win._regions[0]
    assert win._manual_regions.get(id(win._regions[1])) is win._regions[1]
    win.close()


def test_preview_region_selection_registers_user_region_only(qapp, tmp_path, monkeypatch) -> None:
    """预览图上「框选文字」生成的区域只进 _user_regions（页序变化时跟随），不进 _manual_regions。"""
    from dataclasses import replace

    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QDialog

    from handwritesim.gui import main_window as mw_mod

    class _FakeRegionDialog:
        """按 TextRegion 默认值回传；exec() 直接接受。"""

        region_text = "预览框选"
        region_role_id = 0
        region_font_path = ""
        region_printed = False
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
        region_color = None
        region_margin_top = None
        region_margin_bottom = None
        region_margin_left = None
        region_margin_right = None

        def __init__(self, *args, **kwargs) -> None:
            pass

        def exec(self) -> int:
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(mw_mod, "RegionDialog", _FakeRegionDialog)
    win = mw_mod.MainWindow(out_dir=tmp_path / "out")
    p1, p2 = [_image(tmp_path / f"p{i}.png") for i in (1, 2)]
    template = DocTemplate(
        source=str(tmp_path / "doc.pdf"),
        pages=[p1, p2],
        raw_pages=[p1, p2],
        regions=[],
        selected=[1, 2],
        mode="extract",
        dpi=200.0,
    )
    win._apply_background_request(document_request(template))

    win._on_region_selected(QRect(10, 10, 40, 20))
    assert len(win._regions) == 1
    region = win._regions[0]
    assert (region.page, region.text, region.x, region.y, region.w, region.h) == (
        1, "预览框选", 10, 10, 40, 20,
    )
    assert win._user_regions.get(id(region)) is region
    assert len(win._manual_regions) == 0
    assert win._manual_items_for_page(1) == []

    # 调序后按源页跟随，仍登记在 _user_regions；取消勾选其源页则丢弃并计数
    win._apply_background_request(
        document_request(replace(template, selected=[2, 1]))
    )
    assert region.page == 2 and win._user_regions.get(id(region)) is region
    assert "已移除" not in win._ui.lineEdit_14.text()
    win._apply_background_request(document_request(replace(template, selected=[2])))
    assert not any(r is region for r in win._regions)
    assert len(win._user_regions) == 0
    assert win._ui.lineEdit_14.text().endswith("· 已移除 1 处框选区域")
    win.close()


def test_failed_reload_discards_stale_template_and_rejects_application(
    qapp, tmp_path, monkeypatch
) -> None:
    page = _image(tmp_path / "page.png")
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF-1")
    state = {"ok": True}

    def fake_render(path, out_dir, dpi=200, **_kwargs):
        if not state["ok"]:
            raise RuntimeError("源文件损坏")
        return [Path(page)], [_region(1, "字")]

    monkeypatch.setattr(
        bg_mod.doc_render, "document_to_page_images_with_regions", fake_render
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox, "warning", staticmethod(lambda *a, **k: None)
    )

    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg._load_document(str(doc))
    worker = dlg._doc_worker
    assert worker is not None and worker.wait(5000)
    assert _wait_until(qapp, lambda: dlg.list_doc_pages.count() == 1)
    assert dlg.current_request() is not None and dlg.btn_apply.isEnabled() is True

    # 源文件变化后重新渲染失败：旧模板缓存与列表作废，应用被禁用
    doc.write_bytes(b"%PDF-2-longer")
    state["ok"] = False
    dlg._load_document(str(doc))
    worker2 = dlg._doc_worker
    assert worker2 is not None and worker2.wait(5000)
    assert _wait_until(qapp, lambda: dlg.list_doc_pages.count() == 0)
    qapp.processEvents()
    assert "渲染失败" in dlg.label_doc_status.text()
    assert dlg.current_request() is None
    assert dlg.btn_apply.isEnabled() is False
    key = dlg._source_key(str(doc))
    assert key not in dlg._templates

    # 重新加载成功后再修改源文件：路径框切走再切回也不能恢复过期缓存
    state["ok"] = True
    dlg._load_document(str(doc))
    worker3 = dlg._doc_worker
    assert worker3 is not None and worker3.wait(5000)
    assert _wait_until(qapp, lambda: dlg.list_doc_pages.count() == 1)
    doc.write_bytes(b"%PDF-3-even-longer")
    other = tmp_path / "other.pdf"
    other.write_bytes(b"%PDF")
    dlg.edit_doc.setText(str(other))
    assert dlg.list_doc_pages.count() == 0
    dlg.edit_doc.setText(str(doc))
    assert dlg.list_doc_pages.count() == 0
    assert dlg.current_request() is None
    assert dlg.btn_apply.isEnabled() is False
    assert "源文档已修改" in dlg.label_doc_status.text()
    assert key not in dlg._templates


def test_restore_initial_stale_template_is_not_applied(qapp, tmp_path) -> None:
    pages = [_image(tmp_path / f"p{i}.png") for i in range(1, 3)]
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF-1")
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.set_document_pages(str(doc), pages)
    template = dlg._templates[dlg._source_key(str(doc))]
    assert template.source_size > 0

    doc.write_bytes(b"%PDF-2-longer")
    restored = BackgroundDialog(
        out_dir=tmp_path / "out", initial_template=template
    )
    assert restored.list_doc_pages.count() == 0
    assert restored.current_request() is None
    assert restored.btn_apply.isEnabled() is False
    assert "源文档已修改" in restored.label_doc_status.text()


def test_cancel_on_close_stops_running_worker(qapp, tmp_path, monkeypatch) -> None:
    page = _image(tmp_path / "a.png")
    doc = tmp_path / "a.pdf"
    doc.write_bytes(b"%PDF")
    started = threading.Event()
    cancelled = threading.Event()

    def fake_render(path, out_dir, dpi=200, cancel_check=None):
        started.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if cancel_check is not None and cancel_check():
                cancelled.set()
                raise bg_mod.doc_render.RenderCancelled("渲染已取消")
            time.sleep(0.01)
        raise AssertionError("渲染线程未收到取消请求")

    monkeypatch.setattr(
        bg_mod.doc_render, "document_to_page_images_with_regions", fake_render
    )
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg._load_document(str(doc))
    worker = dlg._doc_worker
    assert worker is not None and started.wait(2.0)

    before = time.monotonic()
    dlg.reject()
    assert time.monotonic() - before < 0.5, "关闭窗口本身不得阻塞等待渲染"
    assert worker.wait(3000)
    assert cancelled.is_set()
    assert _wait_until(qapp, lambda: worker not in bg_mod._ACTIVE_WORKERS)
    assert dlg._doc_worker is None
    assert dlg._templates == {}
    assert dlg.list_doc_pages.count() == 0


def test_shutdown_active_workers_cancels_running_doc_worker(
    qapp, tmp_path, monkeypatch
) -> None:
    doc = tmp_path / "a.pdf"
    doc.write_bytes(b"%PDF")
    started = threading.Event()
    cancelled = threading.Event()

    def fake_render(path, out_dir, dpi=200, cancel_check=None):
        started.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if cancel_check is not None and cancel_check():
                cancelled.set()
                raise bg_mod.doc_render.RenderCancelled("渲染已取消")
            time.sleep(0.01)
        raise AssertionError("渲染线程未收到取消请求")

    monkeypatch.setattr(
        bg_mod.doc_render, "document_to_page_images_with_regions", fake_render
    )
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg._load_document(str(doc))
    worker = dlg._doc_worker
    assert worker is not None and started.wait(2.0)

    before = time.monotonic()
    assert bg_mod.shutdown_active_workers(1500) is True
    assert time.monotonic() - before < 1.0
    assert cancelled.is_set()
    assert _wait_until(qapp, lambda: worker not in bg_mod._ACTIVE_WORKERS)
    assert dlg._templates == {}
    dlg.reject()


def test_doc_page_list_drag_reorder_refreshes_template(qapp, tmp_path) -> None:
    """页面模板列表支持拖拽排序：顺序、勾选、模板编号、缓存与请求同步更新。"""
    pages = [_image(tmp_path / f"p{i}.png") for i in range(1, 4)]
    raws = [_image(tmp_path / f"r{i}.png", "gray") for i in range(1, 4)]
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF")
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.set_document_pages(str(doc), pages, raw_pages=raws)

    lst = dlg.list_doc_pages
    assert isinstance(lst, bg_mod._DocPageList)
    assert lst.dragDropMode() == QtWidgets.QAbstractItemView.DragDropMode.InternalMove
    assert lst.defaultDropAction() == QtCore.Qt.DropAction.MoveAction
    assert lst.dragEnabled() and lst.acceptDrops()

    # 把第 1 行拖到末尾（插入下标 = count）：列表顺序即模板页序
    lst.setCurrentRow(0)
    assert lst.move_row(0, 3) == 2
    assert _items(dlg) == [(2, True), (3, True), (1, True)]
    assert [lst.item(r).text() for r in range(3)] == [
        "模板 1 · 源第 2 页",
        "模板 2 · 源第 3 页",
        "模板 3 · 源第 1 页",
    ]
    assert lst.currentRow() == 2
    req = dlg.current_request()
    assert req is not None and req.page_sources == [2, 3, 1]

    # 取消勾选后拖动：勾选状态随条目走，未勾选页不进入模板
    lst.item(0).setCheckState(_UNCHECKED)
    lst.setCurrentRow(1)  # 源第 3 页
    assert lst.move_row(1, 0) == 0
    assert _items(dlg) == [(3, True), (2, False), (1, True)]
    assert lst.item(0).text() == "模板 1 · 源第 3 页"
    assert lst.item(1).text() == "源第 2 页（未勾选）"
    assert lst.item(2).text() == "模板 2 · 源第 1 页"
    assert lst.currentRow() == 0
    assert dlg.current_request().page_sources == [3, 1]

    # 原位移动与越界源行：不改变顺序
    assert lst.move_row(0, 0) == 0
    assert lst.move_row(0, 1) == 0
    assert lst.move_row(99, 0) == -1
    assert lst.move_row(-1, 0) == -1
    assert _items(dlg) == [(3, True), (2, False), (1, True)]

    # 拖拽后的页序写回模板缓存：切走再切回仍恢复当前页序
    other_doc = tmp_path / "other.pdf"
    other_doc.write_bytes(b"%PDF")
    dlg.set_document_pages(str(other_doc), pages[:1])
    dlg.edit_doc.setText(str(doc))
    req = dlg.current_request()
    assert req is not None and req.page_sources == [3, 1]


def test_doc_page_list_drop_insert_index_mapping(qapp) -> None:
    """拖拽落点 → 插入下标：条目上方/下方、条目上半/下半、首项上方、末项下方。"""
    drop_pos = QtWidgets.QAbstractItemView.DropIndicatorPosition

    class _ProbeList(bg_mod._DocPageList):
        indicator = drop_pos.OnViewport

        def dropIndicatorPosition(self):  # type: ignore[override]
            return self.indicator

    class _Event:
        def __init__(self, pos: QtCore.QPoint) -> None:
            self._pos = pos

        def position(self) -> QtCore.QPointF:
            return QtCore.QPointF(self._pos)

    lst = _ProbeList()
    lst.addItems(["p1", "p2", "p3"])
    lst.resize(220, 400)
    lst.show()
    qapp.processEvents()
    try:
        r0 = lst.visualItemRect(lst.item(0))
        r1 = lst.visualItemRect(lst.item(1))
        r2 = lst.visualItemRect(lst.item(2))

        lst.indicator = drop_pos.AboveItem
        assert lst._drop_insert_index(_Event(QtCore.QPoint(10, r2.top() + 2))) == 2
        lst.indicator = drop_pos.BelowItem
        assert lst._drop_insert_index(_Event(QtCore.QPoint(10, r1.bottom() - 2))) == 2
        lst.indicator = drop_pos.OnItem
        assert lst._drop_insert_index(_Event(QtCore.QPoint(10, r1.top() + 2))) == 1
        assert lst._drop_insert_index(_Event(QtCore.QPoint(10, r1.bottom() - 2))) == 2
        lst.indicator = drop_pos.OnViewport
        assert lst._drop_insert_index(_Event(QtCore.QPoint(10, r2.bottom() + 5))) == 3
        assert lst._drop_insert_index(_Event(QtCore.QPoint(10, -1))) == 0
    finally:
        lst.close()


def test_document_template_multi_select_batch(qapp, tmp_path) -> None:
    """页面模板支持多选整块上移 / 下移 / 复制 / 删除。"""
    from handwritesim.gui.background_dialog import _DocPageList

    pages = [_image(tmp_path / f"p{i}.png") for i in range(1, 6)]
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF")
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.set_document_pages(str(doc), pages, regions=[_region(2, "二"), _region(4, "四")])
    lst = dlg.list_doc_pages

    def sources() -> list[int]:
        req = dlg.current_request()
        assert req is not None
        return req.page_sources

    assert sources() == [1, 2, 3, 4, 5]
    # 多选第 2、3 页整体上移：块内顺序保持，源页映射与区域重映射同步
    lst.select_rows([1, 2])
    dlg._move_doc_row(-1)
    assert sources() == [2, 3, 1, 4, 5]
    assert lst.selected_rows() == [0, 1]
    assert [r.page for r in dlg.current_request().regions] == [1, 4]

    # 多选第 4、5 页整体下移（已到底部时不动）
    lst.select_rows([3, 4])
    dlg._move_doc_row(1)
    assert sources() == [2, 3, 1, 4, 5]

    # 多选复制：按原顺序插到选中块之后，各副本有独立数据
    lst.select_rows([0, 2])
    dlg._copy_doc_row()
    assert sources() == [2, 3, 1, 2, 1, 4, 5]
    assert lst.selected_rows() == [3, 4]

    # 多选删除：只删选中行，同源页其它副本勾选状态不变
    lst.select_rows([3, 4])
    dlg._delete_doc_row()
    assert sources() == [2, 3, 1, 4, 5]
    assert [r.page for r in dlg.current_request().regions] == [1, 4]

    # 拖拽多行：move_rows 按原顺序整体插入目标位置
    moved = _DocPageList()
    moved.addItems([f"p{i}" for i in range(1, 6)])
    emitted: list[int] = []
    moved.orderChanged.connect(lambda: emitted.append(1))
    assert moved.move_rows([1, 3], 5) == [3, 4]
    assert [moved.item(i).text() for i in range(moved.count())] == [
        "p1", "p3", "p5", "p2", "p4"
    ]
    # 不连续选区落在空洞内（insert_index=2）时仍须穿插搬动，不能当成未移动
    hole = _DocPageList()
    hole.addItems([f"p{i}" for i in range(1, 6)])
    assert hole.move_rows([1, 3], 2) == [1, 2]
    assert [hole.item(i).text() for i in range(hole.count())] == [
        "p1", "p2", "p4", "p3", "p5"
    ]
    hole.close()
    # 连续选区原位不动不触发 orderChanged
    before = len(emitted)
    assert moved.move_rows([0, 1], 0) == [0, 1]
    assert len(emitted) == before
    assert len(emitted) == 1
    moved.close()


def test_document_template_cleared_selection_disables_actions(qapp, tmp_path) -> None:
    """取消选中后 currentRow 仍可能保留，但按钮应禁用且不会误删行。"""
    pages = [_image(tmp_path / f"p{i}.png") for i in range(1, 4)]
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF")
    dlg = BackgroundDialog(out_dir=tmp_path / "out")
    dlg.set_document_pages(str(doc), pages)
    lst = dlg.list_doc_pages
    lst.setCurrentRow(0)
    assert lst.selected_rows() == [0]
    assert dlg.btn_doc_copy.isEnabled()

    lst.clearSelection()
    # Qt 保留 currentRow，但已无选区：selected_rows 不回退、按钮全部禁用
    assert lst.currentRow() == 0
    assert lst.selected_rows() == []
    for btn in (
        dlg.btn_doc_up, dlg.btn_doc_down, dlg.btn_doc_copy, dlg.btn_doc_delete
    ):
        assert not btn.isEnabled()
    dlg._delete_doc_row()
    dlg._move_doc_row(-1)
    dlg._copy_doc_row()
    assert lst.count() == 3
    assert dlg.current_request().page_sources == [1, 2, 3]
