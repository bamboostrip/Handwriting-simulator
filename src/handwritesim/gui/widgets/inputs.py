"""禁用滚轮改值的输入控件。

参数面板放在 QScrollArea 里，滚动时鼠标停在数字框/下拉框上会被
Qt 默认的 wheelEvent 吃掉，导致滚动中断或误改数值，故统一禁用。
"""

from __future__ import annotations

from PyQt6 import QtWidgets


class NoWheelSpinBox(QtWidgets.QSpinBox):
    """禁用鼠标滚轮改值的整数输入框。"""

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.ignore()


class NoWheelDoubleSpinBox(QtWidgets.QDoubleSpinBox):
    """禁用鼠标滚轮改值的浮点输入框。"""

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()


class NoWheelComboBox(QtWidgets.QComboBox):
    """禁用鼠标滚轮切换的下拉框，并强制使用 QListView 弹窗。

    用 QListView 而非默认的 QTableView 弹出列表，QSS 中的
    ``QComboBox QAbstractItemView`` 才能整行规整渲染（否则末列留白）。
    """

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setView(QtWidgets.QListView(self))

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()


__all__ = ["NoWheelComboBox", "NoWheelDoubleSpinBox", "NoWheelSpinBox"]
