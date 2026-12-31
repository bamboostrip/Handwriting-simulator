"""param_spec 单一来源回归：字段集合、CLI 往返、GUI 读写往返与 --help 顺序。

背景：排版 / 扰动 / 边距 / 颜色 / 错字参数曾在 cli.py、gui/ui.py、main_window 三处手写，
现在由 ``handwritesim.param_spec.PARAM_FIELDS`` 一张表登记。这里守护：
- (a) spec 字段 ⊆ HandwritingParams 字段，且不含已被拒绝的 ``fixed_advance``；
- (b) CLI parse → params 往返，未给出的 flag 不覆盖预设值；
- (c) GUI 控件 → params → 控件 往返（假控件 + 真实 Ui_Form），以及 --help 的 flag 顺序不变。
"""

from __future__ import annotations

import argparse
import re
from dataclasses import fields as dataclass_fields
from dataclasses import replace

import pytest

from handwritesim import cli, param_spec
from handwritesim.core.models import HandwritingParams
from handwritesim.param_spec import PARAM_FIELDS, ParamField, add_cli_arguments, apply_cli_args, read_into, write_into

# 重构前 cli.py 手写 add_argument 的顺序（= --help 中的出现顺序）；输入项仍手写在前。
LEGACY_FLAG_ORDER = [
    "--docx", "--markdown", "--font", "--background", "--width", "--height", "--out",
    "--preset", "--save-preset", "--preview-only", "--pdf",
    "--font-size", "--word-spacing", "--line-spacing", "--left-margin", "--right-margin",
    "--top-margin", "--bottom-margin",
    "--word-spacing-sigma", "--line-spacing-sigma", "--font-size-sigma",
    "--perturb-x-sigma", "--perturb-y-sigma", "--perturb-theta-sigma",
    "--red", "--green", "--blue", "--no-antialias",
    "--miswrite-rate", "--miswrite-mode", "--miswrite-style",
]

GUI_BOUND_FIELDS = {
    "font_size", "word_spacing", "line_spacing",
    "left_margin", "right_margin", "top_margin", "bottom_margin",
    "word_spacing_sigma", "line_spacing_sigma", "font_size_sigma",
    "perturb_x_sigma", "perturb_y_sigma", "perturb_theta_sigma",
}

ALL_SPEC_FLAGS = [
    "--font-size", "40", "--word-spacing", "9", "--line-spacing", "50",
    "--left-margin", "1", "--right-margin", "2", "--top-margin", "3", "--bottom-margin", "4",
    "--word-spacing-sigma", "5", "--line-spacing-sigma", "6", "--font-size-sigma", "7",
    "--perturb-x-sigma", "8", "--perturb-y-sigma", "9", "--perturb-theta-sigma", "0.25",
    "--red", "10", "--green", "20", "--blue", "30", "--no-antialias",
    "--miswrite-rate", "0.5", "--miswrite-mode", "rewrite", "--miswrite-style", "cross",
]


def _model_field_types() -> dict[str, str]:
    return {f.name: f.type for f in dataclass_fields(HandwritingParams)}


# ----------------------------------------------------------------------
# (a) 字段集合
# ----------------------------------------------------------------------
def test_spec_fields_exist_in_model_and_exclude_fixed_advance() -> None:
    """spec 字段 ⊆ HandwritingParams 字段；没有 fixed_advance；field / flag 无重复。"""
    names = [spec.field for spec in PARAM_FIELDS]
    assert set(names) <= set(_model_field_types())
    assert "fixed_advance" not in names
    assert not any("fixed" in spec.flag or "advance" in spec.flag for spec in PARAM_FIELDS)
    assert len(set(names)) == len(names)
    flags = [spec.flag for spec in PARAM_FIELDS]
    assert len(set(flags)) == len(flags)


def test_spec_cli_types_match_model_annotations() -> None:
    """cli_type 与模型注解一致：int/float 字段同型，str 字段 cli_type=None，bool 字段为开关。"""
    types = _model_field_types()
    for spec in PARAM_FIELDS:
        if spec.cli_action:
            assert types[spec.field] == "bool", spec.field
        elif spec.cli_type is None:
            assert types[spec.field] == "str", spec.field
        else:
            assert spec.cli_type.__name__ == types[spec.field], (spec.field, types[spec.field])


