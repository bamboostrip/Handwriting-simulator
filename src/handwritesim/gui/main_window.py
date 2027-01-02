"""主窗口：组装设计器生成的界面与核心引擎。

负责界面控件与 HandwritingParams 的映射、按钮事件、后台任务调度。
业务逻辑（校验、渲染、导出）全部委托给 core 模块。
"""

from __future__ import annotations

import atexit
import copy
import math
import random
import time
import weakref
from pathlib import Path
from typing import Callable

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QMainWindow,
    QFileDialog,
    QMessageBox,
)

from .. import __version__
from .. import param_spec
from ..core.models import (
    HandwritingParams,
    Paragraph,
    TextRegion,
    TextRun,
    HandwritingRole,
    InkParams,
    default_roles,
)
from ..core import presets
from ..core.grid_constants import GRID_REGION_LIMIT
from ..core.preset_assets import describe_issues, resolve_asset_fallbacks
from .role_manager import RoleManagerDialog, role_background
from .resources import resource_path
from ..core.paths import assets_root, bundled_sdt_pack_path, ensure_assets_dirs
from .region_dialog import RegionDialog
from .viewport import MAX_ABS_SCALE
from .workers import RenderWorker
from .ui import (
    Ui_Form,
    apply_theme,
    cycle_theme_preference,
    effective_dark,
    get_theme_preference,
    theme_preference_label,
    token,
)


_LAZY_CLASSES = {
    "BackgroundDialog": (".background_dialog", "BackgroundDialog"),
    "AboutDialog": (".about_dialog", "AboutDialog"),
    "CheckUpdateWorker": (".about_dialog", "CheckUpdateWorker"),
    "UpdateDialog": (".update_dialog", "UpdateDialog"),
}


def _lazy_class(name: str):
    """按需导入对话框 / 更新线程类，并允许测试在模块属性上 monkeypatch。"""
    cls = globals().get(name)
    if cls is None:
        import importlib

        module_name, attr = _LAZY_CLASSES[name]
        cls = getattr(importlib.import_module(module_name, __package__), attr)
        globals()[name] = cls
    return cls


def _background_dialog_class():
    return _lazy_class("BackgroundDialog")


def is_auto_check_enabled() -> bool:
    """启动项检查：延迟导入更新器（避免启动时加载 urllib / ssl / zipfile）。"""
    from ..core.updater import is_auto_check_enabled as _impl

    return _impl()


def get_skipped_version() -> str:
    from ..core.updater import get_skipped_version as _impl

    return _impl()


def _doc_render():
    """首次导入文档时才加载 doc_render（numpy / Pillow 不进入启动路径）。"""
    mod = globals().get("doc_render")
    if mod is None:
        from ..core import doc_render as mod

        globals()["doc_render"] = mod
    return mod


_LAZY_ATTRS = {
    "doc_render": ("..core.doc_render", None),
    "paper": ("..core.paper", None),
    "BackgroundDialog": (".background_dialog", "BackgroundDialog"),
    "AboutDialog": (".about_dialog", "AboutDialog"),
    "CheckUpdateWorker": (".about_dialog", "CheckUpdateWorker"),
    "UpdateDialog": (".update_dialog", "UpdateDialog"),
    "BackgroundRequest": (".background_dialog", "BackgroundRequest"),
    "DocTemplate": (".background_dialog", "DocTemplate"),
    "document_request": (".background_dialog", "document_request"),
    "raw_page_path": (".background_dialog", "raw_page_path"),
    "PaperStyle": ("..core.paper", "PaperStyle"),
    "Image": ("PIL.Image", None),
    "ImageQt": ("PIL.ImageQt", None),
    "GridLayout": ("..core.grid", "GridLayout"),
    "calibrate_grid": ("..core.grid", "calibrate_grid"),
    "detect_grid": ("..core.grid", "detect_grid"),
    "grid_region_count": ("..core.grid", "grid_region_count"),
    "regions_from_grid": ("..core.grid", "regions_from_grid"),
}


def __getattr__(name: str):
    """兼容旧代码通过 main_window 访问的惰性属性（不改变正常启动导入）。"""
    spec = _LAZY_ATTRS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = spec
    import importlib

    module = importlib.import_module(
        module_name, __package__ if module_name.startswith(".") else None
    )
    return module if attr is None else getattr(module, attr)


def _is_under_assets(path: Path) -> bool:
    """判断路径是否位于资产根目录（exe 旁）内。"""
    try:
        path.resolve().relative_to(Path(assets_root()).resolve())
    except (ValueError, OSError):
        return False
    return True


# 关闭窗口时等待渲染线程在页间响应取消的宽限期（毫秒）
_WORKER_SHUTDOWN_TIMEOUT_MS = 2000

# 关闭被暂缓后，把紧随其后的关闭请求当作重复请求忽略的时长（秒）。上面那段
# 有界等待会让界面卡住一会儿，用户在卡住期间补点的关闭会排在事件队列里，
# 界面一恢复就送达——那是同一次关闭请求的重复，不能当成"放弃等待"。
_CLOSE_REPEAT_GRACE_S = 1.0

# 已放弃等待、但仍在运行的 QThread。放弃后所有者（窗口）可能随即被宿主回收，
# 若那是最后一个引用，QThread 会在运行中被析构并触发 Qt qFatal
# （"QThread: Destroyed while thread is still running"）；这里保活到它自行结束。
_ABANDONED_WORKERS: set[QtCore.QThread] = set()


def _worker_is_running(worker: object) -> bool:
    is_running = getattr(worker, "isRunning", None)
    if not callable(is_running):
        return False
    try:
        return bool(is_running())
    except RuntimeError:  # 底层 C++ 对象已销毁
        return False


def _connect_once(worker: QtCore.QThread, on_finished) -> Callable[[], None]:
    """挂接线程结束的一次性回调，返回可主动断开该连接的函数。

    不能直接写 ``worker.finished.connect(lambda w=worker: ...)``：连接由线程的
    C++ 对象持有，闭包又持有线程的 Python 包装对象，GC 看不穿 C++ 这一侧，
    线程结束后包装对象永远无法回收。触发后或主动断开后引用才解除。

    返回值供“挂接时线程恰好已经结束”的竞态分支主动断开：这时 finished 已经
    发过，一次性槽等不到触发，不断开就会把回调和它引用的对象钉在线程对象上。
    """

    def slot(w=worker):
        try:
            w.finished.disconnect(slot)
        except (RuntimeError, TypeError):
            pass  # 连接已随 C++ 对象销毁而失效
        on_finished(w)

    worker.finished.connect(slot)

    def disconnect() -> None:
        try:
            worker.finished.disconnect(slot)
        except (RuntimeError, TypeError):
            pass  # 连接已随 C++ 对象销毁而失效

    return disconnect


def _abandon_worker(worker: QtCore.QThread) -> None:
    """放弃等待仍在运行的 Qt 线程：保活到其结束，之后从集合移除。

    已被放弃过的线程不重复挂接；挂接前一刻刚好结束的线程（finished 已发出）
    立即解除登记，避免已结束的包装对象永久留在集合里。
    """
    if worker in _ABANDONED_WORKERS:
        return
    _ABANDONED_WORKERS.add(worker)
    try:
        disconnect = _connect_once(worker, _ABANDONED_WORKERS.discard)
    except (AttributeError, RuntimeError, TypeError):
        return  # 没有 finished 信号可挂接：留在集合里，直到解释器退出
    if not _worker_is_running(worker):
        disconnect()
        _ABANDONED_WORKERS.discard(worker)


def _wait_for_abandoned_workers_at_exit() -> None:
    """解释器退出前再给被放弃的线程一个宽限期。

    宿主（如 pytest）不处理事件循环时，线程结束的 finished 信号无人派发，
    线程对象会一直留在集合里，直到退出时的模块清理才析构；若那时它还在
    运行就会触发 Qt qFatal。期内结束的线程因此得以正常收尾，拒不结束的
    线程无安全手段可止，仍按 Qt 的语义在退出时中止进程。
    """
    deadline = time.monotonic() + _WORKER_SHUTDOWN_TIMEOUT_MS / 1000.0
    for worker in list(_ABANDONED_WORKERS):
        wait = getattr(worker, "wait", None)
        if not callable(wait) or not _worker_is_running(worker):
            continue
        try:
            wait(max(0, int((deadline - time.monotonic()) * 1000)))
        except Exception:  # noqa: BLE001
            pass


atexit.register(_wait_for_abandoned_workers_at_exit)


