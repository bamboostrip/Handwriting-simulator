"""主界面：纯 Qt 控件 + 自动布局（不再依赖背景图片）。

所有界面文字均为真实 QLabel，窗口可自由缩放，控件随布局自适应，
任何尺寸下都保持可读。控件属性名与旧版保持一致，main_window 可无缝复用。

右栏按使用阶段分为 6 个可折叠分组（对齐 Rust 0.5.0 右栏重排）：
① 文本内容 ② 文字区域 ③ 笔迹角色 ④ 导入素材 ⑤ 笔迹仿真与版式 ⑥ 预设；
折叠状态与主题偏好写入 QSettings（组织/应用名沿用 updater.py 的约定）。
"""

from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtWidgets

# ----------------------------------------------------------------------
# 主题 / 自定义控件 / 参数面板：实现已拆到同名子包，这里按原路径重新导出，
# main_window 与既有测试的 `from .ui import ...` 保持不变：
#   theme   —— 语义色 token + QSS 模板 + QPalette + 主题偏好持久化
#   widgets —— 禁滚轮输入框、预览区、折叠分组（几何算法可单测）
#   params  —— 参数面板的声明式描述（界面 / 读写 / CLI 共用一份 spec）
# ----------------------------------------------------------------------
from ..param_spec import read_into, write_into  # noqa: F401
from .params import build_layout_group, build_perturb_group  # noqa: F401
from .resources import resource_path  # noqa: F401
from .theme import (  # noqa: F401
    _DARK_QSS,
    _LIGHT_QSS,
    PANEL_GROUPS,
    THEME_PREFERENCES,
    apply_theme,
    cycle_theme_preference,
    effective_dark,
    get_theme_preference,
    get_theme_qss,
    is_dark_mode,
    load_panel_collapse_state,
    repolish,
    save_panel_collapse_state,
    set_dynamic_property,
    set_theme_preference,
    theme_preference_label,
)
from .widgets import (  # noqa: F401
    CollapsibleSection,
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
    NoWheelSpinBox,
    PreviewLabel,
)




def _hint_label(parent: QtWidgets.QWidget, text: str) -> QtWidgets.QLabel:
    """构造一行小字说明（QSS 中 ``QLabel[hint="true"]`` 为次要灰色文字）。"""
    label = QtWidgets.QLabel(text, parent)
    label.setWordWrap(True)
    label.setProperty("hint", True)
    return label


