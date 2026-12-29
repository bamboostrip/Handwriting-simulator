"""空白纸张编辑器与对话框。

``PaperEditor`` 是可复用的表单控件：既嵌在「背景与底图」窗口的「空白纸张」
来源页里，也被独立的 ``BlankPaperDialog`` 包裹（保留给旧调用与测试直接使用）。
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from ..core.paper import (
    MAX_DPI,
    MIN_DPI,
    PAPER_COLORS,
    PAPER_SIZES,
    RULE_COLORS,
    RULE_STYLES,
    PaperStyle,
    _normalize_color,
)

# 常见组合一键套用：名称 → (纹路, 线距, 页边距)
PAPER_TEMPLATES: tuple[tuple[str, str, int, int], ...] = (
    ("信纸横线", "line", 120, 120),
    ("作文方格", "grid", 150, 120),
    ("竖排信笺", "vertical", 120, 120),
    ("素纸", "none", 120, 120),
)


def _combo_color(combo: QtWidgets.QComboBox, fallback: str) -> str:
    """读取颜色下拉：手输 / 取色得到的 ``#RRGGBB`` 优先，否则取预设数据。"""
    typed = _normalize_color(combo.currentText(), "")
    if typed:
        return typed
    return _normalize_color(combo.currentData(), fallback)


