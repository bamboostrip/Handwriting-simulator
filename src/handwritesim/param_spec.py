"""参数 spec：字段 / 控件名 / CLI 参数的唯一来源（无 Qt 依赖）。

改之前，「排版参数 / 笔画扰动 / 边距」这 14 个字段在四处各写一遍：
``gui/params.py`` 按 spec 建控件、``main_window.collect_params`` 读、``apply_params`` 写、
``cli.py`` 注册命令行参数。加一个字段要改四个地方，漏一处就是静默失效。

现在 ``LAYOUT_ROWS`` / ``PERTURB_ROWS`` / ``MARGIN_ROWS`` 是唯一来源：

- ``build_layout_group`` / ``build_perturb_group`` 按 spec 生成控件
- ``read_into`` / ``write_into`` 按 spec 读写 ``HandwritingParams``
- ``add_cli_arguments`` / ``apply_cli_args`` 按 spec 生成命令行参数

字段类型也由 spec 决定（int / float / hex），不再手写 ``_int_of`` 之类的转换。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass

from .core.models import HandwritingParams, parse_color


@dataclass(frozen=True)
class LayoutRow:
    """「数值 + 扰动 σ」成对的一行（字间距 / 行距 / 字号）。"""

    field: str            # HandwritingParams 字段
    value_widget: str     # 数值输入框属性名（QLineEdit）
    sigma_field: str      # 对应的 σ 字段
    sigma_widget: str     # σ 输入框属性名（NoWheelSpinBox）
    label_widget: str     # 标签属性名
    sigma_label_widget: str
    flag: str             # CLI 参数名
    sigma_flag: str
    title: str            # CLI help


@dataclass(frozen=True)
class SpinRow:
    """单行数字框（笔画扰动）。"""

    field: str
    widget: str
    label_widget: str
    flag: str
    title: str
    default: float
    is_float: bool = False
    step: float = 1.0


@dataclass(frozen=True)
class MarginRow:
    """边距输入框（四向，UI 为十字布局，仅读写走 spec）。"""

    field: str
    widget: str
    flag: str
    title: str


LAYOUT_ROWS: tuple[LayoutRow, ...] = (
    LayoutRow(
        field="word_spacing",
        value_widget="lineEdit_7",
        sigma_field="word_spacing_sigma",
        sigma_widget="spinBox",
        label_widget="label_word_spacing",
        sigma_label_widget="label_sigma_1",
        flag="--word-spacing",
        sigma_flag="--word-spacing-sigma",
        title="字水平间距",
    ),
    LayoutRow(
        field="line_spacing",
        value_widget="lineEdit_8",
        sigma_field="line_spacing_sigma",
        sigma_widget="spinBox_2",
        label_widget="label_line_spacing",
        sigma_label_widget="label_sigma_2",
        flag="--line-spacing",
        sigma_flag="--line-spacing-sigma",
        title="字竖直间距（行距，不含字高）",
    ),
    LayoutRow(
        field="font_size",
        value_widget="lineEdit_9",
        sigma_field="font_size_sigma",
        sigma_widget="spinBox_3",
        label_widget="label_font_size",
        sigma_label_widget="label_sigma_3",
        flag="--font-size",
        sigma_flag="--font-size-sigma",
        title="字体大小",
    ),
)

PERTURB_ROWS: tuple[SpinRow, ...] = (
    SpinRow(
        field="perturb_x_sigma",
        widget="spinBox_5",
        label_widget="label_perturb_x",
        flag="--perturb-x-sigma",
        title="笔画水平位移扰动",
        default=4,
    ),
    SpinRow(
        field="perturb_y_sigma",
        widget="spinBox_4",
        label_widget="label_perturb_y",
        flag="--perturb-y-sigma",
        title="笔画竖直位移扰动",
        default=4,
    ),
    SpinRow(
        field="perturb_theta_sigma",
        widget="doubleSpinBox_6",
        label_widget="label_perturb_theta",
        flag="--perturb-theta-sigma",
        title="笔画旋转扰动（弧度）",
        default=0.05,
        is_float=True,
        step=0.01,
    ),
)

MARGIN_ROWS: tuple[MarginRow, ...] = (
    MarginRow("top_margin", "lineEdit_3", "--top-margin", "上边距"),
    MarginRow("left_margin", "lineEdit_5", "--left-margin", "左边距"),
    MarginRow("right_margin", "lineEdit_6", "--right-margin", "右边距"),
    MarginRow("bottom_margin", "lineEdit_4", "--bottom-margin", "下边距"),
)

COLOR_WIDGET = "lineEdit_10"


# ----------------------------------------------------------------------
# 读写 HandwritingParams
# ----------------------------------------------------------------------
def read_int(widget: object, default: int) -> int:
    try:
        return int(widget.text().strip())  # type: ignore[attr-defined]
    except (ValueError, AttributeError):
        return int(default)


def read_float(widget: object, default: float) -> float:
    try:
        return float(widget.text().strip())  # type: ignore[attr-defined]
    except (ValueError, AttributeError):
        return float(default)


def read_color(widget: object, default: tuple[int, int, int]) -> tuple[int, int, int]:
    try:
        return parse_color(widget.text())  # type: ignore[attr-defined]
    except (ValueError, AttributeError):
        return default


def read_into(ui: object, params: HandwritingParams) -> HandwritingParams:
    """把界面控件值读入 ``params``（就地修改并返回）。"""
    for row in LAYOUT_ROWS:
        setattr(params, row.field, read_int(getattr(ui, row.value_widget), getattr(params, row.field)))
        setattr(
            params,
            row.sigma_field,
            read_int(getattr(ui, row.sigma_widget), getattr(params, row.sigma_field)),
        )
    for spin_row in PERTURB_ROWS:
        value = getattr(ui, spin_row.widget).value()
        setattr(params, spin_row.field, float(value) if spin_row.is_float else int(value))
    for margin in MARGIN_ROWS:
        setattr(params, margin.field, read_int(getattr(ui, margin.widget), getattr(params, margin.field)))
    params.red, params.green, params.blue = read_color(
        getattr(ui, COLOR_WIDGET), params.fill
    )
    return params


def write_into(ui: object, params: HandwritingParams) -> None:
    """把 ``params`` 回填到界面控件。"""
    for row in LAYOUT_ROWS:
        getattr(ui, row.value_widget).setText(str(getattr(params, row.field)))
        getattr(ui, row.sigma_widget).setValue(int(getattr(params, row.sigma_field)))
    for spin_row in PERTURB_ROWS:
        getattr(ui, spin_row.widget).setValue(getattr(params, spin_row.field))
    for margin in MARGIN_ROWS:
        getattr(ui, margin.widget).setText(str(getattr(params, margin.field)))
    getattr(ui, COLOR_WIDGET).setText(params.color)


# ----------------------------------------------------------------------
# 命令行
# ----------------------------------------------------------------------
def _dest(flag: str) -> str:
    """``--font-size`` → ``font_size``（与 argparse 的 dest 规则一致）。"""
    return flag.lstrip("-").replace("-", "_")


def add_cli_arguments(parser: argparse.ArgumentParser) -> None:
    """按 spec 注册排版 / 扰动 / 边距参数（默认 None 表示"不覆盖"）。"""
    for row in LAYOUT_ROWS:
        parser.add_argument(row.flag, type=int, default=None, help=row.title)
        parser.add_argument(
            row.sigma_flag,
            type=int,
            default=None,
            help=f"{row.title}的随机扰动 σ",
        )
    for spin_row in PERTURB_ROWS:
        parser.add_argument(
            spin_row.flag,
            type=float if spin_row.is_float else int,
            default=None,
            help=spin_row.title,
        )
    for margin in MARGIN_ROWS:
        parser.add_argument(margin.flag, type=int, default=None, help=margin.title)


def apply_cli_args(params: HandwritingParams, args: argparse.Namespace) -> None:
    """把命令行里显式给出的值覆盖到 ``params``（None 跳过）。"""
    for row in LAYOUT_ROWS:
        for flag, field_name in (
            (row.flag, row.field),
            (row.sigma_flag, row.sigma_field),
        ):
            value = getattr(args, _dest(flag), None)
            if value is not None:
                setattr(params, field_name, value)
    for spin_row in PERTURB_ROWS:
        value = getattr(args, _dest(spin_row.flag), None)
        if value is not None:
            setattr(params, spin_row.field, value)
    for margin in MARGIN_ROWS:
        value = getattr(args, _dest(margin.flag), None)
        if value is not None:
            setattr(params, margin.field, value)


__all__ = [
    "COLOR_WIDGET",
    "LAYOUT_ROWS",
    "MARGIN_ROWS",
    "PERTURB_ROWS",
    "LayoutRow",
    "MarginRow",
    "SpinRow",
    "add_cli_arguments",
    "apply_cli_args",
    "read_color",
    "read_float",
    "read_int",
    "read_into",
    "write_into",
]
