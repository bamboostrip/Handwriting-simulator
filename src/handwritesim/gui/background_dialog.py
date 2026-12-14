"""背景与底图对话框（二级窗口）。

把原来分散在「导入素材」里的两个入口——
「选择背景图片」与「导入 PDF / Word 文档底图」——合并成**一个**入口，
并用一个二级窗口承载全部背景来源，按用户实际选中的**文件类型自动分流**：

=====================  ==========================================
用户选中              自动进入
=====================  ==========================================
1 张图片              本地图片（单张背景）
多张图片              多页图片（逐页背景，超出页数复用最后一张）
.pdf / .docx          文档底图（页面模板 + 格线识别，见下）
（不选文件）          内置素材 / 空白纸张（自定义尺寸、底色、纹路）
=====================  ==========================================

文档底图页额外支持：
- **页面模板**：逐页缩略图 + 勾选，列表顺序即页序，可上移 / 下移 / 复制 / 删除，
  关闭窗口后再次打开会恢复上次的勾选与顺序；
- **方格 / 横线识别**（``core/grid_detect.py``）：参数可调（阈值、最短线段、峰值比例、
  合并容差、最小格距），识别结果可「校准排版」（换算边距 / 行距 / 字号 / 字距）
  或「生成文字区域」（每格 / 每行一个可编辑区域）；
- **手动框选**：识别覆盖不到的版式（封面签名处、无格线的空白段落）可以点
  「手动框选…」在整页大画布上直接拖出**文本框**或沿基线拖一条**横线**，
  标注按页保存、随模板复制 / 排序 / 再次打开窗口一起保留，应用后写入文字区域。

返回 ``BackgroundRequest`` 给 ``MainWindow`` 应用，对话框本身不碰渲染状态，
便于单测直接调用 :meth:`BackgroundDialog.route_files` / :meth:`populate_doc_pages`
验证分流与模板行为。
"""

from __future__ import annotations

import copy
import hashlib
import json
import statistics
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from PyQt6 import QtCore, QtGui, QtWidgets

from ..core import doc_render, grid_detect, paper
from ..core.models import TextRegion
from ..core.paths import assets_root
from .cursor import busy_cursor
from .manual_region_dialog import ManualRegionDialog
from .widgets import NoWheelComboBox, NoWheelSpinBox

# 支持的图片 / 文档扩展名（顺序决定文件对话框的过滤器文案）
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff")
DOC_SUFFIXES = (".pdf", ".docx")

_IMAGE_FILTER = "图片 (" + " ".join(f"*{s}" for s in IMAGE_SUFFIXES) + ")"
_DOC_FILTER = "文档 (" + " ".join(f"*{s}" for s in DOC_SUFFIXES) + ")"
_ALL_FILTER = f"背景 / 底图 ({' '.join(f'*{s}' for s in IMAGE_SUFFIXES + DOC_SUFFIXES)})"

# 左侧来源列表：键 -> 显示文案
_SOURCES: tuple[tuple[str, str], ...] = (
    ("image", "本地图片"),
    ("pages", "多页图片"),
    ("document", "文档底图"),
    ("gallery", "内置素材"),
    ("paper", "空白纸张"),
)


@dataclass
class BackgroundRequest:
    """一次背景选择的结果（由 MainWindow 负责落地）。"""

    kind: str = "image"          # image（单张）| pages（逐页图片）| document（PDF/Word）
    path: str = ""               # 单张背景 / 文档源文件路径
    pages: list[str] | None = None  # 逐页背景图片（kind == "pages" 或文档模板页）
    label: str = ""              # 给人看的一句话摘要
    doc_mode: str = "extract"    # extract（提取填空框）| keep（保留完整底图）
    # ---- 文档模板（页面勾选 / 排序 / 复制 / 删除后的结果）----
    page_sources: list[int] | None = None   # 每个模板页对应的源文档页码（1 基，可重复）
    regions: list[TextRegion] | None = None  # 格线识别 / 手动框选生成的文字区域
    layout: dict[str, object] | None = None  # 格线识别换算出的排版参数（含逐页上边距）
    # 手动框选的原始标注（与 pages 同序、每页一个列表），用于再次打开窗口时恢复
    manual_pages: list[list[dict]] | None = None


def _thumb_pixmap(path: str, width: int, height: int) -> QtGui.QPixmap:
    """按目标尺寸解码图片（走 QImageReader 缩放，避免先解全图再缩小）。"""
    reader = QtGui.QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and size.width() > 0 and size.height() > 0:
        reader.setScaledSize(
            size.scaled(
                QtCore.QSize(width, height),
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            )
        )
    image = reader.read()
    return QtGui.QPixmap.fromImage(image) if not image.isNull() else QtGui.QPixmap()


def _image_size(path: str) -> tuple[int, int] | None:
    """读取图片尺寸（只读文件头，不解码整图）。"""
    try:
        with Image.open(path) as img:
            return img.size
    except Exception:  # noqa: BLE001 - 尺寸只用于提示，失败时不阻塞
        return None


# 缩略图缓存：同一张素材重复打开窗口时不必再解码（键为「路径 + 修改时间」）
_ICON_CACHE: dict[tuple[str, float], QtGui.QIcon] = {}
_ICON_CACHE_LIMIT = 200


def _cached_thumb_icon(path: str, size: int = 96) -> QtGui.QIcon:
    """带缓存的缩略图（素材多时避免每次打开窗口都全量解码）。"""
    import os

    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return QtGui.QIcon()
    key = (f"{path}@{size}", stamp)
    icon = _ICON_CACHE.get(key)
    if icon is not None:
        return icon
    pixmap = _thumb_pixmap(path, size, size)
    icon = QtGui.QIcon(pixmap) if not pixmap.isNull() else QtGui.QIcon()
    if len(_ICON_CACHE) >= _ICON_CACHE_LIMIT:
        _ICON_CACHE.clear()
    _ICON_CACHE[key] = icon
    return icon


class _PagesRenderThread(QtCore.QThread):
    """后台渲染文档页面（pypdfium2 渲染较慢，放主线程会卡住窗口）。"""

    ready = QtCore.pyqtSignal(list)   # list[str] 页面 PNG 路径
    failed = QtCore.pyqtSignal(str)

    def __init__(self, path: str, out_dir: Path, dpi: int = 200) -> None:
        super().__init__()
        self._path = path
        self._out_dir = Path(out_dir)
        self._dpi = dpi

    def run(self) -> None:  # noqa: D401 - QThread 入口
        try:
            pages = doc_render.render_pages(self._path, self._out_dir, dpi=self._dpi)
            self.ready.emit([str(p) for p in pages])
        except Exception as exc:  # noqa: BLE001 - 线程内异常统一回传
            self.failed.emit(str(exc))