class PaperEditor(QtWidgets.QWidget):
    """按尺寸、DPI、底色与纹路生成一张空白纸张底图。"""

    # 任一参数变化时发出（供宿主对话框刷新摘要与「应用」按钮状态）
    changed = QtCore.Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        form = QtWidgets.QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)

        self.combo_size = QtWidgets.QComboBox(self)
        for label, _w, _h, _dpi in PAPER_SIZES:
            self.combo_size.addItem(label)
        self.combo_size.addItem("自定义")
        form.addRow("尺寸预设", self.combo_size)

        size_row = QtWidgets.QHBoxLayout()
        self.spin_width = QtWidgets.QSpinBox(self)
        self.spin_width.setRange(200, 20000)
        self.spin_width.setValue(2480)
        self.spin_width.setSuffix(" px")
        self.spin_height = QtWidgets.QSpinBox(self)
        self.spin_height.setRange(200, 20000)
        self.spin_height.setValue(3508)
        self.spin_height.setSuffix(" px")
        size_row.addWidget(QtWidgets.QLabel("宽", self))
        size_row.addWidget(self.spin_width)
        size_row.addWidget(QtWidgets.QLabel("高", self))
        size_row.addWidget(self.spin_height)
        form.addRow("自定义尺寸", size_row)

        self.spin_dpi = QtWidgets.QDoubleSpinBox(self)
        self.spin_dpi.setRange(MIN_DPI, MAX_DPI)
        self.spin_dpi.setDecimals(1)
        self.spin_dpi.setValue(300.0)
        self.spin_dpi.setSuffix(" DPI")
        form.addRow("导出 DPI", self.spin_dpi)

        color_row = QtWidgets.QHBoxLayout()
        self.combo_color = QtWidgets.QComboBox(self)
        self.combo_color.setEditable(True)
        for label, value in PAPER_COLORS:
            self.combo_color.addItem(label, value)
        self.btn_color = QtWidgets.QPushButton("取色…", self)
        self.btn_color.clicked.connect(self._pick_color)
        color_row.addWidget(self.combo_color, 1)
        color_row.addWidget(self.btn_color)
        form.addRow("底纸颜色", color_row)

        self.combo_rule = QtWidgets.QComboBox(self)
        for label, value in RULE_STYLES:
            self.combo_rule.addItem(label, value)
        form.addRow("纹路", self.combo_rule)

        rule_color_row = QtWidgets.QHBoxLayout()
        self.combo_rule_color = QtWidgets.QComboBox(self)
        self.combo_rule_color.setEditable(True)
        for label, value in RULE_COLORS:
            self.combo_rule_color.addItem(label, value)
        self.btn_rule_color = QtWidgets.QPushButton("取色…", self)
        self.btn_rule_color.clicked.connect(self._pick_rule_color)
        rule_color_row.addWidget(self.combo_rule_color, 1)
        rule_color_row.addWidget(self.btn_rule_color)
        form.addRow("线条颜色", rule_color_row)

        self.spin_gap = QtWidgets.QSpinBox(self)
        self.spin_gap.setRange(20, 2000)
        self.spin_gap.setValue(120)
        self.spin_gap.setSuffix(" px")
        form.addRow("线距", self.spin_gap)

        self.spin_line_width = QtWidgets.QSpinBox(self)
        self.spin_line_width.setRange(0, 20)
        self.spin_line_width.setValue(2)
        self.spin_line_width.setSuffix(" px")
        form.addRow("线宽", self.spin_line_width)

        self.spin_margin = QtWidgets.QSpinBox(self)
        self.spin_margin.setRange(0, 1000)
        self.spin_margin.setValue(120)
        self.spin_margin.setSuffix(" px")
        form.addRow("页边距", self.spin_margin)

        self.label_summary = QtWidgets.QLabel(self)
        self.label_summary.setWordWrap(True)
        form.addRow("说明", self.label_summary)

        quick = QtWidgets.QHBoxLayout()
        quick.addWidget(QtWidgets.QLabel("快捷模板", self))
        for name, rule, gap, margin in PAPER_TEMPLATES:
            btn = QtWidgets.QPushButton(name, self)
            btn.clicked.connect(
                lambda _checked=False, r=rule, g=gap, m=margin: self._apply_template(r, g, m)
            )
            quick.addWidget(btn)
        quick.addStretch(1)
        form.addRow(quick)

        self.combo_size.currentIndexChanged.connect(self._on_preset_changed)
        for widget in (
            self.spin_width, self.spin_height, self.spin_dpi, self.combo_color,
            self.combo_rule, self.combo_rule_color, self.spin_gap,
            self.spin_line_width, self.spin_margin,
        ):
            if isinstance(widget, QtWidgets.QComboBox):
                widget.currentIndexChanged.connect(self._refresh_summary)
                if widget.isEditable():
                    widget.editTextChanged.connect(self._refresh_summary)
            else:
                widget.valueChanged.connect(self._refresh_summary)

        self._on_preset_changed(0)

    def _apply_template(self, rule: str, gap: int, margin: int) -> None:
        """快捷模板：套用纹路 / 线距 / 页边距。"""
        index = self.combo_rule.findData(rule)
        if index >= 0:
            self.combo_rule.setCurrentIndex(index)
        self.spin_gap.setValue(gap)
        self.spin_margin.setValue(margin)
        self._refresh_summary()

    def _pick_color(self) -> None:
        """为底纸颜色打开取色器。"""
        self._pick_color_into(self.combo_color, _combo_color(self.combo_color, "#ffffff"))

    def _pick_rule_color(self) -> None:
        """为线条颜色打开取色器。"""
        self._pick_color_into(
            self.combo_rule_color, _combo_color(self.combo_rule_color, "#a8c6e0")
        )

    def _pick_color_into(self, combo: QtWidgets.QComboBox, initial: str) -> None:
        color = QtWidgets.QColorDialog.getColor(
            QtGui.QColor(initial), self, "选择颜色"
        )
        if color.isValid():
            combo.setCurrentText(color.name())

    def _on_preset_changed(self, index: int) -> None:
        if 0 <= index < len(PAPER_SIZES):
            _label, width, height, dpi = PAPER_SIZES[index]
            self.spin_width.setValue(width)
            self.spin_height.setValue(height)
            self.spin_dpi.setValue(dpi)
        self._refresh_summary()

    def _refresh_summary(self, *_args) -> None:
        style = self.get_style()
        self.label_summary.setText(
            f"{style.describe()}；导出 PDF 将按该 DPI 保持真实纸张尺寸。"
        )
        has_rule = style.rule != "none"
        for widget in (
            self.combo_rule_color, self.spin_gap, self.spin_line_width, self.spin_margin
        ):
            widget.setEnabled(has_rule)
        self.changed.emit()

    def get_style(self) -> PaperStyle:
        """读取当前表单参数为 PaperStyle。"""
        return PaperStyle(
            width=self.spin_width.value(),
            height=self.spin_height.value(),
            dpi=self.spin_dpi.value(),
            color=_combo_color(self.combo_color, "#ffffff"),
            rule=self.combo_rule.currentData() or "none",
            rule_color=_combo_color(self.combo_rule_color, "#a8c6e0"),
            rule_gap=self.spin_gap.value(),
            rule_width=self.spin_line_width.value(),
            margin=self.spin_margin.value(),
        ).normalized()

    def set_style(self, style: PaperStyle) -> None:
        """回填一组纸张参数（重开「背景与底图」窗口时恢复上次空白纸张）。

        中途不逐个触发摘要，全部写完后再统一刷新一次 disabled 状态与说明。
        """
        s = style.normalized()
        widgets = (
            self.combo_size, self.spin_width, self.spin_height, self.spin_dpi,
            self.combo_color, self.combo_rule, self.combo_rule_color,
            self.spin_gap, self.spin_line_width, self.spin_margin,
        )
        for widget in widgets:
            widget.blockSignals(True)
        try:
            size_index = next(
                (
                    i
                    for i, (_label, width, height, dpi) in enumerate(PAPER_SIZES)
                    if (width, height) == (s.width, s.height)
                    and abs(float(dpi) - float(s.dpi)) < 1e-6
                ),
                len(PAPER_SIZES),  # 自定义
            )
            self.combo_size.setCurrentIndex(size_index)
            self.spin_width.setValue(int(s.width))
            self.spin_height.setValue(int(s.height))
            self.spin_dpi.setValue(float(s.dpi))
            for combo, value in (
                (self.combo_color, s.color),
                (self.combo_rule, s.rule),
                (self.combo_rule_color, s.rule_color),
            ):
                index = combo.findData(value)
                if index >= 0:
                    combo.setCurrentIndex(index)
                elif combo.isEditable():
                    combo.setCurrentText(value)
            self.spin_gap.setValue(int(s.rule_gap))
            self.spin_line_width.setValue(int(s.rule_width))
            self.spin_margin.setValue(int(s.margin))
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self._refresh_summary()


class BlankPaperDialog(QtWidgets.QDialog):
    """独立空白纸张对话框（薄包装，保留原有属性与 get_style API）。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("生成空白纸张")
        self.setMinimumWidth(420)
        layout = QtWidgets.QVBoxLayout(self)
        self.editor = PaperEditor(self)
        layout.addWidget(self.editor)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel,
            QtCore.Qt.Orientation.Horizontal,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        # 兼容旧访问方式：dlg.combo_size / dlg.spin_width / dlg.label_summary …
        for name in (
            "combo_size", "spin_width", "spin_height", "spin_dpi",
            "combo_color", "btn_color", "combo_rule", "combo_rule_color",
            "btn_rule_color", "spin_gap", "spin_line_width", "spin_margin",
            "label_summary",
        ):
            setattr(self, name, getattr(self.editor, name))

    def get_style(self) -> PaperStyle:
        """读取当前对话框参数为 PaperStyle。"""
        return self.editor.get_style()