class MainWindow(QMainWindow):
    """手写模拟器主窗口。"""

    # 预设下拉框占位项：选中时不触发加载
    _PRESET_PLACEHOLDER = "选择预设"

    def __init__(self, out_dir: str | Path = "output") -> None:
        super().__init__()
        self._ui = Ui_Form()
        self._ui.setupUi(self)
        self._setup_status_bar()
        self._out_dir = Path(out_dir)
        self._worker: RenderWorker | None = None
        # 关闭暂缓态：关窗时渲染线程仍在渲染当前页，等它结束后自动再关一次；
        # 暂缓期间再次请求关闭视为放弃等待（紧随其后的重复请求除外）。
        # _close_deferred_at 为 None 表示当前没有"忽略重复请求"的窗口。
        self._close_pending = False
        self._close_deferred_at: float | None = None
        self._pending_workers: list[QtCore.QThread] = []
        # 便携模式：确保 exe 旁 fonts/backgrounds/presets 目录存在
        ensure_assets_dirs()
        # 最后一次预览使用的随机种子与参数快照：导出复用两者，
        # 保证导出的内容与屏幕上最后一次预览逐像素一致
        self._preview_seed: int | None = None
        self._preview_params: HandwritingParams | None = None
        # 预览全部页与当前页索引
        self._preview_pages: list = []
        self._preview_index = 0
        # 框选文字区域（原始背景像素坐标）与最近一次预览的降采样比例
        self._regions: list[TextRegion] = []
        # 由「生成文字区域」按格子批量生成的区域：重新生成/换背景/改格距时只替换这一批，
        # 不影响预览框选与文档自动识别的区域。
        self._grid_regions: weakref.WeakValueDictionary[int, TextRegion] = (
            weakref.WeakValueDictionary()
        )
        # 预览图上「框选文字」生成的区域（`_on_region_selected`）：页序变化时按源页跟随。
        self._user_regions: weakref.WeakValueDictionary[int, TextRegion] = (
            weakref.WeakValueDictionary()
        )
        # 错误横幅当前的一键操作回调；None 表示只展示信息 / 关闭
        self._error_action: Callable[[], None] | None = None
        # 横幅是否常驻（预设资源回退提示等）：常驻横幅不因下一次预览成功自动消失
        self._error_sticky = False
        self._preview_scale = 1.0
        # 上一次的区域数量：用于「首次生成区域时自动展开文字区域组」
        self._region_count_last = 0
        # 多角色笔迹槽位（动态高亮映射）
        self._roles: list[HandwritingRole] = default_roles()
        # 当前正在预览图上拖动/缩放调整的区域行号（None = 非调整态）
        self._editing_row: int | None = None
        # 文档底图：导入的 PDF/DOCX 打印预览逐页 PNG（None = 未使用）
        self._doc_pages: list[str] | None = None
        # 文档页面模板状态（源文档全部页面 + 勾选页序），供「背景与底图」窗口恢复
        self._doc_template: DocTemplate | None = None
        # 文档模板的 PDF 矢量叠加导出参数：(源 PDF 路径, [0 基源页序号...])。
        # 仅当底图未被改写（保留完整底图，或提取模式但没有擦除任何内容）时为非 None。
        self._pdf_template: tuple[str, list[int]] | None = None
        # 当前背景来自「空白纸张」时记住其参数（重开窗口恢复纸张页与样式）
        self._paper_style: PaperStyle | None = None
        # 当前背景对应的 DPI（PDF 导出按此换算物理页面尺寸；普通图片沿用 300）
        self._background_dpi: float = 300.0
        # 预览分辨率上限：fast 引擎全分辨率渲染已足够快（约 0.15s/页），
        # 上限设高使常见信纸（如 2480 宽）预览与原始程序一样全分辨率渲染，
        # 避免降采样导致笔画变细碎裂、扰动后发丑；仅对超大背景兜底降采样。
        self._preview_max_width = 4096
        # 输入防抖：停止输入后自动预览，实现实时效果
        self._auto = False
        self._worker_quiet = False
        # 预设回填期间暂不接受“换背景作废旧 grid”的联动，回填完成后统一设置。
        self._applying_params = False
        self._applying_grid = False
        # 当前启用中的 grid 对应的背景路径；背景变更时用于失效旧格子。
        self._grid_background_path: str | None = None
        # 逐页上边距（多页模板首页带页眉时格线起点不同），由「校准排版」按页写入。
        self._page_top_margins: list[float] | None = None
        # 校准排版程序化写入上边距输入框时，避免被“手动修改”信号清掉逐页状态。
        self._applying_page_margins = False
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(300)
        self._preview_timer.timeout.connect(self._on_auto_preview)

        self._connect_signals()
        self._refresh_preset_combo()
        self._refresh_region_list()   # 初始化 ② 组头计数（文字区域（0））
        self._update_page_nav()
        self._update_welcome_state()

        # 启动时后台异步检查更新（延迟 1.5 秒，避免阻塞启动）；
        # 是否启用自动检查留到定时器触发后再读，启动阶段不导入更新器。
        self._update_check_worker = None
        QTimer.singleShot(1500, self._check_update_on_startup)

    # ------------------------------------------------------------------
    # 初始化
    # ------------------------------------------------------------------
    def _setup_status_bar(self) -> None:
        """底部状态栏：左侧「v{版本} · 关于与更新」，右侧主题切换（三态循环）。

        对齐 Rust 版 App.vue 的 status-bar：标题行不再放「关于」与主题控件，
        版本入口与主题切换统一收进状态栏，重复入口去重。
        """
        bar = self.statusBar()
        bar.setObjectName("status_bar")
        bar.setSizeGripEnabled(False)
        ui = self._ui
        # 左侧：版本 + 关于与更新（点击走既有 _show_about 逻辑）
        ui.btn_about.setText(f"v{__version__} · 关于与更新")
        ui.btn_about.setToolTip("查看软件版本、开源仓库及更新")
        bar.addWidget(ui.btn_about)
        # 中间：运行状态提示（渲染中 / 就绪等）
        self._status_label = QtWidgets.QLabel("就绪", self)
        self._status_label.setObjectName("label_status")
        self._status_label.setProperty("hint", True)
        bar.addWidget(self._status_label, 1)
        # 右侧：主题切换（跟随系统 → 浅色 → 深色 → 跟随系统）
        bar.addPermanentWidget(ui.btn_theme)
        self._update_theme_button()

    def _update_theme_button(self) -> None:
        """按当前主题偏好刷新状态栏按钮文案与提示。"""
        label = theme_preference_label(get_theme_preference())
        self._ui.btn_theme.setText(label)
        self._ui.btn_theme.setToolTip(
            f"当前主题：{label}（点击切换 跟随系统 → 浅色 → 深色）"
        )

    # ------------------------------------------------------------------
    # 视图辅助：缩放条 / 错误横幅 / 首次引导 / 使用指南
    # ------------------------------------------------------------------
    def _on_view_changed(self) -> None:
        """刷新缩放条百分比与可用状态（适应 / 缩放 / 换页 / 重置都会触发）。"""
        ui = self._ui
        label = ui.label_11
        pct = label.zoom_percent()
        ui.label_zoom.setText(f"{pct}%" if pct > 0 else "—")
        fit = label.is_fit_view()
        ui.btn_zoom_out.setEnabled(pct > 0 and not fit)
        ui.btn_zoom_fit.setEnabled(pct > 0 and not fit)
        ui.btn_zoom_actual.setEnabled(pct > 0)
        ui.btn_zoom_in.setEnabled(
            pct > 0 and label.scale_factor() < MAX_ABS_SCALE - 1e-6
        )

    def _show_error(
        self,
        message: str,
        *,
        action_text: str = "",
        action: Callable[[], None] | None = None,
        sticky: bool = False,
    ) -> None:
        """在预览区顶部显示可操作错误横幅（比模态弹窗更轻，不打断输入）。"""
        text = str(message or "").strip()
        if not text:
            self._hide_error()
            return
        ui = self._ui
        ui.label_error_message.setText(text)
        self._error_sticky = bool(sticky)
        self._error_action = action
        ui.btn_error_action.setText(action_text)
        ui.btn_error_action.setVisible(bool(action_text) and action is not None)
        ui.error_banner.setVisible(True)

    def _show_param_error(self, message: str) -> None:
        """参数校验失败：显示横幅，并按「缺字体 / 缺背景」给出一键选择入口。"""
        text = str(message)
        if "字体" in text:
            self._show_error(text, action_text="选择字体…", action=self._choose_font)
        elif "背景" in text or "底图" in text:
            self._show_error(text, action_text="选择背景…", action=self._choose_background_dialog)
        else:
            self._show_error(text)

    def _hide_error(self) -> None:
        self._error_action = None
        self._error_sticky = False
        self._ui.btn_error_action.setVisible(False)
        self._ui.error_banner.setVisible(False)

    def _on_error_action(self) -> None:
        action = self._error_action
        if callable(action):
            action()

    def _show_guide(self) -> None:
        from .guide_dialog import GuideDialog

        GuideDialog(self).exec()

    def _update_welcome_state(self) -> None:
        """没有正文 / 背景 / 区域 / 预览时显示首次引导，否则显示画布。"""
        ui = self._ui
        if not hasattr(ui, "welcome_panel"):
            return
        # 只有输入了正文（或已有区域）才离开欢迎页；仅先选背景/字体时保留引导，
        # 等预览真正产出后由 _on_preview_ready 切到画布，避免“点了背景却只剩空画布”。
        empty = (
            not ui.textEdit.toPlainText().strip()
            and not self._regions
            and not self._preview_pages
        )
        target = ui.welcome_panel if empty else ui.label_11
        if ui.preview_stack.currentWidget() is not target:
            ui.preview_stack.setCurrentWidget(target)
        # 滚轮缩放提示只在真实画布可见时显示（欢迎页的滚轮用于滚动引导内容）
        if hasattr(ui, "label_zoom_hint"):
            ui.label_zoom_hint.setVisible(target is ui.label_11)

    def _use_demo_assets(self) -> None:
        """首次引导的「用示例素材开始」：自动挑选字体 / 纸张并填入示例文案。"""
        root = Path(assets_root())
        font_dirs = [root / "fonts"]
        font_exts = {".ttf", ".ttc", ".otf"}
        fonts: list[Path] = []
        for folder in font_dirs:
            if folder.is_dir():
                fonts.extend(
                    p for p in sorted(folder.iterdir())
                    if p.is_file() and p.suffix.lower() in font_exts
                )
        bg_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        bgs: list[Path] = []
        bg_root = root / "backgrounds"
        if bg_root.is_dir():
            bgs = [
                p for p in sorted(bg_root.rglob("*"))
                if p.is_file() and p.suffix.lower() in bg_exts
            ]
        if not fonts or not bgs:
            self._show_error(
                "没有找到可用的示例素材：请先把字体文件放进软件旁的 fonts/ 文件夹，"
                "或直接点「选择字体…」「选择背景…」手动指定。",
                action_text="选择字体…",
                action=self._choose_font,
            )
            return
        ui = self._ui
        # 优先载入内置示例预设：字号 / 页边距与信纸配套，首屏即可看到自然排版
        for preset_name in ("华阳体 实线信纸.json", "华阳体 实现信纸.json", "华阳体 白纸.json"):
            preset_path = root / "presets" / preset_name
            if not preset_path.is_file():
                continue
            if self._load_preset_with_fallback(str(preset_path)):
                if not ui.textEdit.toPlainText().strip():
                    ui.textEdit.setPlainText(
                        "你好，这是一张手写稿。\n\n愿你的每一笔，都自然又好看。"
                    )
                ui.lineEdit_14.setText("示例素材 · 可直接预览与导出")
                # 预设发生资源回退时 _load_preset_with_fallback 已设置 sticky 横幅；
                # 不能在这里清掉，否则用户看不到字体/背景被替换的说明。
                if not getattr(self, "_error_sticky", False):
                    self._hide_error()
                self._update_welcome_state()
                self._preview_timer.start()
                self._status_label.setText("已载入示例素材，正在生成预览…")
                return

        preferred_fonts = ("华阳手写体.ttf", "李国夫手写体.ttf", "青叶手写体.ttf")
        font = next(
            (next((p for p in fonts if p.name == name), None) for name in preferred_fonts
            if any(p.name == name for p in fonts)),
            fonts[0],
        )
        preferred_bgs = ("实线信纸.webp", "白色条纸.webp", "发黄 条纸.webp")
        bg = next(
            (next((p for p in bgs if p.name == name), None) for name in preferred_bgs
            if any(p.name == name for p in bgs)),
            bgs[0],
        )
        ui.lineEdit.setText(str(font))
        ui.lineEdit_2.setText(str(bg))
        ui.lineEdit_14.setText("示例素材 · 可直接预览与导出")
        if not ui.textEdit.toPlainText().strip():
            ui.textEdit.setPlainText(
                "你好，这是一张手写稿。\n\n愿你的每一笔，都自然又好看。"
            )
        self._paper_style = None
        self._doc_template = None
        self._pdf_template = None
        self._doc_pages = None
        self._reset_view_pending = True
        self._hide_error()
        self._update_welcome_state()
        self._preview_timer.start()
        self._status_label.setText("已载入示例素材，正在生成预览…")

    def _cycle_theme(self) -> None:
        """状态栏主题按钮：三态循环并立即应用、持久化。"""
        cycle_theme_preference()
        # 应用在 QApplication 层，避免给主窗口留下会遮蔽后续系统主题切换的组件级样式表
        apply_theme()
        self._update_theme_button()

    def _connect_signals(self) -> None:
        ui = self._ui
        # 关于与更新（状态栏左侧版本入口）
        ui.btn_about.clicked.connect(self._show_about)
        # 主题切换（状态栏右侧，跟随系统 / 浅色 / 深色）
        ui.btn_theme.clicked.connect(self._cycle_theme)
        ui.pushButton.clicked.connect(self._choose_font)
        ui.btn_choose_background.clicked.connect(self._choose_background_dialog)
        ui.btn_import_markdown.clicked.connect(self._import_markdown)
        # 手动改背景路径时自动失效文档底图状态
        ui.lineEdit_2.textChanged.connect(self._sync_doc_state)
        ui.lineEdit_2.textChanged.connect(self._on_background_changed)
        ui.pushButton_3.clicked.connect(self._on_preview)
        ui.pushButton_5.clicked.connect(self._on_export)
        ui.pushButton_7.clicked.connect(self._on_export_pdf)
        ui.pushButton_4.clicked.connect(self._on_save_preset)
        ui.pushButton_6.clicked.connect(self._on_load_preset)
        ui.combo_preset.currentIndexChanged.connect(self._on_preset_combo_changed)
        # 富文本排版工具
        ui.btn_align_left.clicked.connect(lambda: self._set_block_align(0))
        ui.btn_center.clicked.connect(lambda: self._set_block_align(1))
        ui.btn_align_right.clicked.connect(lambda: self._set_block_align(2))
        ui.btn_indent.clicked.connect(self._indent_current_block)
        ui.btn_import_docx.clicked.connect(self._import_docx)
        # 格子对齐 / 实验功能
        ui.btn_detect_grid.clicked.connect(self._detect_grid_from_background)
        ui.btn_calibrate_grid.clicked.connect(self._calibrate_grid_layout)
        ui.btn_generate_grid_regions.clicked.connect(self._generate_grid_regions)
        ui.checkBox_grid.toggled.connect(self._on_grid_enabled_toggled)
        for spin in (
            ui.doubleSpinBox_grid_x0,
            ui.doubleSpinBox_grid_y0,
            ui.doubleSpinBox_grid_cell_w,
            ui.doubleSpinBox_grid_row_step,
            ui.doubleSpinBox_grid_cell_h,
        ):
            spin.valueChanged.connect(self._on_grid_geometry_edited)
        for spin in (ui.spinBox_grid_cols, ui.spinBox_grid_rows):
            spin.valueChanged.connect(self._on_grid_geometry_edited)
        ui.checkBox_grid_center.toggled.connect(self._on_grid_param_edited)
        ui.lineEdit_3.textChanged.connect(self._on_top_margin_edited)
        ui.pushButton_sdt_pack.clicked.connect(self._choose_sdt_pack)
        ui.checkBox_ink.toggled.connect(lambda _: self._refresh_experimental_controls())
        self._refresh_grid_controls()
        self._refresh_experimental_controls()
        # 预览翻页
        ui.btn_prev.clicked.connect(self._prev_page)
        ui.btn_next.clicked.connect(self._next_page)
        ui.btn_preview_bg.clicked.connect(self._toggle_preview_bg)
        # 预览缩放 / 平移控制
        ui.btn_zoom_out.clicked.connect(ui.label_11.zoom_out)
        ui.btn_zoom_fit.clicked.connect(ui.label_11.reset_view)
        ui.btn_zoom_actual.clicked.connect(ui.label_11.set_actual_zoom)
        ui.btn_zoom_in.clicked.connect(ui.label_11.zoom_in)
        ui.label_11.view_changed.connect(self._on_view_changed)
        # 首次引导 / 错误横幅 / 使用指南
        ui.btn_guide.clicked.connect(self._show_guide)
        ui.btn_error_close.clicked.connect(self._hide_error)
        ui.btn_error_action.clicked.connect(self._on_error_action)
        ui.welcome_panel.demo_requested.connect(self._use_demo_assets)
        ui.welcome_panel.font_requested.connect(self._choose_font)
        ui.welcome_panel.background_requested.connect(self._choose_background_dialog)
        ui.welcome_panel.guide_requested.connect(self._show_guide)
        # 框选文字区域
        ui.btn_select_region.toggled.connect(self._on_region_mode_toggled)
        ui.label_11.region_selected.connect(self._on_region_selected)
        ui.btn_region_delete.clicked.connect(self._delete_selected_region)
        ui.btn_region_clear.clicked.connect(self._clear_regions)
        ui.region_list.itemDoubleClicked.connect(self._edit_region)
        # 悬浮区域列表项 -> 预览图临时高亮对应框选区域
        ui.region_list.setMouseTracking(True)
        ui.region_list.itemEntered.connect(self._on_region_hover)
        ui.region_list.viewport().installEventFilter(self)
        # 单击列表项 -> 预览图出现可拖动/缩放的调整框
        ui.region_list.itemClicked.connect(self._on_region_item_clicked)
        ui.label_11.region_geometry_changed.connect(self._on_region_geometry_changed)
        ui.label_11.region_edit_cancelled.connect(self._on_region_edit_cancelled)
        # 写错字：滑块数值同步到百分比标签
        ui.miswrite_rate_slider.valueChanged.connect(self._update_miswrite_rate_label)
        self._update_miswrite_rate_label(ui.miswrite_rate_slider.value())
        # 角色管理
        ui.btn_role_add.clicked.connect(self._role_add)
        ui.btn_role_edit.clicked.connect(self._role_edit)
        ui.btn_role_del.clicked.connect(self._role_del)
        ui.btn_role_manage.clicked.connect(self._role_manage)
        ui.role_list.itemDoubleClicked.connect(lambda _: self._role_edit())
        self._refresh_role_list()
        # 划选标记：选中文本一键设为打印/角色
        ui.btn_mark_print.clicked.connect(lambda: self._mark_selection(1))
        ui.btn_mark_role1.clicked.connect(lambda: self._mark_selection(2))
        ui.btn_mark_role2.clicked.connect(lambda: self._mark_selection(3))
        ui.btn_mark_clear.clicked.connect(lambda: self._mark_selection(0))
        ui.textEdit.selectionChanged.connect(self._update_mark_buttons)
        self._update_mark_buttons()
        # 段落状态提示行：段数 / 字数 / 选区字数实时刷新
        ui.textEdit.textChanged.connect(self._update_para_status)
        ui.textEdit.selectionChanged.connect(self._update_para_status)
        ui.textEdit.textChanged.connect(self._update_welcome_state)
        ui.lineEdit_2.textChanged.connect(self._update_welcome_state)
        self._update_para_status()
        self._on_view_changed()
        self._connect_auto_preview()

    def _update_miswrite_rate_label(self, value: int) -> None:
        """滑块值（0~100000）同步为百分比显示（0.00%~100.00%）。"""
        self._ui.label_miswrite_rate_value.setText(f"{value / 1000.0:.2f}%")

    # ------------------------------------------------------------------
    # 角色管理
    # ------------------------------------------------------------------
    def _refresh_role_list(self) -> None:
        from PySide6.QtGui import QColor
        lst = self._ui.role_list
        lst.blockSignals(True)
        lst.clear()
        for r in sorted(self._roles, key=lambda x: x.id):
            bg = role_background(r.id)
            tag = "（内置）" if r.id in (0, 1) else ""
            col = r.color or "跟随"
            font_name = Path(r.font_path).name if r.font_path else "跟随主字体"
            item = QtWidgets.QListWidgetItem(f"[{r.id}] {r.name}{' (打印)' if r.printed else ''}{tag}  {col}  {font_name}")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, r.id)
            if r.id in (0, 1):
                item.setIcon(QtGui.QIcon(resource_path("ui", "lock.svg")))
            item.setBackground(QColor(bg))
            # 根据角色背景设置 tooltip 说明动态映射
            if r.id >= 2:
                item.setToolTip(f"对应 Word 中第 {r.id-1} 个出现的背景高亮（动态映射），及编辑器中{bg}底色文字")
            lst.addItem(item)
        lst.blockSignals(False)
        # 更新标记按钮文本以反映当前角色名；默认无手写角色时按钮隐藏，导入后按需显示
        for rid, btn in [(2, self._ui.btn_mark_role1), (3, self._ui.btn_mark_role2)]:
            role = next((x for x in self._roles if x.id == rid), None)
            if role:
                btn.setText(f"{role.name[:6]}")
                btn.setToolTip(f"设为 {role.name}（{role_background(rid)}底）")
                btn.setVisible(True)
            else:
                btn.setVisible(False)
        # 组头计数：笔迹角色（N）
        self._ui.sections["roles"].set_count(len(self._roles))

    def _role_add(self) -> None:
        nxt = max((r.id for r in self._roles), default=-1) + 1
        from .role_manager import RoleEditDialog
        dlg = RoleEditDialog(self, HandwritingRole(id=nxt, name=f"手写角色{nxt-1}"))
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self._roles.append(dlg.result_role)
            self._refresh_role_list()
            self._refresh_region_list()
            self._preview_timer.start()

    def _role_edit(self) -> None:
        row = self._ui.role_list.currentRow()
        if row < 0:
            return
        rid = self._ui.role_list.item(row).data(QtCore.Qt.ItemDataRole.UserRole)
        role = next((r for r in self._roles if r.id == rid), None)
        if not role:
            return
        from .role_manager import RoleEditDialog
        dlg = RoleEditDialog(self, role)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            nr = dlg.result_role
            nr.id = rid
            for i, r in enumerate(self._roles):
                if r.id == rid:
                    self._roles[i] = nr
                    break
            self._refresh_role_list()
            self._refresh_region_list()
            self._preview_timer.start()

    def _role_del(self) -> None:
        row = self._ui.role_list.currentRow()
        if row < 0:
            return
        rid = self._ui.role_list.item(row).data(QtCore.Qt.ItemDataRole.UserRole)
        if rid in (0, 1):
            QMessageBox.information(self, "提示", "默认手写与打印体不可删除")
            return
        self._roles = [r for r in self._roles if r.id != rid]
        self._refresh_role_list()
        self._refresh_region_list()
        self._preview_timer.start()

    def _role_manage(self) -> None:
        dlg = RoleManagerDialog(self, self._roles)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self._roles = dlg.result_roles
            self._refresh_role_list()
            self._refresh_region_list()
            self._preview_timer.start()

    # 划选标记与高亮预览
    _ROLE_BG = {
        0: None,
        1: QtGui.QColor("#e8e8e8"),
        2: QtGui.QColor("#fff8b8"),
        3: QtGui.QColor("#d1ffd1"),
        4: QtGui.QColor("#c8e8ff"),
        5: QtGui.QColor("#ffd8f0"),
        6: QtGui.QColor("#ffe0b3"),
        7: QtGui.QColor("#e0d8ff"),
    }
    def _role_bg(self, rid: int) -> QtGui.QColor | None:
        if rid in self._ROLE_BG:
            return self._ROLE_BG[rid]
        return QtGui.QColor(role_background(rid))

    def _ensure_role(self, rid: int) -> None:
        if any(r.id == rid for r in self._roles):
            return
        # 动态按需创建手写角色（不在默认里预置）
        name = f"手写角色{rid-1}" if rid >= 2 else f"角色{rid}"
        self._roles.append(HandwritingRole(id=rid, name=name, printed=False))
        self._roles = sorted(self._roles, key=lambda r: r.id)
        self._refresh_role_list()

    def _mark_selection(self, role_id: int) -> None:
        cursor = self._ui.textEdit.textCursor()
        if not cursor.hasSelection():
            # 无选区则对当前词/行不作处理，提示用户先划选
            return
        if role_id >= 2:
            self._ensure_role(role_id)
        fmt = QtGui.QTextCharFormat()
        bg = self._role_bg(role_id)
        if bg is None or role_id == 0:
            fmt.clearBackground()
        else:
            fmt.setBackground(bg)
        # 将 role_id 存入 UserProperty 以便后续收集
        fmt.setProperty(QtGui.QTextFormat.Property.UserProperty, role_id)
        cursor.mergeCharFormat(fmt)
        # 标记后自动预览
        self._preview_timer.start()

    def _update_mark_buttons(self) -> None:
        """有非空选区时显示角色标记条并启用按钮；无选区时整条隐藏。

        标记条按需显示（对齐 Rust 设计文档第 4 节第 5 条）：无选区时
        整条隐藏而不是置灰，避免占屏与无效点击。
        """
        has = self._ui.textEdit.textCursor().hasSelection()
        self._ui.btn_mark_print.setEnabled(has)
        self._ui.btn_mark_role1.setEnabled(has)
        self._ui.btn_mark_role2.setEnabled(has)
        self._ui.btn_mark_clear.setEnabled(has)
        self._ui.widget_marks.setVisible(has)

    def _update_para_status(self) -> None:
        """刷新 ① 文本内容组的段落状态提示行（段数 / 字数 / 选区字数）。"""
        editor = self._ui.textEdit
        blocks = max(1, editor.document().blockCount())
        chars = len(editor.toPlainText().replace("\n", ""))
        status = f"待处理文本 · 共 {blocks} 段 · {chars} 字"
        selected = editor.textCursor().selectedText().replace("\u2029", "").replace("\n", "")
        if selected:
            status += f" · 已选 {len(selected)} 字"
        self._ui.label_text.setText(status)

    def _connect_auto_preview(self) -> None:
        """文本或任意参数变化时防抖自动预览（参数不完整时静默跳过）。

        覆盖文本编辑、字体/背景路径、文字颜色、排版参数、笔画扰动、
        边距与边界提示开关，与手动「预览」按钮效果一致。
        """
        ui = self._ui
        start = lambda *_: self._preview_timer.start()
        for w in (
            ui.textEdit,       # 待处理文本
            ui.lineEdit,       # 字体路径
            ui.lineEdit_2,     # 背景路径
            ui.lineEdit_10,    # 文字颜色
            ui.lineEdit_7,     # 字水平间距
            ui.lineEdit_8,     # 字竖直间距
            ui.lineEdit_9,     # 字体大小
            ui.lineEdit_3,     # 上边距
            ui.lineEdit_4,     # 下边距
            ui.lineEdit_5,     # 左边距
            ui.lineEdit_6,     # 右边距
            ui.lineEdit_13,    # 边界提示颜色
        ):
            w.textChanged.connect(start)
        for w in (
            ui.spinBox,        # 字间距 σ
            ui.spinBox_2,      # 行距 σ
            ui.spinBox_3,      # 字号 σ
            ui.spinBox_5,      # 笔画水平位移
            ui.spinBox_4,      # 笔画竖直位移
        ):
            w.valueChanged.connect(start)
        ui.doubleSpinBox_6.valueChanged.connect(start)  # 笔画旋转
        ui.checkBox_bounds.toggled.connect(start)       # 边界提示开关
        ui.miswrite_rate_slider.valueChanged.connect(start)   # 错字率
        ui.miswrite_mode_combo.currentIndexChanged.connect(start)   # 重写方式
        ui.miswrite_style_combo.currentIndexChanged.connect(start)  # 涂改方式
        # 格子对齐 / 实验功能控件变化也触发防抖预览
        ui.checkBox_grid.toggled.connect(start)
        ui.checkBox_grid_center.toggled.connect(start)
        for spin in (
            ui.doubleSpinBox_grid_x0,
            ui.doubleSpinBox_grid_y0,
            ui.doubleSpinBox_grid_cell_w,
            ui.doubleSpinBox_grid_row_step,
            ui.doubleSpinBox_grid_cell_h,
            ui.spinBox_grid_cols,
            ui.spinBox_grid_rows,
            ui.doubleSpinBox_ink_elasticity,
            ui.doubleSpinBox_ink_density,
            ui.doubleSpinBox_ink_dry_probability,
            ui.doubleSpinBox_ink_dry_opacity,
        ):
            spin.valueChanged.connect(start)
        ui.checkBox_sdt.toggled.connect(start)
        ui.lineEdit_sdt_pack.textChanged.connect(start)
        ui.checkBox_ink.toggled.connect(start)

    # ------------------------------------------------------------------
    # 富文本排版工具
    # ------------------------------------------------------------------
    def _set_block_align(self, flag: int) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QTextBlockFormat

        cursor = self._ui.textEdit.textCursor()
        fmt = QTextBlockFormat()
        fmt.setAlignment((
            Qt.AlignmentFlag.AlignLeft,
            Qt.AlignmentFlag.AlignCenter,
            Qt.AlignmentFlag.AlignRight,
        )[flag])
        cursor.mergeBlockFormat(fmt)
        # 段落格式变化后自动预览
        self._preview_timer.start()

    def _indent_current_block(self) -> None:
        from PySide6.QtGui import QTextBlockFormat

        cursor = self._ui.textEdit.textCursor()
        fmt = QTextBlockFormat()
        fmt.setTextIndent(2 * self._int_of(self._ui.lineEdit_9, 36))
        cursor.mergeBlockFormat(fmt)
        # 段落格式变化后自动预览
        self._preview_timer.start()

    def _set_paragraphs(self, paras) -> None:
        """将段落列表回填为富文本（含 Run 角色背景）。"""
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QTextBlockFormat, QTextCharFormat, QTextCursor

        editor = self._ui.textEdit
        editor.clear()
        cursor = QTextCursor(editor.document())
        for idx, para in enumerate(paras):
            if idx:
                cursor.insertBlock()
            bfmt = QTextBlockFormat()
            if para.align == "center":
                bfmt.setAlignment(Qt.AlignmentFlag.AlignCenter)
            elif para.align == "right":
                bfmt.setAlignment(Qt.AlignmentFlag.AlignRight)
            if para.first_line_indent:
                bfmt.setTextIndent(para.first_line_indent)
            cursor.setBlockFormat(bfmt)
            # 每个新块先清空字符格式：insertBlock 会沿用上一段末尾 run 的字号/no_math
            # 等 UserProperty；不重置会把标题字号或代码标记泄漏到后续普通段落。
            cursor.setCharFormat(QTextCharFormat())
            # 若含 runs，按角色逐段插入并附背景色与 UserProperty（含字体信息以便打印体沿用原文系统字体及加粗）
            has_run_text = bool(para.runs and any(run.text for run in para.runs))
            if has_run_text:
                for run in para.runs or []:
                    cfmt = QTextCharFormat()
                    bg = self._role_bg(run.role_id)
                    if bg is not None and run.role_id != 0:
                        cfmt.setBackground(bg)
                    cfmt.setProperty(QTextCharFormat.Property.UserProperty, run.role_id)
                    if run.font_family:
                        cfmt.setProperty(QTextCharFormat.Property.UserProperty + 1, run.font_family)
                    if run.font_size:
                        fsize_val = float(run.font_size)
                        cfmt.setProperty(
                            QTextCharFormat.Property.UserProperty + 2,
                            int(fsize_val) if fsize_val.is_integer() else fsize_val,
                        )
                    if run.font_file:
                        cfmt.setProperty(QTextCharFormat.Property.UserProperty + 3, run.font_file)
                    if getattr(run, "bold", False):
                        cfmt.setProperty(QTextCharFormat.Property.UserProperty + 4, True)
                        # 编辑器内直观加粗预览（仅打印体）
                        cfmt.setFontWeight(QtGui.QFont.Weight.Bold)
                        f = cfmt.font()
                        f.setBold(True)
                        cfmt.setFont(f)
                    if getattr(run, "no_math", False):
                        cfmt.setProperty(QTextCharFormat.Property.UserProperty + 5, True)
                    if run.color:
                        cfmt.setProperty(QTextCharFormat.Property.UserProperty + 6, run.color)
                        qc = QtGui.QColor(run.color)
                        if qc.isValid():
                            cfmt.setForeground(qc)
                    cursor.setCharFormat(cfmt)
                    # U+2028 在同一个 QTextBlock 内换行并保持块级格式；普通 \n 会被
                    # Qt 拆成多个 block，让多行代码块/软换行段落在收集时被拆散、
                    # 后续行错误继承首行缩进。收集时还原为 \n。
                    cursor.insertText(run.text.replace("\n", "\u2028"))
            else:
                cursor.insertText(para.text.replace("\n", "\u2028"))
        editor.setTextCursor(cursor)

    def _import_docx(self) -> None:
        from ..core.docx_io import (
            extract_roles_from_paragraphs,
            has_docx_highlights,
            load_paragraphs_with_runs,
        )

        path, _ = QFileDialog.getOpenFileName(self, "导入 docx", "", "Word 文档 (*.docx)")
        if not path:
            return
        ignore_hl = False
        if has_docx_highlights(path):
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("检测到文字高亮标记")
            msg_box.setText("检测到文档中部分文字带有高亮或背景色。\n\n请选择排版方式：")
            msg_box.setIcon(QMessageBox.Icon.Question)
            btn_all_handwriting = msg_box.addButton(
                "全部作为手写（推荐）", QMessageBox.ButtonRole.AcceptRole
            )
            btn_mixed = msg_box.addButton("打印/手写混排", QMessageBox.ButtonRole.ActionRole)
            btn_cancel = msg_box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            msg_box.setDefaultButton(btn_all_handwriting)
            msg_box.exec()
            clicked = msg_box.clickedButton()
            if clicked == btn_cancel or clicked is None:
                return
            if clicked == btn_all_handwriting:
                ignore_hl = True
            elif clicked == btn_mixed:
                ignore_hl = False
            else:
                return

        try:
            paras = load_paragraphs_with_runs(
                path, self._int_of(self._ui.lineEdit_9, 36), ignore_highlights=ignore_hl
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        # 检查打印体原文系统字体是否缺失，缺失则让用户自选（手写体固定用用户手写字体，无需检查）
        missing: dict[str, list] = {}
        for p in paras:
            for r in p.runs or []:
                if r.role_id == 1 and r.font_family and not r.font_file:
                    missing.setdefault(r.font_family, []).append(r)
        if missing:
            msg = "检测到以下打印字体未在本机安装：\n" + "\n".join(f"· {fam}" for fam in missing) + "\n\n是否手动为它们选择字体文件？\n（取消则使用默认打印字体/角色字体）"
            ret = QMessageBox.question(self, "缺失字体", msg, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if ret == QMessageBox.StandardButton.Yes:
                for fam, runs in list(missing.items()):
                    fp, _ = QFileDialog.getOpenFileName(self, f"选择字体文件对应 ‘{fam}’", "", "字体 (*.ttf *.ttc *.otf)")
                    if fp and Path(fp).is_file():
                        for rr in runs:
                            rr.font_file = fp
                    # 若用户取消该项，保持 r.font_file 为 None，渲染时回落到打印角色/主字体
        # 将打印体原文系统字体同步到打印角色（便于在角色管理里直观显示“宋体/微软雅黑”等，而非“跟随主字体”）
        # 统计打印 runs 中最常见的系统字体文件
        try:
            from collections import Counter
            printed_files = [r.font_file for p in paras for r in (p.runs or []) if r.role_id == 1 and r.font_file]
            if printed_files:
                most_common, _ = Counter(printed_files).most_common(1)[0]
                for rr in self._roles:
                    if rr.id == 1 and not rr.font_path:
                        rr.font_path = most_common
                        break
                # 若打印角色还未在列表（极少），同步到 new_roles
                for nr in [r for r in extract_roles_from_paragraphs(paras) if r.id == 1]:
                    if not nr.font_path and most_common:
                        nr.font_path = most_common
        except Exception:
            pass
        # 动态角色：按文档中出现的背景高亮自动扩展角色表
        new_roles = extract_roles_from_paragraphs(paras)
        # 合并到现有角色：保留已自定义的字体/颜色，仅补新增 id
        existing_ids = {r.id for r in self._roles}
        for nr in new_roles:
            if nr.id not in existing_ids:
                # 为新增高亮角色赋默认样式：保持默认手写字体，颜色按 run 的标记？此处颜色延用默认
                self._roles.append(nr)
        self._roles = sorted(self._roles, key=lambda r: r.id)
        self._refresh_role_list()
        self._set_paragraphs(paras)
        self._preview_timer.start()

    def _import_markdown(self) -> None:
        """显式选择 Markdown 文件并导入为富文本正文；公式保留源码并提示。"""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入 Markdown",
            "",
            "Markdown (*.md *.markdown);;所有文件 (*)",
        )
        if not path:
            return
        ui = self._ui
        has_existing = bool(ui.textEdit.toPlainText().strip()) or bool(self._regions)
        if has_existing:
            ret = QMessageBox.question(
                self,
                "导入 Markdown",
                "导入 Markdown 将替换当前编辑器中的正文内容，并重新按导入结果排版；\n"
                "已有文字区域/框选保持不动。是否继续？",
            )
            if ret != QMessageBox.StandardButton.Yes:
                return
        try:
            from ..core.markdown_io import load_markdown

            imported = load_markdown(path, self._int_of(ui.lineEdit_9, 36))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        if not imported.paragraphs:
            QMessageBox.information(self, "导入 Markdown", "该 Markdown 文件没有可导入的正文内容。")
            return
        self._set_paragraphs(imported.paragraphs)
        self._preview_timer.start()
        if imported.warnings:
            QMessageBox.information(
                self,
                "Markdown 导入提示",
                "已导入正文，但以下语法尚未完全支持：\n\n" + "\n".join(imported.warnings),
            )

    # ------------------------------------------------------------------
    # 框选文字区域（手写 / 打印混排）
    # ------------------------------------------------------------------
    def _drop_user_regions(self) -> bool:
        """移除预览图上「框选文字」生成的区域（保留格线生成与文档自动识别区域）。"""
        if not self._user_regions:
            return False
        kept = [
            r for r in self._regions
            if self._user_regions.get(id(r)) is not r
        ]
        removed = len(kept) != len(self._regions)
        self._regions = kept
        self._user_regions.clear()
        if removed:
            self._cancel_region_edit()
            self._refresh_region_list()
        return removed

    def _on_region_mode_toggled(self, checked: bool) -> None:
        """预览区进入 / 退出框选模式。"""
        self._ui.label_11.set_region_mode(checked)

    def _on_region_selected(self, rect) -> None:
        """预览图上框选完成：换算回原始背景坐标并弹出编辑对话框。"""
        from PIL import Image
        from PySide6.QtWidgets import QDialog

        # 预览图坐标 -> 原始背景坐标（scale = 原始/预览，≥1）
        scale = self._preview_scale_now()
        x = max(0, round(rect.x() * scale))
        y = max(0, round(rect.y() * scale))
        w = max(8, round(rect.width() * scale))
        h = max(8, round(rect.height() * scale))
        # 钳制到背景图范围内兜底，避免比例异常时产生越界坐标
        try:
            with Image.open(self._ui.lineEdit_2.text().strip()) as bg:
                bw, bh = bg.size
            x, y = min(x, max(0, bw - 8)), min(y, max(0, bh - 8))
            w, h = min(w, bw - x), min(h, bh - y)
        except Exception:  # noqa: BLE001
            pass
        dlg = RegionDialog(
            self,
            main_font_size=self._int_of(self._ui.lineEdit_9, 36),
            page=self._preview_index + 1,
            roles=self._roles,
            role_id=0,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        text = dlg.region_text
        if not text.strip():
            return
        region = TextRegion(
            x=x, y=y, w=w, h=h,
            text=text,
            role_id=dlg.region_role_id,
            font_path=dlg.region_font_path,
            printed=dlg.region_printed,
            font_size=dlg.region_font_size,
            page=dlg.region_page,
            align=dlg.region_align,
            indent_em=dlg.region_indent_em,
            paragraphs=dlg.region_paragraphs,
            word_spacing=dlg.region_word_spacing,
            line_spacing=dlg.region_line_spacing,
            font_size_sigma=dlg.region_font_size_sigma,
            word_spacing_sigma=dlg.region_word_spacing_sigma,
            line_spacing_sigma=dlg.region_line_spacing_sigma,
            perturb_x_sigma=dlg.region_perturb_x_sigma,
            perturb_y_sigma=dlg.region_perturb_y_sigma,
            perturb_theta_sigma=dlg.region_perturb_theta_sigma,
            miswrite_rate=dlg.region_miswrite_rate,
            miswrite_strikeout_style=dlg.region_miswrite_strikeout_style,
            color=dlg.region_color,
            margin_top=dlg.region_margin_top,
            margin_bottom=dlg.region_margin_bottom,
            margin_left=dlg.region_margin_left,
            margin_right=dlg.region_margin_right,
        )
        try:
            region_font_check = (
                f"文字区域字体文件不存在：{region.font_path}"
                if region.font_path
                and not Path(region.font_path).is_file()
                else ""
            )
        except OSError:
            region_font_check = ""
        if region_font_check:
            QMessageBox.warning(self, "字体检查", region_font_check)
            return
        self._regions.append(region)
        self._user_regions[id(region)] = region
        self._refresh_region_list()
        self._preview_timer.start()

    def _region_style_label(self, region: TextRegion) -> str:
        """区域列表里的样式摘要：绑定角色时显示角色名（对齐 Rust regionLabel）。"""
        if region.role_id >= 2:
            role = next((r for r in self._roles if r.id == region.role_id), None)
            if role is not None:
                return role.name
            from ..core.doc_render import HIGHLIGHT_NAMES

            hl_name = HIGHLIGHT_NAMES.get(region.highlight or "", "")
            base = f"手写角色{region.role_id - 1}"
            return f"{base}（{hl_name}）" if hl_name else base
        return "打印" if region.printed else "手写"

    @staticmethod
    def _region_color_icon(color: str) -> QtGui.QIcon | None:
        """区域列表里的墨色小色块（与手写墨色一致）。"""
        from ..core.models import parse_color
        from PySide6.QtWidgets import QApplication

        if QApplication.instance() is None:
            return None
        try:
            r, g, b = parse_color(color)
        except ValueError:
            return None
        pix = QtGui.QPixmap(12, 12)
        pix.fill(QtGui.QColor(r, g, b))
        return QtGui.QIcon(pix)

    def _refresh_region_list(self) -> None:
        """刷新区域列表（红框不再常驻，仅悬浮列表项时临时高亮）。"""
        from PySide6.QtWidgets import QListWidgetItem

        lst = self._ui.region_list
        lst.blockSignals(True)
        lst.clear()
        for i, region in enumerate(self._regions, start=1):
            style = self._region_style_label(region)
            page = f" 第{region.page}页" if region.page > 1 else ""
            tag = " [已自定义]" if region.has_overrides() else ""
            # 表格单元格区域前缀「表N·」（对齐 TextRegion.label 与 Rust regionLabel）
            table = f"表{region.table_index}·" if region.table_index is not None else ""
            item = QListWidgetItem(
                f"{table}{i}. {style}{page} {len(region.text)}字 "
                f"({region.x},{region.y} {region.w}×{region.h}){tag}"
            )
            tips: list[str] = []
            if region.has_overrides():
                tips.append("包含独立自定义排版/扰动/颜色/边距覆盖项")
            if region.color:
                icon = self._region_color_icon(region.color)
                if icon is not None:
                    item.setIcon(icon)
                tips.append(f"墨色：{region.color}")
            if region.valign == "bottom":
                tips.append("文字贴住框底基线（按行生成 / 自动区域）")
            if tips:
                item.setToolTip("\n".join(tips))
            lst.addItem(item)
        lst.blockSignals(False)
        # 组头计数：文字区域（N）；首次生成区域时自动展开该组（对齐 Rust 默认策略）。
        # 自动展开不写 QSettings（notify=False）：导入文档等批量操作不应悄悄改写
        # 用户手动设置的折叠偏好，只有用户点组头才持久化。
        section = self._ui.sections["regions"]
        section.set_count(len(self._regions))
        if self._regions and self._region_count_last == 0:
            section.set_collapsed(False, notify=False)
        self._region_count_last = len(self._regions)
        self._update_welcome_state()

    def apply_font_to_table(
        self, table_index: int, font_path: str, font_size: int
    ) -> int:
        """把字体路径与字号批量写回同一张表格的全部单元格区域。

        对齐 Rust ``store.applyFontToTable``：只改字体与字号，不动文字内容与
        其他逐区域覆盖项；应用后刷新区域列表并触发预览防抖，返回应用条数。
        """
        if table_index is None:  # 防御：None 表示「非表格区域」，不能批量匹配普通区域
            return 0
        applied = 0
        for region in self._regions:
            if region.table_index == table_index:
                region.font_path = font_path
                region.font_size = int(font_size)
                applied += 1
        self._refresh_region_list()
        self._preview_timer.start()
        return applied

    def _preview_scale_now(self) -> float:
        """当前预览位图相对原始背景的缩放比，按两者实际宽度计算。

        不依赖缓存的 _preview_scale，避免切换背景后比例失准；
        背景不可读时退回最近一次预览记录的比例。
        """
        from PIL import Image

        pm = self._ui.label_11.pixmap()
        bg_path = self._ui.lineEdit_2.text().strip()
        if pm is not None and not pm.isNull() and bg_path:
            try:
                with Image.open(bg_path) as bg:
                    bg_w = bg.width
                if bg_w > 0 and pm.width() > 0:
                    return bg_w / pm.width()
            except Exception:  # noqa: BLE001
                pass
        # 回退：_preview_scale 是预览/原始（<1），取倒数统一为原始/预览
        return 1.0 / self._preview_scale if self._preview_scale else 1.0

    def _show_region_highlight(self, row: int | None) -> None:
        """在预览图上临时高亮指定区域；row 为 None 时清除高亮。"""
        from PySide6.QtCore import QRect

        if row is None or not 0 <= row < len(self._regions):
            self._ui.label_11.set_region_rects([])
            return
        r = self._regions[row]
        s = self._preview_scale_now()
        self._ui.label_11.set_region_rects([
            QRect(
                round(r.x / s), round(r.y / s),
                max(1, round(r.w / s)), max(1, round(r.h / s)),
            )
        ])

    def _on_region_hover(self, item) -> None:
        """悬浮区域列表项：在预览图上高亮对应框选区域。

        仅当区域所在页与当前预览页一致时高亮，避免误导；
        单击列表项会自动跳到区域所在页。
        """
        if self._editing_row is not None:
            return  # 调整态下不叠加悬浮高亮，避免与调整框混淆
        row = self._ui.region_list.row(item)
        if not 0 <= row < len(self._regions):
            return
        if self._regions[row].page - 1 != self._preview_index:
            return
        self._show_region_highlight(row)

    def _on_region_item_clicked(self, item) -> None:
        """单击列表项：跳到区域所在页并显示可拖动/缩放的调整框。"""
        row = self._ui.region_list.row(item)
        if not 0 <= row < len(self._regions):
            return
        from PySide6.QtCore import QRect

        region = self._regions[row]
        # 区域在其他页时先翻过去，调整框才有意义
        if region.page - 1 != self._preview_index:
            self._show_page(region.page - 1)
        self._editing_row = row
        s = self._preview_scale_now()
        preview_rect = QRect(
            round(region.x / s), round(region.y / s),
            max(1, round(region.w / s)), max(1, round(region.h / s)),
        )
        self._ui.label_11.begin_region_edit(preview_rect)
        # 单击列表项时把该区域聚焦到预览中央（上限 200%，不越界），方便微调
        self._ui.label_11.focus_region(preview_rect)

    def _on_region_geometry_changed(self, rect) -> None:
        """预览图上拖动/缩放完成：写回区域坐标并自动刷新预览。"""
        from PIL import Image

        if self._editing_row is None or not 0 <= self._editing_row < len(self._regions):
            return
        scale = self._preview_scale_now()
        x = max(0, round(rect.x() * scale))
        y = max(0, round(rect.y() * scale))
        w = max(4, round(rect.width() * scale))
        h = max(4, round(rect.height() * scale))
        # 钳制到背景图范围内兜底
        try:
            with Image.open(self._ui.lineEdit_2.text().strip()) as bg:
                bw, bh = bg.size
            x, y = min(x, max(0, bw - 4)), min(y, max(0, bh - 4))
            w, h = min(w, bw - x), min(h, bh - y)
        except Exception:  # noqa: BLE001
            pass
        region = self._regions[self._editing_row]
        if region.page - 1 != self._preview_index:
            # 防跨页拖拽把当前页坐标写进另一页区域：页已切换就只取消调整。
            self._cancel_region_edit()
            return
        region.x, region.y, region.w, region.h = x, y, w, h
        self._refresh_region_list()
        self._preview_timer.start()

    def _on_region_edit_cancelled(self) -> None:
        """预览图上结束了区域调整（Esc / 点击框外）。"""
        self._editing_row = None

    def _cancel_region_edit(self) -> None:
        """取消列表调整态并移除预览图上的调整框，不改区域数据。"""
        self._editing_row = None
        self._ui.label_11.end_region_edit()
        self._show_region_highlight(None)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        from PySide6.QtCore import QEvent

        if obj is self._ui.region_list.viewport() and event.type() == QEvent.Type.Leave:
            self._show_region_highlight(None)
        return super().eventFilter(obj, event)

    def _delete_selected_region(self) -> None:
        row = self._ui.region_list.currentRow()
        if 0 <= row < len(self._regions):
            self._regions.pop(row)
            self._editing_row = None
            self._ui.label_11.end_region_edit()
            self._show_region_highlight(None)
            self._refresh_region_list()
            self._preview_timer.start()

    def _clear_regions(self) -> None:
        if not self._regions:
            return
        self._regions.clear()
        self._user_regions.clear()
        self._grid_regions.clear()
        self._editing_row = None
        self._ui.label_11.end_region_edit()
        self._show_region_highlight(None)
        self._refresh_region_list()
        self._preview_timer.start()

    def _edit_region(self, item) -> None:
        """双击列表项重新编辑该区域。"""
        from PySide6.QtWidgets import QDialog

        row = self._ui.region_list.row(item)
        if not 0 <= row < len(self._regions):
            return
        region = self._regions[row]
        dlg = RegionDialog(
            self,
            title=f"编辑文字区域 {row + 1}",
            text=region.text,
            printed=region.printed,
            font_path=region.font_path,
            font_size=region.font_size,
            main_font_size=self._int_of(self._ui.lineEdit_9, 36),
            page=region.page,
            align=region.align,
            indent_em=region.indent_em,
            paragraphs=region.paragraphs,
            roles=self._roles,
            role_id=region.role_id or (1 if region.printed else 0),
            word_spacing=region.word_spacing,
            line_spacing=region.line_spacing,
            font_size_sigma=region.font_size_sigma,
            word_spacing_sigma=region.word_spacing_sigma,
            line_spacing_sigma=region.line_spacing_sigma,
            perturb_x_sigma=region.perturb_x_sigma,
            perturb_y_sigma=region.perturb_y_sigma,
            perturb_theta_sigma=region.perturb_theta_sigma,
            miswrite_rate=region.miswrite_rate,
            miswrite_strikeout_style=region.miswrite_strikeout_style,
            color=region.color,
            margin_top=region.margin_top,
            margin_bottom=region.margin_bottom,
            margin_left=region.margin_left,
            margin_right=region.margin_right,
            # 表格单元格区域：对话框内可直接把当前字体批量应用到整张表格
            table_index=region.table_index,
            on_apply_table_font=(
                (lambda fp, fs: self.apply_font_to_table(region.table_index, fp, fs))
                if region.table_index is not None
                else None
            ),
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if not dlg.region_text.strip():
            return
        region.text = dlg.region_text
        region.role_id = dlg.region_role_id
        region.printed = dlg.region_printed
        region.font_path = dlg.region_font_path
        region.font_size = dlg.region_font_size
        new_page = max(1, dlg.region_page)
        page_changed = new_page != region.page
        region.page = new_page
        region.align = dlg.region_align
        region.indent_em = dlg.region_indent_em
        region.paragraphs = dlg.region_paragraphs
        region.word_spacing = dlg.region_word_spacing
        region.line_spacing = dlg.region_line_spacing
        region.font_size_sigma = dlg.region_font_size_sigma
        region.word_spacing_sigma = dlg.region_word_spacing_sigma
        region.line_spacing_sigma = dlg.region_line_spacing_sigma
        region.perturb_x_sigma = dlg.region_perturb_x_sigma
        region.perturb_y_sigma = dlg.region_perturb_y_sigma
        region.perturb_theta_sigma = dlg.region_perturb_theta_sigma
        region.miswrite_rate = dlg.region_miswrite_rate
        region.miswrite_strikeout_style = dlg.region_miswrite_strikeout_style
        region.color = dlg.region_color
        region.margin_top = dlg.region_margin_top
        region.margin_bottom = dlg.region_margin_bottom
        region.margin_left = dlg.region_margin_left
        region.margin_right = dlg.region_margin_right
        self._refresh_region_list()
        if page_changed and region.page - 1 != self._preview_index:
            # 页码被改走时结束调整态，避免调整框留在旧页上误导
            self._editing_row = None
            self._ui.label_11.end_region_edit()
        self._preview_timer.start()

    # ------------------------------------------------------------------
    # 文件选择
    # ------------------------------------------------------------------
    def _choose_font(self) -> None:
        # 默认打开 exe 旁的 fonts/ 目录，便于用户放入字体后直接选择
        start_dir = str(Path(assets_root()) / "fonts")
        path, _ = QFileDialog.getOpenFileName(self, "选择字体", start_dir, "字体 (*.ttf *.ttc *.otf)")
        if path:
            self._ui.lineEdit.setText(path)

    # ------------------------------------------------------------------
    # 背景与底图（统一入口）
    # ------------------------------------------------------------------
    def _choose_background_dialog(self) -> None:
        """打开「背景与底图」窗口，应用选中的背景 / 文档模板 / 空白纸张。"""
        dialog = _background_dialog_class()(
            self,
            out_dir=self._out_dir,
            initial_path=self._ui.lineEdit_2.text().strip(),
            initial_pages=self._doc_pages,
            initial_template=self._doc_template,
            initial_paper=self._paper_style,
        )
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        request = dialog.request()
        if request is not None:
            self._apply_background_request(request)

    def _apply_background_request(
        self, request: BackgroundRequest, *, notify: bool = False
    ) -> None:
        """落地一次背景请求（对话框与旧的直接导入路径共用）。"""
        from ..core import paper

        if request.kind == "document":
            self._paper_style = None
            self._apply_document_request(request, notify=notify)
            return
        if request.kind == "paper":
            style = request.paper_style
            if style is None:
                return
            style = style.normalized()
            try:
                try:
                    path = paper.write_paper(style, self._paper_out_dir())
                except OSError:
                    # 资产目录不可写（如只读安装目录）时退回输出缓存目录
                    path = paper.write_paper(
                        style, Path(self._out_dir) / ".preview_cache" / "papers"
                    )
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "生成空白纸张失败", str(exc))
                return
            self._apply_simple_background(
                [str(path)],
                request.label or f"空白纸张（{style.describe()}）",
                float(style.dpi),
            )
            # _apply_simple_background 已清掉旧纸张状态；写入本次成功应用的样式
            self._paper_style = style
            return
        if request.kind == "pages":
            pages = [str(p) for p in (request.pages or [])]
            if not pages:
                return
            self._apply_simple_background(
                pages,
                request.label or f"{len(pages)} 页逐页背景",
                paper.paper_dpi_from_path(pages[0]),
            )
            return
        path = str(request.path or "").strip()
        if not path:
            return
        self._apply_simple_background(
            [path], request.label or Path(path).name, paper.paper_dpi_from_path(path)
        )

    def _apply_simple_background(
        self, pages: list[str], label: str, dpi: float
    ) -> None:
        """落地单页 / 多页图片或空白纸张背景（非文档模板）。"""
        ui = self._ui
        old_bg = ui.lineEdit_2.text().strip()
        old_pages = (
            list(self._doc_pages) if self._doc_pages else ([old_bg] if old_bg else [])
        )
        changed = (
            pages != old_pages
            or (len(pages) == 1 and pages[0] != old_bg)
            or self._doc_template is not None
        )
        if changed:
            # 背景更换：旧背景上的自动 / 框选 / 批量区域全部失效
            self._regions.clear()
            self._user_regions.clear()
            self._grid_regions.clear()
            self._editing_row = None
            ui.label_11.end_region_edit()
            self._show_region_highlight(None)
            self._refresh_region_list()
            self._reset_view_pending = True
        if pages != old_pages:
            # 页面序列变化（含首图不变、仅增删/调序后续页）：逐页上边距与格子基准失效
            self._invalidate_background_grid_state()
        self._paper_style = None
        self._doc_template = None
        self._pdf_template = None
        self._doc_pages = list(pages) if len(pages) > 1 else None
        ui.lineEdit_2.setText(pages[0])
        # setText 触发 _sync_doc_state 时可能把 DPI 重置为 300，最后再写入实际 DPI；
        # 同一背景原样重应用（changed=False）时：空白纸张保留当前 DPI（含预设载入后
        # 没有样式缓存、只能按图片路径重应用的情况），普通图片按约定回到 300。
        if changed or not self._is_generated_paper_background(pages[0]):
            self._background_dpi = float(dpi)
        ui.lineEdit_14.setText(label)
        # 背景已换：旧预览快照对应旧底图，不能再被导出复用（否则与叠加模板错配）
        self._preview_params = None
        self._preview_seed = None
        self._preview_timer.start()

    def _paper_out_dir(self) -> Path:
        """空白纸张落盘目录：放进 backgrounds/自定义纸张/ 以便素材墙复用。"""
        return Path(assets_root()) / "backgrounds" / "自定义纸张"

    def _is_generated_paper_background(self, path: str) -> bool:
        """该背景路径是否由「空白纸张」生成（用于同路径重应用时保留纸张 DPI）。"""
        try:
            target = Path(path).resolve().parent
            dirs = (
                Path(assets_root()) / "backgrounds" / "自定义纸张",
                self._out_dir / ".preview_cache" / "papers",
            )
            return any(target == directory.resolve() for directory in dirs)
        except OSError:
            return False

    # ------------------------------------------------------------------
    # 文档底图（PDF / Word 打印预览）
    # ------------------------------------------------------------------
    @staticmethod
    def _overlay_template_for(
        request: BackgroundRequest, regions: list[TextRegion]
    ) -> tuple[str, list[int]] | None:
        """构造 PDF 矢量叠加导出参数；不满足条件时返回 None（走位图导出）。

        - 只支持源文件为 ``.pdf`` 的文档模板（DOCX 先转 PDF，原始页不可用）；
        - 只有底图未被改写时才安全：``extract`` 模式会擦掉高亮 / 表格印刷字，
          若直接叠到原 PDF，被擦掉的内容会“复活”，因此有自动区域时退回位图；
        - 模板页可重复、可乱序：按 ``page_sources`` 转成 0 基源页序号列表。
        """
        source = str(request.path or "").strip()
        if Path(source).suffix.lower() != ".pdf" or not Path(source).is_file():
            return None
        if request.doc_mode != "keep" and regions:
            return None
        sources = list(request.page_sources or [])
        if not sources and request.template is not None:
            sources = list(request.template.selected)
        if not sources:
            return None
        return (source, [int(source_page) - 1 for source_page in sources])

    def _regions_for_document_request(
        self, request: BackgroundRequest
    ) -> tuple[list[TextRegion], int]:
        """落地文档模板后的 (区域列表, 丢弃的框选区域数)，并同步手动 / 框选 / 格线跟踪。
        1. 不同文档（含首次应用）：清空跟踪，只保留请求的自动区域，不计丢弃；
        2. 同文档、页序 / 处理方式都没变：原样重应用保留当前列表（含对自动区域的改字 /
           删条目）；安全网按「列表为空」启发式恢复请求里的自动区域；
        3. 同文档但页序 / 处理方式变了：自动区域按请求重建，预览框选区域经
           `_carry_user_regions` 按源页跟随 / 复制，被移除的计数；格线区域随格子基准失效
           （仅切处理方式而页面路径相同时格距基准保留，但格线区域仍清空）。
        已知限制：删掉某条自动区域后原样重应用不恢复（列表非空，安全网不触发）。
        """
        request_regions = list(request.regions or [])
        old = self._doc_template
        new = request.template
        if old is None or not old.same_document_as(new):
            self._user_regions.clear()
            self._grid_regions.clear()
            return request_regions, 0
        old_sources = list(old.selected)
        new_sources = list(request.page_sources or []) or list(new.selected)
        if old_sources == new_sources and old.mode == new.mode:
            # P1 安全网：清空区域后原样重应用 → 恢复自动区域（列表非空时不恢复）
            if not self._regions and request_regions:
                return request_regions, 0
            return list(self._regions), 0
        carried, dropped = self._carry_user_regions(old_sources, new_sources)
        # 兜底：格线区域随格子基准失效，不走按源页跟随
        self._grid_regions.clear()
        return request_regions + carried, dropped

    def _carry_user_regions(
        self, old_sources: list[int], new_sources: list[int]
    ) -> tuple[list[TextRegion], int]:
        """页序 / 处理方式变化时，预览框选区域按「旧模板页 → 源页 → 新模板页」跟随。

        返回 (保留的区域, 丢弃数)。同一源页的旧页面副本按出现顺序与新副本一一配对，
        该页上的全部跟踪区域整体迁移；多出的新副本复制最后一个带跟踪区域的已配对旧页，
        被取消的旧副本整页丢弃并计数；源页取消勾选 / 旧页越界的同样丢弃并计数。
        原对象与克隆重新登记回 `_user_regions`。
        """
        user = self._user_regions
        entries: list[tuple[TextRegion, int]] = []
        by_old_page: dict[int, list[TextRegion]] = {}
        seen: set[int] = set()
        dropped = 0
        for region in self._regions:
            if user.get(id(region)) is not region:
                continue
            if id(region) in seen:
                continue
            seen.add(id(region))
            if not 1 <= region.page <= len(old_sources):
                dropped += 1
                continue
            entries.append((region, region.page))
            by_old_page.setdefault(region.page, []).append(region)

        old_pages_by_source: dict[int, list[int]] = {}
        for page, source in enumerate(old_sources, start=1):
            old_pages_by_source.setdefault(source, []).append(page)
        new_pages_by_source: dict[int, list[int]] = {}
        for page, source in enumerate(new_sources, start=1):
            new_pages_by_source.setdefault(source, []).append(page)

        old_to_new: dict[int, int] = {}
        clone_plan: list[tuple[int, int]] = []
        for source, new_pages in new_pages_by_source.items():
            old_pages = old_pages_by_source.get(source, [])
            paired = min(len(old_pages), len(new_pages))
            for index in range(paired):
                old_to_new[old_pages[index]] = new_pages[index]
            clone_base = next(
                (
                    old_pages[index]
                    for index in range(paired - 1, -1, -1)
                    if by_old_page.get(old_pages[index])
                ),
                None,
            )
            if clone_base is not None:
                clone_plan.extend(
                    (clone_base, page) for page in new_pages[paired:]
                )
        clone_plan.sort(key=lambda item: item[1])

        user.clear()
        carried: list[TextRegion] = []
        for region, old_page in entries:
            new_page = old_to_new.get(old_page)
            if new_page is None:
                dropped += 1
                continue
            region.page = new_page
            carried.append(region)
            user[id(region)] = region
        for old_page, new_page in clone_plan:
            for region in by_old_page.get(old_page, ()):
                clone = copy.deepcopy(region)
                clone.page = new_page
                carried.append(clone)
                user[id(clone)] = clone
        return carried, dropped

    def _apply_document_request(
        self, request: BackgroundRequest, *, notify: bool = False
    ) -> None:
        """落地文档页面模板：模板页路径 + 自动区域 + 模板状态。"""
        pages = [str(p) for p in (request.pages or [])]
        if not pages:
            return
        ui = self._ui
        self._paper_style = None
        if pages != self._background_page_paths():
            # 模板页序列变化但首图不变时 setText 不发 textChanged，
            # 必须显式让旧格距 / 逐页上边距失效。
            self._invalidate_background_grid_state()
            self._reset_view_pending = True
        regions = list(request.regions or [])
        if regions:
            self._sync_detected_roles(regions)
        # 只对请求里的自动区域同步角色；区域列表的保留 / 重建（含手动 / 框选区域按源页跟随）
        # 见 _regions_for_document_request，必须在 _doc_template 换成新模板之前调用。
        self._regions, dropped = self._regions_for_document_request(request)
        self._doc_pages = pages
        self._doc_template = request.template
        self._pdf_template = self._overlay_template_for(request, regions)
        self._editing_row = None
        ui.label_11.end_region_edit()
        self._show_region_highlight(None)
        self._refresh_region_list()
        ui.lineEdit_2.setText(pages[0])
        # setText 触发 _sync_doc_state / _on_background_changed：文档页路径已提前写入，
        # 不会被误判为「手动改选」；DPI 最后写入，避免被重置为 300。
        self._background_dpi = float(request.dpi or 200.0)
        label = request.label or f"{Path(request.path).name}（模板 {len(pages)} 页）"
        if dropped:
            # 页序变化导致框选区域被移除：在摘要上提示（换文档时的清空属预期，不计）
            label += f" · 已移除 {dropped} 处框选区域"
        ui.lineEdit_14.setText(label)
        # 模板已换：旧预览快照对应旧底图 / 旧页序，不能与新的叠加参数混用
        self._preview_params = None
        self._preview_seed = None
        self._preview_timer.start()
        if notify:
            table_cells = sum(1 for r in regions if r.table_index is not None)
            QMessageBox.information(
                self,
                "导入完成",
                f"已导入文档底图（共 {len(pages)} 页），\n"
                f"自动识别提取了 {len(regions)} 处手写填空区域"
                + (f"（含表格单元格 {table_cells} 个）" if table_cells else "")
                + "，\n已在区域列表中生成对应条目并关联笔迹角色。",
            )

    def _import_document(self, path: str | None = None, mode: str | None = None) -> None:
        """导入 PDF/DOCX 文档底图（直接调用路径；界面统一走「背景与底图」窗口）。

        ``path`` / ``mode`` 由调用方传入时不再弹确认框与处理方式选择框；
        缺省时保持原有文件选择 + 确认 + 处理方式选择的交互。
        """
        from .background_dialog import DocTemplate, document_request, raw_page_path

        if path is None:
            start_dir = str(Path(assets_root()) / "backgrounds")
            path, _ = QFileDialog.getOpenFileName(
                self, "导入 PDF / Word 文档", start_dir, "文档 (*.pdf *.docx)"
            )
            if not path:
                return
            ret = QMessageBox.question(
                self,
                "导入文档",
                "导入的文档会按打印预览逐页生成为背景，\n"
                "替换当前选择的背景图片。是否继续？",
            )
            if ret != QMessageBox.StandardButton.Yes:
                return
        out_dir = Path(self._out_dir) / ".preview_cache" / "doc_bg"
        try:
            pages, regions = _doc_render().document_to_page_images_with_regions(
                path, out_dir, dpi=200
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        page_list = [str(p) for p in pages]
        raw_pages = [
            str(raw) if (raw := raw_page_path(p)).is_file() else p
            for p in page_list
        ]
        choice = mode
        if regions and choice is None:
            # 表格单元格区域（table_index 非 None）单独计数：提示文案区分「高亮填空」与「表格单元格」
            table_cells = sum(1 for r in regions if r.table_index is not None)
            detail = (
                f"（其中表格单元格 {table_cells} 个、表外标记 {len(regions) - table_cells} 处）"
                if table_cells
                else ""
            )
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("检测到手写填空标记")
            msg_box.setText(
                f"检测到文档包含 {len(regions)} 处高亮标记、填空区域或表格单元格{detail}。\n\n"
                "请选择底图处理方式："
            )
            msg_box.setIcon(QMessageBox.Icon.Question)
            btn_extract = msg_box.addButton(
                "提取填空框（推荐）", QMessageBox.ButtonRole.AcceptRole
            )
            btn_keep_raw = msg_box.addButton(
                "保留完整底图", QMessageBox.ButtonRole.ActionRole
            )
            btn_cancel = msg_box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            msg_box.setDefaultButton(btn_extract)
            msg_box.exec()
            clicked = msg_box.clickedButton()
            if clicked == btn_cancel or clicked is None:
                return
            choice = "keep" if clicked == btn_keep_raw else "extract"
        chosen_mode = "keep" if choice == "keep" else "extract"
        try:
            source_stat = Path(path).stat()
            source_mtime_ns, source_size = source_stat.st_mtime_ns, source_stat.st_size
        except OSError:
            source_mtime_ns, source_size = 0, 0
        template = DocTemplate(
            source=str(path),
            pages=page_list,
            raw_pages=raw_pages,
            regions=list(regions),
            selected=list(range(1, len(page_list) + 1)),
            mode=chosen_mode,
            dpi=200.0,
            source_mtime_ns=source_mtime_ns,
            source_size=source_size,
        )
        self._apply_background_request(
            document_request(template),
            notify=bool(regions and chosen_mode == "extract"),
        )

    def _sync_detected_roles(self, regions: list[TextRegion]) -> None:
        """把底图识别出的区域同步到角色列表（对齐 Rust 版 store.importDocument）。

        同一高亮颜色在文档中映射到同一角色（首次出现 -> 角色2，次出现 -> 3 …）；
        已存在的角色补记高亮绑定，缺失的按需创建。
        """
        from ..core.doc_render import HIGHLIGHT_NAMES

        changed = False
        for rid in sorted({r.role_id for r in regions if r.role_id >= 2}):
            matching = next(
                (r for r in regions if r.role_id == rid and r.highlight), None
            ) or next((r for r in regions if r.role_id == rid), None)
            highlight = matching.highlight if matching else None
            hl_name = HIGHLIGHT_NAMES.get(highlight or "", "")
            name = f"手写角色{rid - 1}" + (f"（{hl_name}）" if hl_name else "")
            existing = next((x for x in self._roles if x.id == rid), None)
            if existing is not None:
                if not existing.highlight and highlight:
                    existing.highlight = highlight
                    changed = True
            else:
                self._roles.append(
                    HandwritingRole(id=rid, name=name, printed=False, highlight=highlight)
                )
                changed = True
        if changed:
            self._roles = sorted(self._roles, key=lambda r: r.id)
            self._refresh_role_list()

    def _sync_doc_state(self) -> None:
        """背景路径不再指向文档首页时（手动改选），清除文档底图与模板状态。"""
        text = self._ui.lineEdit_2.text().strip()
        self._paper_style = None
        if self._doc_pages and text != self._doc_pages[0]:
            self._doc_pages = None
            self._doc_template = None
            self._pdf_template = None
            self._preview_params = None
            self._preview_seed = None
            self._ui.lineEdit_14.clear()
        elif (self._doc_template is not None and not self._doc_pages) or (
            self._pdf_template is not None and not self._doc_pages
        ):
            self._doc_template = None
            self._pdf_template = None
        if not self._doc_pages and not self._applying_params:
            # 手动改选普通背景图片：DPI 回到模型默认 300
            #（空白纸张/文档底图在设置路径后覆盖；预设回填由 _apply_params_impl 统一写入）
            self._background_dpi = 300.0

    # ------------------------------------------------------------------
    # 参数收集（界面 -> 模型）
    # ------------------------------------------------------------------
    def collect_params(self) -> HandwritingParams:
        """读取界面控件值，映射为 HandwritingParams。"""
        ui = self._ui
        p = HandwritingParams()
        p.text = ui.textEdit.toPlainText()
        p.paragraphs = self._collect_paragraphs()
        p.roles = [copy.copy(r) for r in self._roles]
        p.font_path = ui.lineEdit.text().strip()
        p.background_path = ui.lineEdit_2.text().strip()
        # 文档多页底图：仅当背景仍指向文档首页时生效（手动改背景即失效）
        if self._doc_pages and p.background_path == self._doc_pages[0]:
            p.background_pages = list(self._doc_pages)
        p.background_dpi = self._background_dpi
        p.red, p.green, p.blue = self._color_of(ui.lineEdit_10, (0, 0, 0))
        # 排版数值 / 扰动 σ / 边距：字段 ↔ 控件绑定登记在 param_spec，按表读取
        param_spec.read_into(p, ui)
        p.miswrite_rate = ui.miswrite_rate_slider.value() / 100000.0
        p.miswrite_rewrite_mode = ("above", "rewrite")[ui.miswrite_mode_combo.currentIndex()]
        p.miswrite_strikeout_style = ("line", "double_line", "slash", "cross")[
            ui.miswrite_style_combo.currentIndex()
        ]
        # 框选区域：深拷贝快照，避免渲染线程读到后续被编辑的同一对象及其段落列表
        p.regions = [copy.deepcopy(r) for r in self._regions]
        # 格子对齐：未勾选时不写入任何格子参数，旧预设/默认行为保持 None。
        p.grid = self._grid_from_ui() if ui.checkBox_grid.isChecked() else None
        p.page_top_margins = (
            [float(v) for v in self._page_top_margins] if self._page_top_margins else None
        )
        p.sdt_enabled = bool(ui.checkBox_sdt.isChecked())
        p.sdt_pack_path = ui.lineEdit_sdt_pack.text().strip()
        if ui.checkBox_ink.isChecked():
            p.ink = InkParams(
                enabled=True,
                elasticity=float(ui.doubleSpinBox_ink_elasticity.value()),
                density_jitter=float(ui.doubleSpinBox_ink_density.value()),
                dry_brush_probability=float(ui.doubleSpinBox_ink_dry_probability.value()),
                dry_brush_min_opacity=float(ui.doubleSpinBox_ink_dry_opacity.value()),
            )
        return p

    def _grid_from_ui(self) -> GridLayout:
        """读取格子控件为 GridLayout（坐标单位均为背景原图像素）。"""
        from ..core.grid import GridLayout

        ui = self._ui
        return GridLayout(
            x0=float(ui.doubleSpinBox_grid_x0.value()),
            y0=float(ui.doubleSpinBox_grid_y0.value()),
            cell_w=float(ui.doubleSpinBox_grid_cell_w.value()),
            row_step=float(ui.doubleSpinBox_grid_row_step.value()),
            cell_h=float(ui.doubleSpinBox_grid_cell_h.value()),
            cols=int(ui.spinBox_grid_cols.value()),
            rows=int(ui.spinBox_grid_rows.value()),
            center=bool(ui.checkBox_grid_center.isChecked()),
        )

    def _set_grid_controls(self, grid: GridLayout) -> None:
        """把 GridLayout 写入控件（不触发“手动编辑”提示）。"""
        ui = self._ui
        previous = self._applying_grid
        self._applying_grid = True
        try:
            ui.doubleSpinBox_grid_x0.setValue(float(grid.x0))
            ui.doubleSpinBox_grid_y0.setValue(float(grid.y0))
            ui.doubleSpinBox_grid_cell_w.setValue(float(grid.cell_w))
            ui.doubleSpinBox_grid_row_step.setValue(float(grid.row_step))
            ui.doubleSpinBox_grid_cell_h.setValue(float(grid.cell_h))
            ui.spinBox_grid_cols.setValue(int(grid.cols))
            ui.spinBox_grid_rows.setValue(int(grid.rows))
            ui.checkBox_grid_center.setChecked(bool(grid.center))
        finally:
            self._applying_grid = previous

    def _refresh_grid_controls(self) -> None:
        """格子未启用时禁用几何控件，避免误导用户以为参数正在生效。"""
        ui = self._ui
        enabled = bool(ui.checkBox_grid.isChecked())
        for widget in (
            ui.doubleSpinBox_grid_x0,
            ui.doubleSpinBox_grid_y0,
            ui.doubleSpinBox_grid_cell_w,
            ui.doubleSpinBox_grid_row_step,
            ui.doubleSpinBox_grid_cell_h,
            ui.spinBox_grid_cols,
            ui.spinBox_grid_rows,
            ui.checkBox_grid_center,
        ):
            widget.setEnabled(enabled)

    def _refresh_experimental_controls(self) -> None:
        """墨迹参数只在启用时可编辑；SDT 路径框允许预填，启用后仍需校验。"""
        ui = self._ui
        enabled = bool(ui.checkBox_ink.isChecked())
        for spin in (
            ui.doubleSpinBox_ink_elasticity,
            ui.doubleSpinBox_ink_density,
            ui.doubleSpinBox_ink_dry_probability,
            ui.doubleSpinBox_ink_dry_opacity,
        ):
            spin.setEnabled(enabled)

    def _on_grid_enabled_toggled(self, checked: bool) -> None:
        self._refresh_grid_controls()
        if checked:
            self._grid_background_path = self._ui.lineEdit_2.text().strip()
            # 预设回填期间保持预设里的 grid，不用自动识别覆盖它。
            if self._applying_grid:
                return
            if not self._grid_from_ui().is_valid():
                # 首次启用或换背景后重新启用：默认直接识别当前背景，省去再点一次按钮。
                # 自动路径不弹模态框，失败时只在组内状态行提示手填，不打断操作。
                self._detect_grid_for_controls(interactive=False)
            else:
                # 重新勾选已有合法参数时刷新状态行，避免仍显示“未启用/失效”。
                self._on_grid_param_edited()
        else:
            # 手动关闭不清除归属记录：之后换背景仍能发现旧格距失效并清空。
            self._ui.label_grid_info.setText("未启用格子对齐")

    def _on_grid_param_edited(self, *_args) -> None:
        if self._applying_grid:
            return
        grid = self._grid_from_ui()
        error = grid.validation_error()
        if error:
            self._ui.label_grid_info.setText(f"格子参数待完善：{error}")
        else:
            info = (
                f"手动参数：格宽 {grid.cell_w:.2f}，格高 {grid.cell_h or grid.row_step:.2f}，"
                f"行步进 {grid.row_step:.2f}；{grid.cols or '自动'} 列 × {grid.rows or '自动'} 行"
            )
            if self._page_top_margins:
                info += f"；逐页上边距 {len(self._page_top_margins)} 页"
            self._ui.label_grid_info.setText(info)
        if self._ui.checkBox_grid.isChecked():
            self._grid_background_path = self._ui.lineEdit_2.text().strip()

    def _set_page_top_margins(self, margins: list[float] | None) -> None:
        """设置逐页上边距并同步界面提示（不改写上边距输入框的文本）。"""
        self._page_top_margins = [float(v) for v in margins] if margins else None
        ui = self._ui
        if self._page_top_margins:
            values = self._page_top_margins
            shown = "、".join(f"{v:g}" for v in values[:8])
            if len(values) > 8:
                shown += f"…（共 {len(values)} 页）"
            tip = f"逐页上边距：{shown}；手动修改上边距或格子起点 Y 将退回单值"
            ui.lineEdit_3.setToolTip(tip)
            ui.doubleSpinBox_grid_y0.setToolTip(tip)
        else:
            ui.lineEdit_3.setToolTip("")
            ui.doubleSpinBox_grid_y0.setToolTip("第 1 行格子顶边（背景原图像素，可为小数）")

    def _on_top_margin_edited(self, *_args) -> None:
        """手动修改上边距：退回单值（不再按页覆盖），并清掉 tooltip 提示。"""
        if self._applying_params or self._applying_page_margins:
            return
        if self._page_top_margins:
            self._set_page_top_margins(None)
            if self._ui.checkBox_grid.isChecked():
                self._on_grid_param_edited()

    def _on_grid_geometry_edited(self, *_args) -> None:
        """手动修改格子几何：清掉未填字的批量区域占位，保留已填内容的区域。"""
        if not self._applying_grid:
            if self._page_top_margins:
                self._set_page_top_margins(None)
            self._drop_grid_regions(only_empty=True)
        self._on_grid_param_edited()

    @staticmethod
    def _region_has_text(region: TextRegion) -> bool:
        """区域是否包含文字（纯文本或段落/runs）；用于保护用户已填写的批量区域。"""
        return bool(region.text.strip()) or any(
            (p.plain_text().strip() or p.text.strip())
            for p in (region.paragraphs or [])
        )

    def _drop_grid_regions(self, *, only_empty: bool = False) -> bool:
        """移除由「生成文字区域」批量生成的区域（保留预览框选与自动识别区域）。

        only_empty=True 时只清理尚未填写文字的占位区域，已填内容的区域保留，
        避免改格距 / 重新识别时静默丢掉用户输入。
        """
        if not self._grid_regions:
            return False

        def _removable(region: TextRegion) -> bool:
            if self._grid_regions.get(id(region)) is not region:
                return False
            return not only_empty or not self._region_has_text(region)

        kept = [r for r in self._regions if not _removable(r)]
        if len(kept) == len(self._regions):
            if not only_empty:
                self._grid_regions.clear()
            return False
        self._regions = kept
        kept_ids = {id(r) for r in kept if self._grid_regions.get(id(r)) is r}
        for key in list(self._grid_regions.keys()):
            if key not in kept_ids:
                self._grid_regions.pop(key, None)
        self._cancel_region_edit()
        self._refresh_region_list()
        return True

    def _invalidate_background_grid_state(self) -> bool:
        """当前背景的格子参数 / 逐页上边距失效时复位控件；返回是否做了清理。"""
        from ..core.grid import GridLayout

        if self._grid_background_path is None and self._page_top_margins is None:
            return False
        had_grid = self._grid_background_path is not None
        self._set_grid_controls(GridLayout())
        if self._ui.checkBox_grid.isChecked():
            self._ui.checkBox_grid.setChecked(False)
        self._grid_background_path = None
        self._set_page_top_margins(None)
        self._drop_grid_regions()
        if had_grid:
            self._ui.label_grid_info.setText("背景已更换：旧格子参数已失效，请重新识别或手动填写")
        else:
            self._ui.label_grid_info.setText("背景已更换：旧逐页上边距已失效")
        return True

    def _on_background_changed(self, *_args) -> None:
        """换背景时旧格子结果失效：无论当前是否启用都清空旧格距，避免再启用时套新纸。"""
        if self._applying_params:
            return
        # 背景路径变化（含用户直接编辑路径框）：下一次预览完成回到适应窗口
        self._reset_view_pending = True
        new_bg = self._ui.lineEdit_2.text().strip()
        grid_stale = self._grid_background_path is not None and self._grid_background_path != new_bg
        margins_stale = self._page_top_margins is not None and (
            (self._grid_background_path or "") != new_bg
        )
        if grid_stale or margins_stale:
            self._invalidate_background_grid_state()

    def _detect_grid_from_background(self) -> None:
        """点击“按背景识别格子”：识别并给出完整的交互提示。"""
        self._detect_grid_for_controls(interactive=True)

    def _detect_grid_for_controls(self, *, interactive: bool) -> bool:
        """按当前背景识别并回填格子控件，返回是否识别成功。

        ``interactive=False`` 用于勾选启用时的自动识别：只更新控件和状态行，
        不弹模态框；手动按钮仍保留失败/低置信度提示。
        """
        from ..core.grid import detect_grid

        path_text = self._ui.lineEdit_2.text().strip()
        if not path_text or not Path(path_text).is_file():
            self._ui.label_grid_info.setText("未找到背景图片：请先选择背景")
            if interactive:
                QMessageBox.information(self, "识别格子", "请先选择有效的背景图片，再按背景识别格子。")
            return False
        try:
            detection = detect_grid(path_text)
        except Exception as exc:  # noqa: BLE001
            self._ui.label_grid_info.setText(f"识别失败：{exc}")
            if interactive:
                QMessageBox.warning(
                    self,
                    "识别格子",
                    f"读取或识别背景图片失败：{exc}\n请更换可读的图片，或手动填写格子参数。",
                )
            return False
        if detection is None:
            self._ui.label_grid_info.setText("未识别到等距格子：请手动填写格子参数或更换稿纸")
            if interactive:
                QMessageBox.information(
                    self,
                    "识别格子",
                    "未能在当前背景中识别出等距稿纸格子（纯白纸、横线信纸或横线不等距均会失败）。\n"
                    "请手动填写起点、格宽、格高、行步进与行列数。",
                )
            return False
        grid = detection.grid
        self._set_grid_controls(grid)
        if not self._ui.checkBox_grid.isChecked():
            self._ui.checkBox_grid.setChecked(True)
        self._refresh_grid_controls()
        self._grid_background_path = path_text
        # 新识别结果只对应当前页，旧的逐页上边距失效；未填字的批量区域占位清掉，
        # 已填内容的区域保留，避免静默丢失用户输入。
        self._set_page_top_margins(None)
        self._drop_grid_regions(only_empty=True)
        info = (
            f"已识别：格宽 {grid.cell_w:.2f} × 格高 {grid.cell_h:.2f}，"
            f"行步进 {grid.row_step:.2f}，{grid.cols} 列 × {grid.rows} 行，"
            f"置信度 {detection.confidence:.0%}"
        )
        if detection.confidence < 0.5:
            info += "（置信度偏低，请核对后使用）"
        self._ui.label_grid_info.setText(info)
        if detection.confidence < 0.5 and interactive:
            QMessageBox.information(
                self,
                "识别格子",
                f"{info}\n建议人工核对起点与格距；如不正确请手动修改格子参数。",
            )
        return True

    def _background_page_paths(self) -> list[str]:
        """当前背景的全部页路径：多页文档底图用 _doc_pages，否则单张背景。"""
        if self._doc_pages:
            return list(self._doc_pages)
        path = self._ui.lineEdit_2.text().strip()
        return [path] if path else []

    def _calibrate_grid_layout(self) -> None:
        """按当前背景（多页逐页）校准格子排版：推荐字号 + 启用格子对齐 + 逐页上边距。"""
        from ..core.grid import calibrate_grid, detect_grid

        pages = self._background_page_paths()
        if not pages or not Path(pages[0]).is_file():
            QMessageBox.information(self, "校准排版", "请先选择有效的背景图片。")
            return
        detections = []
        for path in pages:
            try:
                detections.append(detect_grid(path))
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "校准排版", f"读取或识别背景图片失败：{exc}")
                return
        calibration = calibrate_grid(detections)
        if calibration is None:
            QMessageBox.information(
                self,
                "校准排版",
                "未能在当前背景中识别出等距稿纸格子。\n请手动填写格子参数后再试，或更换稿纸。",
            )
            return
        ui = self._ui
        grid = calibration.grid
        self._set_grid_controls(grid)
        if not ui.checkBox_grid.isChecked():
            ui.checkBox_grid.setChecked(True)
        self._refresh_grid_controls()
        self._grid_background_path = ui.lineEdit_2.text().strip()
        self._set_page_top_margins(calibration.page_top_margins)
        if calibration.page_top_margins:
            # 上边距输入框显示首页值；手动改动会退回单值（见 _on_top_margin_edited）。
            self._applying_page_margins = True
            try:
                ui.lineEdit_3.setText(str(int(round(calibration.page_top_margins[0]))))
            finally:
                self._applying_page_margins = False
        ui.lineEdit_9.setText(str(calibration.font_size))
        # 重新校准只清理未填字的批量区域占位，已填内容的区域保留。
        self._drop_grid_regions(only_empty=True)
        info = (
            f"已校准：字号 {calibration.font_size}，"
            f"格宽 {grid.cell_w:.2f} × 格高 {grid.cell_h or grid.row_step:.2f}，"
            f"{grid.cols or '自动'} 列 × {grid.rows or '自动'} 行"
        )
        if calibration.page_top_margins:
            values = "、".join(f"{v:g}" for v in calibration.page_top_margins[:6])
            info += f"；逐页上边距 {values}"
            if len(calibration.page_top_margins) > 6:
                info += "…"
        if calibration.notes:
            info += "；" + "；".join(calibration.notes)
        ui.label_grid_info.setText(info)
        self._preview_timer.start()

    def _generate_grid_regions(self) -> None:
        """按当前格子参数批量生成文字区域（每格 / 每行），替换上次生成的这一批。"""
        from PIL import Image
        from ..core.grid import grid_region_count, regions_from_grid

        ui = self._ui
        grid = self._grid_from_ui()
        error = grid.validation_error()
        if error:
            QMessageBox.information(
                self,
                "生成文字区域",
                f"格子参数不可用：{error}\n请先识别或手动填写格子参数。",
            )
            return
        pages = self._background_page_paths()
        if not pages or not any(Path(p).is_file() for p in pages):
            QMessageBox.information(self, "生成文字区域", "请先选择有效的背景图片。")
            return
        per_row = ui.combo_grid_granularity.currentIndex() == 1
        new_regions: list[TextRegion] = []
        expected_total = 0
        for page_index, path in enumerate(pages):
            if not Path(path).is_file():
                continue
            try:
                with Image.open(path) as img:
                    width, height = img.size
            except Exception:  # noqa: BLE001
                continue
            y0 = None
            if self._page_top_margins and page_index < len(self._page_top_margins):
                y0 = float(self._page_top_margins[page_index])
            expected_total += grid_region_count(grid, width, height, y0=y0, per_row=per_row)
            remaining = GRID_REGION_LIMIT - len(new_regions)
            if remaining <= 0:
                continue
            new_regions.extend(
                regions_from_grid(
                    grid, width, height, page=page_index + 1, y0=y0,
                    per_row=per_row, limit=remaining,
                )
            )
        if not new_regions:
            QMessageBox.information(
                self,
                "生成文字区域",
                "当前格子参数在背景画布内放不下任何格子行/列，\n请检查起点、格宽与行列数。",
            )
            return
        # 上次生成的区域里已有用户填写的文字时先确认，避免重新生成静默覆盖内容。
        filled = sum(
            1
            for r in self._regions
            if self._grid_regions.get(id(r)) is r and self._region_has_text(r)
        )
        if filled:
            ret = QMessageBox.question(
                self,
                "生成文字区域",
                f"上次生成的区域中有 {filled} 个已填写文字，\n"
                "重新生成将替换它们（预览框选与自动识别区域不受影响）。\n是否继续？",
            )
            if ret != QMessageBox.StandardButton.Yes:
                return
        # 只替换上次由本功能生成的区域；预览框选与文档自动识别区域原样保留。
        self._drop_grid_regions()
        self._regions.extend(new_regions)
        for region in new_regions:
            self._grid_regions[id(region)] = region
        self._cancel_region_edit()
        self._refresh_region_list()
        truncated = expected_total > len(new_regions)
        tip = (
            f"已生成 {len(new_regions)} 个文字区域（"
            f"{'每行一个' if per_row else '每格一个'}）"
        )
        if truncated:
            tip += f"；超过上限 {GRID_REGION_LIMIT}，仅生成前 {GRID_REGION_LIMIT} 个"
        ui.label_grid_info.setText(tip)
        if truncated:
            QMessageBox.information(
                self,
                "生成文字区域",
                tip + "。\n可改用「每行一个」减少数量，或清空部分区域后再生成。",
            )
        self._preview_timer.start()

    def _choose_sdt_pack(self) -> None:
        """为 SDT 轨迹渲染选择自定义 zip 轨迹包（目录可直接在路径框输入）。"""
        start_dir = str(Path(assets_root()) / "assets")
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 SDT 轨迹包 (.zip)", start_dir, "SDT 轨迹包 (*.zip);;所有文件 (*)"
        )
        if path:
            self._ui.lineEdit_sdt_pack.setText(path)

    def _collect_paragraphs(self):
        """从富文本编辑器的块/字符格式收集段落（含 Run 角色）。

        空行保留为空段落，使渲染结果与纯文本路径的空行行为一致；
        全文为空时返回 []，交由校验提示未输入文字。
        通过 QTextFragment 的 UserProperty 或背景色还原 role_id，
        合并连续同角色片段为 TextRun，实现自然流式混排。
        """
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QTextCharFormat

        from ..core.docx_io import _is_chinese_heading
        from ..core.models import Paragraph, TextRun

        # 背景色到 role_id 的反向映射（与 _role_bg、role_background 保持一致）
        bg_to_role: dict[str, int] = {
            QtGui.QColor("#e8e8e8").name(): 1,
            QtGui.QColor("#fff8b8").name(): 2,
            QtGui.QColor("#d1ffd1").name(): 3,
            QtGui.QColor("#c8e8ff").name(): 4,
            QtGui.QColor("#ffd8f0").name(): 5,
        }
        doc = self._ui.textEdit.document()
        paras: list[Paragraph] = []
        has_text = False
        for i in range(doc.blockCount()):
            block = doc.findBlockByNumber(i)
            raw = block.text().replace("\u2028", "\n")
            if raw.strip():
                has_text = True
            fmt = block.blockFormat()
            alignment = fmt.alignment()
            if alignment & Qt.AlignmentFlag.AlignCenter:
                align = "center"
            elif alignment & Qt.AlignmentFlag.AlignRight:
                align = "right"
            else:
                align = "left"
            # 收集该块内各 fragment 的角色（含字体信息，打印体沿用原文系统字体）
            runs: list[TextRun] = []
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid():
                    text = frag.text().replace("\u2028", "\n")
                    if text:
                        cf = frag.charFormat()
                        rid_val = cf.property(QTextCharFormat.Property.UserProperty)
                        if isinstance(rid_val, int) and rid_val >= 0:
                            rid = rid_val
                        else:
                            # 兼容：无 UserProperty 时按背景色推断
                            bg = cf.background()
                            if bg.style() != Qt.BrushStyle.NoBrush:
                                name = bg.color().name().lower()
                                rid = bg_to_role.get(name, 0)
                                # 额外容忍未列入的动态角色背景（取 role_background 推断）
                                if rid == 0:
                                    for cand in range(2, 20):
                                        if QtGui.QColor(role_background(cand)).name().lower() == name:
                                            rid = cand
                                            break
                            else:
                                rid = 0
                        # 取字体信息（仅打印体有效，手写体忽略）及加粗
                        fam_val = cf.property(QTextCharFormat.Property.UserProperty + 1)
                        size_val = cf.property(QTextCharFormat.Property.UserProperty + 2)
                        file_val = cf.property(QTextCharFormat.Property.UserProperty + 3)
                        bold_val = cf.property(QTextCharFormat.Property.UserProperty + 4)
                        no_math_val = cf.property(QTextCharFormat.Property.UserProperty + 5)
                        color_val = cf.property(QTextCharFormat.Property.UserProperty + 6)
                        no_math = bool(no_math_val) if no_math_val not in (None, "") else False
                        color = (
                            str(color_val).strip()
                            if isinstance(color_val, str) and color_val.strip()
                            else None
                        )
                        fam = str(fam_val).strip() if isinstance(fam_val, str) and fam_val else None
                        try:
                            if isinstance(size_val, (int, float)) and not isinstance(size_val, bool) and size_val > 0:
                                sval = float(size_val)
                                fsize = int(sval) if sval.is_integer() else round(sval, 1)
                            else:
                                fsize = None
                        except Exception:
                            fsize = None
                        ffile = str(file_val).strip() if isinstance(file_val, str) and file_val else None
                        if fam and not ffile:
                            # 若仅有 family 但无文件，尝试即时解析
                            try:
                                from ..core.system_fonts import family_to_file as _ftf
                                p = _ftf(fam)
                                if p and Path(p).is_file():
                                    ffile = str(p)
                            except Exception:
                                pass
                        # 加粗：优先 UserProperty，其次编辑器字重（用于粘贴或历史数据）
                        is_bold = False
                        if isinstance(bold_val, bool):
                            is_bold = bold_val
                        elif bold_val not in (None, ""):
                            is_bold = bool(bold_val)
                        else:
                            try:
                                is_bold = (cf.fontWeight() >= QtGui.QFont.Weight.Bold) or cf.font().bold()
                            except Exception:
                                is_bold = False
                        # 仅打印体保留加粗，手写体忽略原文加粗
                        if rid != 1:
                            is_bold = False
                        is_heading_block = _is_chinese_heading(raw, align=align, is_first_para=(i == 0))
                        if is_heading_block and rid == 1:
                            is_bold = True
                            if not fam:
                                fam = "黑体"
                            if not ffile:
                                try:
                                    from ..core.system_fonts import family_to_file as _ftf
                                    p = _ftf(fam)
                                    if p and Path(p).is_file():
                                        ffile = str(p)
                                except Exception:
                                    pass
                        # 合并连续同 role+字体+加粗 的片段
                        if runs and runs[-1].role_id == rid and runs[-1].color == color and runs[-1].font_family == fam and runs[-1].font_size == fsize and runs[-1].font_file == ffile and getattr(runs[-1], "bold", False) == is_bold and getattr(runs[-1], "no_math", False) == no_math:
                            runs[-1].text += text
                        else:
                            runs.append(TextRun(text=text, role_id=rid, color=color, font_family=fam, font_size=fsize, font_file=ffile, bold=is_bold, no_math=no_math))
                it += 1
            # 若块无有效 fragment（如空行），构造空 text
            if not runs:
                runs = [TextRun(text=raw, role_id=0)] if raw else [TextRun(text="", role_id=0)]
                # 去除纯空行的冗余 role 包装，外层会判 has_text
                if not raw.strip():
                    paras.append(Paragraph(text="", align=align, first_line_indent=int(fmt.textIndent()), runs=None))
                    continue
            # 单一默认角色且文本与 raw 一致时，退化为 text 兼容模式
            if (
                len(runs) == 1
                and runs[0].role_id == 0
                and runs[0].text == raw
                and not getattr(runs[0], "no_math", False)
                and not runs[0].font_size
                and not runs[0].font_family
                and not runs[0].font_file
                and not getattr(runs[0], "bold", False)
                and not runs[0].color
            ):
                paras.append(Paragraph(text=raw, align=align, first_line_indent=int(fmt.textIndent()), runs=None))
            else:
                # 多角色或非对齐情况，保留完整 runs
                plain = "".join(r.text for r in runs)
                # 确保 plain 与 raw 基本一致（fragment 可能丢失最后换行）
                paras.append(Paragraph(text=plain or raw, align=align, first_line_indent=int(fmt.textIndent()), runs=runs))
        return paras if has_text else []

    @staticmethod
    def _validate_ui_preset_fields(p: HandwritingParams) -> None:
        """回填前检查新字段类型/范围，避免 QSpinBox 范围截断把非法预设悄悄改值。"""
        for name in (
            "word_spacing", "line_spacing", "word_spacing_sigma", "line_spacing_sigma",
            "font_size", "font_size_sigma", "perturb_x_sigma", "perturb_y_sigma",
            "perturb_theta_sigma", "top_margin", "bottom_margin", "left_margin", "right_margin",
        ):
            value = getattr(p, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
            ):
                raise HandwritingParams.ValidationError(f"预设中的 {name} 必须是有限数值")
            if value < 0:
                raise HandwritingParams.ValidationError(f"预设中的 {name} 不能为负")
        if p.font_size < 1:
            raise HandwritingParams.ValidationError("预设中的 font_size 必须至少为 1")
        for name in ("font_path", "background_path", "color"):
            if not isinstance(getattr(p, name), str):
                raise HandwritingParams.ValidationError(f"预设中的 {name} 必须是字符串")
        if p.miswrite_rewrite_mode not in ("above", "rewrite"):
            raise HandwritingParams.ValidationError(
                f"未知重写方式：{p.miswrite_rewrite_mode!r}，可选 above/rewrite"
            )
        if p.miswrite_strikeout_style not in ("line", "double_line", "slash", "cross"):
            raise HandwritingParams.ValidationError(
                f"未知涂改方式：{p.miswrite_strikeout_style!r}，可选 line/double_line/slash/cross"
            )
        if not 0.0 <= p.miswrite_rate <= 1.0:
            raise HandwritingParams.ValidationError("miswrite_rate 必须在 0~1 之间")
        from ..core.grid import GridLayout

        if p.grid is not None:
            if not isinstance(p.grid, GridLayout):
                raise HandwritingParams.ValidationError("预设中的 grid 必须是 GridLayout 或 null")
            error = p.grid.validation_error()
            if error:
                raise HandwritingParams.ValidationError(f"格子对齐参数无效：{error}")
        if p.ink is not None:
            if not isinstance(p.ink, InkParams):
                raise HandwritingParams.ValidationError("预设中的 ink 必须是 InkParams 或 null")
            try:
                p.ink.validate()
            except ValueError as exc:
                raise HandwritingParams.ValidationError(f"墨迹参数无效：{exc}") from exc
        if not isinstance(p.sdt_enabled, bool):
            raise HandwritingParams.ValidationError("预设中的 sdt_enabled 必须是布尔值")
        if not isinstance(p.sdt_pack_path, str):
            raise HandwritingParams.ValidationError("预设中的 sdt_pack_path 必须是字符串")
        # 最后用模型完整校验兜底 roles/段落/背景列表等尚未在 UI 层逐项检查的字段，
        # 确保 apply_params 在修改任何控件或内部状态前原子拒绝坏预设。
        p.validate(require_text=False)

    def apply_params(self, p: HandwritingParams) -> None:
        """将 HandwritingParams 回填到界面控件（异常时也恢复内部回填标志）。"""
        self._validate_ui_preset_fields(p)
        previous_applying = self._applying_params
        self._applying_params = True
        try:
            self._apply_params_impl(p)
        finally:
            self._applying_params = previous_applying

    def _apply_params_impl(self, p: HandwritingParams) -> None:
        ui = self._ui
        # 角色回填
        if p.roles is not None:
            self._roles = [copy.copy(r) for r in p.roles]
            self._refresh_role_list()
        # 预设不含文本内容：仅当预设自带文本时才回填，否则保留当前输入
        if p.paragraphs:
            # 若预设含角色，段落中的 role_id 需与当前角色一致；此处先按预设角色合并
            self._set_paragraphs(p.paragraphs)
        elif p.text:
            ui.textEdit.setPlainText(p.text)
        old_background = ui.lineEdit_2.text().strip()
        ui.lineEdit.setText(p.font_path)
        self._background_dpi = float(p.background_dpi)
        ui.lineEdit_2.setText(p.background_path)
        # 预设换背景：_applying_params=True 时 _on_background_changed 会直接返回，
        # 这里必须显式让旧背景上的框选区域 / 文档模板状态失效，否则旧坐标或旧模板
        # 会被带入新背景。
        if p.background_path.strip() != old_background:
            self._drop_user_regions()
            self._drop_grid_regions()
            self._reset_view_pending = True
            self._doc_template = None
            self._pdf_template = None
            self._paper_style = None
            self._preview_params = None
            self._preview_seed = None
            ui.lineEdit_14.clear()
        ui.lineEdit_10.setText(p.color)
        # 排版数值 / 扰动 σ / 边距：按 param_spec 表回填（颜色 / 错字等特殊控件仍手写）
        param_spec.write_into(p, ui)
        ui.miswrite_rate_slider.setValue(round(p.miswrite_rate * 100000))
        ui.miswrite_mode_combo.setCurrentIndex(0 if p.miswrite_rewrite_mode == "above" else 1)
        ui.miswrite_style_combo.setCurrentIndex(
            ("line", "double_line", "slash", "cross").index(p.miswrite_strikeout_style)
        )
        # 格子 / 实验功能回填：与背景路径一起原子应用，不被“换背景失效”误清理。
        previous_grid = self._applying_grid
        self._applying_grid = True
        try:
            if p.grid is not None:
                self._set_grid_controls(p.grid)
                ui.checkBox_grid.setChecked(True)
                self._grid_background_path = ui.lineEdit_2.text().strip()
                ui.label_grid_info.setText(
                    f"已载入预设的格子参数：{p.grid.cols or '自动'} 列 × {p.grid.rows or '自动'} 行，"
                    f"格宽 {p.grid.cell_w:.2f}，行步进 {p.grid.row_step:.2f}"
                )
            else:
                ui.checkBox_grid.setChecked(False)
                # 旧预设无 grid：清空控件残留，避免用户重新勾选时套用上一份预设的格距。
                from ..core.grid import GridLayout

                self._set_grid_controls(GridLayout())
                self._grid_background_path = None
                ui.label_grid_info.setText("未启用格子对齐")
            self._refresh_grid_controls()
        finally:
            self._applying_grid = previous_grid
        # 预设/完整参数回填后旧格距上的空占位区域清掉；同一背景上已填内容的
        # 批量区域保留（换背景时上面已整批清理）。
        self._drop_grid_regions(only_empty=True)
        self._set_page_top_margins(
            [float(v) for v in p.page_top_margins] if p.page_top_margins else None
        )
        if p.page_top_margins:
            # 上边距输入框显示首页值；手动改动会退回单值。
            self._applying_page_margins = True
            try:
                ui.lineEdit_3.setText(str(int(round(float(p.page_top_margins[0])))))
            finally:
                self._applying_page_margins = False

        ui.checkBox_sdt.setChecked(bool(p.sdt_enabled))
        # 旧预设/显式空路径启用时回填便携包随附的默认包；未携带 assets/ 的独立 exe 仍为空。
        ui.lineEdit_sdt_pack.setText(p.sdt_pack_path or bundled_sdt_pack_path())
        ink = p.ink
        if ink is not None:
            ui.doubleSpinBox_ink_elasticity.setValue(float(ink.elasticity))
            ui.doubleSpinBox_ink_density.setValue(float(ink.density_jitter))
            ui.doubleSpinBox_ink_dry_probability.setValue(float(ink.dry_brush_probability))
            ui.doubleSpinBox_ink_dry_opacity.setValue(float(ink.dry_brush_min_opacity))
            ui.checkBox_ink.setChecked(bool(ink.enabled))
        else:
            ui.checkBox_ink.setChecked(False)
            ui.doubleSpinBox_ink_elasticity.setValue(1.0)
            ui.doubleSpinBox_ink_density.setValue(0.30)
            ui.doubleSpinBox_ink_dry_probability.setValue(0.60)
            ui.doubleSpinBox_ink_dry_opacity.setValue(0.55)
        self._refresh_experimental_controls()

    @staticmethod
    def _int_of(widget, default: int) -> int:
        try:
            return int(widget.text().strip())
        except (ValueError, AttributeError):
            return int(default)

    @staticmethod
    def _color_of(widget, default: tuple[int, int, int]) -> tuple[int, int, int]:
        """解析 #RRGGBB 颜色输入；格式非法时回退到默认三元组。"""
        from ..core.models import parse_color

        try:
            return parse_color(widget.text())
        except (ValueError, AttributeError):
            return default

    # ------------------------------------------------------------------
    # 按钮事件
    # ------------------------------------------------------------------
    def _on_preview(self) -> None:
        # worker 忙时不重算降采样：共享预览缓存（bg_preview.png）被并发覆盖会读坏图
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "提示", "任务进行中，请稍候")
            return
        raw = self.collect_params()
        params = self._downsample_preview(raw)
        try:
            # 允许纯背景预览：只要背景就绪即可预览，方便用户空背景框选
            params.validate(require_text=False)
        except HandwritingParams.ValidationError as exc:
            self._show_param_error(str(exc))
            return
        self._auto = False
        seed = self._new_seed()
        if self._start_worker(params, "preview", seed=seed):
            self._remember_preview(seed, raw)

    def _on_auto_preview(self) -> None:
        """防抖触发的自动预览：参数不完整时静默跳过。"""
        if self._worker is not None and self._worker.isRunning():
            return  # 渲染中不覆盖共享预览缓存，等下一次输入防抖再触发
        raw = self.collect_params()
        params = self._downsample_preview(raw)
        try:
            # 与手动预览一致：纯背景（无文字）也允许自动预览
            params.validate(require_text=False)
        except HandwritingParams.ValidationError as exc:
            # 首次引导阶段缺字体/背景：在横幅里给出下一步，而不是静默失败让界面停住。
            # 完全空白的初始状态不报错；已有 sticky 预设回退提示时不覆盖它。
            ui = self._ui
            has_input = bool(
                ui.textEdit.toPlainText().strip()
                or ui.lineEdit_2.text().strip()
                or self._regions
            )
            if has_input and not getattr(self, "_error_sticky", False):
                self._show_param_error(str(exc))
            return
        self._auto = True
        # 连续输入时上一次渲染可能仍在进行，静默跳过本次，避免弹窗打断输入；
        # 注意：被跳过的预览不得更新 seed/参数快照，否则屏幕内容仍是旧预览，
        # 而导出却用了新 seed+新参数，导致预览与导出对不上
        seed = self._new_seed()
        if self._start_worker(params, "preview", quiet=True, seed=seed):
            self._remember_preview(seed, raw)

    def _new_seed(self) -> int:
        """生成一个新随机种子（暂不记录，仅渲染真正启动后生效）。"""
        return random.SystemRandom().randrange(2**31)

    def _remember_preview(self, seed: int, raw: HandwritingParams) -> None:
        """记录最后一次预览的种子与参数快照（导出复用，保证与预览一致）。

        快照保存原始（未降采样）参数：导出始终全分辨率渲染；
        常见背景（≤4096px）下预览未降采样，导出与预览逐像素一致。
        """
        self._preview_seed = seed
        self._preview_params = raw

    def _on_export(self) -> None:
        # 优先复用最后一次预览的参数与种子：导出的内容与屏幕上的
        # 预览一致；从未预览过时用当前界面参数，每次导出保持随机
        params = self._preview_params if self._preview_params is not None else self.collect_params()
        try:
            params.validate(require_text=True)
        except HandwritingParams.ValidationError as exc:
            self._show_param_error(str(exc))
            return
        self._start_worker(params, "export", seed=self._preview_seed)

    def _on_export_pdf(self) -> None:
        # 与图片导出相同：复用最后一次预览的参数与种子，保证与预览一致
        params = self._preview_params if self._preview_params is not None else self.collect_params()
        try:
            params.validate(require_text=True)
        except HandwritingParams.ValidationError as exc:
            self._show_param_error(str(exc))
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 PDF", str(self._out_dir / "handwrite.pdf"), "PDF (*.pdf)"
        )
        if not path:
            return
        self._start_worker(
            params,
            "pdf",
            seed=self._preview_seed,
            out_pdf=path,
            pdf_template=self._pdf_template,
        )

    def _on_save_preset(self) -> None:
        # 默认保存到 exe 旁的 presets/ 目录，文件名可自行编辑
        default_path = str(Path(assets_root()) / "presets" / "preset.json")
        path, _ = QFileDialog.getSaveFileName(
            self, "保存预设", default_path, "预设 (*.json);;旧版文本 (*.txt *.preset)"
        )
        if not path:
            return
        try:
            presets.save(path, self.collect_params())
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        # 保存到预设文件夹时同步到快捷下拉框
        self._refresh_preset_combo(select=path)
        QMessageBox.information(self, "完成", "预设已保存")

    def _load_preset_with_fallback(self, path: str) -> bool:
        """载入预设；缺字体 / 背景等资源时沿用当前资产并在错误横幅中说明。"""
        try:
            loaded = presets.load(path)
        except Exception as exc:  # noqa: BLE001
            self._applying_params = False
            self._applying_grid = False
            self._show_error(f"载入预设失败：{exc}")
            return False
        ui = self._ui
        try:
            resolved, report = resolve_asset_fallbacks(
                loaded,
                current_font_path=ui.lineEdit.text().strip(),
                current_background_path=ui.lineEdit_2.text().strip(),
                # SDT 路径输入框为空时实际生效的是便携包内置轨迹包，回退也应把
                # 它当作当前可用资产（与 apply_params 的回填逻辑一致）。
                current_sdt_pack_path=(
                    ui.lineEdit_sdt_pack.text().strip() or bundled_sdt_pack_path()
                ),
            )
        except Exception as exc:  # noqa: BLE001 - 类型错误等畸形预设需转为横幅提示
            self._applying_params = False
            self._applying_grid = False
            self._show_error(f"载入预设失败：{exc}")
            return False
        if report.issues:
            text = describe_issues(report.issues)
            self._show_error("无法完整载入预设，当前设置保持不变：\n" + text)
            return False
        try:
            self.apply_params(resolved)
        except Exception as exc:  # noqa: BLE001
            self._applying_params = False
            self._applying_grid = False
            self._show_error(f"载入预设失败：{exc}")
            return False
        if report.has_fallbacks:
            self._show_error(
                "已载入预设；部分资源不可用，已自动沿用当前资产：\n"
                + describe_issues(report.fallbacks),
                sticky=True,
            )
        else:
            self._hide_error()
        return True

    def _on_load_preset(self) -> None:
        # 默认打开 exe 旁的 presets/ 目录，也允许选择任意位置
        start_dir = str(Path(assets_root()) / "presets")
        path, _ = QFileDialog.getOpenFileName(
            self, "载入预设", start_dir, "预设 (*.json *.txt *.preset)"
        )
        if not path:
            return
        if not self._load_preset_with_fallback(path):
            return
        # 载入的预设位于预设文件夹内时，同步高亮下拉框
        if _is_under_assets(Path(path)):
            self._refresh_preset_combo(select=path)

    def _refresh_preset_combo(self, select: str | None = None) -> None:
        """扫描预设文件夹，刷新快捷切换下拉框。

        select 为要选中的预设文件路径（位于预设文件夹内时高亮）。
        """
        combo = self._ui.combo_preset
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(self._PRESET_PLACEHOLDER)
        preset_dir = Path(assets_root()) / "presets"
        files = sorted(
            p for p in preset_dir.iterdir()
            if p.is_file() and p.suffix.lower() in (".json", ".preset", ".txt")
        )
        for p in files:
            combo.addItem(p.stem, userData=str(p))
        if select:
            target = Path(select).resolve()
            for i in range(1, combo.count()):
                if Path(combo.itemData(i)).resolve() == target:
                    combo.setCurrentIndex(i)
                    break
            else:
                combo.setCurrentIndex(0)
        else:
            combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def _on_preset_combo_changed(self, index: int) -> None:
        """下拉框切换预设：跳过占位项，载入并应用到界面。"""
        if index <= 0:
            return
        path = self._ui.combo_preset.itemData(index)
        if not path or not Path(path).is_file():
            return
        if not self._load_preset_with_fallback(path):
            # 载入失败时当前设置保持不变：下拉框回退到占位项，避免停在失败项上
            # 让用户以为已选中（再次选择同一项也不会触发信号）。
            self._ui.combo_preset.setCurrentIndex(0)

    # ------------------------------------------------------------------
    # 预览降采样
    # ------------------------------------------------------------------
    _SPATIAL_ATTRS = (
        "font_size", "line_spacing", "word_spacing",
        "left_margin", "right_margin", "top_margin", "bottom_margin",
        "word_spacing_sigma", "line_spacing_sigma", "font_size_sigma",
        "perturb_x_sigma", "perturb_y_sigma",
    )

    @staticmethod
    def _scaled_run(r: TextRun, scale: float) -> TextRun:
        """预览降采样时重建 Run：保留字体/加粗/颜色，仅字号按比例缩放。

        字段丢失会让预览中 docx 导入的加粗与黑体/宋体/仿宋混排
        全部回落到打印角色默认字体（导出不受影响，仅预览失真）。
        """
        scaled_size = None
        if r.font_size:
            scaled = r.font_size * scale
            # 旧 docx 字号是整数像素：保持既有四舍五入为整数；Markdown 标题/
            # 代码块的字号带一位小数，降采样时保留一位小数避免标题失真。
            scaled_size = (
                max(1, round(scaled))
                if float(r.font_size).is_integer()
                else max(1.0, round(scaled, 1))
            )
        return TextRun(
            text=r.text,
            role_id=r.role_id,
            color=r.color,
            font_family=r.font_family,
            font_size=scaled_size,
            font_file=r.font_file,
            bold=r.bold,
            no_math=getattr(r, "no_math", False),
        )

    def _downsample_preview(self, params: HandwritingParams) -> HandwritingParams:
        """预览时若背景过大则降采样并按比例缩放参数，保证实时性。

        不影响导出（导出使用原始参数）。同时记录缩放比例，
        供框选区域在预览坐标与原始背景坐标之间换算。
        """
        from PIL import Image

        bg_path = Path(params.background_path)
        if not bg_path.is_file():
            self._preview_scale = 1.0
            return params
        try:
            with Image.open(bg_path) as bg:
                width, height = bg.size
        except Exception:  # noqa: BLE001
            self._preview_scale = 1.0
            return params
        if width <= self._preview_max_width:
            self._preview_scale = 1.0
            return params

        scale = self._preview_max_width / width
        self._preview_scale = scale
        new_width = self._preview_max_width
        new_height = max(1, round(height * scale))
        with Image.open(bg_path) as bg:
            thumb = bg.resize((new_width, new_height), Image.Resampling.LANCZOS)

        cache_dir = self._out_dir / ".preview_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        thumb_path = cache_dir / "bg_preview.png"
        thumb.save(thumb_path)
        thumb_pages: list[str] | None = None
        if params.background_pages:
            # 多页文档底图也必须一起缩放；否则引擎仍读取原始大图，
            # 而字号/区域/grid 已按首图缩小，预览比例与坐标换算都会失真。
            thumb_pages = []
            for bg_index, page_path in enumerate(params.background_pages):
                with Image.open(page_path) as page_bg:
                    page_thumb = page_bg.resize((new_width, new_height), Image.Resampling.LANCZOS)
                page_thumb_path = cache_dir / f"bg_preview_{bg_index}.png"
                page_thumb.save(page_thumb_path)
                thumb_pages.append(str(page_thumb_path))

        preview = copy.copy(params)
        preview.background_path = str(thumb_path)
        if thumb_pages is not None:
            preview.background_pages = thumb_pages
        # 保留浮点缩放值（不取整）：各参数独立取整会产生每行 ≤1px 的
        # 舍入误差并随行数累积，导致预览文字与背景行线逐渐错位。
        # 导出仍使用原始整数参数，不受影响。
        for attr in self._SPATIAL_ATTRS:
            setattr(preview, attr, getattr(preview, attr) * scale)
        preview.font_size = max(1.0, preview.font_size)
        # 格子几何同样按比例缩放，保留浮点不取整（行列数/居中开关不变）。
        preview.grid = params.grid.scaled(scale) if params.grid is not None else None
        preview.page_top_margins = (
            [float(v) * scale for v in params.page_top_margins]
            if params.page_top_margins
            else None
        )
        if params.roles is not None:
            preview.roles = []
            for r in params.roles:
                nr = copy.copy(r)
                if nr.font_size:
                    nr.font_size = max(1, round(nr.font_size * scale))
                if nr.font_size_sigma is not None:
                    nr.font_size_sigma = max(0.0, float(nr.font_size_sigma) * scale)
                if nr.word_spacing is not None:
                    nr.word_spacing = max(0.0, float(nr.word_spacing) * scale)
                if nr.line_spacing is not None:
                    nr.line_spacing = max(0.0, float(nr.line_spacing) * scale)
                if nr.word_spacing_sigma is not None:
                    nr.word_spacing_sigma = max(0.0, float(nr.word_spacing_sigma) * scale)
                if nr.line_spacing_sigma is not None:
                    nr.line_spacing_sigma = max(0.0, float(nr.line_spacing_sigma) * scale)
                if nr.perturb_x_sigma is not None:
                    nr.perturb_x_sigma = max(0.0, float(nr.perturb_x_sigma) * scale)
                if nr.perturb_y_sigma is not None:
                    nr.perturb_y_sigma = max(0.0, float(nr.perturb_y_sigma) * scale)
                preview.roles.append(nr)
        if params.paragraphs:
            preview.paragraphs = []
            for p in params.paragraphs:
                runs = None
                if p.runs:
                    runs = [self._scaled_run(r, scale) for r in p.runs]
                preview.paragraphs.append(
                    Paragraph(
                        text=p.text,
                        align=p.align,
                        first_line_indent=p.first_line_indent * scale,
                        runs=runs,
                    )
                )
        # 框选区域同样按比例缩放到预览坐标（深拷贝，保留全部排版、对齐、覆盖项与段落/runs）
        preview.regions = []
        for r in params.regions or []:
            scaled_paras = None
            if r.paragraphs:
                scaled_paras = []
                for p in r.paragraphs:
                    runs = None
                    if p.runs:
                        runs = [self._scaled_run(rr, scale) for rr in p.runs]
                    scaled_paras.append(Paragraph(text=p.text, align=p.align, first_line_indent=p.first_line_indent * scale, runs=runs))
            preview.regions.append(
                TextRegion(
                    x=round(r.x * scale),
                    y=round(r.y * scale),
                    w=max(1, round(r.w * scale)),
                    h=max(1, round(r.h * scale)),
                    text=r.text,
                    role_id=r.role_id,
                    highlight=r.highlight,
                    font_path=r.font_path,
                    printed=r.printed,
                    font_size=max(1, round(r.font_size * scale)) if r.font_size else 0,
                    page=r.page,
                    align=r.align,
                    indent_em=r.indent_em,
                    paragraphs=scaled_paras,
                    word_spacing=round(r.word_spacing * scale) if r.word_spacing is not None else None,
                    line_spacing=round(r.line_spacing * scale) if r.line_spacing is not None else None,
                    font_size_sigma=round(r.font_size_sigma * scale) if r.font_size_sigma is not None else None,
                    word_spacing_sigma=round(r.word_spacing_sigma * scale) if r.word_spacing_sigma is not None else None,
                    line_spacing_sigma=round(r.line_spacing_sigma * scale) if r.line_spacing_sigma is not None else None,
                    perturb_x_sigma=round(r.perturb_x_sigma * scale) if r.perturb_x_sigma is not None else None,
                    perturb_y_sigma=round(r.perturb_y_sigma * scale) if r.perturb_y_sigma is not None else None,
                    perturb_theta_sigma=r.perturb_theta_sigma,
                    miswrite_rate=r.miswrite_rate,
                    miswrite_strikeout_style=r.miswrite_strikeout_style,
                    color=r.color,
                    margin_top=round(r.margin_top * scale) if r.margin_top is not None else None,
                    margin_bottom=round(r.margin_bottom * scale) if r.margin_bottom is not None else None,
                    margin_left=round(r.margin_left * scale) if r.margin_left is not None else None,
                    margin_right=round(r.margin_right * scale) if r.margin_right is not None else None,
                    table_index=r.table_index,
                    valign=r.valign,
                )
            )
        return preview

    # ------------------------------------------------------------------
    # 后台任务
    # ------------------------------------------------------------------
    def _start_worker(
        self,
        params: HandwritingParams,
        mode: str,
        quiet: bool = False,
        seed: object | None = None,
        out_pdf: str | Path = "",
        pdf_template: tuple[str, list[int]] | None = None,
    ) -> bool:
        """启动后台任务；worker 忙时跳过并返回 False（调用方据此决定是否记录状态）。"""
        if self._close_pending:
            return False  # 暂缓关闭期间不再接新任务
        if self._worker is not None and self._worker.isRunning():
            if not quiet:
                QMessageBox.information(self, "提示", "任务进行中，请稍候")
            return False
        self._set_busy(True)
        # 失败提示按「本次 worker」判断是否静默；不能用跨任务残留的 _auto。
        self._worker_quiet = bool(quiet)
        bounds = None
        ui = self._ui
        if mode == "preview" and ui.checkBox_bounds.isChecked():
            bounds = self._color_of(ui.lineEdit_13, (76, 166, 166))
        worker = RenderWorker(
            params,
            mode,
            self._out_dir,
            out_pdf=out_pdf,
            bounds=bounds,
            seed=seed,
            pdf_template=pdf_template,
        )
        worker.succeeded.connect(self._on_success)
        worker.preview_ready.connect(self._on_preview_ready)
        worker.failed.connect(self._on_failure)
        worker.finished.connect(worker.deleteLater)
        # 结束后清空引用，避免下次访问已删除的 C++ 对象
        worker.finished.connect(lambda w=worker: self._forget_worker(w))
        self._worker = worker
        worker.start()
        return True

    def _forget_worker(self, worker) -> None:
        """清空已结束 worker 的引用，防止访问已销毁的 C++ 对象。"""
        if self._worker is worker:
            self._worker = None

    def _owned_workers(self) -> list:
        """本窗口启动的全部后台 worker（启动更新检查、渲染导出），未创建的不计。"""
        return [
            w
            for w in (
                getattr(self, "_update_check_worker", None),
                getattr(self, "_worker", None),
            )
            if w is not None
        ]

    def shutdown_workers(self, timeout_ms: int | None = None) -> bool:
        """取消并等待本窗口启动的后台 worker，返回是否全部结束。

        更新检查等阻塞网络 worker 为守护线程：取消后不等待，避免关窗被网络
        卡住；渲染导出 QThread 支持页间取消，这里等待其退出以免退出时析构
        仍在运行的 QThread 触发 Qt qFatal。宽限期内仍未结束的线程会被登记
        保活（见 _ABANDONED_WORKERS），即使窗口随后被回收也不会在运行中被析构。
        """
        timeout_ms = _WORKER_SHUTDOWN_TIMEOUT_MS if timeout_ms is None else timeout_ms
        workers = self._owned_workers()
        for worker in workers:
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                try:
                    cancel()
                except Exception:  # noqa: BLE001
                    pass

        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
        all_stopped = True
        for worker in workers:
            # 仅等待 Qt 线程；守护线程型 worker 取消即可，不阻塞关闭
            if not isinstance(worker, QtCore.QThread) or not _worker_is_running(worker):
                continue
            wait = getattr(worker, "wait", None)
            if not callable(wait):
                all_stopped = False
                _abandon_worker(worker)
                continue
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            try:
                stopped = bool(wait(remaining_ms))
            except Exception:  # noqa: BLE001
                stopped = False
            if not stopped and _worker_is_running(worker):
                all_stopped = False
                _abandon_worker(worker)
        return all_stopped

    @property
    def close_deferred(self) -> bool:
        """关闭事件是否已进入暂缓等待后台线程的状态。"""
        return self._close_pending

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        """关闭主窗口时取消并收尾后台任务。

        渲染线程只在页间响应取消：当前页渲染超过宽限期时既不硬退出也不让界面
        一直卡着，而是暂缓关闭（忽略本次事件），线程结束后自动再关一次。本类
        不调用 os._exit——是否终止进程只由入口层决定（见 app.main），否则嵌入
        pytest 等宿主时会把整个宿主进程连同后续用例一起结束掉。
        """
        if self._close_pending:
            deferred_at = self._close_deferred_at
            if deferred_at is not None and time.monotonic() - deferred_at < _CLOSE_REPEAT_GRACE_S:
                # 紧随暂缓之后的重复请求（见 _CLOSE_REPEAT_GRACE_S）：继续等
                event.ignore()
                return
            # 停顿片刻后再次请求关闭（再点一次 X 等）：放弃等待、照常关闭，
            # 仍在运行的线程交由入口层收尾。
            super().closeEvent(event)
            return
        if self.shutdown_workers():
            super().closeEvent(event)
            return
        if not self._watch_running_workers():
            super().closeEvent(event)
            return
        self._close_pending = True
        self._close_deferred_at = time.monotonic()
        self._status_label.setText("正在结束后台任务，完成后自动关闭（稍后再次关闭将直接退出）")
        event.ignore()

    def _watch_running_workers(self) -> bool:
        """登记仍在运行的 Qt 线程以便结束后重新关闭；返回是否有可等待的线程。"""
        pending: list[QtCore.QThread] = []
        for worker in self._owned_workers():
            if not isinstance(worker, QtCore.QThread) or not _worker_is_running(worker):
                continue
            try:
                disconnect = _connect_once(worker, self._on_pending_worker_finished)
            except (AttributeError, RuntimeError, TypeError):  # 底层 C++ 对象已销毁/无信号
                continue
            if not _worker_is_running(worker):
                # 挂接前一刻刚好结束：finished 已发出（Qt 先清运行标志再发信号），
                # 这条连接等不到它，主动断开并把线程留给释放，不挂进待等列表，
                # 否则窗口既不会自动关闭，连接还会钉住窗口对象
                disconnect()
                continue
            pending.append(worker)
        self._pending_workers = pending
        return bool(pending)

    def _on_pending_worker_finished(self, worker: QtCore.QThread) -> None:
        if worker in self._pending_workers:
            self._pending_workers.remove(worker)
        if self._pending_workers or not self._close_pending:
            return
        # 线程结束后由窗口自己发起的关闭，不属于用户的重复请求：不受上面的忽略窗口影响
        self._close_deferred_at = None
        try:
            self.close()
        except RuntimeError:  # 宿主已销毁窗口（deleteLater），无需再关
            pass

    def _set_busy(self, busy: bool) -> None:
        self._ui.pushButton_3.setEnabled(not busy)
        self._ui.pushButton_5.setEnabled(not busy)
        self._ui.pushButton_7.setEnabled(not busy)
        self._status_label.setText("渲染中…" if busy else "就绪")

    def _on_preview_ready(self, pages) -> None:
        from PIL import Image, ImageQt

        # 暂缓关闭期间不再刷新预览（窗口即将关闭）
        if self._close_pending:
            return
        # 预览全部页已生成，在主线程将 PIL.Image 安全转换为 QPixmap
        old_pages = self._preview_pages
        old_index = self._preview_index
        old_pixmap = self._ui.label_11.pixmap()
        new_pages = [
            ImageQt.toqpixmap(p) if isinstance(p, Image.Image) else p
            for p in pages
        ]
        if not new_pages:
            self._preview_pages = []
            self._reset_view_pending = False
            self._preview_index = 0
            self._update_page_nav()
            self._update_welcome_state()
            return
        # 同页重渲染保留当前缩放 / 平移与调整框；仅首次预览、背景/模板变化、
        # 当前页消失或页面尺寸变化时回到「适应窗口」。
        reset_pending = bool(getattr(self, "_reset_view_pending", False))
        self._reset_view_pending = False
        new_index = old_index if 0 <= old_index < len(new_pages) else 0
        new_pixmap = new_pages[new_index]
        size_changed = (
            old_pixmap is not None
            and not old_pixmap.isNull()
            and old_pixmap.size() != new_pixmap.size()
        )
        reset_view = (
            not old_pages
            or reset_pending
            or size_changed
            or new_index != old_index
        )
        self._preview_pages = new_pages
        self._show_page(new_index, reset_view=reset_view)
        self._update_welcome_state()
        # 从欢迎页切换到画布后，label 才拥有真实尺寸；补刷一次缩放百分比，
        # 否则 _show_page 里按隐藏状态（100x30）算出的 1% 会留在标签上。
        self._on_view_changed()
        if not getattr(self, "_error_sticky", False):
            self._hide_error()
        if self._preview_pages:
            self._status_label.setText(f"预览完成：共 {len(self._preview_pages)} 页")

    def _show_page(self, index: int, *, reset_view: bool = True) -> None:
        """显示指定页并更新翻页状态。

        reset_view=False 用于同页自动重渲染：只替换位图，保留缩放/平移视口与
        正在调整的区域框；换页或背景变化（默认）回到「适应窗口」。
        """
        if not self._preview_pages:
            self._update_page_nav()
            return
        index = max(0, min(index, len(self._preview_pages) - 1))
        if index != self._preview_index and self._editing_row is not None:
            self._cancel_region_edit()
        old_pixmap = self._ui.label_11.pixmap()
        new_pixmap = self._preview_pages[index]
        preserve = (
            not reset_view
            and index == self._preview_index
            and old_pixmap is not None
            and not old_pixmap.isNull()
            and old_pixmap.size() == new_pixmap.size()
        )
        self._preview_index = index
        self._ui.label_11.setPixmap(new_pixmap, reset_view=not preserve)
        self._update_page_nav()
        self._on_view_changed()

    # 预览底色候选：None = 跟随主题；其余为浅灰 / 深色，背景图撞色时可切换区分
    _PREVIEW_BG_COLORS: tuple[str | None, ...] = (None, "#aeb8c0", "#11171e")

    def _toggle_preview_bg(self) -> None:
        """循环切换预览画布底色，避免背景图与底色撞色时边界不可辨。"""
        idx = (getattr(self, "_preview_bg_idx", 0) + 1) % len(self._PREVIEW_BG_COLORS)
        self._preview_bg_idx = idx
        self._ui.label_11.set_canvas_color(self._PREVIEW_BG_COLORS[idx])

    def _prev_page(self) -> None:
        self._show_page(self._preview_index - 1)

    def _next_page(self) -> None:
        self._show_page(self._preview_index + 1)

    def _update_page_nav(self) -> None:
        """更新页码标签与翻页按钮可用状态。"""
        total = len(self._preview_pages)
        if total == 0:
            self._ui.label_page.setText("第 1 / 1 页")
            self._ui.btn_prev.setEnabled(False)
            self._ui.btn_next.setEnabled(False)
            return
        self._ui.label_page.setText(f"第 {self._preview_index + 1} / {total} 页")
        self._ui.btn_prev.setEnabled(self._preview_index > 0)
        self._ui.btn_next.setEnabled(self._preview_index < total - 1)

    def _on_success(self, files: list[str]) -> None:
        # 暂缓关闭期间不弹"完成"提示：取消恰好落在最后一页时仍会走到这里
        if self._close_pending:
            return
        self._set_busy(False)
        if files:
            # 导出成功：清掉上一次非预设回退类错误横幅
            if not getattr(self, "_error_sticky", False):
                self._hide_error()
            if Path(files[0]).suffix.lower() == ".pdf":
                QMessageBox.information(self, "完成", f"PDF 已导出：{files[0]}")
            else:
                QMessageBox.information(self, "完成", f"已导出 {len(files)} 张图片到 {self._out_dir} 目录")
        # 预览场景无需额外提示

    def _on_failure(self, message: str) -> None:
        if self._close_pending:
            return
        self._set_busy(False)
        if getattr(self, "_worker_quiet", False):
            # 自动预览失败保持安静：不弹框，也不覆盖预设回退等 sticky 提示
            self._status_label.setText("自动预览未更新：请检查字体 / 背景或参数")
            if not getattr(self, "_error_sticky", False):
                # 没有 sticky 提示时仍用横幅说明原因（如字体文件损坏），
                # 否则用户只看到状态栏文字，画布还停留在旧预览。
                self._show_error(f"处理失败：{message}")
            return
        # 统一走预览区顶部错误横幅，不再同时弹模态框（避免同一错误提示两次）
        self._show_error(f"处理失败：{message}")

    def _show_about(self) -> None:
        """显示关于对话框。"""
        dlg = _lazy_class("AboutDialog")(self)
        dlg.exec()

    def _check_update_manually(self) -> None:
        """手动检查更新。"""
        self._show_about()

    def _check_update_on_startup(self) -> None:
        """启动时静默检查更新。"""
        if self._close_pending:
            return  # 窗口正在关闭：不再启动新的后台任务
        if not is_auto_check_enabled():
            return
        self._update_check_worker = _lazy_class("CheckUpdateWorker")(__version__)
        self._update_check_worker.finished.connect(self._on_startup_update_checked)
        self._update_check_worker.start()

    def _on_startup_update_checked(self, info: UpdateInfo | None) -> None:
        if self._close_pending:
            return  # 暂缓关闭期间不再弹更新提示，也不拉起 UpdateDialog
        if info is None:
            return
        from ..core.updater import compare_versions

        if compare_versions(info.version, __version__) > 0:
            if info.version != get_skipped_version():
                dlg = _lazy_class("UpdateDialog")(info, __version__, self)
                dlg.show()
