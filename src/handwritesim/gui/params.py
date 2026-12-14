"""按 ``param_spec`` 生成参数面板控件（唯一需要 Qt 的部分）。

字段、控件名与 CLI 参数的定义都在 :mod:`handwritesim.param_spec`，
本模块只负责把 spec 变成 QWidget，保证 CLI 不因导入 spec 而依赖 Qt。
"""

from __future__ import annotations

from PyQt6 import QtCore, QtWidgets

from ..param_spec import LAYOUT_ROWS, PERTURB_ROWS
from .widgets.inputs import NoWheelDoubleSpinBox, NoWheelSpinBox


# ----------------------------------------------------------------------
# 界面构建
# ----------------------------------------------------------------------
def build_layout_group(owner: object, parent: QtWidgets.QWidget) -> QtWidgets.QGroupBox:
    """按 ``LAYOUT_ROWS`` 生成「排版参数」分组（表头 + N 行数值/σ）。

    控件以原属性名挂到 ``owner``（Ui_Form 实例）上，``retranslateUi``
    与 ``main_window`` 仍按旧名字取用，行为不变。
    """
    box = QtWidgets.QGroupBox(parent)
    grid = QtWidgets.QGridLayout(box)

    head_val = QtWidgets.QLabel(box)
    head_val.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
    setattr(owner, "label_head_val", head_val)
    grid.addWidget(head_val, 0, 1)

    head_sigma = QtWidgets.QLabel(box)
    head_sigma.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
    setattr(owner, "label_head_sigma", head_sigma)
    grid.addWidget(head_sigma, 0, 3)

    for row_index, row in enumerate(LAYOUT_ROWS, start=1):
        label = QtWidgets.QLabel(box)
        setattr(owner, row.label_widget, label)
        grid.addWidget(label, row_index, 0)

        value = QtWidgets.QLineEdit(box)
        value.setObjectName(row.value_widget)
        value.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        setattr(owner, row.value_widget, value)
        grid.addWidget(value, row_index, 1)

        sigma_label = QtWidgets.QLabel(box)
        setattr(owner, row.sigma_label_widget, sigma_label)
        grid.addWidget(sigma_label, row_index, 2)

        sigma = NoWheelSpinBox(box)
        sigma.setObjectName(row.sigma_widget)
        setattr(owner, row.sigma_widget, sigma)
        grid.addWidget(sigma, row_index, 3)

    # 等距落格：方格纸「校准排版」写入格宽，保证每字正好占一格
    grid.setColumnStretch(1, 1)

    row_base = len(LAYOUT_ROWS) + 1
    check = QtWidgets.QCheckBox(box)
    check.setObjectName("checkBox_fixed_advance")
    check.setToolTip(
        "按固定步进推进每个字（= 格宽），标点与宽窄字都不会跑偏；"
        "由「方格识别 → 校准排版」自动勾选，也可手动调整"
    )
    setattr(owner, "checkBox_fixed_advance", check)
    grid.addWidget(check, row_base, 0, 1, 2)

    fixed_label = QtWidgets.QLabel(box)
    setattr(owner, "label_fixed_advance", fixed_label)
    grid.addWidget(fixed_label, row_base, 2)

    fixed_spin = NoWheelSpinBox(box)
    fixed_spin.setObjectName("spinBox_fixed_advance")
    fixed_spin.setRange(0, 3000)
    fixed_spin.setValue(0)
    fixed_spin.setSpecialValueText("关闭")
    fixed_spin.setEnabled(False)
    setattr(owner, "spinBox_fixed_advance", fixed_spin)
    grid.addWidget(fixed_spin, row_base, 3)
    return box


def build_perturb_group(owner: object, parent: QtWidgets.QWidget) -> QtWidgets.QGroupBox:
    """按 ``PERTURB_ROWS`` 生成「笔画扰动」分组。"""
    box = QtWidgets.QGroupBox(parent)
    grid = QtWidgets.QGridLayout(box)
    for row_index, row in enumerate(PERTURB_ROWS):
        label = QtWidgets.QLabel(box)
        setattr(owner, row.label_widget, label)
        grid.addWidget(label, row_index, 0)

        if row.is_float:
            spin: QtWidgets.QAbstractSpinBox = NoWheelDoubleSpinBox(box)
            spin.setSingleStep(row.step)
        else:
            spin = NoWheelSpinBox(box)
        spin.setObjectName(row.widget)
        spin.setValue(row.default)
        setattr(owner, row.widget, spin)
        grid.addWidget(spin, row_index, 1)
    grid.setColumnStretch(1, 1)
    return box


__all__ = ["build_layout_group", "build_perturb_group"]
