"""背景与底图窗口：统一的背景入口 + 文档页面模板。

把原先分散的「背景图片」「导入 PDF / Word 文档底图」「生成空白纸张」三个入口
合并为一个二级窗口，左侧按来源分五页：

- 本地图片：单张图片作为所有页背景；
- 多页图片：多张图片按列表顺序对应第 1、2… 页（超出页数复用最后一张）；
- 文档底图：PDF / Word 逐页渲染为缩略图，**勾选**决定哪些页成为模板页，
  列表顺序即页序，可拖拽排序 / 上移 / 下移 / 复制 / 删除，关闭后再打开恢复上次的页序；
- 内置素材：``backgrounds/`` 下的缩略图墙（递归子目录），双击即用；
- 空白纸张：尺寸 / DPI / 底色 / 纹路（复用 ``PaperEditor``）。

设计约定：

- 对话框只产出 :class:`BackgroundRequest`，不直接修改主窗口状态；
  落地由 ``MainWindow._apply_background_request`` 负责，便于单测。
- 文档渲染在后台 ``QThread`` 中执行：每次加载带递增的**代际 token**，
  过期结果直接丢弃；关闭 / 重新加载时断连信号并请求**协作式取消**
  （PDF 页间、DOCX 转换子进程轮询），线程由模块级存活集合持有直到
  ``finished``，不阻塞关闭、也不在运行中析构 ``QThread``。
- 页面模板状态 :class:`DocTemplate` 保留源文档全部页面路径与自动识别区域；
  ``selected`` 记录模板页序（1 基源页码，可重复）。主窗口记住该对象，
  再次打开窗口时据此恢复勾选与顺序，无需重新渲染。
"""

from __future__ import annotations

import copy
import hashlib
import threading
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from ..core import doc_render
from ..core.models import TextRegion
from ..core.paper import PaperStyle, paper_dpi_from_path
from ..core.paths import assets_root
from .paper_dialog import PaperEditor

# 支持的图片 / 文档扩展名
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff")
DOC_SUFFIXES = (".pdf", ".docx")

_IMAGE_FILTER = "图片 (" + " ".join(f"*{s}" for s in IMAGE_SUFFIXES) + ")"
_DOC_FILTER = "文档 (" + " ".join(f"*{s}" for s in DOC_SUFFIXES) + ")"
_ALL_FILTER = (
    "背景 / 底图 ("
    + " ".join(f"*{s}" for s in IMAGE_SUFFIXES + DOC_SUFFIXES)
    + ")"
)

# 左侧来源列表：键 -> 显示文案（顺序即 QStackedWidget 页序）
_SOURCES: tuple[tuple[str, str], ...] = (
    ("image", "本地图片"),
    ("pages", "多页图片"),
    ("document", "文档底图"),
    ("gallery", "内置素材"),
    ("paper", "空白纸张"),
)
_SOURCE_INDEX = {key: index for index, (key, _label) in enumerate(_SOURCES)}

# 文档页面缩略图尺寸
_DOC_THUMB = 56
# 内置素材缩略图尺寸与每批填充数量（避免一次性解码全部大图卡顿）
_GALLERY_THUMB = 96
_GALLERY_BATCH = 3

# 缩略图 / 预览图缓存：key 含 mtime，文件变化后自动失效
_PIXMAP_CACHE: dict[tuple[str, int, int, int], QtGui.QPixmap] = {}
_ICON_CACHE: dict[tuple[str, int, int], QtGui.QIcon] = {}

# 运行中的文档渲染线程：关闭窗口后仍由这里持有引用，直到线程真正结束
_ACTIVE_WORKERS: set[QtCore.QThread] = set()


def _release_worker(worker: QtCore.QThread) -> None:
    """线程结束：从存活集合移除并延迟析构（必须等 run 返回后才可销毁）。"""
    _ACTIVE_WORKERS.discard(worker)
    worker.deleteLater()


@dataclass
class DocTemplate:
    """文档页面模板状态（源文档全部页面 + 当前勾选页序）。"""

    source: str                       # 源文档路径（PDF / DOCX）
    pages: list[str]                  # 源文档逐页 PNG（处理后：擦除高亮 / 表格分析）
    raw_pages: list[str]              # 源文档逐页 PNG（原始：保留完整底图）
    regions: list[TextRegion]         # 自动识别区域（page = 源页码，1 基）
    selected: list[int]               # 模板页序：每项为 1 基源页码，可重复
    mode: str = "extract"             # "extract"（提取填空框）| "keep"（保留完整底图）
    dpi: float = 200.0
    # 渲染时源文档的 mtime / 大小：源文件被修改后再次加载会重新渲染
    source_mtime_ns: int = 0
    source_size: int = 0

    def same_document_as(self, other: "DocTemplate | None") -> bool:
        """同一源文件且未重渲染：路径 / mtime / 大小 / DPI 全同（不含处理方式与页序）。"""
        if other is None:
            return False
        return (self.source, self.source_mtime_ns, self.source_size, self.dpi) == (
            other.source,
            other.source_mtime_ns,
            other.source_size,
            other.dpi,
        )


@dataclass
class BackgroundRequest:
    """一次背景选择的结果（由 MainWindow 负责落地）。"""

    kind: str = "image"               # image | pages | document | paper
    path: str = ""                    # 单张背景 / 源文档路径
    pages: list[str] | None = None    # 逐页背景路径（pages / document 模板页）
    label: str = ""                   # 给人看的一句话摘要
    dpi: float = 300.0                # 背景对应的渲染 / 导出 DPI
    doc_mode: str = "extract"         # 文档处理方式：extract | keep
    page_sources: list[int] | None = None   # 每个模板页对应的源文档页码（1 基）
    regions: list[TextRegion] | None = None  # 按模板页序重排后的自动区域
    template: DocTemplate | None = None      # 供再次打开窗口时恢复模板状态
    paper_style: PaperStyle | None = None    # kind == "paper" 时的纸张参数


def raw_page_path(page: str | Path) -> Path:
    """由处理后的页面路径推导同目录的原始（未擦除）页面路径。"""
    p = Path(page)
    return p.with_name(f"{p.stem}_raw{p.suffix}")


def doc_page_path(template: DocTemplate, source: int, mode: str) -> str:
    """取源文档第 ``source`` 页（1 基）在指定处理方式下的页面路径。"""
    index = source - 1
    if mode == "keep" and 0 <= index < len(template.raw_pages):
        raw = template.raw_pages[index]
        if raw:
            return raw
    return template.pages[index]


def document_request(template: DocTemplate) -> BackgroundRequest:
    """由文档模板状态构造落地请求（纯函数，便于单测）。

    - 只输出 ``selected`` 中的页面（按模板页序，可重复）；
    - ``keep`` 模式使用原始页面、不生成自动区域；
    - ``extract`` 模式把自动识别区域按「源页 → 模板页」重映射，复制页各得一份。
    """
    selected = [s for s in template.selected if 1 <= s <= len(template.pages)]
    mode = "keep" if template.mode == "keep" else "extract"
    if mode == "keep":
        pages = [doc_page_path(template, source, "keep") for source in selected]
        regions: list[TextRegion] = []
        label = f"{Path(template.source).name}（{len(pages)} 页，完整底图）"
    else:
        pages = [template.pages[source - 1] for source in selected]
        regions = []
        for template_page, source in enumerate(selected, start=1):
            for region in template.regions:
                if region.page == source:
                    clone = copy.deepcopy(region)
                    clone.page = template_page
                    regions.append(clone)
        label = f"{Path(template.source).name}（模板 {len(pages)} 页）"
    return BackgroundRequest(
        kind="document",
        path=template.source,
        pages=pages,
        label=label,
        dpi=float(template.dpi),
        doc_mode=mode,
        page_sources=list(selected),
        regions=regions,
        template=DocTemplate(
            source=template.source,
            pages=list(template.pages),
            raw_pages=list(template.raw_pages),
            regions=list(template.regions),
            selected=list(selected),
            mode=mode,
            dpi=float(template.dpi),
            source_mtime_ns=template.source_mtime_ns,
            source_size=template.source_size,
        ),
    )


