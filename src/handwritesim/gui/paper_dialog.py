"""空白纸张生成对话框（轻量，独立于背景与底图二级窗口）。"""

from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from ..core.paper import (
    MAX_DPI,
    MIN_DPI,
    PAPER_COLORS,
    PAPER_SIZES,
    RULE_COLORS,
    RULE_STYLES,
    PaperStyle,
)


class BlankPaperDialog(QtWidgets.QDialog):
    """按尺寸、DPI、底色与纹路生成一张空白纸张底图。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("生成空白纸张")
        self.setMinimumWidth(420)
        form = QtWidgets.QFormLayout(self)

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

        self.combo_color = QtWidgets.QComboBox(self)
        for label, value in PAPER_COLORS:
            self.combo_color.addItem(label, value)
        form.addRow("底纸颜色", self.combo_color)

        self.combo_rule = QtWidgets.QComboBox(self)
        for label, value in RULE_STYLES:
            self.combo_rule.addItem(label, value)
        form.addRow("纹路", self.combo_rule)

        self.combo_rule_color = QtWidgets.QComboBox(self)
        for label, value in RULE_COLORS:
            self.combo_rule_color.addItem(label, value)
        form.addRow("线条颜色", self.combo_rule_color)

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

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel,
            QtCore.Qt.Orientation.Horizontal,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

        self.combo_size.currentIndexChanged.connect(self._on_preset_changed)
        for widget in (
            self.spin_width, self.spin_height, self.spin_dpi, self.combo_color,
            self.combo_rule, self.combo_rule_color, self.spin_gap,
            self.spin_line_width, self.spin_margin,
        ):
            if isinstance(widget, QtWidgets.QComboBox):
                widget.currentIndexChanged.connect(self._refresh_summary)
            else:
                widget.valueChanged.connect(self._refresh_summary)

        self._on_preset_changed(0)

    def _on_preset_changed(self, index: int) -> None:
        if 0 <= index < len(PAPER_SIZES):
            _label, width, height, dpi = PAPER_SIZES[index]
            self.spin_width.setValue(width)
            self.spin_height.setValue(height)
            self.spin_dpi.setValue(dpi)
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        style = self.get_style()
        self.label_summary.setText(
            f"{style.describe()}；导出 PDF 将按该 DPI 保持真实纸张尺寸。"
        )
        has_rule = style.rule != "none"
        for widget in (
            self.combo_rule_color, self.spin_gap, self.spin_line_width, self.spin_margin
        ):
            widget.setEnabled(has_rule)

    def get_style(self) -> PaperStyle:
        """读取当前对话框参数为 PaperStyle。"""
        return PaperStyle(
            width=self.spin_width.value(),
            height=self.spin_height.value(),
            dpi=self.spin_dpi.value(),
            color=self.combo_color.currentData() or "#ffffff",
            rule=self.combo_rule.currentData() or "none",
            rule_color=self.combo_rule_color.currentData() or "#a8c6e0",
            rule_gap=self.spin_gap.value(),
            rule_width=self.spin_line_width.value(),
            margin=self.spin_margin.value(),
        ).normalized()