def test_gui_bound_fields_are_the_regular_numeric_fields() -> None:
    """GUI 侧走 spec 的恰好是 13 个规整数值字段；颜色 / 错字等特殊控件不在此列。"""
    bound = {spec.field for spec in param_spec.gui_fields()}
    assert bound == GUI_BOUND_FIELDS
    for spec in PARAM_FIELDS:
        assert (spec.widget is None) == (spec.gui_kind is None), spec.field
        assert (spec.widget is not None) == (spec.field in GUI_BOUND_FIELDS), spec.field


def test_argdest_follows_argparse_rule() -> None:
    """dest 由 flag 推导；与 field 不同名的只有 --no-antialias / --miswrite-mode / --miswrite-style。"""
    renamed = {spec.field: spec.argdest for spec in PARAM_FIELDS if spec.field != spec.argdest}
    assert renamed == {
        "antialias": "no_antialias",
        "miswrite_rewrite_mode": "miswrite_mode",
        "miswrite_strikeout_style": "miswrite_style",
    }


# ----------------------------------------------------------------------
# (b) CLI 往返
# ----------------------------------------------------------------------
def _spec_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="spec-only")
    add_cli_arguments(parser)
    return parser


def test_cli_flags_parse_and_apply_onto_params() -> None:
    args = _spec_parser().parse_args(ALL_SPEC_FLAGS)
    params = HandwritingParams()
    apply_cli_args(params, args)
    assert (params.font_size, params.word_spacing, params.line_spacing) == (40, 9, 50)
    assert (params.left_margin, params.right_margin, params.top_margin, params.bottom_margin) == (1, 2, 3, 4)
    assert (params.word_spacing_sigma, params.line_spacing_sigma, params.font_size_sigma) == (5, 6, 7)
    assert (params.perturb_x_sigma, params.perturb_y_sigma, params.perturb_theta_sigma) == (8, 9, 0.25)
    assert (params.red, params.green, params.blue) == (10, 20, 30)
    assert params.antialias is False
    assert (params.miswrite_rate, params.miswrite_rewrite_mode, params.miswrite_strikeout_style) == (
        0.5,
        "rewrite",
        "cross",
    )


def test_cli_absent_flags_keep_preset_values() -> None:
    """未给出的 flag（default=None）不得覆盖预设值；--no-antialias 未给出时保留 params 现值。"""
    args = _spec_parser().parse_args([])
    assert args.no_antialias is False
    preset = HandwritingParams(font_size=42, word_spacing=8, left_margin=25, miswrite_rate=0.1, antialias=False)
    apply_cli_args(preset, args)
    assert (preset.font_size, preset.word_spacing, preset.left_margin, preset.miswrite_rate) == (42, 8, 25, 0.1)
    assert preset.antialias is False
    assert preset.miswrite_rewrite_mode == "above" and preset.miswrite_strikeout_style == "line"


def test_cli_invalid_choice_rejected() -> None:
    with pytest.raises(SystemExit):
        _spec_parser().parse_args(["--miswrite-mode", "bogus"])
    with pytest.raises(SystemExit):
        _spec_parser().parse_args(["--miswrite-style", "bogus"])
    with pytest.raises(SystemExit):
        _spec_parser().parse_args(["--font-size", "abc"])


def test_cli_main_applies_spec_flags_to_engine_params(monkeypatch, tmp_path) -> None:
    """端到端：cli.main 把全部 spec flag 落到引擎收到的 HandwritingParams 上。"""
    from PIL import Image

    font = tmp_path / "fake.ttf"
    font.write_bytes(b"placeholder")
    seen: list[HandwritingParams] = []

    class _FakeEngine:
        def render_preview(self, params: HandwritingParams):
            seen.append(params)
            return Image.new("RGB", (8, 8), "white")

    monkeypatch.setattr(cli, "HandwritingEngine", _FakeEngine)
    ret = cli.main([
        "--font", str(font), "--width", "64", "--height", "64",
        *ALL_SPEC_FLAGS,
        "--preview-only", "--out", str(tmp_path / "out"), "测试",
    ])
    assert ret == 0
    p = seen[-1]
    assert p.font_path == str(font) and p.text == "测试"
    assert (p.font_size, p.word_spacing, p.line_spacing) == (40, 9, 50)
    assert (p.left_margin, p.right_margin, p.top_margin, p.bottom_margin) == (1, 2, 3, 4)
    assert (p.word_spacing_sigma, p.line_spacing_sigma, p.font_size_sigma) == (5, 6, 7)
    assert (p.perturb_x_sigma, p.perturb_y_sigma, p.perturb_theta_sigma) == (8, 9, 0.25)
    assert (p.red, p.green, p.blue, p.antialias) == (10, 20, 30, False)
    assert (p.miswrite_rate, p.miswrite_rewrite_mode, p.miswrite_strikeout_style) == (
        0.5,
        "rewrite",
        "cross",
    )