class Ui_Form(object):
    def setupUi(self, Form):
        Form.setObjectName("Form")
        Form.resize(1040, 680)
        Form.setMinimumSize(QtCore.QSize(960, 640))
        # 直接按路径构造 QIcon：ICO 内含 16~256 多档位图，Qt 会按屏幕
        # DPR 挑选最合适的一档（addPixmap 只喂一张 256，Retina 上会发虚）
        Form.setWindowIcon(QtGui.QIcon(resource_path("ui", "3d.ico")))
        Form.setWindowOpacity(0.98)

        central = QtWidgets.QWidget(Form)
        central.setObjectName("central")
        Form.setCentralWidget(central)
        root = QtWidgets.QHBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(10)

        # ---- 左侧：预览区 + 翻页导航 ----
        left = QtWidgets.QWidget(central)
        left_col = QtWidgets.QVBoxLayout(left)
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(6)
        self.label_11 = PreviewLabel(left)
        self.label_11.setObjectName("label_11")
        self.label_11.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Ignored
        )
        left_col.addWidget(self.label_11, 1)
        row_nav = QtWidgets.QHBoxLayout()
        self.btn_prev = QtWidgets.QPushButton(left)
        self.btn_prev.setObjectName("btn_prev")
        row_nav.addWidget(self.btn_prev)
        self.label_page = QtWidgets.QLabel(left)
        self.label_page.setObjectName("label_page")
        self.label_page.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        row_nav.addWidget(self.label_page, 1)
        self.btn_next = QtWidgets.QPushButton(left)
        self.btn_next.setObjectName("btn_next")
        row_nav.addWidget(self.btn_next)
        self.btn_preview_bg = QtWidgets.QPushButton(left)
        self.btn_preview_bg.setObjectName("btn_preview_bg")
        row_nav.addWidget(self.btn_preview_bg)
        self.btn_select_region = QtWidgets.QPushButton(left)
        self.btn_select_region.setObjectName("btn_select_region")
        self.btn_select_region.setCheckable(True)
        row_nav.addWidget(self.btn_select_region)
        left_col.addLayout(row_nav)
        root.addWidget(left, 1)

        # ---- 右侧：参数面板（可滚动） ----
        scroll = QtWidgets.QScrollArea(central)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right = QtWidgets.QWidget(central)
        right.setFixedWidth(400)
        right_col = QtWidgets.QVBoxLayout(right)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(8)
        right_col.addWidget(scroll, 1)
        root.addWidget(right)
        panel = QtWidgets.QWidget(scroll)
        scroll.setWidget(panel)
        self.panel = panel  # 右栏滚动内容容器（便于定位控件与测试断言）
        v = QtWidgets.QVBoxLayout(panel)
        v.setContentsMargins(2, 2, 6, 2)
        v.setSpacing(8)

        # ---- 右栏分组：按使用阶段分 6 组折叠（对齐 Rust 0.5.0 右栏重排） ----
        # 折叠状态读自 QSettings（键 panel/collapse，JSON，true=折叠），首次按默认策略；
        # ①②③ 折叠时只隐藏内容、不销毁控件，保住编辑器焦点/选区与列表悬浮态。
        collapse_state = load_panel_collapse_state()
        self.sections: dict[str, CollapsibleSection] = {}

        def add_section(key: str, title: str, default_collapsed: bool) -> CollapsibleSection:
            """按固定顺序创建折叠组，并把折叠态变化写回 QSettings。"""
            section = CollapsibleSection(
                title,
                panel,
                collapsed=collapse_state.get(key, default_collapsed),
                key=key,
            )
            section.set_collapse_callback(self._persist_collapse_state)
            v.addWidget(section)
            self.sections[key] = section
            return section

        # ① 文本内容（默认展开）：对齐/缩进工具行 + 选区角色标记条 + 段落状态 + 编辑器
        body_text = add_section("text", "文本内容", False).content_layout

        # 排版工具按钮（「导入 docx」已移入 ④ 导入素材，统一导入入口）
        row_tools = QtWidgets.QHBoxLayout()
        self.btn_align_left = QtWidgets.QPushButton(panel)
        self.btn_align_left.setObjectName("btn_align_left")
        self.btn_center = QtWidgets.QPushButton(panel)
        self.btn_center.setObjectName("btn_center")
        self.btn_align_right = QtWidgets.QPushButton(panel)
        self.btn_align_right.setObjectName("btn_align_right")
        self.btn_indent = QtWidgets.QPushButton(panel)
        self.btn_indent.setObjectName("btn_indent")
        row_tools.addWidget(self.btn_align_left)
        row_tools.addWidget(self.btn_center)
        row_tools.addWidget(self.btn_align_right)
        row_tools.addWidget(self.btn_indent)
        row_tools.addStretch(1)
        body_text.addLayout(row_tools)

        # 选区角色标记条：仅当编辑器存在非空选区时显示（selectionChanged 驱动，
        # 见 main_window._update_mark_buttons）；无选区整条隐藏，避免无效点击。
        self.widget_marks = QtWidgets.QWidget(panel)
        self.widget_marks.setObjectName("widget_marks")
        row_marks = QtWidgets.QHBoxLayout(self.widget_marks)
        row_marks.setContentsMargins(0, 0, 0, 0)
        row_marks.setSpacing(6)
        self.btn_mark_print = QtWidgets.QPushButton(self.widget_marks)
        self.btn_mark_print.setObjectName("btn_mark_print")
        self.btn_mark_role1 = QtWidgets.QPushButton(self.widget_marks)
        self.btn_mark_role1.setObjectName("btn_mark_role1")
        self.btn_mark_role2 = QtWidgets.QPushButton(self.widget_marks)
        self.btn_mark_role2.setObjectName("btn_mark_role2")
        self.btn_mark_clear = QtWidgets.QPushButton(self.widget_marks)
        self.btn_mark_clear.setObjectName("btn_mark_clear")
        row_marks.addWidget(self.btn_mark_print)
        row_marks.addWidget(self.btn_mark_role1)
        row_marks.addWidget(self.btn_mark_role2)
        row_marks.addWidget(self.btn_mark_clear)
        row_marks.addStretch(1)
        body_text.addWidget(self.widget_marks)
        self.widget_marks.setVisible(False)

        # 段落状态提示行（段数 / 字数 / 选区字数，由 main_window 实时刷新）
        self.label_text = QtWidgets.QLabel(panel)
        self.label_text.setObjectName("label_text")
        self.label_text.setWordWrap(True)
        self.label_text.setProperty("hint", True)
        body_text.addWidget(self.label_text)

        self.textEdit = QtWidgets.QTextEdit(panel)
        self.textEdit.setObjectName("textEdit")
        # 文本输入区适当加大，便于一次录入大量文字
        self.textEdit.setMinimumHeight(120)
        self.textEdit.setMaximumHeight(200)
        body_text.addWidget(self.textEdit)

        # ② 文字区域（N）：区域非空时展开（首次无区域则折叠，生成首个区域后自动展开，
        # 见 main_window._refresh_region_list）；group_regions 整体搬入，避免双标题
        body_regions = add_section("regions", "文字区域", True).content_layout

        # 框选文字区域（实验特性：手写 / 打印混排）
        self.group_regions = QtWidgets.QGroupBox(panel)
        self.group_regions.setObjectName("group_regions")
        gr = QtWidgets.QVBoxLayout(self.group_regions)
        self.label_regions_hint = QtWidgets.QLabel(self.group_regions)
        self.label_regions_hint.setWordWrap(True)
        self.label_regions_hint.setProperty("hint", True)
        gr.addWidget(self.label_regions_hint)
        self.region_list = QtWidgets.QListWidget(self.group_regions)
        self.region_list.setObjectName("region_list")
        self.region_list.setMinimumHeight(64)
        self.region_list.setMaximumHeight(120)
        gr.addWidget(self.region_list)
        row_region_btns = QtWidgets.QHBoxLayout()
        self.btn_region_delete = QtWidgets.QPushButton(self.group_regions)
        self.btn_region_delete.setObjectName("btn_region_delete")
        row_region_btns.addWidget(self.btn_region_delete)
        self.btn_region_clear = QtWidgets.QPushButton(self.group_regions)
        self.btn_region_clear.setObjectName("btn_region_clear")
        row_region_btns.addWidget(self.btn_region_clear)
        row_region_btns.addStretch(1)
        gr.addLayout(row_region_btns)
        body_regions.addWidget(self.group_regions)

        # ③ 笔迹角色（N，默认折叠）：group_roles 整体搬入
        body_roles = add_section("roles", "笔迹角色", True).content_layout

        # 笔迹角色管理（多角色手写槽位，动态高亮映射）
        self.group_roles = QtWidgets.QGroupBox(panel)
        self.group_roles.setObjectName("group_roles")
        gro = QtWidgets.QVBoxLayout(self.group_roles)
        self.label_roles_hint = QtWidgets.QLabel(self.group_roles)
        self.label_roles_hint.setWordWrap(True)
        self.label_roles_hint.setProperty("hint", True)
        gro.addWidget(self.label_roles_hint)
        self.role_list = QtWidgets.QListWidget(self.group_roles)
        self.role_list.setObjectName("role_list")
        self.role_list.setMinimumHeight(72)
        self.role_list.setMaximumHeight(130)
        gro.addWidget(self.role_list)
        row_role_btns = QtWidgets.QHBoxLayout()
        self.btn_role_add = QtWidgets.QPushButton(self.group_roles)
        self.btn_role_add.setObjectName("btn_role_add")
        row_role_btns.addWidget(self.btn_role_add)
        self.btn_role_edit = QtWidgets.QPushButton(self.group_roles)
        self.btn_role_edit.setObjectName("btn_role_edit")
        row_role_btns.addWidget(self.btn_role_edit)
        self.btn_role_del = QtWidgets.QPushButton(self.group_roles)
        self.btn_role_del.setObjectName("btn_role_del")
        row_role_btns.addWidget(self.btn_role_del)
        self.btn_role_manage = QtWidgets.QPushButton(self.group_roles)
        self.btn_role_manage.setObjectName("btn_role_manage")
        row_role_btns.addWidget(self.btn_role_manage)
        row_role_btns.addStretch(1)
        gro.addLayout(row_role_btns)
        body_roles.addWidget(self.group_roles)

        # ④ 导入素材（默认展开）：四个「导入文件」入口统一收拢，各配一句说明
        body_import = add_section("import", "导入素材", False).content_layout

        # (1) 待处理文本：Word 正文文本导入（原在 ① 对齐按钮行，属性名保持不变）
        self.btn_import_docx = QtWidgets.QPushButton(panel)
        self.btn_import_docx.setObjectName("btn_import_docx")
        body_import.addWidget(self.btn_import_docx)
        body_import.addWidget(
            _hint_label(panel, "导入为待处理文本，保留文档中的高亮 / 角色标记")
        )

        # (2) 背景 / 底图（图片、多页图片、PDF·Word 文档、内置素材、空白纸张统一入口）
        #     (3) 字体：标签 + 路径框 + 选择按钮 + 一句说明
        grid_file = QtWidgets.QGridLayout()
        grid_file.setColumnStretch(1, 1)
        grid_file.setHorizontalSpacing(6)
        grid_file.setVerticalSpacing(4)
        # 背景 / 底图：一个按钮打开「背景与底图」二级窗口，按文件类型自动分流
        self.label_bg = QtWidgets.QLabel(panel)
        self.label_bg.setObjectName("label_bg")
        grid_file.addWidget(self.label_bg, 0, 0)
        self.lineEdit_2 = QtWidgets.QLineEdit(panel)
        self.lineEdit_2.setObjectName("lineEdit_2")
        self.lineEdit_2.setPlaceholderText("点右侧按钮选择背景，或粘贴图片路径")
        grid_file.addWidget(self.lineEdit_2, 0, 1)
        self.pushButton_2 = QtWidgets.QPushButton(panel)
        self.pushButton_2.setObjectName("pushButton_2")
        grid_file.addWidget(self.pushButton_2, 0, 2)
        grid_file.addWidget(
            _hint_label(panel, "图片 / 多页图片 / PDF·Word 文档 / 内置素材 / 空白纸张"),
            1, 1, 1, 2,
        )
        # 当前背景摘要（只读）：文件名 · 尺寸 / 页数，由主窗口维护
        self.lineEdit_14 = QtWidgets.QLineEdit(panel)
        self.lineEdit_14.setObjectName("lineEdit_14")
        self.lineEdit_14.setReadOnly(True)
        self.lineEdit_14.setPlaceholderText("当前背景：未选择")
        grid_file.addWidget(self.lineEdit_14, 2, 1, 1, 2)
        # 字体
        self.label_font = QtWidgets.QLabel(panel)
        grid_file.addWidget(self.label_font, 3, 0)
        self.lineEdit = QtWidgets.QLineEdit(panel)
        self.lineEdit.setObjectName("lineEdit")
        grid_file.addWidget(self.lineEdit, 3, 1)
        self.pushButton = QtWidgets.QPushButton(panel)
        self.pushButton.setObjectName("pushButton")
        grid_file.addWidget(self.pushButton, 3, 2)
        grid_file.addWidget(
            _hint_label(panel, "手写字体文件（.ttf/.ttc/.otf），留空则使用系统字体"),
            4, 1, 1, 2,
        )
        body_import.addLayout(grid_file)

        # ⑤ 笔迹仿真与版式（默认折叠）：文字颜色 + 排版参数 + 笔画扰动 + 写错字 + 边距
        body_sim = add_section("sim", "笔迹仿真与版式", True).content_layout

        # 文字颜色（#RRGGBB 十六进制）
        row_color = QtWidgets.QHBoxLayout()
        self.label_color = QtWidgets.QLabel(panel)
        row_color.addWidget(self.label_color)
        self.lineEdit_10 = QtWidgets.QLineEdit(panel)
        self.lineEdit_10.setObjectName("lineEdit_10")
        self.lineEdit_10.setMaximumWidth(96)
        self.lineEdit_10.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        row_color.addWidget(self.lineEdit_10)
        row_color.addStretch(1)
        body_sim.addLayout(row_color)

        # 排版参数（行定义见 params.LAYOUT_ROWS：值 + 扰动 σ 成对）
        self.group_layout = build_layout_group(self, panel)
        body_sim.addWidget(self.group_layout)

        # 笔画扰动（行定义见 params.PERTURB_ROWS）
        self.group_perturb = build_perturb_group(self, panel)
        body_sim.addWidget(self.group_perturb)

        # 写错字：错字率（0~30%）+ 重写方式 + 涂改方式
        self.group_miswrite = QtWidgets.QGroupBox(panel)
        gmw = QtWidgets.QGridLayout(self.group_miswrite)
        gmw.setSpacing(6)
        self.label_miswrite_rate = QtWidgets.QLabel(self.group_miswrite)
        gmw.addWidget(self.label_miswrite_rate, 0, 0)
        self.miswrite_rate_slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal, self.group_miswrite)
        self.miswrite_rate_slider.setObjectName("miswrite_rate_slider")
        self.miswrite_rate_slider.setRange(0, 300)  # 0~30%，步进 0.1%
        self.miswrite_rate_slider.setValue(0)
        gmw.addWidget(self.miswrite_rate_slider, 0, 1)
        self.label_miswrite_rate_value = QtWidgets.QLabel(self.group_miswrite)
        self.label_miswrite_rate_value.setObjectName("label_miswrite_rate_value")
        self.label_miswrite_rate_value.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.label_miswrite_rate_value.setMinimumWidth(40)
        gmw.addWidget(self.label_miswrite_rate_value, 0, 2)
        self.label_miswrite_mode = QtWidgets.QLabel(self.group_miswrite)
        gmw.addWidget(self.label_miswrite_mode, 1, 0)
        self.miswrite_mode_combo = QtWidgets.QComboBox(self.group_miswrite)
        self.miswrite_mode_combo.setObjectName("miswrite_mode_combo")
        gmw.addWidget(self.miswrite_mode_combo, 1, 1, 1, 2)
        self.label_miswrite_style = QtWidgets.QLabel(self.group_miswrite)
        gmw.addWidget(self.label_miswrite_style, 2, 0)
        self.miswrite_style_combo = QtWidgets.QComboBox(self.group_miswrite)
        self.miswrite_style_combo.setObjectName("miswrite_style_combo")
        gmw.addWidget(self.miswrite_style_combo, 2, 1, 1, 2)
        gmw.setColumnStretch(1, 1)
        body_sim.addWidget(self.group_miswrite)

        # 边距：位置式布局——上/下/左/右输入框环绕中心“边距”，位置即含义
        self.group_margin = QtWidgets.QGroupBox(panel)
        gm = QtWidgets.QGridLayout(self.group_margin)
        gm.setSpacing(6)
        self.lineEdit_3 = QtWidgets.QLineEdit(self.group_margin)  # 上
        self.lineEdit_3.setObjectName("lineEdit_3")
        self.lineEdit_3.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lineEdit_4 = QtWidgets.QLineEdit(self.group_margin)  # 下
        self.lineEdit_4.setObjectName("lineEdit_4")
        self.lineEdit_4.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lineEdit_5 = QtWidgets.QLineEdit(self.group_margin)  # 左
        self.lineEdit_5.setObjectName("lineEdit_5")
        self.lineEdit_5.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lineEdit_6 = QtWidgets.QLineEdit(self.group_margin)  # 右
        self.lineEdit_6.setObjectName("lineEdit_6")
        self.lineEdit_6.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.label_margin_center = QtWidgets.QLabel(self.group_margin)
        self.label_margin_center.setObjectName("label_margin_center")
        self.label_margin_center.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        # 用动态属性交给 QSS（原先内联 #4ca6a6 会压过主题，深色下也不跟随）
        self.label_margin_center.setProperty("accent", True)
        gm.addWidget(self.lineEdit_3, 0, 1)
        gm.addWidget(self.lineEdit_5, 1, 0)
        gm.addWidget(self.label_margin_center, 1, 1)
        gm.addWidget(self.lineEdit_6, 1, 2)
        gm.addWidget(self.lineEdit_4, 2, 1)
        gm.setColumnStretch(0, 1)
        gm.setColumnStretch(2, 1)
        # 边界提示（仅预览）：开关 + 提示颜色 #RRGGBB
        row_bounds = QtWidgets.QHBoxLayout()
        self.checkBox_bounds = QtWidgets.QCheckBox(self.group_margin)
        self.checkBox_bounds.setObjectName("checkBox_bounds")
        self.checkBox_bounds.setChecked(False)
        row_bounds.addWidget(self.checkBox_bounds)
        self.lineEdit_13 = QtWidgets.QLineEdit(self.group_margin)
        self.lineEdit_13.setObjectName("lineEdit_13")
        self.lineEdit_13.setMaximumWidth(96)
        self.lineEdit_13.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        row_bounds.addWidget(self.lineEdit_13)
        row_bounds.addStretch(1)
        gm.addLayout(row_bounds, 3, 0, 1, 3)
        body_sim.addWidget(self.group_margin)

        # 预设：下拉框快捷切换（预设文件夹内）+ 载入/保存按钮（任意位置）
        # ⑥ 预设（默认折叠）：放在 ⑤ 之后，保持「先内容、后导入、再参数、末预设」的使用顺序
        body_preset = add_section("preset", "预设", True).content_layout
        row_preset = QtWidgets.QHBoxLayout()
        self.label_preset = QtWidgets.QLabel(panel)
        row_preset.addWidget(self.label_preset)
        self.combo_preset = NoWheelComboBox(panel)
        self.combo_preset.setObjectName("combo_preset")
        self.combo_preset.setMinimumWidth(90)
        row_preset.addWidget(self.combo_preset, 1)
        self.pushButton_6 = QtWidgets.QPushButton(panel)
        self.pushButton_6.setObjectName("pushButton_6")
        row_preset.addWidget(self.pushButton_6)
        self.pushButton_4 = QtWidgets.QPushButton(panel)
        self.pushButton_4.setObjectName("pushButton_4")
        row_preset.addWidget(self.pushButton_4)
        body_preset.addLayout(row_preset)

        # 面板底部留伸缩空间：全部折叠时组头紧凑排列，不被均分拉高
        v.addStretch(1)

        # 预览 / 导出
        row_btn = QtWidgets.QHBoxLayout()
        self.pushButton_3 = QtWidgets.QPushButton(panel)
        self.pushButton_3.setObjectName("pushButton_3")
        self.pushButton_3.setProperty("primary", True)
        self.pushButton_3.setMinimumHeight(34)
        row_btn.addWidget(self.pushButton_3, 1)
        self.pushButton_5 = QtWidgets.QPushButton(panel)
        self.pushButton_5.setObjectName("pushButton_5")
        self.pushButton_5.setProperty("primary", True)
        self.pushButton_5.setMinimumHeight(34)
        row_btn.addWidget(self.pushButton_5, 1)
        self.pushButton_7 = QtWidgets.QPushButton(panel)
        self.pushButton_7.setObjectName("pushButton_7")
        self.pushButton_7.setProperty("primary", True)
        self.pushButton_7.setMinimumHeight(34)
        row_btn.addWidget(self.pushButton_7, 1)
        right_col.addLayout(row_btn)

        # ---- 底部状态栏按钮（由主窗口挂到 QMainWindow.statusBar()） ----
        # 标题行的「ℹ️ 关于」已移除：版本 + 关于与更新收进状态栏左侧，
        # 主题切换（跟随系统 / 浅色 / 深色）放在状态栏右侧；属性名 btn_about 保留。
        self.btn_about = QtWidgets.QPushButton("关于与更新", Form)
        self.btn_about.setObjectName("btn_about")
        self.btn_about.setProperty("link", True)
        self.btn_about.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_about.setToolTip("查看软件版本、开源仓库及更新")

        self.btn_theme = QtWidgets.QPushButton("跟随系统", Form)
        self.btn_theme.setObjectName("btn_theme")
        self.btn_theme.setProperty("link", True)
        self.btn_theme.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_theme.setToolTip("切换界面主题：跟随系统 → 浅色 → 深色")


        if not Form.styleSheet() and (QtWidgets.QApplication.instance() is None or not QtWidgets.QApplication.instance().styleSheet()):
            apply_theme(Form)
        self.retranslateUi(Form)
        QtCore.QMetaObject.connectSlotsByName(Form)

    # ------------------------------------------------------------------
    # 右栏折叠状态持久化
    # ------------------------------------------------------------------
    def _persist_collapse_state(self, _collapsed: bool | None = None) -> None:
        """把六组折叠状态写回 QSettings（键 panel/collapse，JSON，true=折叠）。"""
        save_panel_collapse_state(
            {key: section.is_collapsed() for key, section in self.sections.items()}
        )

    def retranslateUi(self, Form):
        _translate = QtCore.QCoreApplication.translate
        Form.setWindowTitle(_translate("Form", "手写模拟"))
        self.btn_prev.setText("◀ 上一页")
        self.btn_next.setText("下一页 ▶")
        self.btn_preview_bg.setText("预览底色")
        self.btn_select_region.setText("框选文字")
        self.btn_select_region.setToolTip(
            "勾选后在预览图上按住鼠标拖出矩形，松开后输入该区域的文字\n"
            "（可独立选择手写体 / 打印体，实现混排）"
        )
        self.group_regions.setTitle("手写 / 打印混排")
        self.label_regions_hint.setText(
            "「框选文字」后在预览图拖出矩形生成区域；单击列表项可调整边框，双击可编辑文字。"
        )
        self.btn_region_delete.setText("删除选中")
        self.btn_region_clear.setText("清空")
        self.label_page.setText("第 1 / 1 页")
        self.label_text.setText(_translate("Form", "待处理文本"))
        self.btn_align_left.setText("左对齐")
        self.btn_center.setText("居中")
        self.btn_align_right.setText("右对齐")
        self.btn_indent.setText("首行缩进")
        self.btn_import_docx.setText(_translate("Form", "导入 Word 正文文本 (.docx)"))
        self.textEdit.setPlaceholderText(_translate(
            "Form",
            "请输入文本内容，支持多行。\n",
        ))
        self.label_font.setText(_translate("Form", "字体"))
        self.pushButton.setText(_translate("Form", "选择"))
        self.label_bg.setText(_translate("Form", "背景 / 底图"))
        self.pushButton_2.setText(_translate("Form", "选择背景…"))
        self.pushButton_2.setToolTip(
            "打开「背景与底图」窗口：可以选图片、多页图片、PDF / Word 文档底图、\n"
            "内置素材，或自定义空白纸张（尺寸 / 底色 / 横线方格纹路）"
        )
        self.label_color.setText(_translate("Form", "文字颜色"))
        self.lineEdit_10.setText("#000000")
        self.lineEdit_10.setPlaceholderText("#000000")
        self.label_preset.setText(_translate("Form", "预设"))
        self.pushButton_6.setText(_translate("Form", "载入预设"))
        self.pushButton_4.setText(_translate("Form", "保存预设"))
        self.group_layout.setTitle(_translate("Form", "排版参数"))
        self.label_head_val.setText(_translate("Form", "数值"))
        self.label_head_sigma.setText(_translate("Form", "扰动 σ"))
        self.label_word_spacing.setText(_translate("Form", "字水平间距"))
        self.lineEdit_7.setPlaceholderText("5")
        self.label_sigma_1.setText("σ")
        self.label_line_spacing.setText(_translate("Form", "字竖直间距"))
        self.lineEdit_8.setPlaceholderText("48")
        self.label_sigma_2.setText("σ")
        self.label_font_size.setText(_translate("Form", "字体大小"))
        self.checkBox_fixed_advance.setText(_translate("Form", "等距落格"))
        self.label_fixed_advance.setText(_translate("Form", "步进"))
        self.lineEdit_9.setPlaceholderText("36")
        self.label_sigma_3.setText("σ")
        self.group_perturb.setTitle(_translate("Form", "笔画扰动"))
        self.label_perturb_x.setText(_translate("Form", "水平笔画位移"))
        self.label_perturb_y.setText(_translate("Form", "竖直笔画位移"))
        self.label_perturb_theta.setText(_translate("Form", "笔画旋转"))
        self.group_margin.setTitle(_translate("Form", "边距"))
        self.label_margin_center.setText(_translate("Form", "边距"))
        self.checkBox_bounds.setText(_translate("Form", "边界提示(仅预览)"))
        self.lineEdit_13.setText("#4ca6a6")
        self.lineEdit_13.setPlaceholderText("#4ca6a6")
        self.lineEdit_3.setPlaceholderText("30")
        self.lineEdit_4.setPlaceholderText("30")
        self.lineEdit_5.setPlaceholderText("30")
        self.lineEdit_6.setPlaceholderText("30")
        self.pushButton_3.setText(_translate("Form", "预览"))
        self.pushButton_5.setText(_translate("Form", "导出"))
        self.pushButton_7.setText(_translate("Form", "导出 PDF"))
        self.group_miswrite.setTitle(_translate("Form", "写错字"))
        self.label_miswrite_rate.setText(_translate("Form", "错字率"))
        self.miswrite_rate_slider.setToolTip(_translate("Form", "0~30%"))
        self.label_miswrite_mode.setText(_translate("Form", "重写方式"))
        self.miswrite_mode_combo.addItems(["右上方重写", "后文重写"])
        self.label_miswrite_style.setText(_translate("Form", "涂改方式"))
        self.miswrite_style_combo.addItems(["单横线", "双横线", "斜线", "叉号"])
        self.group_roles.setTitle(_translate("Form", "字体 / 颜色 / 扰动"))
        self.label_roles_hint.setText(_translate("Form", "动态映射：Word 中首次出现的背景色→手写角色1，次出现→手写角色2… 在此调整各角色字体/颜色/扰动。"))
        self.btn_role_add.setText(_translate("Form", "新增"))
        self.btn_role_edit.setText(_translate("Form", "编辑"))
        self.btn_role_del.setText(_translate("Form", "删除"))
        self.btn_role_manage.setText(_translate("Form", "管理…"))
        self.btn_mark_print.setText(_translate("Form", "设为打印"))
        self.btn_mark_print.setToolTip(_translate("Form", "将选中文字设为打印体（灰底）"))
        self.btn_mark_role1.setText(_translate("Form", "角色1 黄"))
        self.btn_mark_role1.setToolTip(_translate("Form", "设为手写角色1（黄底）"))
        self.btn_mark_role2.setText(_translate("Form", "角色2 绿"))
        self.btn_mark_role2.setToolTip(_translate("Form", "设为手写角色2（绿底）"))
        self.btn_mark_clear.setText(_translate("Form", "清除标记"))
        self.btn_mark_clear.setToolTip(_translate("Form", "清除选中文字的角色标记，回到默认手写"))