class BackgroundDialog(QtWidgets.QDialog):
    """背景 / 底图统一入口：左侧选来源，右侧配置并预览。"""

    def __init__(
        self,
        parent: QtWidgets.QWidget | None = None,
        *,
        current_path: str = "",
        current_pages: list[str] | None = None,
        current_label: str = "",
        current_document: str = "",
        current_template: list[dict] | None = None,
        paper_dir: Path | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("背景与底图")
        self.resize(1000, 720)
        self.setMinimumSize(860, 620)
        self.setAcceptDrops(True)

        self._request = BackgroundRequest()
        self._paper_dir = paper_dir
        self._cache_dir = Path(cache_dir) if cache_dir else None
        self._gallery_loaded = False
        # 打开窗口时已有的文档模板（恢复勾选 / 顺序用）
        self._initial_template: list[dict] = list(current_template or [])
        self._initial_document = current_document
        self._applied_template = False
        # 文档处理方式：由当前状态反推（「完整底图」保留原样）
        self._doc_mode = "keep" if "完整底图" in (current_label or "") else "extract"
        self._paper_preview_timer = QtCore.QTimer(self)
        self._paper_preview_timer.setSingleShot(True)
        self._paper_preview_timer.setInterval(160)
        self._paper_preview_timer.timeout.connect(self._refresh_preview)
        # 内置素材缩略图分批填充队列
        self._icon_queue: list[tuple[QtWidgets.QListWidgetItem, str]] = []
        self._icon_timer = QtCore.QTimer(self)
        self._icon_timer.setInterval(0)
        self._icon_timer.timeout.connect(self._fill_icons)
        # 文档页面：渲染防抖 + 后台线程 + 格线识别结果
        self._doc_load_timer = QtCore.QTimer(self)
        self._doc_load_timer.setSingleShot(True)
        self._doc_load_timer.setInterval(350)
        self._doc_load_timer.timeout.connect(self._start_doc_load)
        self._render_thread: _PagesRenderThread | None = None
        self._grid_results: dict[str, grid_detect.GridResult] = {}
        self._grid_snapshot: grid_detect.GridParams | None = None

        self._build_ui()
        self._restore_current(current_path, current_pages or [])
        self._refresh_preview()

    # ------------------------------------------------------------------
    # 界面装配
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        hint = QtWidgets.QLabel(
            "选择背景来源：图片直接当底图；PDF / Word 逐页渲染；也可以挑内置素材，"
            "或用「空白纸张」自定义尺寸、底色与纹路。",
            self,
        )
        hint.setWordWrap(True)
        hint.setProperty("hint", True)
        root.addWidget(hint)

        body = QtWidgets.QHBoxLayout()
        body.setSpacing(12)

        # 左：来源导航（用 QListWidget，随主题换色）
        self.list_sources = QtWidgets.QListWidget(self)
        self.list_sources.setObjectName("bg_source_list")
        self.list_sources.setFixedWidth(148)
        self.list_sources.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        for _key, title in _SOURCES:
            item = QtWidgets.QListWidgetItem(title)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, _key)
            self.list_sources.addItem(item)
        self.list_sources.currentRowChanged.connect(self._on_source_changed)
        body.addWidget(self.list_sources)

        # 右：来源配置页 + 预览
        right = QtWidgets.QVBoxLayout()
        right.setSpacing(8)
        self.stack = QtWidgets.QStackedWidget(self)
        self.stack.addWidget(self._build_image_page())
        self.stack.addWidget(self._build_pages_page())
        self.stack.addWidget(self._build_document_page())
        self.stack.addWidget(self._build_gallery_page())
        self.stack.addWidget(self._build_paper_page())
        right.addWidget(self.stack, 1)

        preview_box = QtWidgets.QGroupBox("预览", self)
        preview_box.setMaximumHeight(215)
        pv = QtWidgets.QVBoxLayout(preview_box)
        pv.setContentsMargins(8, 6, 8, 8)
        self.label_preview = QtWidgets.QLabel(preview_box)
        self.label_preview.setObjectName("bg_preview")
        self.label_preview.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.label_preview.setMinimumHeight(140)
        self.label_preview.setWordWrap(True)
        pv.addWidget(self.label_preview)
        right.addWidget(preview_box)
        body.addLayout(right, 1)
        root.addLayout(body, 1)

        # 底部：文件导入（按类型自动分流）+ 摘要 + 应用
        bottom = QtWidgets.QHBoxLayout()
        self.btn_import_file = QtWidgets.QPushButton("从文件导入…", self)
        self.btn_import_file.setToolTip(
            "按扩展名自动匹配功能：图片 → 图片背景（多选则逐页）；"
            "PDF / Word → 逐页渲染的文档底图"
        )
        self.btn_import_file.clicked.connect(self._pick_files)
        bottom.addWidget(self.btn_import_file)

        self.label_summary = QtWidgets.QLabel("", self)
        self.label_summary.setProperty("hint", True)
        self.label_summary.setWordWrap(True)
        bottom.addWidget(self.label_summary, 1)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        ok = buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        cancel = buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        ok.setText("应用")
        ok.setProperty("primary", True)
        cancel.setText("取消")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        self._buttons = buttons
        self._btn_ok = ok
        bottom.addWidget(buttons)
        root.addLayout(bottom)

    def _build_image_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        v = QtWidgets.QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(QtWidgets.QLabel("背景图片", page))
        row = QtWidgets.QHBoxLayout()
        self.edit_image = QtWidgets.QLineEdit(page)
        self.edit_image.setObjectName("bg_edit_image")
        self.edit_image.setPlaceholderText("选择或粘贴一张图片路径（png / jpg / webp / bmp）")
        self.edit_image.textChanged.connect(self._refresh_preview)
        row.addWidget(self.edit_image, 1)
        self.btn_browse_image = QtWidgets.QPushButton("浏览…", page)
        self.btn_browse_image.clicked.connect(self._pick_image)
        row.addWidget(self.btn_browse_image)
        v.addLayout(row)
        v.addWidget(
            self._hint(
                page,
                "整张图片作为所有页的背景；也可以把图片文件直接拖进本窗口。",
            )
        )
        v.addStretch(1)
        return page

    def _build_pages_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        v = QtWidgets.QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(QtWidgets.QLabel("逐页背景图片（按列表顺序对应第 1、2… 页）", page))
        self.list_pages = QtWidgets.QListWidget(page)
        self.list_pages.setObjectName("bg_list_pages")
        self.list_pages.setMinimumHeight(160)
        self.list_pages.currentRowChanged.connect(self._refresh_preview)
        v.addWidget(self.list_pages, 1)
        row = QtWidgets.QHBoxLayout()
        self.btn_add_pages = QtWidgets.QPushButton("添加图片…", page)
        self.btn_add_pages.clicked.connect(self._add_pages)
        self.btn_remove_page = QtWidgets.QPushButton("移除", page)
        self.btn_remove_page.clicked.connect(self._remove_page)
        self.btn_move_up = QtWidgets.QPushButton("上移", page)
        self.btn_move_up.clicked.connect(lambda: self._move_page(-1))
        self.btn_move_down = QtWidgets.QPushButton("下移", page)
        self.btn_move_down.clicked.connect(lambda: self._move_page(1))
        self.btn_clear_pages = QtWidgets.QPushButton("清空", page)
        self.btn_clear_pages.clicked.connect(self._clear_pages)
        for btn in (
            self.btn_add_pages,
            self.btn_remove_page,
            self.btn_move_up,
            self.btn_move_down,
            self.btn_clear_pages,
        ):
            row.addWidget(btn)
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(
            self._hint(
                page,
                "文字超过图片页数时复用最后一张；不同尺寸的图片会缩放对齐到首页尺寸。",
            )
        )
        return page

    def _build_document_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        v = QtWidgets.QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)

        # 源文件
        row = QtWidgets.QHBoxLayout()
        self.edit_doc = QtWidgets.QLineEdit(page)
        self.edit_doc.setObjectName("bg_edit_doc")
        self.edit_doc.setPlaceholderText("选择 .pdf 或 .docx，页面载入后可勾选 / 排序 / 复制")
        self.edit_doc.textChanged.connect(self._on_doc_path_changed)
        row.addWidget(self.edit_doc, 1)
        self.btn_browse_doc = QtWidgets.QPushButton("浏览…", page)
        self.btn_browse_doc.clicked.connect(self._pick_document)
        row.addWidget(self.btn_browse_doc)
        v.addLayout(row)

        # 处理方式（横排省高度）
        modes = QtWidgets.QHBoxLayout()
        self.radio_extract = QtWidgets.QRadioButton("提取填空框", page)
        self.radio_extract.setObjectName("bg_radio_extract")
        self.radio_extract.setToolTip("擦除高亮底色、按标记自动生成手写区域（高亮 / 表格识别）")
        self.radio_keep = QtWidgets.QRadioButton("保留完整底图", page)
        self.radio_keep.setObjectName("bg_radio_keep")
        self.radio_keep.setToolTip("原样保留颜色与文字，不生成填空区域")
        (self.radio_keep if self._doc_mode == "keep" else self.radio_extract).setChecked(True)
        for radio in (self.radio_extract, self.radio_keep):
            radio.toggled.connect(self._refresh_preview)
            modes.addWidget(radio)
        modes.addStretch(1)
        v.addLayout(modes)

        # 左右分栏：页面模板 | 格线识别
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal, page)
        splitter.addWidget(self._build_page_list_panel(splitter))
        splitter.addWidget(self._build_grid_panel(splitter))
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([340, 300])
        v.addWidget(splitter, 1)

        # 手动框选：识别覆盖不到的版式，人工拖出文本框 / 横线
        manual_row = QtWidgets.QHBoxLayout()
        self.btn_manual = QtWidgets.QPushButton("手动框选…", page)
        self.btn_manual.setObjectName("bg_manual_draw")
        self.btn_manual.setToolTip(
            "在整页大画布上拖出「文本框」（段落）或沿基线拖「横线」（单行），"
            "适用于封面签名处、无格线的空白段落等自动识别覆盖不到的位置"
        )
        self.btn_manual.clicked.connect(self._open_manual_regions)
        self.btn_manual_clear = QtWidgets.QPushButton("清除本页标注", page)
        self.btn_manual_clear.setToolTip("只清除当前选中页的手动标注，不影响识别结果")
        self.btn_manual_clear.clicked.connect(self._clear_manual_regions)
        self.label_manual = QtWidgets.QLabel("", page)
        self.label_manual.setProperty("hint", True)
        manual_row.addWidget(self.btn_manual)
        manual_row.addWidget(self.btn_manual_clear)
        manual_row.addWidget(self.label_manual, 1)
        v.addLayout(manual_row)

        v.addWidget(
            self._hint(
                page,
                "PDF 开箱即用；.docx 需要本机装有 Microsoft Word（Windows）或 LibreOffice。"
                "版式要求严格时，建议先在 Word 中另存为 PDF 再导入。",
            )
        )
        return page

    def _build_page_list_panel(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        """页面模板列表：勾选即入选，顺序即页序，可复制 / 删除。"""
        box = QtWidgets.QWidget(parent)
        v = QtWidgets.QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        v.addWidget(QtWidgets.QLabel("页面模板（勾选为模板页，列表顺序即页序）", box))

        self.list_doc_pages = QtWidgets.QListWidget(box)
        self.list_doc_pages.setObjectName("bg_doc_pages")
        self.list_doc_pages.setIconSize(QtCore.QSize(56, 56))
        self.list_doc_pages.setMinimumHeight(150)
        self.list_doc_pages.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection
        )
        # 支持拖拽调整顺序（列表顺序即页序），拖完刷新"模板 N"文案
        self.list_doc_pages.setDragDropMode(
            QtWidgets.QAbstractItemView.DragDropMode.InternalMove
        )
        self.list_doc_pages.setDefaultDropAction(QtCore.Qt.DropAction.MoveAction)
        self.list_doc_pages.model().rowsMoved.connect(lambda *_: self._refresh_doc_items())
        self.list_doc_pages.itemChanged.connect(self._on_doc_item_changed)
        self.list_doc_pages.currentRowChanged.connect(self._refresh_preview)
        v.addWidget(self.list_doc_pages, 1)

        row1 = QtWidgets.QHBoxLayout()
        self.btn_doc_all = QtWidgets.QPushButton("全选", box)
        self.btn_doc_all.clicked.connect(lambda: self._set_all_doc_pages(True))
        self.btn_doc_none = QtWidgets.QPushButton("全不选", box)
        self.btn_doc_none.clicked.connect(lambda: self._set_all_doc_pages(False))
        row1.addWidget(self.btn_doc_all)
        row1.addWidget(self.btn_doc_none)
        row1.addStretch(1)
        v.addLayout(row1)

        row2 = QtWidgets.QHBoxLayout()
        self.btn_doc_up = QtWidgets.QPushButton("上移", box)
        self.btn_doc_up.clicked.connect(lambda: self._move_doc_page(-1))
        self.btn_doc_down = QtWidgets.QPushButton("下移", box)
        self.btn_doc_down.clicked.connect(lambda: self._move_doc_page(1))
        self.btn_doc_copy = QtWidgets.QPushButton("复制", box)
        self.btn_doc_copy.setToolTip("复制选中页到其后（同一页可重复使用，如印刷模板 + 手写页交替）")
        self.btn_doc_copy.clicked.connect(self._copy_doc_page)
        self.btn_doc_delete = QtWidgets.QPushButton("删除", box)
        self.btn_doc_delete.clicked.connect(self._delete_doc_page)
        for btn in (self.btn_doc_up, self.btn_doc_down, self.btn_doc_copy, self.btn_doc_delete):
            row2.addWidget(btn)
        row2.addStretch(1)
        v.addLayout(row2)

        self.label_doc_status = QtWidgets.QLabel("未选择文档", box)
        self.label_doc_status.setProperty("hint", True)
        self.label_doc_status.setWordWrap(True)
        v.addWidget(self.label_doc_status)
        return box

    def _build_grid_panel(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        """格线识别：类型 + 参数 + 识别动作 + 结果用途。"""
        box = QtWidgets.QWidget(parent)
        v = QtWidgets.QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        group = QtWidgets.QGroupBox("格线识别", box)
        grid = QtWidgets.QGridLayout(group)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)

        grid.addWidget(QtWidgets.QLabel("类型", group), 0, 0)
        self.combo_grid_mode = NoWheelComboBox(group)
        self.combo_grid_mode.setObjectName("bg_combo_grid_mode")
        for name, value in grid_detect.MODES:
            self.combo_grid_mode.addItem(name, userData=value)
        self.combo_grid_mode.currentIndexChanged.connect(self._on_grid_params_changed)
        grid.addWidget(self.combo_grid_mode, 0, 1, 1, 3)

        self.spin_grid_block = self._grid_spin(group, 3, 101, 2, 25)
        self.spin_grid_c = self._grid_spin(group, 0, 60, 1, 10)
        self.spin_grid_segment = self._grid_spin(group, 10, 95, 5, 45, suffix="%")
        self.spin_grid_peak = self._grid_spin(group, 5, 95, 5, 35, suffix="%")
        self.spin_grid_merge = self._grid_spin(group, 0, 60, 1, 8)
        self.spin_grid_gap = self._grid_spin(group, 5, 400, 1, 24)
        pairs = (
            ("阈值块", self.spin_grid_block, "自适应阈值窗口（奇数）：越大越抗噪、越吃细节"),
            ("阈值偏移", self.spin_grid_c, "阈值常量：越大越容易把浅色线当墨迹"),
            ("最短线段", self.spin_grid_segment, "横线最短长度占页宽比例：越大越只保留长直线"),
            ("峰值比例", self.spin_grid_peak, "投影峰值阈值：越大越严格，少误检但可能漏线（竖线按行带高度衡量）"),
            ("合并容差", self.spin_grid_merge, "相邻线间距小于该值（px）视为同一条线"),
            ("最小格距", self.spin_grid_gap, "格距小于该值（px）不当作格线，可滤掉文字横画"),
        )
        for index, (label, widget, tip) in enumerate(pairs):
            r = 1 + index // 2
            c = (index % 2) * 2
            lab = QtWidgets.QLabel(label, group)
            lab.setToolTip(tip)
            widget.setToolTip(tip)
            grid.addWidget(lab, r, c)
            grid.addWidget(widget, r, c + 1)
        v.addWidget(group)

        actions = QtWidgets.QHBoxLayout()
        self.btn_detect_page = QtWidgets.QPushButton("识别本页", box)
        self.btn_detect_page.setProperty("primary", True)
        self.btn_detect_page.clicked.connect(self._detect_current_page)
        self.btn_detect_all = QtWidgets.QPushButton("识别全部", box)
        self.btn_detect_all.clicked.connect(self._detect_all_pages)
        self.btn_detect_clear = QtWidgets.QPushButton("清除结果", box)
        self.btn_detect_clear.clicked.connect(self._clear_grid_results)
        actions.addWidget(self.btn_detect_page)
        actions.addWidget(self.btn_detect_all)
        actions.addWidget(self.btn_detect_clear)
        actions.addStretch(1)
        v.addLayout(actions)

        use = QtWidgets.QGroupBox("识别结果用途", box)
        uv = QtWidgets.QVBoxLayout(use)
        uv.setContentsMargins(8, 6, 8, 8)
        self.radio_use_layout = QtWidgets.QRadioButton(
            "校准排版：按格线设置边距 / 行距 / 字号 / 字距", use
        )
        self.radio_use_layout.setObjectName("bg_use_layout")
        self.radio_use_layout.setToolTip("让手写正好落在格子或横线上，不改动文字区域")
        self.radio_use_regions = QtWidgets.QRadioButton(
            "生成文字区域：每格 / 每行一个可编辑区域", use
        )
        self.radio_use_regions.setObjectName("bg_use_regions")
        self.radio_use_regions.setToolTip(
            "勾选后底图按「保留完整底图」使用（不擦高亮），区域可在主界面逐个填写"
        )
        self.radio_use_layout.setChecked(True)
        for radio in (self.radio_use_layout, self.radio_use_regions):
            radio.toggled.connect(self._on_grid_usage_changed)
            uv.addWidget(radio)
        row_granularity = QtWidgets.QHBoxLayout()
        row_granularity.addSpacing(20)
        self.label_granularity = QtWidgets.QLabel("区域粒度", use)
        row_granularity.addWidget(self.label_granularity)
        self.combo_granularity = NoWheelComboBox(use)
        self.combo_granularity.setObjectName("bg_combo_granularity")
        self.combo_granularity.addItem("每格一个区域（逐格填写）", userData="cell")
        self.combo_granularity.addItem("每行一个区域（整行书写）", userData="row")
        self.combo_granularity.setToolTip(
            "方格纸每格一个区域适合表格填空；作文纸建议每行一个区域，区域少也更好填"
        )
        self.combo_granularity.currentIndexChanged.connect(self._on_granularity_changed)
        row_granularity.addWidget(self.combo_granularity, 1)
        uv.addLayout(row_granularity)
        v.addWidget(use)

        self.label_grid_summary = QtWidgets.QLabel("尚未识别", box)
        self.label_grid_summary.setObjectName("bg_grid_summary")
        self.label_grid_summary.setProperty("hint", True)
        self.label_grid_summary.setWordWrap(True)
        v.addWidget(self.label_grid_summary)
        v.addStretch(1)
        # 初始为「校准排版」：区域粒度控件此时不可用
        self._on_grid_usage_changed()
        return box

    def _grid_spin(
        self,
        parent: QtWidgets.QWidget,
        low: int,
        high: int,
        step: int,
        value: int,
        suffix: str = "",
    ) -> NoWheelSpinBox:
        spin = NoWheelSpinBox(parent)
        spin.setRange(low, high)
        spin.setSingleStep(step)
        spin.setValue(value)
        if suffix:
            spin.setSuffix(suffix)
        spin.valueChanged.connect(self._on_grid_params_changed)
        return spin

    def _build_gallery_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        v = QtWidgets.QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(QtWidgets.QLabel("内置素材（backgrounds/ 文件夹）", page))
        self.gallery = QtWidgets.QListWidget(page)
        self.gallery.setObjectName("bg_gallery")
        self.gallery.setViewMode(QtWidgets.QListView.ViewMode.IconMode)
        self.gallery.setIconSize(QtCore.QSize(96, 96))
        self.gallery.setGridSize(QtCore.QSize(120, 166))
        self.gallery.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)
        self.gallery.setMovement(QtWidgets.QListView.Movement.Static)
        self.gallery.setWordWrap(True)
        self.gallery.setSpacing(4)
        self.gallery.currentItemChanged.connect(self._refresh_preview)
        self.gallery.itemDoubleClicked.connect(self._on_gallery_double_clicked)
        v.addWidget(self.gallery, 1)
        v.addWidget(
            self._hint(
                page,
                "双击可直接应用；把自备图片放进 backgrounds/ 后重新打开本窗口即可看到。",
            )
        )
        return page

    def _build_paper_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        v = QtWidgets.QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        grid.addWidget(QtWidgets.QLabel("纸张尺寸", page), 0, 0)
        self.combo_size = NoWheelComboBox(page)
        self.combo_size.setObjectName("bg_combo_size")
        for name, w, h in paper.PAPER_SIZES:
            self.combo_size.addItem(name, userData=(w, h))
        self.combo_size.addItem("自定义尺寸…", userData=None)
        self.combo_size.currentIndexChanged.connect(self._on_size_preset_changed)
        grid.addWidget(self.combo_size, 0, 1, 1, 3)

        grid.addWidget(QtWidgets.QLabel("宽", page), 1, 0)
        self.spin_width = NoWheelSpinBox(page)
        self.spin_width.setObjectName("bg_spin_width")
        self.spin_width.setRange(200, 20000)
        self.spin_width.setSingleStep(100)
        self.spin_width.valueChanged.connect(self._on_paper_edited)
        grid.addWidget(self.spin_width, 1, 1)
        grid.addWidget(QtWidgets.QLabel("高", page), 1, 2)
        self.spin_height = NoWheelSpinBox(page)
        self.spin_height.setObjectName("bg_spin_height")
        self.spin_height.setRange(200, 20000)
        self.spin_height.setSingleStep(100)
        self.spin_height.valueChanged.connect(self._on_paper_edited)
        grid.addWidget(self.spin_height, 1, 3)

        grid.addWidget(QtWidgets.QLabel("底色", page), 2, 0)
        self.combo_color = NoWheelComboBox(page)
        self.combo_color.setObjectName("bg_combo_color")
        self.combo_color.setEditable(True)
        for name, value in paper.PAPER_COLORS:
            self.combo_color.addItem(f"{name}  {value}", userData=value)
        self.combo_color.currentTextChanged.connect(self._on_paper_edited)
        grid.addWidget(self.combo_color, 2, 1)
        self.btn_color = QtWidgets.QPushButton("取色…", page)
        self.btn_color.clicked.connect(self._pick_paper_color)
        grid.addWidget(self.btn_color, 2, 2, 1, 2)

        grid.addWidget(QtWidgets.QLabel("纹路", page), 3, 0)
        self.combo_rule = NoWheelComboBox(page)
        self.combo_rule.setObjectName("bg_combo_rule")
        for name, value in paper.RULE_STYLES:
            self.combo_rule.addItem(name, userData=value)
        self.combo_rule.currentIndexChanged.connect(self._on_paper_edited)
        grid.addWidget(self.combo_rule, 3, 1)
        self.edit_rule_color = QtWidgets.QLineEdit(page)
        self.edit_rule_color.setObjectName("bg_edit_rule_color")
        self.edit_rule_color.setPlaceholderText("#a8c6e0")
        self.edit_rule_color.editingFinished.connect(self._on_paper_edited)
        grid.addWidget(self.edit_rule_color, 3, 2)
        self.btn_rule_color = QtWidgets.QPushButton("取色…", page)
        self.btn_rule_color.clicked.connect(self._pick_rule_color)
        grid.addWidget(self.btn_rule_color, 3, 3)

        grid.addWidget(QtWidgets.QLabel("线距", page), 4, 0)
        self.spin_gap = NoWheelSpinBox(page)
        self.spin_gap.setObjectName("bg_spin_gap")
        self.spin_gap.setRange(20, 2000)
        self.spin_gap.setSingleStep(10)
        self.spin_gap.valueChanged.connect(self._on_paper_edited)
        grid.addWidget(self.spin_gap, 4, 1)
        grid.addWidget(QtWidgets.QLabel("线宽", page), 4, 2)
        self.spin_rule_width = NoWheelSpinBox(page)
        self.spin_rule_width.setObjectName("bg_spin_rule_width")
        self.spin_rule_width.setRange(0, 20)
        self.spin_rule_width.valueChanged.connect(self._on_paper_edited)
        grid.addWidget(self.spin_rule_width, 4, 3)

        grid.addWidget(QtWidgets.QLabel("边距", page), 5, 0)
        self.spin_margin = NoWheelSpinBox(page)
        self.spin_margin.setObjectName("bg_spin_margin")
        self.spin_margin.setRange(0, 1000)
        self.spin_margin.setSingleStep(10)
        self.spin_margin.valueChanged.connect(self._on_paper_edited)
        grid.addWidget(self.spin_margin, 5, 1)
        v.addLayout(grid)

        # 常见组合一键套用，省得逐项调
        quick = QtWidgets.QHBoxLayout()
        quick.addWidget(QtWidgets.QLabel("快捷模板", page))
        for name, rule, gap, margin in (
            ("信纸横线", "line", 120, 120),
            ("作文方格", "grid", 150, 120),
            ("竖排信笺", "vertical", 120, 120),
            ("素纸", "none", 120, 120),
        ):
            btn = QtWidgets.QPushButton(name, page)
            btn.clicked.connect(
                lambda _checked=False, r=rule, g=gap, m=margin: self._apply_paper_template(r, g, m)
            )
            quick.addWidget(btn)
        quick.addStretch(1)
        v.addLayout(quick)

        v.addWidget(
            self._hint(
                page,
                "生成的纸张会保存在 backgrounds/自定义纸张/，之后可直接在「内置素材」里复用。",
            )
        )
        v.addStretch(1)

        # 默认值：A4 300 DPI 纯白横线纸（最常用）
        self.spin_width.setValue(paper.PAPER_SIZES[0][1])
        self.spin_height.setValue(paper.PAPER_SIZES[0][2])
        self.spin_gap.setValue(120)
        self.spin_rule_width.setValue(2)
        self.spin_margin.setValue(120)
        self.combo_color.setCurrentText("纯白  #ffffff")
        self.edit_rule_color.setText("#a8c6e0")
        self.combo_rule.setCurrentIndex(1)  # 横线
        return page

    def _hint(self, parent: QtWidgets.QWidget, text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text, parent)
        label.setWordWrap(True)
        label.setProperty("hint", True)
        return label

    # ------------------------------------------------------------------
    # 初始状态
    # ------------------------------------------------------------------
    def _restore_current(self, current_path: str, current_pages: list[str]) -> None:
        """按主窗口当前背景回填，并定位到对应来源页。"""
        row = 0
        if self._initial_document:
            # 上次用的是文档模板：回到文档页并重新载入源文档（勾选 / 顺序随后恢复）
            self.edit_doc.setText(self._initial_document)
            row = 2
        elif current_pages:
            self.list_pages.clear()
            for p in current_pages:
                self._append_page_item(p)
            self.edit_image.setText(current_pages[0])
            row = 1
        elif current_path:
            suffix = Path(current_path).suffix.lower()
            if suffix in DOC_SUFFIXES:
                self.edit_doc.setText(current_path)
                row = 2
            else:
                self.edit_image.setText(current_path)
                row = 0
        else:
            row = 3  # 首次使用直接展示内置素材，挑一张最快
        self.list_sources.setCurrentRow(row)

    # ------------------------------------------------------------------
    # 来源切换
    # ------------------------------------------------------------------
    def _source_key(self, row: int | None = None) -> str:
        row = self.list_sources.currentRow() if row is None else row
        item = self.list_sources.item(row) if row >= 0 else None
        return str(item.data(QtCore.Qt.ItemDataRole.UserRole)) if item else "image"

    def _on_source_changed(self, row: int) -> None:
        self.stack.setCurrentIndex(max(0, row))
        if self._source_key(row) == "gallery" and not self._gallery_loaded:
            self._load_gallery()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # 文件选择 / 类型分流
    # ------------------------------------------------------------------
    def _pick_files(self) -> None:
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "选择背景 / 底图", self._start_dir(), _ALL_FILTER
        )
        if paths:
            self.route_files(paths)

    def _pick_image(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "选择背景图片", self._start_dir(), _IMAGE_FILTER
        )
        if path:
            self.route_files([path])

    def _pick_document(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "选择 PDF / Word 文档", self._start_dir(), _DOC_FILTER
        )
        if path:
            self.route_files([path])

    def _start_dir(self) -> str:
        """文件对话框默认打开 backgrounds/（便携模式放素材的位置）。"""
        directory = Path(assets_root()) / "backgrounds"
        return str(directory if directory.is_dir() else Path.home())

    # ------------------------------------------------------------------
    # 文档页面模板：载入 / 勾选 / 排序 / 复制 / 删除
    # ------------------------------------------------------------------
    def _doc_cache_root(self) -> Path:
        """页面渲染缓存目录（按「路径 + mtime + 大小」分桶，重复打开秒开）。"""
        if self._cache_dir is not None:
            return self._cache_dir
        return Path(assets_root()) / "output" / ".preview_cache" / "dialog"

    def _on_doc_path_changed(self, _text: str) -> None:
        self._doc_load_timer.start()
        self._refresh_preview()

    def _set_doc_status(self, text: str) -> None:
        self.label_doc_status.setText(text)

    def _start_doc_load(self) -> None:
        """路径确定后渲染页面：命中缓存直接用，否则后台线程渲染。"""
        path = self.edit_doc.text().strip()
        self._grid_results.clear()
        self._grid_snapshot = None
        self.list_doc_pages.blockSignals(True)
        self.list_doc_pages.clear()
        self.list_doc_pages.blockSignals(False)
        self._update_grid_summary()
        if not path:
            self._set_doc_status("未选择文档")
            self._refresh_preview()
            return
        file = Path(path)
        if not file.is_file():
            self._set_doc_status("文件不存在")
            self._refresh_preview()
            return
        try:
            stat = file.stat()
        except OSError as exc:
            self._set_doc_status(f"无法读取文件：{exc}")
            self._refresh_preview()
            return
        if stat.st_size == 0:
            self._set_doc_status("文件为空，请重新选择（或先另存为 PDF）")
            self._refresh_preview()
            return
        if self._render_thread is not None and self._render_thread.isRunning():
            return

        key = hashlib.sha1(
            f"{file.resolve()}|{int(stat.st_mtime)}|{stat.st_size}|200".encode()
        ).hexdigest()[:12]
        out_dir = self._doc_cache_root() / "doc_tpl" / key
        manifest = out_dir / "pages.json"
        if manifest.is_file():
            try:
                names = json.loads(manifest.read_text("utf-8")).get("pages", [])
                cached = [str(out_dir / name) for name in names]
                if cached and all(Path(p).is_file() for p in cached):
                    self._on_pages_ready(cached)
                    return
            except (OSError, ValueError):
                pass

        self._set_doc_status("正在渲染页面…")
        self._refresh_preview()
        thread = _PagesRenderThread(path, out_dir)
        thread.ready.connect(self._on_pages_ready)
        thread.failed.connect(self._on_pages_failed)
        thread.finished.connect(self._on_render_thread_finished)
        self._render_thread = thread
        thread.start()

    def _on_render_thread_finished(self) -> None:
        self._render_thread = None

    def _on_pages_failed(self, message: str) -> None:
        self._set_doc_status(f"页面渲染失败：{message}")
        self._refresh_preview()

    def _on_pages_ready(self, pages: list) -> None:
        pages = [str(p) for p in pages]
        if not pages:
            self._set_doc_status("文档没有页面")
            return
        out_dir = Path(pages[0]).parent
        try:
            manifest = out_dir / "pages.json"
            manifest.write_text(
                json.dumps({"pages": [Path(p).name for p in pages]}, ensure_ascii=False),
                "utf-8",
            )
        except OSError:
            pass  # 缓存清单写失败不影响本次使用
        template = self._initial_template if not self._applied_template else None
        self.populate_doc_pages(pages, template)

    def populate_doc_pages(
        self, pages: list[str], template: list[dict] | None = None
    ) -> None:
        """用渲染好的页面填充模板列表（``template`` 用于恢复上次的勾选与顺序）。"""
        page_by_source = {index + 1: path for index, path in enumerate(pages)}
        entries: list[dict] = []
        if template:
            for entry in template:
                source = int(entry.get("source") or 0)
                path = page_by_source.get(source)
                if path:
                    entries.append(
                        {
                            "path": path,
                            "source": source,
                            "checked": True,
                            # 手动框选的标注跟着模板页一起恢复
                            "manual": [dict(item) for item in (entry.get("manual") or [])],
                        }
                    )
            referenced = {int(e.get("source") or 0) for e in template}
            for source, path in page_by_source.items():
                if source not in referenced:
                    entries.append({"path": path, "source": source, "checked": False})
        else:
            entries = [
                {"path": path, "source": source, "checked": True}
                for source, path in page_by_source.items()
            ]

        self.list_doc_pages.blockSignals(True)
        self.list_doc_pages.clear()
        for entry in entries:
            item = QtWidgets.QListWidgetItem()
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                QtCore.Qt.CheckState.Checked
                if entry["checked"]
                else QtCore.Qt.CheckState.Unchecked
            )
            data = {"path": entry["path"], "source": entry["source"]}
            if entry.get("manual"):
                data["manual"] = [dict(item) for item in entry["manual"]]
            item.setData(QtCore.Qt.ItemDataRole.UserRole, data)
            item.setIcon(_cached_thumb_icon(entry["path"], 56))
            self.list_doc_pages.addItem(item)
        self.list_doc_pages.blockSignals(False)
        self._applied_template = False
        self._refresh_doc_items()
        if self.list_doc_pages.count():
            self._select_only(0)
        self._refresh_preview()

    def _doc_entries(self) -> list[dict]:
        entries = []
        for index in range(self.list_doc_pages.count()):
            item = self.list_doc_pages.item(index)
            data = item.data(QtCore.Qt.ItemDataRole.UserRole) or {}
            entries.append(
                {
                    "path": str(data.get("path", "")),
                    "source": int(data.get("source") or 0),
                    "checked": item.checkState() == QtCore.Qt.CheckState.Checked,
                    "manual": list(data.get("manual") or []),
                    "item": item,
                }
            )
        return entries

    def _doc_checked_entries(self) -> list[dict]:
        return [entry for entry in self._doc_entries() if entry["checked"]]

    def _refresh_doc_items(self) -> None:
        """刷新条目文案（页序 + 源页 + 识别结果）与状态栏。"""
        self.list_doc_pages.blockSignals(True)
        total = self.list_doc_pages.count()
        for index in range(total):
            item = self.list_doc_pages.item(index)
            data = item.data(QtCore.Qt.ItemDataRole.UserRole) or {}
            source = int(data.get("source") or 0)
            result = self._grid_results.get(str(data.get("path", "")))
            text = f"模板 {index + 1} · 源第 {source} 页"
            if result is not None:
                text += f" · {result.describe()}"
            manual = list(data.get("manual") or [])
            if manual:
                text += f" · 手动标注 {len(manual)} 处"
            item.setText(text)
        self.list_doc_pages.blockSignals(False)

        checked = len(self._doc_checked_entries())
        if total == 0:
            self._set_doc_status("页面已清空，可重新选择文档或重载页面")
            self._update_apply_enabled()
            return
        status = f"共 {total} 页，已勾选 {checked} 页"
        if self._grid_results:
            grids = sum(1 for r in self._grid_results.values() if r.kind == "grid")
            lines = sum(1 for r in self._grid_results.values() if r.kind == "lines")
            status += f" · 已识别：方格 {grids} 页 / 横线 {lines} 页"
        self._set_doc_status(status)
        self._update_grid_summary()
        self._update_apply_enabled()

    def _on_doc_item_changed(self, _item: QtWidgets.QListWidgetItem) -> None:
        self._refresh_doc_items()
        self._refresh_preview()

    def _set_all_doc_pages(self, checked: bool) -> None:
        state = (
            QtCore.Qt.CheckState.Checked if checked else QtCore.Qt.CheckState.Unchecked
        )
        self.list_doc_pages.blockSignals(True)
        for index in range(self.list_doc_pages.count()):
            self.list_doc_pages.item(index).setCheckState(state)
        self.list_doc_pages.blockSignals(False)
        self._refresh_doc_items()
        self._refresh_preview()

    def _select_only(self, row: int) -> None:
        """单选一行：先清掉旧选区，避免「复制后旧行仍被选中」导致后续误删。"""
        self.list_doc_pages.clearSelection()
        if 0 <= row < self.list_doc_pages.count():
            self.list_doc_pages.setCurrentRow(row)

    def _selected_doc_rows(self) -> list[int]:
        rows = sorted(index.row() for index in self.list_doc_pages.selectedIndexes())
        if not rows:
            row = self.list_doc_pages.currentRow()
            return [row] if row >= 0 else []
        return rows

    def _move_doc_page(self, delta: int) -> None:
        """上移 / 下移：多选时整块移动，并保持块内顺序。"""
        rows = self._selected_doc_rows()
        if not rows:
            return
        count = self.list_doc_pages.count()
        if delta < 0:
            if rows[0] <= 0:
                return
            order = rows  # 从上往下搬，防止互相覆盖
        else:
            if rows[-1] >= count - 1:
                return
            order = list(reversed(rows))
        self.list_doc_pages.blockSignals(True)
        for row in order:
            item = self.list_doc_pages.takeItem(row)
            self.list_doc_pages.insertItem(row + delta, item)
        self.list_doc_pages.blockSignals(False)
        self._select_only(rows[0] + delta)
        self._refresh_doc_items()
        self._refresh_preview()

    def _copy_doc_page(self) -> None:
        rows = self._selected_doc_rows()
        if not rows:
            return
        insert_at = rows[-1] + 1
        self.list_doc_pages.blockSignals(True)
        for offset, row in enumerate(rows):
            source_item = self.list_doc_pages.item(row)
            data = copy.deepcopy(source_item.data(QtCore.Qt.ItemDataRole.UserRole) or {})
            clone = QtWidgets.QListWidgetItem()
            clone.setFlags(clone.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            clone.setCheckState(source_item.checkState())
            clone.setData(QtCore.Qt.ItemDataRole.UserRole, data)
            clone.setIcon(source_item.icon())
            self.list_doc_pages.insertItem(insert_at + offset, clone)
        self.list_doc_pages.blockSignals(False)
        self._select_only(insert_at)
        self._refresh_doc_items()
        self._refresh_preview()

    def _delete_doc_page(self) -> None:
        rows = self._selected_doc_rows()
        if not rows:
            return
        self.list_doc_pages.blockSignals(True)
        for row in sorted(rows, reverse=True):
            self.list_doc_pages.takeItem(row)
        self.list_doc_pages.blockSignals(False)
        self._refresh_doc_items()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # 格线识别
    # ------------------------------------------------------------------
    def _grid_params(self) -> grid_detect.GridParams:
        return grid_detect.grid_params_from_ui(
            mode=str(self.combo_grid_mode.currentData() or "auto"),
            block_size=self.spin_grid_block.value(),
            threshold_c=self.spin_grid_c.value(),
            segment_percent=self.spin_grid_segment.value(),
            peak_percent=self.spin_grid_peak.value(),
            merge_tol=self.spin_grid_merge.value(),
            min_gap=self.spin_grid_gap.value(),
        )

    def _on_grid_params_changed(self, *_args) -> None:
        """参数一改，旧结果就不作数了（避免用旧结果算新排版）。"""
        if not hasattr(self, "label_grid_summary"):
            return
        self._grid_results.clear()
        self._grid_snapshot = None
        self._refresh_doc_items()
        self.label_grid_summary.setText("参数已修改，请重新识别")
        self._refresh_preview()

    def _on_grid_usage_changed(self, *_args) -> None:
        """选「生成文字区域」时强制保留完整底图（两套区域不混用）。"""
        regions_mode = self.radio_use_regions.isChecked()
        self.radio_extract.setEnabled(not regions_mode)
        self.radio_keep.setEnabled(not regions_mode)
        self.combo_granularity.setEnabled(regions_mode)
        self.label_granularity.setEnabled(regions_mode)
        if regions_mode:
            self.radio_keep.setChecked(True)
        self._update_grid_summary()
        self._update_apply_enabled()

    def _on_granularity_changed(self, *_args) -> None:
        self._update_grid_summary()
        self._update_apply_enabled()

    def _per_row(self) -> bool:
        return str(self.combo_granularity.currentData() or "cell") == "row"

    def _update_grid_summary(self) -> None:
        if not hasattr(self, "label_grid_summary"):
            return
        self._refresh_manual_label()
        manual_total = sum(
            len(entry.get("manual") or []) for entry in self._doc_checked_entries()
        )
        manual_note = f"手动标注 {manual_total} 处" if manual_total else ""
        if not self._grid_results:
            self.label_grid_summary.setText(
                "尚未识别" + (f"；{manual_note}" if manual_note else "")
            )
            return
        grids = sum(1 for r in self._grid_results.values() if r.kind == "grid")
        lines = sum(1 for r in self._grid_results.values() if r.kind == "lines")
        none = len(self._grid_results) - grids - lines
        text = f"已识别 {len(self._grid_results)} 页：方格 {grids} 页、横线 {lines} 页"
        if none:
            text += f"、未识别 {none} 页"
        if self.radio_use_regions.isChecked():
            per_row = self._per_row()
            total = sum(
                (r.rows if per_row else r.cell_count)
                for r in self._grid_results.values()
                if r.ok
            )
            granularity = "每行一个" if per_row else "每格一个"
            cap = self._grid_params().max_regions
            note = f"；上限 {cap}，超出不生成" if total > cap else ""
            text += f"；将生成约 {total} 个区域（{granularity}{note}）"
        if manual_note:
            text += f"；{manual_note}"
        if "page_top_margins" in self._checked_layout_hint():
            text += "；各页格线起点不同，已按页适配上边距"
        self.label_grid_summary.setText(text)

    def _detect_current_page(self) -> None:
        row = self.list_doc_pages.currentRow()
        if row < 0:
            self.label_grid_summary.setText("请先载入并选中一页")
            return
        self._detect_items([self.list_doc_pages.item(row)])

    def _detect_all_pages(self) -> None:
        items = [entry["item"] for entry in self._doc_checked_entries()]
        if not items:
            items = [self.list_doc_pages.item(i) for i in range(self.list_doc_pages.count())]
        self._detect_items(items)

    def _detect_items(self, items: list[QtWidgets.QListWidgetItem]) -> None:
        if not items:
            self.label_grid_summary.setText("请先载入文档页面")
            return
        params = self._grid_params()
        failed: list[str] = []
        with busy_cursor():
            for item in items:
                data = item.data(QtCore.Qt.ItemDataRole.UserRole) or {}
                path = str(data.get("path", ""))
                if not path:
                    continue
                try:
                    with Image.open(path) as image:
                        self._grid_results[path] = grid_detect.detect_grid(image, params)
                except Exception as exc:  # noqa: BLE001 - 单页失败不影响其余页
                    failed.append(f"{Path(path).name}: {exc}")
        self._grid_snapshot = params
        self._refresh_doc_items()
        if failed:
            self.label_grid_summary.setText(
                f"部分页面识别失败（{len(failed)} 页）：{failed[0]}"
            )
        self._refresh_preview()

    def _clear_grid_results(self) -> None:
        self._grid_results.clear()
        self._grid_snapshot = None
        self._refresh_doc_items()
        self.label_grid_summary.setText("已清除识别结果")
        self._refresh_preview()

    # ------------------------------------------------------------------
    # 手动框选：在模板页上人工画文本框 / 横线
    # ------------------------------------------------------------------
    def _manual_items(self, item: QtWidgets.QListWidgetItem | None) -> list[dict]:
        if item is None:
            return []
        data = item.data(QtCore.Qt.ItemDataRole.UserRole) or {}
        return [dict(entry) for entry in (data.get("manual") or [])]

    def _set_manual_items(
        self, item: QtWidgets.QListWidgetItem, items: list[dict]
    ) -> None:
        data = dict(item.data(QtCore.Qt.ItemDataRole.UserRole) or {})
        if items:
            data["manual"] = [dict(entry) for entry in items]
        else:
            data.pop("manual", None)
        item.setData(QtCore.Qt.ItemDataRole.UserRole, data)

    def _manual_regions(self) -> list[TextRegion]:
        """手动标注转文字区域：一个框 = 一个区域（带自己的文字与颜色）。

        页号取模板页序（与格线区域一致）；横线区域 ``valign="bottom"``，
        让文字压在用户画的那条基线上；颜色作为该框的墨色，多个框一眼可分。
        """
        regions: list[TextRegion] = []
        for page_index, entry in enumerate(self._doc_checked_entries(), start=1):
            for item in entry.get("manual") or []:
                x, y = int(item.get("x", 0)), int(item.get("y", 0))
                w, h = int(item.get("w", 0)), int(item.get("h", 0))
                if w < 4 or h < 4:
                    continue
                is_line = item.get("kind") == "line"
                regions.append(
                    TextRegion(
                        x=x,
                        y=y,
                        w=w,
                        h=h,
                        page=page_index,
                        text=str(item.get("text") or ""),
                        color=item.get("color") or None,
                        valign="bottom" if is_line else "top",
                    )
                )
        return regions

    def _manual_line_height(self, result) -> int:
        """横线默认行高：优先用该页识别出的行带高度 / 行距。"""
        if result is not None and getattr(result, "ok", False):
            value = float(getattr(result, "row_pitch", 0) or 0) or float(
                getattr(result, "cell_h", 0) or 0
            )
            if value >= 12:
                return int(round(value))
        return 60

    def _open_manual_regions(self) -> None:
        item = self.list_doc_pages.currentItem()
        if item is None:
            QtWidgets.QMessageBox.information(
                self, "请先选择页面", "先载入文档并在左侧列表里选中一页，再手动框选。"
            )
            return
        data = item.data(QtCore.Qt.ItemDataRole.UserRole) or {}
        path = str(data.get("path", ""))
        if not (path and Path(path).is_file()):
            QtWidgets.QMessageBox.warning(self, "页面不可用", "该页图片已失效，请重新载入文档。")
            return
        result = self._grid_results.get(path)
        dialog = ManualRegionDialog(
            self,
            page_path=path,
            page_label=(
                f"模板第 {self.list_doc_pages.currentRow() + 1} 页"
                f"（源第 {int(data.get('source') or 0)} 页）"
            ),
            items=self._manual_items(item),
            line_height=self._manual_line_height(result),
            grid=result,
        )
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        self._set_manual_items(item, dialog.items)
        self._refresh_doc_items()
        self._refresh_manual_label()
        self._refresh_preview()

    def _clear_manual_regions(self) -> None:
        item = self.list_doc_pages.currentItem()
        if item is None:
            return
        if not self._manual_items(item):
            self.label_manual.setText("当前页没有手动标注")
            return
        self._set_manual_items(item, [])
        self._refresh_doc_items()
        self._refresh_manual_label()
        self._refresh_preview()

    def _refresh_manual_label(self) -> None:
        """当前页标注数 + 全部勾选页合计（提示会生成多少区域）。"""
        if not hasattr(self, "label_manual"):
            return
        current = self._manual_items(self.list_doc_pages.currentItem())
        total = sum(len(entry.get("manual") or []) for entry in self._doc_checked_entries())
        parts = []
        if current:
            boxes = sum(1 for entry in current if entry.get("kind") == "box")
            parts.append(f"当前页 {len(current)} 处（框 {boxes} · 线 {len(current) - boxes}）")
        else:
            parts.append("当前页无标注")
        if total:
            parts.append(f"勾选页合计 {total} 处，应用后写入文字区域")
        self.label_manual.setText("；".join(parts))

    def _checked_layout_hint(self) -> dict[str, object]:
        """多页识别结果的排版建议：各页 hint 取中位数，避免个别页带偏。

        例外是**上边距**：多页模板的首页往往带页眉（标题 / 班级姓名栏），格线起点
        比后面几页低一两行，取中位数会让首页文字压到页眉上。所以各页上边距不一致时
        额外返回 ``page_top_margins``（按勾选页序），引擎按页取用；相同时不返回，
        保持单值参数的简单行为。
        """
        hints = [
            result.layout_hint()
            for entry in self._doc_checked_entries()
            if (result := self._grid_results.get(entry["path"])) is not None
            and result.ok
        ]
        hints = [hint for hint in hints if hint]
        if not hints:
            return {}
        keys = set().union(*(hint.keys() for hint in hints))
        hint: dict[str, object] = {
            key: int(round(statistics.median(values)))
            for key in keys
            if (values := [h[key] for h in hints if key in h])
        }
        tops = [int(h["top_margin"]) for h in hints if "top_margin" in h]
        if len(tops) == len(hints) and len(set(tops)) > 1:
            hint["page_top_margins"] = tops
            # 界面显示首页的值（用户看到的就是第一页的实际边距）
            hint["top_margin"] = tops[0]
        return hint

    def _checked_grid_regions(self) -> list[TextRegion]:
        """按勾选页序生成区域；页号与模板页序一致（1 基）。"""
        regions: list[TextRegion] = []
        params = self._grid_snapshot or self._grid_params()
        for page_index, entry in enumerate(self._doc_checked_entries(), start=1):
            result = self._grid_results.get(entry["path"])
            if result is None or not result.ok:
                continue
            remaining = params.max_regions - len(regions)
            if remaining <= 0:
                break
            regions.extend(
                grid_detect.regions_from_grid(
                    result, page_index, limit=remaining, per_row=self._per_row()
                )
            )
        return regions

    def route_files(self, paths: list[str]) -> None:
        """按扩展名把文件分流到对应来源页（本功能的核心规则）。

        - 全是图片：1 张 → 本地图片；多张 → 多页图片（追加到现有列表）
        - 含文档：第一份文档 → 文档底图
        - 其余：提示不支持，不做任何变更
        """
        images: list[str] = []
        documents: list[str] = []
        unknown: list[str] = []
        for raw in paths:
            path = str(raw or "").strip()
            if not path:
                continue
            suffix = Path(path).suffix.lower()
            if suffix in IMAGE_SUFFIXES:
                images.append(path)
            elif suffix in DOC_SUFFIXES:
                documents.append(path)
            else:
                unknown.append(Path(path).name)

        if documents:
            self.edit_doc.setText(documents[0])
            self.list_sources.setCurrentRow(2)
            if len(documents) > 1:
                QtWidgets.QMessageBox.information(
                    self,
                    "一次导入一份文档",
                    "一次只能导入一份 PDF / Word 文档底图，已使用第一份：\n"
                    f"{Path(documents[0]).name}",
                )
        if images:
            if len(images) == 1 and not self.list_pages.count():
                self.edit_image.setText(images[0])
                self.list_sources.setCurrentRow(0)
            else:
                for image in images:
                    self._append_page_item(image)
                self.list_sources.setCurrentRow(1)
                self.list_pages.setCurrentRow(0)
        if unknown:
            QtWidgets.QMessageBox.warning(
                self,
                "不支持的文件",
                "以下文件类型无法作为背景使用：\n"
                + "、".join(unknown)
                + "\n\n图片支持："
                + " ".join(IMAGE_SUFFIXES)
                + "\n文档支持："
                + " ".join(DOC_SUFFIXES),
            )
        self._refresh_preview()

    # ------------------------------------------------------------------
    # 多页图片
    # ------------------------------------------------------------------
    def _append_page_item(self, path: str) -> None:
        size = _image_size(path)
        text = Path(path).name + (f"（{size[0]}×{size[1]}）" if size else "")
        item = QtWidgets.QListWidgetItem(text)
        item.setData(QtCore.Qt.ItemDataRole.UserRole, path)
        item.setToolTip(path)
        self.list_pages.addItem(item)

    def _add_pages(self) -> None:
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "添加逐页背景图片", self._start_dir(), _IMAGE_FILTER
        )
        if not paths:
            return
        start = self.list_pages.count()
        for path in paths:
            self._append_page_item(path)
        self.list_pages.setCurrentRow(start)

    def _page_paths(self) -> list[str]:
        return [
            str(self.list_pages.item(i).data(QtCore.Qt.ItemDataRole.UserRole))
            for i in range(self.list_pages.count())
        ]

    def _remove_page(self) -> None:
        row = self.list_pages.currentRow()
        if row >= 0:
            self.list_pages.takeItem(row)
            self._refresh_preview()

    def _move_page(self, delta: int) -> None:
        row = self.list_pages.currentRow()
        target = row + delta
        if row < 0 or not (0 <= target < self.list_pages.count()):
            return
        item = self.list_pages.takeItem(row)
        self.list_pages.insertItem(target, item)
        self.list_pages.setCurrentRow(target)
        self._refresh_preview()

    def _clear_pages(self) -> None:
        self.list_pages.clear()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # 内置素材
    # ------------------------------------------------------------------
    def _load_gallery(self) -> None:
        """扫描 backgrounds/（含子目录）先列出条目，缩略图随后分批填充。

        素材多时一次性解码几十张大图会卡住窗口（实测 ~90ms/张），
        因此先建条目再逐张塞图标，用户立刻能看到列表。
        """
        self._gallery_loaded = True
        root = Path(assets_root()) / "backgrounds"
        self.gallery.clear()
        self._icon_queue.clear()
        if not root.is_dir():
            return
        files: list[Path] = []
        for path in root.rglob("*"):
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
                files.append(path)
        for path in sorted(files, key=lambda p: (len(p.parts), str(p))):
            try:
                rel = path.relative_to(root)
            except ValueError:
                rel = Path(path.name)
            title = str(rel.with_suffix("")) if rel.parent != Path(".") else path.stem
            item = QtWidgets.QListWidgetItem(title)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(str(path))
            self.gallery.addItem(item)
            self._icon_queue.append((item, str(path)))
        if self._icon_queue:
            self._icon_timer.start()

    def _fill_icons(self) -> None:
        """逐个填充缩略图（每轮少量，避免阻塞界面）。"""
        for _ in range(2):
            if not self._icon_queue:
                self._icon_timer.stop()
                return
            item, path = self._icon_queue.pop(0)
            icon = _cached_thumb_icon(path)
            if not icon.isNull():
                item.setIcon(icon)

    def _on_gallery_double_clicked(self, item: QtWidgets.QListWidgetItem) -> None:
        """双击内置素材 = 选中并立即应用（省一次点击）。"""
        path = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if not path:
            return
        self.edit_image.setText(str(path))
        self._on_accept()

    # ------------------------------------------------------------------
    # 空白纸张
    # ------------------------------------------------------------------
    def _on_size_preset_changed(self, index: int) -> None:
        data = self.combo_size.itemData(index)
        if data:
            width, height = data
            self.spin_width.blockSignals(True)
            self.spin_height.blockSignals(True)
            self.spin_width.setValue(int(width))
            self.spin_height.setValue(int(height))
            self.spin_width.blockSignals(False)
            self.spin_height.blockSignals(False)
        self._on_paper_edited()

    def _on_paper_edited(self, *_args) -> None:
        self._sync_size_preset()
        self._paper_preview_timer.start()

    def _sync_size_preset(self) -> None:
        """手改宽高后，尺寸下拉自动落到「自定义尺寸」。"""
        current = (self.spin_width.value(), self.spin_height.value())
        matched = -1
        for index in range(self.combo_size.count()):
            data = self.combo_size.itemData(index)
            if data and tuple(data) == current:
                matched = index
                break
        target = matched if matched >= 0 else self.combo_size.count() - 1
        if target != self.combo_size.currentIndex():
            self.combo_size.blockSignals(True)
            self.combo_size.setCurrentIndex(target)
            self.combo_size.blockSignals(False)

    def _apply_paper_template(self, rule: str, gap: int, margin: int) -> None:
        """快捷模板：套用纹路 / 线距 / 边距。"""
        index = self.combo_rule.findData(rule)
        if index >= 0:
            self.combo_rule.setCurrentIndex(index)
        self.spin_gap.setValue(gap)
        self.spin_margin.setValue(margin)
        self._refresh_preview()

    def _paper_style(self) -> paper.PaperStyle:
        return paper.PaperStyle(
            width=self.spin_width.value(),
            height=self.spin_height.value(),
            color=self._paper_color(),
            rule=str(self.combo_rule.currentData() or "none"),
            rule_color=self.edit_rule_color.text().strip() or "#a8c6e0",
            rule_gap=self.spin_gap.value(),
            rule_width=self.spin_rule_width.value(),
            margin=self.spin_margin.value(),
        ).normalized()

    def _paper_color(self) -> str:
        text = self.combo_color.currentText().strip()
        # 下拉项文案为「名称  #RRGGBB」，也允许用户直接输入色值
        if "#" in text:
            return text[text.index("#") :].strip()
        data = self.combo_color.currentData()
        return str(data or "#ffffff")

    def _pick_paper_color(self) -> None:
        self._pick_color_into(self.combo_color, self._paper_color())

    def _pick_rule_color(self) -> None:
        self._pick_color_into(self.edit_rule_color, self.edit_rule_color.text().strip() or "#a8c6e0")

    def _pick_color_into(self, target, initial: str) -> None:
        color = QtWidgets.QColorDialog.getColor(
            QtGui.QColor(initial), self, "选择颜色"
        )
        if not color.isValid():
            return
        if isinstance(target, QtWidgets.QComboBox):
            # 保留名称前缀，色值随用户选择变化
            text = target.currentText().split("#")[0].strip() or "自定义"
            target.setCurrentText(f"{text}  {color.name()}")
        else:
            target.setText(color.name())
        self._refresh_preview()

    def _paper_out_dir(self) -> Path:
        if self._paper_dir is not None:
            return Path(self._paper_dir)
        return Path(assets_root()) / "backgrounds" / "自定义纸张"

    # ------------------------------------------------------------------
    # 预览与摘要
    # ------------------------------------------------------------------
    def _refresh_preview(self, *_args) -> None:
        """按当前来源刷新预览图与底部摘要。"""
        key = self._source_key()
        text, pixmap = "", None
        if key == "image":
            path = self.edit_image.text().strip()
            if path and Path(path).is_file():
                size = _image_size(path)
                pixmap = _thumb_pixmap(path, 520, 200)
                text = f"{Path(path).name}" + (f" · {size[0]}×{size[1]}" if size else "")
            else:
                text = "尚未选择背景图片"
        elif key == "pages":
            pages = self._page_paths()
            row = self.list_pages.currentRow()
            if pages:
                current = pages[row] if 0 <= row < len(pages) else pages[0]
                pixmap = _thumb_pixmap(current, 520, 200)
                text = f"共 {len(pages)} 张 · 当前：{Path(current).name}"
            else:
                text = "尚未添加逐页背景图片"
        elif key == "document":
            path = self.edit_doc.text().strip()
            item = self.list_doc_pages.currentItem()
            entry = (
                item.data(QtCore.Qt.ItemDataRole.UserRole) or {} if item else {}
            )
            page_path = str(entry.get("path", ""))
            if page_path and Path(page_path).is_file():
                pixmap = _thumb_pixmap(page_path, 520, 200)
                result = self._grid_results.get(page_path)
                if result is not None:
                    pixmap = self._overlay_grid(pixmap, result)
                manual = list(entry.get("manual") or [])
                if manual:
                    page_size = (
                        result.size if result is not None else _image_size(page_path)
                    )
                    if page_size:
                        pixmap = self._overlay_manual(pixmap, manual, page_size)
                mode = "保留完整底图" if self.radio_keep.isChecked() else "提取填空框"
                text = f"{Path(path).name} · 模板第 {self.list_doc_pages.currentRow() + 1} 页"
                text += f" · {result.describe()}" if result is not None else f"（{mode}）"
                if manual:
                    text += f" · 手动标注 {len(manual)} 处"
            elif path and Path(path).is_file():
                text = f"{Path(path).name}\n正在载入页面…"
            else:
                text = "尚未选择 PDF / Word 文档"
        elif key == "gallery":
            item = self.gallery.currentItem()
            if item is not None:
                path = str(item.data(QtCore.Qt.ItemDataRole.UserRole))
                pixmap = _thumb_pixmap(path, 520, 200)
                text = Path(path).name
            else:
                text = "在下方挑一张内置背景（双击可直接应用）"
        else:  # paper
            style = self._paper_style()
            pixmap = self._paper_preview_pixmap(style)
            text = style.describe()

        if pixmap is not None and not pixmap.isNull():
            self.label_preview.setPixmap(pixmap)
        else:
            self.label_preview.clear()
            self.label_preview.setText(text)
        self.label_summary.setText(text.splitlines()[0] if text else "")
        if key == "document":
            self._refresh_manual_label()
        self._update_apply_enabled()

    def _overlay_grid(self, pixmap: QtGui.QPixmap, result) -> QtGui.QPixmap:
        """在预览缩略图上叠加识别到的格线（红细线，便于核对参数）。"""
        if pixmap.isNull() or not result.ok:
            return pixmap
        out = QtGui.QPixmap(pixmap)
        painter = QtGui.QPainter(out)
        pen = QtGui.QPen(QtGui.QColor(235, 64, 52, 200))
        pen.setWidth(1)
        painter.setPen(pen)
        width, height = out.width(), out.height()
        sx = width / max(1, result.size[0])
        sy = height / max(1, result.size[1])
        for y in result.horizontal[:400]:
            painter.drawLine(0, int(y * sy), width, int(y * sy))
        for x in result.vertical[:400]:
            painter.drawLine(int(x * sx), 0, int(x * sx), height)
        painter.end()
        return out

    def _overlay_manual(
        self, pixmap: QtGui.QPixmap, items: list[dict], page_size: tuple[int, int]
    ) -> QtGui.QPixmap:
        """在预览缩略图上画出手动标注（蓝框 / 蓝基线），便于确认位置。"""
        if pixmap.isNull():
            return pixmap
        out = QtGui.QPixmap(pixmap)
        painter = QtGui.QPainter(out)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        width, height = out.width(), out.height()
        sx = width / max(1, page_size[0])
        sy = height / max(1, page_size[1])
        for item in items:
            rect = QtCore.QRectF(
                item.get("x", 0) * sx,
                item.get("y", 0) * sy,
                max(1, item.get("w", 0) * sx),
                max(1, item.get("h", 0) * sy),
            )
            if item.get("kind") == "line":
                pen = QtGui.QPen(QtGui.QColor(31, 122, 224, 220))
                pen.setWidth(2)
                painter.setPen(pen)
                painter.fillRect(rect, QtGui.QColor(31, 122, 224, 36))
                painter.drawLine(
                    QtCore.QPointF(rect.left(), rect.bottom()),
                    QtCore.QPointF(rect.right(), rect.bottom()),
                )
            else:
                pen = QtGui.QPen(QtGui.QColor(31, 122, 224, 210))
                pen.setWidth(1)
                painter.setPen(pen)
                painter.drawRect(rect)
        painter.end()
        return out

    def _paper_preview_pixmap(self, style: paper.PaperStyle) -> QtGui.QPixmap:
        """纸张预览按比例缩小绘制（避免大尺寸逐次全量渲染）。"""
        scale = min(1.0, 480 / max(1, style.width))
        if scale < 1.0:
            preview_style = paper.PaperStyle(
                width=max(80, int(style.width * scale)),
                height=max(80, int(style.height * scale)),
                color=style.color,
                rule=style.rule,
                rule_color=style.rule_color,
                rule_gap=max(4, int(style.rule_gap * scale)),
                rule_width=max(1, int(round(style.rule_width * max(0.4, scale)))),
                margin=max(0, int(style.margin * scale)),
            )
        else:
            preview_style = style
        image = paper.render_paper(preview_style)
        qimage = QtGui.QImage(
            image.tobytes(),
            image.width,
            image.height,
            3 * image.width,
            QtGui.QImage.Format.Format_RGB888,
        ).copy()
        return QtGui.QPixmap.fromImage(qimage)

    def _update_apply_enabled(self) -> None:
        """当前来源不可用时禁用「应用」，避免空背景被应用到主窗口。"""
        if not hasattr(self, "_btn_ok"):
            return
        self._btn_ok.setEnabled(self.current_request() is not None)

    # ------------------------------------------------------------------
    # 结果
    # ------------------------------------------------------------------
    def current_request(self) -> BackgroundRequest | None:
        """把当前页的配置整理为一次性请求；不可用时返回 None。"""
        key = self._source_key()
        if key == "image":
            path = self.edit_image.text().strip()
            if not (path and Path(path).is_file()):
                return None
            size = _image_size(path)
            label = Path(path).name + (f" · {size[0]}×{size[1]}" if size else "")
            return BackgroundRequest(kind="image", path=path, label=label)
        if key == "pages":
            pages = [p for p in self._page_paths() if Path(p).is_file()]
            if not pages:
                return None
            label = f"{len(pages)} 张图片逐页 · {Path(pages[0]).name}"
            return BackgroundRequest(kind="pages", path=pages[0], pages=pages, label=label)
        if key == "document":
            path = self.edit_doc.text().strip()
            if not (path and Path(path).is_file()):
                return None
            entries = self._doc_checked_entries()
            # 页面尚未载入完成时（列表为空）视为不可应用，避免「点了没反应」
            if not entries:
                return None
            pages = [entry["path"] for entry in entries]
            sources = [int(entry["source"]) for entry in entries]
            manual = self._manual_regions()
            regions = None
            layout = None
            if self.radio_use_regions.isChecked():
                regions = self._checked_grid_regions() + manual
                mode = "keep"
            else:
                mode = "keep" if self.radio_keep.isChecked() else "extract"
                layout = self._checked_layout_hint() or None
                # 手动标注无论「校准排版」还是「生成区域」都要落地
                regions = manual or None
            template_note = "" if len(pages) == self.list_doc_pages.count() else "（已选部分页）"
            label = f"{Path(path).name}（模板 {len(pages)} 页{template_note}）"
            return BackgroundRequest(
                kind="document",
                path=path,
                pages=pages,
                page_sources=sources,
                regions=regions,
                layout=layout,
                label=label,
                doc_mode=mode,
                manual_pages=[list(entry.get("manual") or []) for entry in entries],
            )
        if key == "gallery":
            item = self.gallery.currentItem()
            path = str(item.data(QtCore.Qt.ItemDataRole.UserRole)) if item else ""
            if not (path and Path(path).is_file()):
                return None
            size = _image_size(path)
            label = Path(path).name + (f" · {size[0]}×{size[1]}" if size else "")
            return BackgroundRequest(kind="image", path=path, label=label)
        # paper：应用时才落盘
        return BackgroundRequest(
            kind="image", path="", label=self._paper_style().describe()
        )

    def _on_accept(self) -> None:
        request = self.current_request()
        if request is None:
            QtWidgets.QMessageBox.warning(self, "背景未就绪", "请先选择可用的背景文件或素材。")
            return
        if self._source_key() == "document" and self.radio_use_regions.isChecked():
            if not request.regions:
                QtWidgets.QMessageBox.warning(
                    self,
                    "还没有识别结果",
                    "「生成文字区域」需要先识别格线：点「识别本页」或「识别全部」后再应用。",
                )
                return
        if self._source_key() == "paper":
            style = self._paper_style()
            try:
                path = paper.write_paper(style, self._paper_out_dir())
            except OSError as exc:
                QtWidgets.QMessageBox.warning(
                    self,
                    "生成纸张失败",
                    f"无法写入纸张文件：{exc}\n\n可换用「本地图片」或「内置素材」。",
                )
                return
            request.path = str(path)
            request.label = style.describe()
        self._applied_template = bool(request.page_sources)
        self._request = request
        self.accept()

    @property
    def request(self) -> BackgroundRequest:
        """对话框接受后的结果（未接受时为空请求）。"""
        return self._request

    # ------------------------------------------------------------------
    # 拖拽：图片 / PDF / Word 直接拖进来，按类型自动分流
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:  # noqa: N802
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile() and url.toLocalFile()
        ]
        if paths:
            self.route_files(paths)
            event.acceptProposedAction()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
        """关闭前等后台渲染线程收尾，避免 QThread 运行中被析构导致崩溃。"""
        thread = self._render_thread
        if thread is not None and thread.isRunning():
            thread.requestInterruption()
            thread.wait(5000)
            self._render_thread = None
        super().closeEvent(event)