def test_cli_help_preserves_legacy_flag_order_and_texts(monkeypatch) -> None:
    """spec 注册顺序 = 重构前 --help 的出现顺序；help 文案与"无 help"的字段原样保留。"""
    monkeypatch.setenv("COLUMNS", "200")  # argparse 据此定宽，避免换行随终端变化
    text = cli._build_parser().format_help()
    options = text.split("options:", 1)[1]
    order = re.findall(r"^  (--[a-z][a-z-]*)", options, flags=re.MULTILINE)
    assert order == LEGACY_FLAG_ORDER
    for spec in PARAM_FIELDS:
        if spec.help is None:
            assert f"  {spec.flag} {spec.argdest.upper()}\n" in text, spec.flag
        else:
            assert spec.help in text, spec.flag


# ----------------------------------------------------------------------
# (c) GUI 读写往返
# ----------------------------------------------------------------------
class _FakeLineEdit:
    def __init__(self, text: str = "") -> None:
        self._text = text

    def text(self) -> str:
        return self._text

    def setText(self, value: str) -> None:
        self._text = value


class _FakeDoubleSpinBox:
    """模拟 QDoubleSpinBox(decimals=4)：text() 返回定宽小数文本。"""

    def __init__(self, value: float = 0.0) -> None:
        self._value = float(value)

    def value(self) -> float:
        return self._value

    def text(self) -> str:
        return f"{self._value:.4f}"

    def setValue(self, value: float) -> None:
        self._value = float(value)


class _UnparsableWidget:
    def text(self) -> str:
        return "abc"


class _FakeUi:
    """按 spec 登记的 widget 名造出对应类型的假控件。"""

    def __init__(self) -> None:
        for spec in param_spec.gui_fields():
            cls = _FakeLineEdit if spec.gui_kind == "line_int" else _FakeDoubleSpinBox
            setattr(self, spec.widget, cls())


def _numeric_params() -> HandwritingParams:
    return HandwritingParams(
        font_size=41, word_spacing=9, line_spacing=55,
        left_margin=1, right_margin=2, top_margin=3, bottom_margin=4,
        word_spacing_sigma=3, line_spacing_sigma=4.5, font_size_sigma=5,
        perturb_x_sigma=6, perturb_y_sigma=7, perturb_theta_sigma=0.125,
    )


def test_gui_read_write_roundtrip_with_fake_widgets() -> None:
    ui = _FakeUi()
    params = _numeric_params()
    write_into(params, ui)
    # 写回语义与原手写一致：行编辑框写 str()，数值框写 float
    assert (ui.lineEdit_9.text(), ui.lineEdit_7.text(), ui.lineEdit_8.text()) == ("41", "9", "55")
    assert (ui.lineEdit_5.text(), ui.lineEdit_6.text(), ui.lineEdit_3.text(), ui.lineEdit_4.text()) == (
        "1", "2", "3", "4",
    )
    assert (ui.spinBox.value(), ui.spinBox_2.value(), ui.spinBox_3.value()) == (3.0, 4.5, 5.0)
    assert (ui.spinBox_5.value(), ui.spinBox_4.value(), ui.doubleSpinBox_6.value()) == (6.0, 7.0, 0.125)
    got = HandwritingParams()
    read_into(got, ui)
    for spec in param_spec.gui_fields():
        assert getattr(got, spec.field) == getattr(params, spec.field), spec.field
    # σ 字段沿用原 _float_of 语义：读回为 float
    assert isinstance(got.word_spacing_sigma, float) and got.word_spacing_sigma == 3.0


def test_gui_read_falls_back_to_params_value_on_bad_text() -> None:
    """空 / 非法文本或控件缺 text() 时回退到 params 现值（原 _int_of / _float_of 语义）。"""
    ui = _FakeUi()
    ui.lineEdit_7.setText("abc")
    ui.lineEdit_9.setText("")
    ui.spinBox = _UnparsableWidget()
    ui.spinBox_2 = object()
    params = HandwritingParams(word_spacing=8, font_size=44, word_spacing_sigma=2, line_spacing_sigma=6)
    read_into(params, ui)
    assert (params.word_spacing, params.font_size) == (8, 44)
    assert (params.word_spacing_sigma, params.line_spacing_sigma) == (2.0, 6.0)