def scan_backgrounds(root: str | Path) -> list[Path]:
    """递归扫描内置素材目录，返回排序后的图片路径列表。"""
    root = Path(root)
    if not root.is_dir():
        return []
    files: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.name.startswith("."):
            continue
        if path.suffix.lower() in IMAGE_SUFFIXES:
            files.append(path)
    files.sort(key=lambda p: p.relative_to(root).as_posix().lower())
    return files


def _scaled_pixmap(path: str, box_w: int, box_h: int) -> QtGui.QPixmap:
    """按目标框等比缩放解码图片（走 QImageReader，不先解全图再缩）。"""
    p = Path(str(path or ""))
    try:
        stat = p.stat()
    except OSError:
        return QtGui.QPixmap()
    key = (str(p), stat.st_mtime_ns, int(box_w), int(box_h))
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached

    pixmap = QtGui.QPixmap()
    reader = QtGui.QImageReader(str(p))
    # 不启用 autoTransform：与引擎用 PIL 读取背景的口径一致（EXIF 旋转不改变坐标）
    size = reader.size()
    if size.isValid() and size.width() > 0 and size.height() > 0:
        scale = min(box_w / size.width(), box_h / size.height())
        if scale > 1.0:
            scale = 1.0  # 小图不放大，避免糊
        target_w = max(1, int(round(size.width() * scale)))
        target_h = max(1, int(round(size.height() * scale)))
        reader.setScaledSize(QtCore.QSize(target_w, target_h))
        image = reader.read()
        if not image.isNull():
            pixmap = QtGui.QPixmap.fromImage(image)
    if pixmap.isNull():
        raw = QtGui.QPixmap(str(p))
        if not raw.isNull():
            pixmap = raw.scaled(
                box_w,
                box_h,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
    if len(_PIXMAP_CACHE) > 400:
        _PIXMAP_CACHE.clear()
    _PIXMAP_CACHE[key] = pixmap
    return pixmap


def _thumb_icon(path: str, size: int = _DOC_THUMB) -> QtGui.QIcon:
    """列表缩略图图标（按路径 + mtime 缓存）。"""
    p = Path(str(path or ""))
    try:
        stat = p.stat()
    except OSError:
        return QtGui.QIcon()
    key = (str(p), stat.st_mtime_ns, int(size))
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    pixmap = _scaled_pixmap(str(p), size, size)
    icon = QtGui.QIcon(pixmap) if not pixmap.isNull() else QtGui.QIcon()
    if len(_ICON_CACHE) > 600:
        _ICON_CACHE.clear()
    _ICON_CACHE[key] = icon
    return icon


class DocRenderWorker(QtCore.QThread):
    """后台渲染 PDF / DOCX 为逐页 PNG 并识别高亮 / 表格区域。

    不设置 parent：对话框关闭后线程仍由模块级 ``_ACTIVE_WORKERS`` 持有，
    直到 ``finished`` 触发才移除并 ``deleteLater``，避免运行中的 QThread 被析构。
    ``cancel()`` 置协作式取消标志：PDF 在页间、DOCX 在转换子进程轮询处尽快退出。
    """

    ready = QtCore.Signal(int, str, list, list)   # token, path, pages, regions
    failed = QtCore.Signal(int, str, str)         # token, path, message

    def __init__(self, token: int, path: str, out_dir: str | Path, dpi: float = 200.0) -> None:
        super().__init__()
        self._token = int(token)
        self._path = str(path)
        self._out_dir = Path(out_dir)
        self._dpi = float(dpi)
        self._cancel = threading.Event()

    def cancel(self) -> None:
        """请求协作式取消（线程安全，可从主线程调用）。"""
        self._cancel.set()

    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    def run(self) -> None:  # noqa: D401 - QThread 入口
        cancel_check = self._cancel.is_set
        try:
            if cancel_check():
                return
            pages, regions = doc_render.document_to_page_images_with_regions(
                self._path,
                self._out_dir,
                dpi=self._dpi,
                cancel_check=cancel_check,
            )
        except doc_render.RenderCancelled:
            return
        except Exception as exc:  # noqa: BLE001 - 后台线程不抛异常给 Qt
            if cancel_check():
                return  # 取消引起的次生异常（如子进程被杀）按取消处理
            self.failed.emit(self._token, self._path, str(exc))
            return
        if cancel_check():
            return
        self.ready.emit(
            self._token, self._path, [str(p) for p in pages], list(regions)
        )


class _DocPageList(QtWidgets.QListWidget):
    """页面模板列表：支持拖拽调整页序（列表顺序即页序）。

    只接管内部拖拽移动；外部文件拖入仍由对话框的 ``dropEvent`` 按扩展名分流。
    拖拽落点先换算成「移动前的插入下标」（0..count），再复用 :meth:`move_rows`
    完成移动——与上移 / 下移按钮走同一条刷新路径（文案编号、模板缓存、预览）。
    """

    orderChanged = QtCore.Signal()

    def selected_rows(self) -> list[int]:
        """当前选中的行号（升序去重）；无选区返回空列表（不回退当前行）。"""
        return sorted({index.row() for index in self.selectedIndexes()})

    def select_rows(self, rows: list[int]) -> None:
        """按行号集合恢复多选（连续段合并），并设首个为当前行。"""
        count = self.count()
        rows = sorted({int(row) for row in rows if 0 <= int(row) < count})
        self.clearSelection()
        if not rows:
            self.setCurrentRow(-1)
            return
        runs: list[tuple[int, int]] = []
        start = prev = rows[0]
        for row in rows[1:]:
            if row == prev + 1:
                prev = row
            else:
                runs.append((start, prev))
                start = prev = row
        runs.append((start, prev))
        selection = QtCore.QItemSelection()
        model = self.model()
        for first, last in runs:
            selection.select(model.index(first, 0), model.index(last, 0))
        self.selectionModel().select(
            selection, QtCore.QItemSelectionModel.SelectionFlag.Select
        )
        self.setCurrentRow(rows[0], QtCore.QItemSelectionModel.SelectionFlag.NoUpdate)

    def move_rows(self, rows: list[int], insert_index: int) -> list[int]:
        """把多行按原顺序整体移到 ``insert_index``（移动前的插入下标）。"""
        count = self.count()
        rows = sorted({int(row) for row in rows if 0 <= int(row) < count})
        if not rows:
            return []
        insert_index = max(0, min(int(insert_index), count))
        before = sum(1 for row in rows if row < insert_index)
        target = insert_index - before
        # 仅当连续选区整体位置未变化时才视为未移动（单点时等价于
        # insert_index in (row, row + 1)）；不连续选区仍可能穿插搬动
        if rows == list(range(rows[0], rows[-1] + 1)) and target == rows[0]:
            return rows
        self.blockSignals(True)
        items = []
        for row in reversed(rows):
            items.append(self.takeItem(row))
        items.reverse()
        for offset, item in enumerate(items):
            self.insertItem(target + offset, item)
        new_rows = list(range(target, target + len(rows)))
        self.select_rows(new_rows)
        self.blockSignals(False)
        self.orderChanged.emit()
        return new_rows

    def move_row(self, source_row: int, insert_index: int) -> int:
        """把 ``source_row`` 移到 ``insert_index``（移动前的插入位置），返回新行号。

        插入位置等于自身原位（``source_row`` 或 ``source_row + 1``）时视为未移动。
        """
        if not 0 <= source_row < self.count():
            return -1
        new_rows = self.move_rows([source_row], insert_index)
        return new_rows[0] if new_rows else source_row

    def _drop_insert_index(self, event: QtGui.QDropEvent) -> int:
        """把拖拽落点换算成插入下标（0..count）。"""
        pos = event.position().toPoint()
        index = self.indexAt(pos)
        indicator = self.dropIndicatorPosition()
        drop_pos = QtWidgets.QAbstractItemView.DropIndicatorPosition
        if index.isValid():
            row = index.row()
            if indicator == drop_pos.AboveItem:
                return row
            if indicator == drop_pos.BelowItem:
                return row + 1
            # OnItem（悬停在条目中间）：按落点在条目上/下半区决定插前 / 插后
            rect = self.visualItemRect(self.item(row))
            return row if pos.y() < rect.center().y() else row + 1
        # 空白区域：首项上方 → 插到最前；其余（末项下方）→ 追加到末尾
        if self.count() and pos.y() < self.visualItemRect(self.item(0)).top():
            return 0
        return self.count()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:  # noqa: N802
        if event.source() is not self:
            event.ignore()
            return
        rows = self.selected_rows()
        if not rows:
            event.ignore()
            return
        self.move_rows(rows, self._drop_insert_index(event))
        # 未走基类 dropEvent：自行清理自动滚动与落点指示线
        self.stopAutoScroll()
        self.viewport().update()
        event.acceptProposedAction()


class BackgroundDialog(QtWidgets.QDialog):
    """「背景与底图」二级窗口：统一五种背景来源 + 文档页面模板。"""

    def __init__(
        self,
        parent: QtWidgets.QWidget | None = None,
        *,
        out_dir: str | Path = "output",
        initial_path: str = "",
        initial_pages: list[str] | None = None,
        initial_template: DocTemplate | None = None,
        initial_paper: PaperStyle | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("背景与底图")
        self.setMinimumSize(820, 560)
        self.resize(900, 620)
        self.setAcceptDrops(True)

        self._out_dir = Path(out_dir)
        self._doc_out_dir = self._out_dir / ".preview_cache" / "doc_bg"

        # 文档模板缓存：key = 源路径解析结果；stat 用于判断是否需要重新渲染
        self._templates: dict[str, DocTemplate] = {}
        self._template_stats: dict[str, tuple[int, int]] = {}
        self._doc_worker: DocRenderWorker | None = None
        self._doc_token = 0
        self._doc_loading = False
        self._doc_loading_key: str | None = None

        self._closed = False
        self._result: BackgroundRequest | None = None

        # 内置素材
        self._gallery_paths: list[Path] = []
        self._gallery_icon_row = 0
        self._gallery_loaded = False
        self._gallery_timer = QtCore.QTimer(self)
        self._gallery_timer.setInterval(0)
        self._gallery_timer.timeout.connect(self._fill_gallery_icons)

        self._build_ui()
        self._restore_initial(
            initial_path, initial_pages, initial_template, initial_paper
        )

    # ------------------------------------------------------------------
    # 界面构建
    # ------------------------------------------------------------------
    @staticmethod
    def _hint(parent: QtWidgets.QWidget, text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text, parent)
        label.setWordWrap(True)
        label.setProperty("hint", True)
        return label

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        body = QtWidgets.QHBoxLayout()
        body.setSpacing(12)

        self.source_list = QtWidgets.QListWidget(self)
        self.source_list.setFixedWidth(132)
        self.source_list.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        for _key, label in _SOURCES:
            self.source_list.addItem(label)
        self.source_list.currentRowChanged.connect(self._on_source_changed)
        body.addWidget(self.source_list)

        self.stack = QtWidgets.QStackedWidget(self)
        self.stack.addWidget(self._build_image_page())
        self.stack.addWidget(self._build_pages_page())
        self.stack.addWidget(self._build_document_page())
        self.stack.addWidget(self._build_gallery_page())
        self.stack.addWidget(self._build_paper_page())
        body.addWidget(self.stack, 1)
        root.addLayout(body, 1)

        bottom = QtWidgets.QHBoxLayout()
        bottom.setSpacing(8)
        self.btn_import_files = QtWidgets.QPushButton("从文件导入…", self)
        self.btn_import_files.setToolTip(
            "选择一个或多个文件：1 张图片 → 本地图片；多张图片 → 多页图片；"
            "PDF / Word → 文档底图。也可直接把文件拖进本窗口。"
        )
        self.btn_import_files.clicked.connect(self._pick_files)
        bottom.addWidget(self.btn_import_files)

        self.label_summary = QtWidgets.QLabel(self)
        self.label_summary.setWordWrap(True)
        self.label_summary.setProperty("hint", True)
        bottom.addWidget(self.label_summary, 1)

        self.btn_apply = QtWidgets.QPushButton("应用", self)
        self.btn_apply.setProperty("primary", True)
        self.btn_apply.setMinimumWidth(84)
        # 显式默认按钮：路径框等控件按回车时应用当前来源，而不是误触旁边的「浏览…」
        self.btn_apply.setDefault(True)
        self.btn_apply.clicked.connect(self._on_apply)
        self.btn_cancel = QtWidgets.QPushButton("取消", self)
        self.btn_cancel.setMinimumWidth(72)
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_apply)
        bottom.addWidget(self.btn_cancel)
        root.addLayout(bottom)

    def _build_image_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        self.edit_image = QtWidgets.QLineEdit(page)
        self.edit_image.setPlaceholderText("图片路径（png / jpg / webp / bmp）")
        self.btn_browse_image = QtWidgets.QPushButton("浏览…", page)
        row.addWidget(self.edit_image, 1)
        row.addWidget(self.btn_browse_image)
        lay.addLayout(row)
        lay.addWidget(
            self._hint(
                page,
                "单张图片作为所有页的背景；导出 PDF 时按 300 DPI 换算页面尺寸。",
            )
        )
        self.preview_image = QtWidgets.QLabel(page)
        self.preview_image.setText("未选择图片")
        self.preview_image.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.preview_image.setMinimumHeight(260)
        self.preview_image.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        lay.addWidget(self.preview_image, 1)

        self.edit_image.textChanged.connect(self._on_image_edited)
        self.btn_browse_image.clicked.connect(self._pick_image)
        return page

    def _build_pages_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(
            self._hint(
                page,
                "按列表顺序对应第 1、2… 页；实际页数超出列表时复用最后一张。",
            )
        )
        body = QtWidgets.QHBoxLayout()
        self.list_pages = QtWidgets.QListWidget(page)
        self.list_pages.setIconSize(QtCore.QSize(56, 56))
        self.list_pages.currentRowChanged.connect(lambda _: self._refresh_pages_buttons())
        body.addWidget(self.list_pages, 1)

        tools = QtWidgets.QVBoxLayout()
        self.btn_pages_add = QtWidgets.QPushButton("添加图片…", page)
        self.btn_pages_remove = QtWidgets.QPushButton("移除", page)
        self.btn_pages_up = QtWidgets.QPushButton("上移", page)
        self.btn_pages_down = QtWidgets.QPushButton("下移", page)
        self.btn_pages_clear = QtWidgets.QPushButton("清空", page)
        for btn in (
            self.btn_pages_add, self.btn_pages_remove, self.btn_pages_up,
            self.btn_pages_down, self.btn_pages_clear,
        ):
            tools.addWidget(btn)
        tools.addStretch(1)
        body.addLayout(tools)
        lay.addLayout(body, 1)

        self.btn_pages_add.clicked.connect(self._add_pages_dialog)
        self.btn_pages_remove.clicked.connect(self._remove_page)
        self.btn_pages_up.clicked.connect(lambda: self._move_page(-1))
        self.btn_pages_down.clicked.connect(lambda: self._move_page(1))
        self.btn_pages_clear.clicked.connect(self._clear_pages)
        self._refresh_pages_buttons()
        return page

    def _build_document_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)

        row = QtWidgets.QHBoxLayout()
        self.edit_doc = QtWidgets.QLineEdit(page)
        self.edit_doc.setPlaceholderText("PDF / Word 文档路径")
        self.btn_browse_doc = QtWidgets.QPushButton("浏览…", page)
        self.btn_load_doc = QtWidgets.QPushButton("加载页面", page)
        row.addWidget(self.edit_doc, 1)
        row.addWidget(self.btn_browse_doc)
        row.addWidget(self.btn_load_doc)
        lay.addLayout(row)

        mode_row = QtWidgets.QHBoxLayout()
        self.radio_extract = QtWidgets.QRadioButton("提取填空框（擦除高亮并生成手写区域）", page)
        self.radio_keep = QtWidgets.QRadioButton("保留完整底图（不擦除、不生成区域）", page)
        self.radio_extract.setChecked(True)
        mode_row.addWidget(self.radio_extract)
        mode_row.addWidget(self.radio_keep)
        mode_row.addStretch(1)
        lay.addLayout(mode_row)

        lay.addWidget(
            self._hint(
                page,
                "勾选决定哪些页成为模板页，列表顺序即页序；可拖拽调整顺序，或上移 / 下移 / 复制 / 删除；"
                "关闭后再打开会恢复上次的模板页序。",
            )
        )

        body = QtWidgets.QHBoxLayout()
        left = QtWidgets.QVBoxLayout()
        self.list_doc_pages = _DocPageList(page)
        self.list_doc_pages.setIconSize(QtCore.QSize(_DOC_THUMB, _DOC_THUMB))
        self.list_doc_pages.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection
        )
        # 支持拖拽调整顺序（列表顺序即页序），拖完刷新「模板 N」文案与预览
        self.list_doc_pages.setDragDropMode(
            QtWidgets.QAbstractItemView.DragDropMode.InternalMove
        )
        self.list_doc_pages.setDefaultDropAction(QtCore.Qt.DropAction.MoveAction)
        self.list_doc_pages.currentRowChanged.connect(self._on_doc_row_changed)
        self.list_doc_pages.itemChanged.connect(self._on_doc_item_changed)
        self.list_doc_pages.orderChanged.connect(self._on_doc_order_changed)
        left.addWidget(self.list_doc_pages, 1)

        row_select = QtWidgets.QHBoxLayout()
        self.btn_doc_all = QtWidgets.QPushButton("全选", page)
        self.btn_doc_none = QtWidgets.QPushButton("全不选", page)
        self.btn_doc_reset = QtWidgets.QPushButton("重置", page)
        self.btn_doc_reset.setToolTip("恢复为源文档全部页面、按源页序勾选")
        for btn in (self.btn_doc_all, self.btn_doc_none, self.btn_doc_reset):
            row_select.addWidget(btn)
        left.addLayout(row_select)

        row_edit = QtWidgets.QHBoxLayout()
        self.btn_doc_up = QtWidgets.QPushButton("上移", page)
        self.btn_doc_down = QtWidgets.QPushButton("下移", page)
        self.btn_doc_copy = QtWidgets.QPushButton("复制", page)
        self.btn_doc_delete = QtWidgets.QPushButton("删除", page)
        for btn in (self.btn_doc_up, self.btn_doc_down, self.btn_doc_copy, self.btn_doc_delete):
            row_edit.addWidget(btn)
        left.addLayout(row_edit)
        body.addLayout(left, 1)

        right = QtWidgets.QVBoxLayout()
        self.label_doc_preview = QtWidgets.QLabel("选择文档并加载页面后在此预览", page)
        self.label_doc_preview.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.label_doc_preview.setFixedSize(300, 400)
        right.addWidget(self.label_doc_preview)
        self.label_doc_status = QtWidgets.QLabel("尚未加载文档页面", page)
        self.label_doc_status.setWordWrap(True)
        self.label_doc_status.setProperty("hint", True)
        right.addWidget(self.label_doc_status)
        right.addStretch(1)
        body.addLayout(right)
        lay.addLayout(body, 1)

        self.btn_browse_doc.clicked.connect(self._pick_doc)
        self.btn_load_doc.clicked.connect(
            lambda: self._load_document(self.edit_doc.text().strip())
        )
        self.edit_doc.returnPressed.connect(
            lambda: self._load_document(self.edit_doc.text().strip())
        )
        self.edit_doc.textChanged.connect(self._on_doc_path_edited)
        self.radio_extract.toggled.connect(lambda _: self._on_doc_mode_changed())
        self.radio_keep.toggled.connect(lambda _: self._on_doc_mode_changed())
        self.btn_doc_all.clicked.connect(lambda: self._set_all_doc_checked(True))
        self.btn_doc_none.clicked.connect(lambda: self._set_all_doc_checked(False))
        self.btn_doc_reset.clicked.connect(self._reset_doc_template)
        self.btn_doc_up.clicked.connect(lambda: self._move_doc_row(-1))
        self.btn_doc_down.clicked.connect(lambda: self._move_doc_row(1))
        self.btn_doc_copy.clicked.connect(self._copy_doc_row)
        self.btn_doc_delete.clicked.connect(self._delete_doc_row)
        self.list_doc_pages.itemSelectionChanged.connect(self._refresh_doc_buttons)
        self._refresh_doc_buttons()
        return page

    def _build_gallery_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(
            self._hint(page, "backgrounds/ 中的内置素材（含子目录），双击直接应用。"),
            1,
        )
        self.btn_gallery_refresh = QtWidgets.QPushButton("刷新", page)
        top.addWidget(self.btn_gallery_refresh)
        lay.addLayout(top)

        body = QtWidgets.QHBoxLayout()
        self.list_gallery = QtWidgets.QListWidget(page)
        self.list_gallery.setViewMode(QtWidgets.QListView.ViewMode.IconMode)
        self.list_gallery.setIconSize(QtCore.QSize(_GALLERY_THUMB, _GALLERY_THUMB))
        self.list_gallery.setGridSize(QtCore.QSize(118, 128))
        self.list_gallery.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)
        self.list_gallery.setMovement(QtWidgets.QListView.Movement.Static)
        self.list_gallery.setWordWrap(True)
        self.list_gallery.setUniformItemSizes(True)
        self.list_gallery.currentItemChanged.connect(self._on_gallery_selection_changed)
        self.list_gallery.itemDoubleClicked.connect(self._on_gallery_double_clicked)
        body.addWidget(self.list_gallery, 1)

        self.preview_gallery = QtWidgets.QLabel(page)
        self.preview_gallery.setText("未选择素材")
        self.preview_gallery.setFixedSize(240, 320)
        self.preview_gallery.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        body.addWidget(self.preview_gallery)
        lay.addLayout(body, 1)

        self.btn_gallery_refresh.clicked.connect(self._load_gallery)
        return page

    def _build_paper_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self)
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        self.paper_editor = PaperEditor(page)
        self.paper_editor.changed.connect(self._refresh_summary)
        lay.addWidget(self.paper_editor)
        lay.addWidget(
            self._hint(
                page,
                "生成的纸张会直接应用为背景；同参数复用同一文件，"
                "导出 PDF 按纸张 DPI 保持真实物理尺寸。",
            )
        )
        lay.addStretch(1)
        return page

    # ------------------------------------------------------------------
    # 初始状态恢复
    # ------------------------------------------------------------------
    def _restore_initial(
        self,
        initial_path: str,
        initial_pages: list[str] | None,
        initial_template: DocTemplate | None,
        initial_paper: PaperStyle | None = None,
    ) -> None:
        if initial_template is not None and initial_template.pages:
            key = self._source_key(initial_template.source)
            self._store_template(initial_template)
            fresh = self._template_is_fresh(key)
            if not fresh:
                # 源文档已修改：旧页面作废，等待用户重新加载后再勾选 / 应用
                self._templates.pop(key, None)
                self._template_stats.pop(key, None)
            self.edit_doc.blockSignals(True)
            self.edit_doc.setText(initial_template.source)
            self.edit_doc.blockSignals(False)
            if fresh:
                if initial_template.mode == "keep":
                    self.radio_keep.setChecked(True)
                else:
                    self.radio_extract.setChecked(True)
                self._populate_doc_list(initial_template)
            self._select_source(_SOURCE_INDEX["document"])
            if not fresh:
                self._refresh_doc_labels()
                self._set_doc_status(
                    "源文档已修改：请点击「加载页面」重新渲染（重新应用会清除已画的手动 / 框选区域）"
                )
            return
        if initial_paper is not None:
            self.paper_editor.set_style(initial_paper)
            self._select_source(_SOURCE_INDEX["paper"])
            return
        if initial_pages and len(initial_pages) > 1:
            for path in initial_pages:
                self._append_page_item(str(path))
            self.list_pages.setCurrentRow(0)
            self._refresh_pages_state()
            self._select_source(_SOURCE_INDEX["pages"])
            return
        path = str(initial_path or "").strip()
        if path:
            suffix = Path(path).suffix.lower()
            if suffix in DOC_SUFFIXES:
                self.edit_doc.setText(path)
                self._select_source(_SOURCE_INDEX["document"])
                return
            if suffix in IMAGE_SUFFIXES:
                self.edit_image.setText(path)
                self._select_source(_SOURCE_INDEX["image"])
                return
        self._select_source(_SOURCE_INDEX["image"])

    def _select_source(self, index: int) -> None:
        if self.source_list.currentRow() == index:
            self._on_source_changed(index)
        else:
            self.source_list.setCurrentRow(index)

    def _on_source_changed(self, row: int) -> None:
        if not 0 <= row < len(_SOURCES):
            return
        self.stack.setCurrentIndex(row)
        if _SOURCES[row][0] == "gallery" and not self._gallery_loaded:
            self._load_gallery()
        self._refresh_summary()

    # ------------------------------------------------------------------
    # 通用：当前来源 / 摘要 / 应用
    # ------------------------------------------------------------------
    def _current_source_key(self) -> str:
        row = self.source_list.currentRow()
        if 0 <= row < len(_SOURCES):
            return _SOURCES[row][0]
        return ""

    def _can_apply(self) -> bool:
        key = self._current_source_key()
        if key == "image":
            path = self.edit_image.text().strip()
            return bool(path) and Path(path).is_file()
        if key == "pages":
            return self.list_pages.count() > 0 and all(
                Path(path).is_file() for path in self._page_paths()
            )
        if key == "document":
            if self._doc_loading:
                return False
            template = self._active_doc_template()
            if template is None:
                return False
            return any(
                self.list_doc_pages.item(row).checkState()
                == QtCore.Qt.CheckState.Checked
                for row in range(self.list_doc_pages.count())
            )
        if key == "gallery":
            item = self.list_gallery.currentItem()
            if item is None:
                return False
            path = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
            return Path(path).is_file()
        return True  # paper

    def _refresh_summary(self, *_args) -> None:
        key = self._current_source_key()
        if key == "image":
            path = self.edit_image.text().strip()
            text = f"本地图片：{Path(path).name}" if path else "本地图片：未选择"
        elif key == "pages":
            count = self.list_pages.count()
            text = f"多页图片：{count} 页" if count else "多页图片：未添加"
        elif key == "document":
            template = self._active_doc_template()
            if self._doc_loading:
                text = "文档底图：正在渲染页面…"
            elif template is None:
                text = "文档底图：选择 PDF / Word 后加载页面"
            else:
                checked = sum(
                    1
                    for row in range(self.list_doc_pages.count())
                    if self.list_doc_pages.item(row).checkState()
                    == QtCore.Qt.CheckState.Checked
                )
                text = (
                    f"文档底图：{Path(template.source).name} · "
                    f"模板 {checked} / 源 {len(template.pages)} 页"
                )
        elif key == "gallery":
            item = self.list_gallery.currentItem()
            text = f"内置素材：{item.text()}" if item is not None else "内置素材：未选择"
        else:
            text = f"空白纸张：{self.paper_editor.get_style().describe()}"
        self.label_summary.setText("当前：" + text)
        self.btn_apply.setEnabled(self._can_apply())

    def current_request(self) -> BackgroundRequest | None:
        """按当前来源页构造背景请求；条件不完整时返回 None。"""
        key = self._current_source_key()
        if key == "image":
            path = self.edit_image.text().strip()
            if not path or not Path(path).is_file():
                return None
            return BackgroundRequest(
                kind="image",
                path=path,
                label=Path(path).name,
                dpi=paper_dpi_from_path(path),
            )
        if key == "pages":
            pages = self._page_paths()
            if not pages or not all(Path(p).is_file() for p in pages):
                return None
            return BackgroundRequest(
                kind="pages",
                path=pages[0],
                pages=pages,
                label=f"{len(pages)} 页逐页背景",
                dpi=paper_dpi_from_path(pages[0]),
            )
        if key == "document":
            if self._doc_loading:
                return None
            template = self._current_doc_template()
            if template is None or not template.selected:
                return None
            return document_request(template)
        if key == "gallery":
            item = self.list_gallery.currentItem()
            if item is None:
                return None
            path = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
            if not Path(path).is_file():
                return None
            return BackgroundRequest(
                kind="image",
                path=path,
                label=f"内置素材：{item.text()}",
                dpi=paper_dpi_from_path(path),
            )
        style = self.paper_editor.get_style()
        return BackgroundRequest(
            kind="paper",
            label=f"空白纸张（{style.describe()}）",
            dpi=float(style.dpi),
            paper_style=style,
        )

    def request(self) -> BackgroundRequest | None:
        """对话框 accept 后返回的请求。"""
        return self._result

    def _on_apply(self) -> None:
        request = self.current_request()
        if request is None:
            return
        self._result = request
        self.accept()

    # ------------------------------------------------------------------
    # 本地图片
    # ------------------------------------------------------------------
    def _on_image_edited(self, _text: str) -> None:
        path = self.edit_image.text().strip()
        if not path:
            self.preview_image.setPixmap(QtGui.QPixmap())
            self.preview_image.setText("未选择图片")
        else:
            pixmap = _scaled_pixmap(path, 560, 380)
            if pixmap.isNull():
                self.preview_image.setPixmap(QtGui.QPixmap())
                self.preview_image.setText("无法预览：文件不存在或格式不支持")
            else:
                self.preview_image.setText("")
                self.preview_image.setPixmap(pixmap)
        self._refresh_summary()

    def _pick_image(self) -> None:
        start_dir = str(Path(assets_root()) / "backgrounds")
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "选择背景图片", start_dir, _IMAGE_FILTER
        )
        if path:
            self.edit_image.setText(path)

    # ------------------------------------------------------------------
    # 多页图片
    # ------------------------------------------------------------------
    def _append_page_item(self, path: str) -> None:
        item = QtWidgets.QListWidgetItem(Path(path).name)
        item.setToolTip(str(path))
        item.setData(QtCore.Qt.ItemDataRole.UserRole, str(path))
        item.setIcon(_thumb_icon(str(path), 56))
        self.list_pages.addItem(item)

    def _page_paths(self) -> list[str]:
        return [
            str(self.list_pages.item(row).data(QtCore.Qt.ItemDataRole.UserRole) or "")
            for row in range(self.list_pages.count())
        ]

    def _refresh_pages_state(self) -> None:
        self._refresh_pages_buttons()
        self._refresh_summary()

    def _refresh_pages_buttons(self) -> None:
        has_current = self.list_pages.currentRow() >= 0
        for btn in (self.btn_pages_remove, self.btn_pages_up, self.btn_pages_down):
            btn.setEnabled(has_current)
        self.btn_pages_clear.setEnabled(self.list_pages.count() > 0)

    def _add_pages_dialog(self) -> None:
        start_dir = str(Path(assets_root()) / "backgrounds")
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "添加背景图片", start_dir, _IMAGE_FILTER
        )
        if not paths:
            return
        first_new = self.list_pages.count()
        for path in paths:
            self._append_page_item(path)
        if first_new < self.list_pages.count():
            self.list_pages.setCurrentRow(first_new)
        self._refresh_pages_state()

    def _remove_page(self) -> None:
        row = self.list_pages.currentRow()
        if row < 0:
            return
        self.list_pages.takeItem(row)
        self._refresh_pages_state()

    def _move_page(self, delta: int) -> None:
        row = self.list_pages.currentRow()
        if row < 0:
            return
        target = row + delta
        if not 0 <= target < self.list_pages.count():
            return
        item = self.list_pages.takeItem(row)
        self.list_pages.insertItem(target, item)
        self.list_pages.setCurrentRow(target)
        self._refresh_pages_state()

    def _clear_pages(self) -> None:
        self.list_pages.clear()
        self._refresh_pages_state()

    # ------------------------------------------------------------------
    # 文档底图 + 页面模板
    # ------------------------------------------------------------------
    @staticmethod
    def _source_key(path: str) -> str:
        raw = str(path or "").strip()
        if not raw:
            return ""
        try:
            return str(Path(raw).expanduser().resolve())
        except OSError:
            return raw

    def _store_template(self, template: DocTemplate) -> None:
        key = self._source_key(template.source)
        if not key:
            return
        if template.source_mtime_ns == 0 and template.source_size == 0:
            try:
                stat = Path(template.source).stat()
                template.source_mtime_ns = stat.st_mtime_ns
                template.source_size = stat.st_size
            except OSError:
                pass
        self._templates[key] = template
        self._template_stats[key] = (
            int(template.source_mtime_ns),
            int(template.source_size),
        )

    def _template_is_fresh(self, key: str) -> bool:
        template = self._templates.get(key)
        if template is None:
            return False
        try:
            stat = Path(template.source).stat()
        except OSError:
            return True  # 源文件不在也能用已渲染页面恢复
        return self._template_stats.get(key) == (stat.st_mtime_ns, stat.st_size)

    def _active_doc_template(self) -> DocTemplate | None:
        key = self._source_key(self.edit_doc.text())
        if not key:
            return None
        return self._templates.get(key)

    def _doc_mode(self) -> str:
        return "keep" if self.radio_keep.isChecked() else "extract"

    def _current_doc_template(self) -> DocTemplate | None:
        template = self._active_doc_template()
        if template is None:
            return None
        selected: list[int] = []
        for row in range(self.list_doc_pages.count()):
            item = self.list_doc_pages.item(row)
            if item.checkState() == QtCore.Qt.CheckState.Checked:
                selected.append(int(item.data(QtCore.Qt.ItemDataRole.UserRole) or 0))
        return DocTemplate(
            source=template.source,
            pages=list(template.pages),
            raw_pages=list(template.raw_pages),
            regions=list(template.regions),
            selected=selected,
            mode=self._doc_mode(),
            dpi=float(template.dpi),
            source_mtime_ns=template.source_mtime_ns,
            source_size=template.source_size,
        )

    def _set_doc_status(self, text: str) -> None:
        self.label_doc_status.setText(text)

    def _refresh_doc_status(self) -> None:
        if self._doc_loading:
            self._set_doc_status("正在渲染文档页面…")
            return
        template = self._active_doc_template()
        if template is None:
            if self.list_doc_pages.count():
                self._set_doc_status("路径已修改：点击「加载页面」渲染文档页面")
            else:
                self._set_doc_status("选择 PDF / Word 文档并点击「加载页面」")
            return
        checked = sum(
            1
            for row in range(self.list_doc_pages.count())
            if self.list_doc_pages.item(row).checkState()
            == QtCore.Qt.CheckState.Checked
        )
        self._set_doc_status(
            f"源文档共 {len(template.pages)} 页，模板已选 {checked} 页"
        )

    def _refresh_doc_buttons(self) -> None:
        has_selection = bool(self.list_doc_pages.selected_rows())
        for btn in (
            self.btn_doc_up, self.btn_doc_down, self.btn_doc_copy, self.btn_doc_delete
        ):
            btn.setEnabled(has_selection)
        has_items = self.list_doc_pages.count() > 0
        for btn in (self.btn_doc_all, self.btn_doc_none, self.btn_doc_reset):
            btn.setEnabled(has_items)

    def _populate_doc_list(self, template: DocTemplate) -> None:
        """用模板填充页面列表：已选页按模板页序在前，未选源页在后。"""
        entries: list[tuple[int, bool]] = []
        seen: set[int] = set()
        for source in template.selected:
            if 1 <= source <= len(template.pages):
                entries.append((source, True))
                seen.add(source)
        for source in range(1, len(template.pages) + 1):
            if source not in seen:
                entries.append((source, False))

        self.list_doc_pages.blockSignals(True)
        self.list_doc_pages.clear()
        for source, checked in entries:
            item = QtWidgets.QListWidgetItem()
            item.setFlags(
                item.flags()
                | QtCore.Qt.ItemFlag.ItemIsUserCheckable
                | QtCore.Qt.ItemFlag.ItemIsSelectable
                | QtCore.Qt.ItemFlag.ItemIsEnabled
            )
            item.setCheckState(
                QtCore.Qt.CheckState.Checked
                if checked
                else QtCore.Qt.CheckState.Unchecked
            )
            item.setData(QtCore.Qt.ItemDataRole.UserRole, int(source))
            item.setIcon(_thumb_icon(doc_page_path(template, source, "extract"), _DOC_THUMB))
            self.list_doc_pages.addItem(item)
        self.list_doc_pages.blockSignals(False)
        if self.list_doc_pages.count():
            self.list_doc_pages.setCurrentRow(0)
        self._refresh_doc_labels()
        self._update_doc_preview()

    def _refresh_doc_labels(self) -> None:
        """刷新条目文案（模板页序编号 / 未勾选标记）与状态行。"""
        self.list_doc_pages.blockSignals(True)
        number = 0
        for row in range(self.list_doc_pages.count()):
            item = self.list_doc_pages.item(row)
            source = int(item.data(QtCore.Qt.ItemDataRole.UserRole) or 0)
            if item.checkState() == QtCore.Qt.CheckState.Checked:
                number += 1
                item.setText(f"模板 {number} · 源第 {source} 页")
            else:
                item.setText(f"源第 {source} 页（未勾选）")
        self.list_doc_pages.blockSignals(False)
        self._refresh_doc_status()
        self._refresh_doc_buttons()
        self._refresh_summary()
        template = self._active_doc_template()
        if template is not None:
            # 列表变更后把当前勾选页序写回模板缓存（doc_source 不变，仅 selected 变化）
            current = self._current_doc_template()
            if current is not None:
                self._store_template(current)

    def _update_doc_preview(self) -> None:
        item = self.list_doc_pages.currentItem()
        template = self._active_doc_template()
        if item is None or template is None:
            self.label_doc_preview.setPixmap(QtGui.QPixmap())
            self.label_doc_preview.setText("选择文档并加载页面后在此预览")
            return
        source = int(item.data(QtCore.Qt.ItemDataRole.UserRole) or 0)
        if not 1 <= source <= len(template.pages):
            self.label_doc_preview.setPixmap(QtGui.QPixmap())
            self.label_doc_preview.setText("无法预览该页")
            return
        path = doc_page_path(template, source, self._doc_mode())
        pixmap = _scaled_pixmap(path, 300, 400)
        if pixmap.isNull():
            self.label_doc_preview.setPixmap(QtGui.QPixmap())
            self.label_doc_preview.setText("无法预览该页")
        else:
            self.label_doc_preview.setText("")
            self.label_doc_preview.setPixmap(pixmap)

    def _on_doc_path_edited(self, _text: str) -> None:
        key = self._source_key(self.edit_doc.text())
        if self._doc_loading and key != self._doc_loading_key:
            # 渲染途中改成别的路径：放弃这次加载并请求取消（由存活集合收尾）
            self._doc_token += 1
            self._doc_loading = False
            self._doc_loading_key = None
            self._abandon_doc_worker()
        stale_removed = False
        if key and key in self._templates:
            if self._template_is_fresh(key):
                # 改回已加载且仍有效的文档：直接恢复该模板的页面列表（无需重新渲染）
                self._populate_doc_list(self._templates[key])
                return
            # 源文档已修改：旧模板页面不可再应用，等待「加载页面」重新渲染
            self._templates.pop(key, None)
            self._template_stats.pop(key, None)
            stale_removed = True
        if self.list_doc_pages.count():
            # 改成了未加载的新路径：清空旧模板条目，避免误以为还在编辑旧文档
            self.list_doc_pages.blockSignals(True)
            self.list_doc_pages.clear()
            self.list_doc_pages.blockSignals(False)
            self._update_doc_preview()
        self._refresh_doc_labels()
        if stale_removed:
            self._set_doc_status(
                "源文档已修改：请点击「加载页面」重新渲染（重新应用会清除已画的手动 / 框选区域）"
            )

    def _on_doc_row_changed(self, _row: int) -> None:
        self._refresh_doc_buttons()
        self._update_doc_preview()

    def _on_doc_item_changed(self, _item: QtWidgets.QListWidgetItem) -> None:
        self._refresh_doc_labels()
        self._update_doc_preview()

    def _on_doc_order_changed(self) -> None:
        """拖拽调整页序后：刷新模板编号、缓存页序、按钮状态与预览。"""
        self._refresh_doc_labels()
        self._update_doc_preview()

    def _on_doc_mode_changed(self) -> None:
        self._update_doc_preview()
        self._refresh_doc_labels()

    def _set_all_doc_checked(self, checked: bool) -> None:
        state = (
            QtCore.Qt.CheckState.Checked
            if checked
            else QtCore.Qt.CheckState.Unchecked
        )
        self.list_doc_pages.blockSignals(True)
        for row in range(self.list_doc_pages.count()):
            self.list_doc_pages.item(row).setCheckState(state)
        self.list_doc_pages.blockSignals(False)
        self._refresh_doc_labels()

    def _reset_doc_template(self) -> None:
        template = self._active_doc_template()
        if template is None:
            return
        reset = DocTemplate(
            source=template.source,
            pages=list(template.pages),
            raw_pages=list(template.raw_pages),
            regions=list(template.regions),
            selected=list(range(1, len(template.pages) + 1)),
            mode=self._doc_mode(),
            dpi=float(template.dpi),
            source_mtime_ns=template.source_mtime_ns,
            source_size=template.source_size,
        )
        self._populate_doc_list(reset)
        self._store_template(reset)

    def _move_doc_row(self, delta: int) -> None:
        """上移 / 下移：支持多选逐行平移（连续选区即整块移动），保持选中行相对顺序。"""
        rows = self.list_doc_pages.selected_rows()
        if not rows:
            return
        count = self.list_doc_pages.count()
        if delta < 0 and rows[0] <= 0:
            return
        if delta > 0 and rows[-1] >= count - 1:
            return
        # 上移按升序、下移按降序逐行搬：takeItem 后后续行下标不变
        order = rows if delta < 0 else list(reversed(rows))
        self.list_doc_pages.blockSignals(True)
        for row in order:
            item = self.list_doc_pages.takeItem(row)
            self.list_doc_pages.insertItem(row + delta, item)
        self.list_doc_pages.select_rows([row + delta for row in rows])
        self.list_doc_pages.blockSignals(False)
        self._refresh_doc_labels()
        self._update_doc_preview()

    def _copy_doc_row(self) -> None:
        """复制：支持多选，按原顺序插到选中块之后。"""
        rows = self.list_doc_pages.selected_rows()
        if not rows:
            return
        insert_at = rows[-1] + 1
        self.list_doc_pages.blockSignals(True)
        for offset, row in enumerate(rows):
            source_item = self.list_doc_pages.item(row)
            clone = QtWidgets.QListWidgetItem()
            clone.setFlags(source_item.flags())
            clone.setCheckState(source_item.checkState())
            clone.setData(
                QtCore.Qt.ItemDataRole.UserRole,
                copy.deepcopy(source_item.data(QtCore.Qt.ItemDataRole.UserRole)),
            )
            clone.setIcon(source_item.icon())
            self.list_doc_pages.insertItem(insert_at + offset, clone)
        self.list_doc_pages.select_rows(list(range(insert_at, insert_at + len(rows))))
        self.list_doc_pages.blockSignals(False)
        self._refresh_doc_labels()
        self._update_doc_preview()

    def _delete_doc_row(self) -> None:
        """删除选中行；同一源页的其它行（重复勾选的副本）保持原勾选状态。"""
        rows = self.list_doc_pages.selected_rows()
        if not rows:
            return
        self.list_doc_pages.blockSignals(True)
        for row in sorted(rows, reverse=True):
            self.list_doc_pages.takeItem(row)
        count = self.list_doc_pages.count()
        remaining = [min(rows[0], count - 1)] if count else []
        self.list_doc_pages.select_rows(remaining)
        self.list_doc_pages.blockSignals(False)
        self._refresh_doc_labels()
        self._update_doc_preview()

    def _pick_doc(self) -> None:
        start_dir = str(Path(assets_root()) / "backgrounds")
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "选择 PDF / Word 文档", start_dir, _DOC_FILTER
        )
        if not path:
            return
        self.edit_doc.setText(path)
        self._select_source(_SOURCE_INDEX["document"])
        self._load_document(path)

    # ---- 异步渲染 ------------------------------------------------------
    def _abandon_doc_worker(self) -> None:
        """断连当前渲染线程的信号并请求协作取消（由存活集合负责收尾）。"""
        worker = self._doc_worker
        self._doc_worker = None
        if worker is None:
            return
        for signal in (worker.ready, worker.failed):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        cancel = getattr(worker, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except RuntimeError:
                pass

    def _load_document(self, path: str) -> None:
        """加载文档页面：命中缓存直接恢复，否则后台线程渲染。"""
        path = str(path or "").strip()
        if not path:
            return
        if self.edit_doc.text().strip() != path:
            # 程序化调用（测试 / 拖拽分流）时同步路径框，避免状态与界面不一致
            self.edit_doc.blockSignals(True)
            self.edit_doc.setText(path)
            self.edit_doc.blockSignals(False)
        self._select_source(_SOURCE_INDEX["document"])
        suffix = Path(path).suffix.lower()
        if suffix not in DOC_SUFFIXES:
            QtWidgets.QMessageBox.warning(
                self,
                "加载文档",
                f"不支持的文档类型：{suffix or '未知'}（支持 .pdf / .docx）",
            )
            return
        key = self._source_key(path)
        if self._doc_loading and self._doc_loading_key == key:
            return  # 同一路径正在渲染：忽略重复点击
        if key in self._templates and self._template_is_fresh(key):
            self._doc_loading = False
            self._doc_loading_key = None
            self._populate_doc_list(self._templates[key])
            self._refresh_summary()
            return
        if not Path(path).is_file():
            self._set_doc_status(f"文件不存在：{path}")
            self._refresh_summary()
            return

        self._doc_token += 1
        token = self._doc_token
        self._abandon_doc_worker()
        self._doc_loading = True
        self._doc_loading_key = key
        self._set_doc_status("正在渲染文档页面…")
        self._refresh_doc_buttons()
        self._refresh_summary()

        # 每个源路径独立子目录，避免同名文档（不同目录）互相清理页面文件
        sub_dir = self._doc_out_dir / hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
        worker = DocRenderWorker(token, path, sub_dir, dpi=200.0)
        worker.ready.connect(self._on_doc_ready)
        worker.failed.connect(self._on_doc_failed)
        worker.finished.connect(partial(_release_worker, worker))
        _ACTIVE_WORKERS.add(worker)
        self._doc_worker = worker
        worker.start()

    def _on_doc_ready(
        self, token: int, path: str, pages: list, regions: list
    ) -> None:
        if self._closed or token != self._doc_token:
            return  # 过期结果：丢弃
        self._doc_worker = None
        self._doc_loading = False
        self._doc_loading_key = None
        page_list = [str(p) for p in pages]
        raw_pages: list[str] = []
        for page in page_list:
            raw = raw_page_path(page)
            raw_pages.append(str(raw) if raw.is_file() else page)
        mtime_ns = 0
        size = 0
        try:
            stat = Path(path).stat()
            mtime_ns, size = stat.st_mtime_ns, stat.st_size
        except OSError:
            pass
        template = DocTemplate(
            source=str(path),
            pages=page_list,
            raw_pages=raw_pages,
            regions=list(regions),
            selected=list(range(1, len(page_list) + 1)),
            mode=self._doc_mode(),
            dpi=200.0,
            source_mtime_ns=mtime_ns,
            source_size=size,
        )
        self._store_template(template)
        if self._source_key(self.edit_doc.text()) != self._source_key(path):
            # 结果到达前路径框已被改成别的文档：只入缓存，不覆盖当前界面
            self._refresh_doc_labels()
            self._refresh_summary()
            return
        self._populate_doc_list(template)
        self._refresh_summary()

    def _on_doc_failed(self, token: int, path: str, message: str) -> None:
        if self._closed or token != self._doc_token:
            return
        self._doc_worker = None
        self._doc_loading = False
        self._doc_loading_key = None
        key = self._source_key(path)
        # 本次渲染失败：该路径已有的旧模板同样不再可信，丢弃缓存并清空列表，
        # 避免失败提示之后「应用」仍把旧页面写回主窗口。
        self._templates.pop(key, None)
        self._template_stats.pop(key, None)
        if self._source_key(self.edit_doc.text()) != self._source_key(path):
            self._refresh_doc_labels()
            self._refresh_summary()
            return
        self.list_doc_pages.blockSignals(True)
        self.list_doc_pages.clear()
        self.list_doc_pages.blockSignals(False)
        self._update_doc_preview()
        self._set_doc_status(f"渲染失败：{message}")
        self._refresh_doc_buttons()
        self._refresh_summary()
        QtWidgets.QMessageBox.warning(
            self,
            "文档渲染失败",
            f"无法渲染文档页面：{message}\n\n请确认文件未损坏；DOCX 需要本机装有 "
            "Microsoft Word 或 LibreOffice。",
        )

    def set_document_pages(
        self,
        source: str,
        pages: list[str],
        raw_pages: list[str] | None = None,
        regions: list[TextRegion] | None = None,
        template: DocTemplate | None = None,
    ) -> DocTemplate:
        """直接填充已渲染的页面（供测试与缓存复用，不启动线程）。"""
        page_list = [str(p) for p in pages]
        if raw_pages is None:
            derived: list[str] = []
            for page in page_list:
                raw = raw_page_path(page)
                derived.append(str(raw) if raw.is_file() else page)
            raw_list = derived
        else:
            raw_list = [str(p) for p in raw_pages]
        if template is None:
            mtime_ns = 0
            size = 0
            try:
                stat = Path(source).stat()
                mtime_ns, size = stat.st_mtime_ns, stat.st_size
            except OSError:
                pass
            template = DocTemplate(
                source=str(source),
                pages=page_list,
                raw_pages=raw_list,
                regions=list(regions or []),
                selected=list(range(1, len(page_list) + 1)),
                mode=self._doc_mode(),
                dpi=200.0,
                source_mtime_ns=mtime_ns,
                source_size=size,
            )
        self._store_template(template)
        self.edit_doc.blockSignals(True)
        self.edit_doc.setText(str(source))
        self.edit_doc.blockSignals(False)
        self._doc_loading = False
        self._doc_loading_key = None
        self._populate_doc_list(template)
        self._select_source(_SOURCE_INDEX["document"])
        self._refresh_summary()
        return template

    # ------------------------------------------------------------------
    # 内置素材
    # ------------------------------------------------------------------
    def _load_gallery(self) -> None:
        self._gallery_timer.stop()
        root = Path(assets_root()) / "backgrounds"
        self._gallery_paths = scan_backgrounds(root)
        self._gallery_icon_row = 0
        self._gallery_loaded = True
        self.list_gallery.blockSignals(True)
        self.list_gallery.clear()
        for path in self._gallery_paths:
            rel = path.relative_to(root)
            item = QtWidgets.QListWidgetItem(rel.with_suffix("").as_posix())
            item.setToolTip(str(path))
            item.setData(QtCore.Qt.ItemDataRole.UserRole, str(path))
            item.setSizeHint(QtCore.QSize(112, 124))
            self.list_gallery.addItem(item)
        self.list_gallery.blockSignals(False)
        if self._gallery_paths:
            self._gallery_timer.start()
        self._on_gallery_selection_changed(None, None)
        self._refresh_summary()

    def _fill_gallery_icons(self) -> None:
        total = self.list_gallery.count()
        if self._gallery_icon_row >= total:
            self._gallery_timer.stop()
            return
        end = min(total, self._gallery_icon_row + _GALLERY_BATCH)
        for row in range(self._gallery_icon_row, end):
            item = self.list_gallery.item(row)
            path = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
            item.setIcon(_thumb_icon(path, _GALLERY_THUMB))
        self._gallery_icon_row = end
        if end >= total:
            self._gallery_timer.stop()

    def _on_gallery_selection_changed(self, current, _previous=None) -> None:
        if current is None:
            self.preview_gallery.setPixmap(QtGui.QPixmap())
            self.preview_gallery.setText("未选择素材")
        else:
            path = str(current.data(QtCore.Qt.ItemDataRole.UserRole) or "")
            pixmap = _scaled_pixmap(path, 240, 320)
            if pixmap.isNull():
                self.preview_gallery.setPixmap(QtGui.QPixmap())
                self.preview_gallery.setText("无法预览")
            else:
                self.preview_gallery.setText("")
                self.preview_gallery.setPixmap(pixmap)
        self._refresh_summary()

    def _on_gallery_double_clicked(self, item: QtWidgets.QListWidgetItem) -> None:
        self.list_gallery.setCurrentItem(item)
        self._on_apply()

    # ------------------------------------------------------------------
    # 文件分流 / 拖拽
    # ------------------------------------------------------------------
    def route_files(self, paths: list[str]) -> None:
        """按扩展名把选中的文件分流到对应来源页。"""
        files = [str(p) for p in paths if str(p).strip()]
        if not files:
            return
        images: list[str] = []
        docs: list[str] = []
        unknown: list[str] = []
        for path in files:
            suffix = Path(path).suffix.lower()
            if suffix in IMAGE_SUFFIXES:
                images.append(path)
            elif suffix in DOC_SUFFIXES:
                docs.append(path)
            else:
                unknown.append(path)
        if unknown:
            QtWidgets.QMessageBox.warning(
                self,
                "不支持的文件",
                "以下文件不是支持的图片或文档：\n"
                + "\n".join(Path(p).name for p in unknown),
            )
            return
        if docs and images:
            QtWidgets.QMessageBox.warning(
                self,
                "无法混合导入",
                "一次选择中不能混合文档与图片，请分别导入。",
            )
            return
        if docs:
            if len(docs) > 1:
                QtWidgets.QMessageBox.warning(
                    self,
                    "一次一个文档",
                    "一次只能导入一个 PDF / Word 文档；多页请在页面模板里勾选。",
                )
                return
            path = docs[0]
            self.edit_doc.setText(path)
            self._select_source(_SOURCE_INDEX["document"])
            self._load_document(path)
            return
        if len(images) == 1:
            self.edit_image.setText(images[0])
            self._select_source(_SOURCE_INDEX["image"])
            return
        self.list_pages.clear()
        for path in images:
            self._append_page_item(path)
        if self.list_pages.count():
            self.list_pages.setCurrentRow(0)
        self._select_source(_SOURCE_INDEX["pages"])
        self._refresh_pages_state()
        self._refresh_summary()

    def _pick_files(self) -> None:
        start_dir = str(Path(assets_root()) / "backgrounds")
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "选择背景 / 底图文件", start_dir, _ALL_FILTER
        )
        if paths:
            self.route_files(list(paths))

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event: QtGui.QDropEvent) -> None:  # noqa: N802
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile()
        ]
        if paths:
            self.route_files(paths)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

    # ------------------------------------------------------------------
    # 关闭 / 收尾
    # ------------------------------------------------------------------
    def done(self, result: int) -> None:
        """accept / reject / 关窗统一收尾：忽略迟到结果，不阻塞等待线程。"""
        self._closed = True
        self._doc_token += 1
        self._doc_loading = False
        self._doc_loading_key = None
        self._abandon_doc_worker()
        self._gallery_timer.stop()
        super().done(result)


def shutdown_active_workers(timeout_ms: int = 2000) -> bool:
    """请求取消并等待仍在运行的文档渲染线程结束（应用退出前调用）。

    对话框关闭时不阻塞等待渲染线程；若用户在渲染途中关闭窗口并立即退出程序，
    这里先发协作式取消（PDF 页间 / DOCX 转换子进程轮询），再给线程一个有界
    等待，避免运行中的 ``QThread`` 在解释器退出时被析构；只有真正不响应取消
    的线程才会耗尽等待并让入口层按强制退出处理。
    返回是否全部线程都已结束。
    """
    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    workers = list(_ACTIVE_WORKERS)
    for worker in workers:
        cancel = getattr(worker, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except RuntimeError:
                pass
    all_stopped = True
    for worker in workers:
        wait = getattr(worker, "wait", None)
        if not callable(wait):
            all_stopped = False
            continue
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        try:
            stopped = bool(wait(remaining_ms))
        except RuntimeError:
            continue
        if not stopped:
            all_stopped = False
    return all_stopped
