"""参数规格：排版 / 扰动 / 边距 / 颜色 / 错字等标量参数的 CLI flag 与 GUI 控件绑定（单一来源）。

设计
----
``core.models.HandwritingParams`` 是字段名、类型、默认值的唯一真理；本模块只登记
"每个字段在 CLI 与 GUI 两端如何出现"，不复制默认值：

- ``PARAM_FIELDS``：按 ``handwrite-cli --help`` 中的出现顺序排列的字段表。每条
  ``ParamField`` 含模型属性名 ``field``、CLI ``flag`` 及 argparse 注册信息
  （``cli_type`` / ``help`` / ``choices`` / ``cli_action``），以及可选的 GUI 绑定
  （``widget`` = 主窗口 ``Ui`` 上的控件属性名，``gui_kind`` = 读写方式）。
- ``add_cli_arguments(parser)`` / ``apply_cli_args(params, args)``：按表注册 CLI 参数，
  把命令行显式给出的值覆盖到 params（``None`` = 未给出，保留预设值）。
- ``read_into(params, ui)`` / ``write_into(params, ui)``：按表在 HandwritingParams 与
  主窗口控件之间读写规整的数值字段，替代 main_window 手写的 ``_int_of`` /
  ``_float_of`` / ``setText`` / ``setValue`` 列表。

保留手写、不进表的部分（spec 难以表达的特例）
---------------------------------------------
- CLI：``text`` / ``--font`` / ``--background`` / ``--docx`` / ``--markdown`` 等输入项，
  以及 ``--background`` 触发的旧格距作废逻辑（见 cli.py）。
- GUI：文字颜色（red/green/blue 共用 ``lineEdit_10``）、错字率（滑块按 1e5 缩放）、
  重写 / 涂改方式（下拉框按下标映射）、文本 / 段落 / 角色 / 区域 / 格子 / 实验开关等
  有状态控件（见 main_window.collect_params / _apply_params_impl）。
- 控件本身的创建、布局、默认值、tooltip 仍由 gui/ui.py 负责，本模块不建控件。

为什么没有 ``fixed_advance``
---------------------------
PR #4 的 spec 曾列入 ``fixed_advance``（第二套等距落格）；main 已明确拒绝该方向，
格子对齐只有 ``HandwritingParams.grid``（GridLayout）一条路径，且其 GUI 读写涉及
启用开关与几何联动，不是本表的标量字段。任何 ``HandwritingParams`` 没有的字段都
不得加入 ``PARAM_FIELDS``（tests/test_param_spec.py 守护）。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from typing import Any, Callable, Literal

from .core.models import HandwritingParams

GuiKind = Literal["line_int", "text_float"]
"""GUI 读写方式：``line_int`` = QLineEdit 文本 → int（写回 ``str(v)``）；
``text_float`` = QDoubleSpinBox 沿用 ``text()`` → float 读取（写回 ``setValue(float(v))``）。"""


@dataclass(frozen=True)
class ParamField:
    """一个可被 CLI 覆盖的标量字段在两端的登记信息。"""

    field: str
    """HandwritingParams 属性名；类型与默认值以 models.py 为准。"""

    flag: str
    """CLI 长选项（如 ``--font-size``）。"""

    cli_type: type | None = None
    """argparse ``type``；``None`` = 字符串字段或开关。"""

    help: str | None = None
    """argparse ``help``；``None`` 与原 CLI 一致，不在 ``--help`` 中显示说明。"""

    choices: tuple[str, ...] | None = None
    """argparse ``choices``。"""

    cli_action: str | None = None
    """``"store_true"`` = 关闭型开关（``--no-*``）：仅在显式给出时把字段置为 False；其余值被 ``__post_init__`` 拒绝。"""

    widget: str | None = None
    """主窗口 ``Ui`` 上的控件属性名；``None`` = GUI 侧保留手写（特殊控件）。"""

    gui_kind: GuiKind | None = None
    """GUI 读写方式，见 ``_GUI_IO``；必须与 ``widget`` 同时给出。"""

    def __post_init__(self) -> None:
        """收紧录入错误：空串 / 非法标识符 / 未登记的 gui_kind / 非 store_true 的 action 等。"""
        if not (isinstance(self.field, str) and self.field.isidentifier()):
            raise ValueError(f"param_spec: field {self.field!r} 必须是非空的合法 Python 标识符")
        # flag 是必填项：argdest / add_cli_arguments 都不处理无 flag 条目，None 一并拒绝
        if not (
            isinstance(self.flag, str)
            and self.flag.startswith("--")
            and len(self.flag) > 2
            and self.flag[2].isalnum()
            and all(ch.isalnum() or ch in "-_" for ch in self.flag[2:])
        ):
            raise ValueError(
                f"param_spec: 字段 {self.field} 的 flag {self.flag!r} 必须是以 -- 开头的合法长选项"
            )
        if (self.widget is None) != (self.gui_kind is None):
            raise ValueError(f"param_spec: 字段 {self.field} 的 widget 与 gui_kind 必须同时给出或同时省略")
        if self.widget is not None and not (
            isinstance(self.widget, str) and self.widget.isidentifier()
        ):
            raise ValueError(
                f"param_spec: 字段 {self.field} 的 widget {self.widget!r} 不能为空串且必须是合法标识符"
            )
        if self.gui_kind is not None and self.gui_kind not in _GUI_IO:
            raise ValueError(
                f"param_spec: 字段 {self.field} 的 gui_kind {self.gui_kind!r} 未登记"
                f"（可选：{', '.join(_GUI_IO)}）"
            )
        if self.cli_action not in (None, "store_true"):
            raise ValueError(
                f"param_spec: 字段 {self.field} 的 cli_action {self.cli_action!r} 不受支持"
                "（只支持 None / store_true）"
            )
        if self.cli_action and (self.cli_type is not None or self.choices is not None):
            raise ValueError(f"param_spec: 开关型参数 {self.flag} 不接受 cli_type / choices")

    @property
    def argdest(self) -> str:
        """argparse 的 dest，推导规则与 argparse 对长选项的一致（``--miswrite-mode`` → ``miswrite_mode``）。"""
        return self.flag.lstrip("-").replace("-", "_")


# 必须先于 PARAM_FIELDS 定义：ParamField.__post_init__ 用 _GUI_IO 校验 gui_kind。
# ----------------------------------------------------------------------
# GUI 读写
# ----------------------------------------------------------------------
def _read_line_int(widget: object, default: Any) -> int:
    try:
        return int(widget.text().strip())  # type: ignore[attr-defined]
    except (ValueError, AttributeError):
        return int(default)


def _read_text_float(widget: object, default: Any) -> float:
    # 沿用原 main_window._float_of 的 text() 读取语义（不改为 value()）：解析失败回退默认值。
    try:
        return float(widget.text().strip())  # type: ignore[attr-defined]
    except (ValueError, AttributeError):
        return float(default)


def _write_text(widget: object, value: Any) -> None:
    widget.setText(str(value))  # type: ignore[attr-defined]


def _write_spin_value(widget: object, value: Any) -> None:
    widget.setValue(float(value))  # type: ignore[attr-defined]


_GUI_IO: dict[GuiKind, tuple[Callable[[object, Any], Any], Callable[[object, Any], None]]] = {
    "line_int": (_read_line_int, _write_text),
    "text_float": (_read_text_float, _write_spin_value),
}


# 顺序 = 重构前 cli.py 手写 add_argument 的顺序 = --help 中的出现顺序，不可调整。
PARAM_FIELDS: tuple[ParamField, ...] = (
    # ---- 排版：数值列（QLineEdit 文本 → int）----
    ParamField("font_size", "--font-size", cli_type=int, widget="lineEdit_9", gui_kind="line_int"),
    ParamField("word_spacing", "--word-spacing", cli_type=int, widget="lineEdit_7", gui_kind="line_int"),
    ParamField("line_spacing", "--line-spacing", cli_type=int, widget="lineEdit_8", gui_kind="line_int"),
    ParamField("left_margin", "--left-margin", cli_type=int, widget="lineEdit_5", gui_kind="line_int"),
    ParamField("right_margin", "--right-margin", cli_type=int, widget="lineEdit_6", gui_kind="line_int"),
    ParamField("top_margin", "--top-margin", cli_type=int, widget="lineEdit_3", gui_kind="line_int"),
    ParamField("bottom_margin", "--bottom-margin", cli_type=int, widget="lineEdit_4", gui_kind="line_int"),
    # ---- 扰动 σ（QDoubleSpinBox：读 text() → float，写 setValue(float)）----
    ParamField("word_spacing_sigma", "--word-spacing-sigma", cli_type=int, widget="spinBox", gui_kind="text_float"),
    ParamField("line_spacing_sigma", "--line-spacing-sigma", cli_type=int, widget="spinBox_2", gui_kind="text_float"),
    ParamField("font_size_sigma", "--font-size-sigma", cli_type=int, widget="spinBox_3", gui_kind="text_float"),
    ParamField("perturb_x_sigma", "--perturb-x-sigma", cli_type=int, widget="spinBox_5", gui_kind="text_float"),
    ParamField("perturb_y_sigma", "--perturb-y-sigma", cli_type=int, widget="spinBox_4", gui_kind="text_float"),
    ParamField("perturb_theta_sigma", "--perturb-theta-sigma", cli_type=float, widget="doubleSpinBox_6", gui_kind="text_float"),
    # ---- 颜色：三个字段共用 lineEdit_10（#RRGGBB），GUI 侧保留手写 ----
    ParamField("red", "--red", cli_type=int),
    ParamField("green", "--green", cli_type=int),
    ParamField("blue", "--blue", cli_type=int),
    # ---- 渲染质量：关闭型开关 ----
    ParamField(
        "antialias", "--no-antialias", cli_action="store_true",
        help="关闭笔画抗锯齿，回到 1-bit 二值掩码（用于与参考输出做像素比对）",
    ),
    # ---- 写错字：滑块缩放 / 下拉框下标映射，GUI 侧保留手写 ----
    ParamField("miswrite_rate", "--miswrite-rate", cli_type=float, help="错字率 0~1（默认 0 关闭）"),
    ParamField(
        "miswrite_rewrite_mode", "--miswrite-mode",
        help="重写方式：above=右上方小字重写，rewrite=后文正常位置重写",
        choices=("above", "rewrite"),
    ),
    ParamField(
        "miswrite_strikeout_style", "--miswrite-style",
        help="涂改方式：line/double_line/slash/cross",
        choices=("line", "double_line", "slash", "cross"),
    ),
)


def gui_fields() -> tuple[ParamField, ...]:
    """表中带 GUI 绑定的条目（按表顺序），供测试 / 调试核对。"""
    return tuple(spec for spec in PARAM_FIELDS if spec.widget is not None)


def read_into(params: HandwritingParams, ui: object) -> None:
    """界面 → 模型：按表读取控件值并就地写入 ``params``；解析失败保留 ``params`` 现值。"""
    for spec in PARAM_FIELDS:
        if spec.widget is None or spec.gui_kind is None:
            continue
        read, _write = _GUI_IO[spec.gui_kind]
        setattr(params, spec.field, read(getattr(ui, spec.widget), getattr(params, spec.field)))


def write_into(params: HandwritingParams, ui: object) -> None:
    """模型 → 界面：按表把 ``params`` 的字段回填到控件。"""
    for spec in PARAM_FIELDS:
        if spec.widget is None or spec.gui_kind is None:
            continue
        _read, write = _GUI_IO[spec.gui_kind]
        write(getattr(ui, spec.widget), getattr(params, spec.field))


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def add_cli_arguments(parser: argparse.ArgumentParser) -> None:
    """按表顺序注册全部 CLI 覆盖参数（顺序即 ``--help`` 中的出现顺序，不可调整）。"""
    for spec in PARAM_FIELDS:
        if spec.cli_action:
            parser.add_argument(spec.flag, action=spec.cli_action, help=spec.help)
            continue
        kwargs: dict[str, Any] = {"default": None, "help": spec.help}
        if spec.cli_type is not None:
            kwargs["type"] = spec.cli_type
        if spec.choices is not None:
            kwargs["choices"] = spec.choices
        parser.add_argument(spec.flag, **kwargs)


def apply_cli_args(params: HandwritingParams, args: argparse.Namespace) -> None:
    """把命令行显式给出的值覆盖到 ``params``。

    ``default=None`` 表示未给出、保留预设值；关闭型开关（``cli_action="store_true"``）
    仅在给出时把字段置为 False，未给出时同样保留 ``params`` 现值。
    """
    for spec in PARAM_FIELDS:
        value = getattr(args, spec.argdest)
        if spec.cli_action:
            if value:
                setattr(params, spec.field, False)
        elif value is not None:
            setattr(params, spec.field, value)


__all__ = [
    "PARAM_FIELDS",
    "GuiKind",
    "ParamField",
    "add_cli_arguments",
    "apply_cli_args",
    "gui_fields",
    "read_into",
    "write_into",
]