def test_gui_bindings_resolve_on_real_ui(tmp_path, monkeypatch) -> None:
    """spec 登记的控件名在真实 Ui_Form 上全部存在，且真实控件读写往返一致。"""
    pytest.importorskip("PySide6.QtWidgets")
    import handwritesim.gui.theme as theme_module
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QMainWindow

    from handwritesim.gui.ui import Ui_Form

    ini = tmp_path / "panel-settings.ini"
    monkeypatch.setattr(
        theme_module,
        "_panel_settings",
        lambda: QSettings(str(ini), QSettings.Format.IniFormat),
    )
    assert QApplication.instance() or QApplication([]) is not None
    form = QMainWindow()  # setupUi 需要 setCentralWidget / statusBar
    ui = Ui_Form()
    ui.setupUi(form)
    for spec in param_spec.gui_fields():
        assert getattr(ui, spec.widget, None) is not None, spec.widget
    params = _numeric_params()
    write_into(params, ui)
    assert (ui.lineEdit_9.text(), ui.lineEdit_7.text(), ui.lineEdit_4.text()) == ("41", "9", "4")
    got = HandwritingParams()
    read_into(got, ui)
    for spec in param_spec.gui_fields():
        assert getattr(got, spec.field) == getattr(params, spec.field), spec.field


# ----------------------------------------------------------------------
# 录入校验：ParamField.__post_init__ 拒绝非法条目（终审 🟢6）
# ----------------------------------------------------------------------
_BAD_ENTRIES = [
    pytest.param("", "--x", {}, "合法", id="field-empty"),
    pytest.param("not-an-id", "--x", {}, "合法", id="field-not-identifier"),
    pytest.param("x", "", {}, "--", id="flag-empty"),
    pytest.param("x", "font-size", {}, "--", id="flag-no-dashes"),
    pytest.param("x", "--", {}, "--", id="flag-only-dashes"),
    pytest.param("x", "---", {}, "合法长选项", id="flag-triple-dash"),
    pytest.param("x", "--x=y", {}, "合法长选项", id="flag-equals"),
    pytest.param("x", None, {}, "--", id="flag-none"),
    pytest.param("x", "--x", {"widget": "", "gui_kind": "line_int"}, "空串", id="widget-empty"),
    pytest.param("x", "--x", {"widget": " ", "gui_kind": "line_int"}, "合法标识符", id="widget-whitespace"),
    pytest.param("x", "--x", {"widget": "lineEdit-9", "gui_kind": "line_int"}, "合法标识符", id="widget-not-identifier"),
    pytest.param("x", "--x", {"widget": "lineEdit_9"}, "同时给出或同时省略", id="widget-without-kind"),
    pytest.param("x", "--x", {"gui_kind": "line_int"}, "同时给出或同时省略", id="kind-without-widget"),
    pytest.param("x", "--x", {"widget": "w", "gui_kind": "spin_int"}, "未登记", id="kind-unknown"),
    pytest.param("x", "--x", {"cli_action": "store_false"}, "store_true", id="action-store_false"),
    pytest.param("x", "--x", {"cli_action": "count"}, "store_true", id="action-count"),
    pytest.param("x", "--x", {"cli_action": "store_true", "cli_type": int}, "cli_type", id="action-with-type"),
]


@pytest.mark.parametrize(("field", "flag", "kwargs", "fragment"), _BAD_ENTRIES)
def test_param_field_rejects_malformed_entries(field, flag, kwargs, fragment) -> None:
    """空 field / 非法标识符、空或不以 -- 开头的 flag、空 widget、未登记 gui_kind、
    store_false / count 等 action 都在构造时抛 ValueError，且消息含字段名。"""
    with pytest.raises(ValueError) as excinfo:
        ParamField(field, flag, **kwargs)
    message = str(excinfo.value)
    assert fragment in message
    if field:
        assert field in message


def test_param_fields_entries_pass_validation() -> None:
    """防误伤：现有 20 条 PARAM_FIELDS（含 --no-antialias 开关与 widget=None 条目）全部通过收紧后的校验。"""
    assert len(PARAM_FIELDS) == 20
    for spec in PARAM_FIELDS:
        assert replace(spec) == spec  # replace 重新走 __init__ → __post_init__
