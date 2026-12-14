"""等距落格（fixed_advance）：引擎步进、预设往返与主窗口接口。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from handwritesim.core.engine_fast import _advance_step
from handwritesim.core.models import HandwritingParams

# 仓库自带的字体（不依赖系统字体，测试在任何平台都能跑）
_FONT = Path(__file__).resolve().parents[1] / "fonts" / "我爱万伟伟手写体.ttf"


def _font() -> Path:
    if not _FONT.is_file():
        pytest.skip("缺少仓库自带字体")
    return _FONT


def test_advance_step_default_uses_char_width_plus_spacing() -> None:
    """默认推进 = 字宽 + 字距（保持原有手写疏密变化）。"""
    params = HandwritingParams(word_spacing=8)
    assert _advance_step(params, 30) == pytest.approx(38)
    assert _advance_step(params, 55) == pytest.approx(63)


def test_advance_step_fixed_ignores_char_width() -> None:
    """开启等距落格后，无论字多宽/多窄都固定推进一格。"""
    params = HandwritingParams(word_spacing=8, fixed_advance=75)
    assert _advance_step(params, 30) == pytest.approx(75)
    assert _advance_step(params, 92) == pytest.approx(75)


def test_preset_round_trip_keeps_fixed_advance() -> None:
    """预设保存/载入保留等距落格步进（否则载入后字又不落格）。"""
    params = HandwritingParams(font_size=58, word_spacing=17, fixed_advance=75)
    data = params.to_preset_dict()
    assert data["fixed_advance"] == 75
    restored = HandwritingParams.from_dict(data)
    assert restored.fixed_advance == 75


def test_old_preset_without_field_defaults_to_zero() -> None:
    """旧预设没有该字段时按 0（关闭）处理，行为不变。"""
    params = HandwritingParams.from_dict({"font_size": 36, "word_spacing": 5})
    assert params.fixed_advance == 0


# ---------------------------------------------------------------------------
# 主窗口接口：校准排版写入 / 收集 / 预览缩放
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_main_window_applies_and_collects_fixed_advance(qapp, tmp_path: Path) -> None:
    """校准排版写入步进 → 勾选状态与收集参数一致；取消勾选后回 0。"""
    from handwritesim.gui.main_window import MainWindow

    win = MainWindow(out_dir=tmp_path / "out")
    win._apply_layout_hint(
        {
            "font_size": 58,
            "line_spacing": 47,
            "word_spacing": 17,
            "fixed_advance": 75,
            "left_margin": 126,
            "top_margin": 363,
        }
    )
    assert win._ui.checkBox_fixed_advance.isChecked() is True
    assert win._ui.spinBox_fixed_advance.isEnabled() is True
    assert win._ui.spinBox_fixed_advance.value() == 75
    assert win.collect_params().fixed_advance == 75

    win._ui.checkBox_fixed_advance.setChecked(False)
    assert win.collect_params().fixed_advance == 0


def test_downsample_scales_fixed_advance(qapp, tmp_path: Path) -> None:
    """超大背景预览时步进要跟字号一起缩放，否则预览里字不落格。"""
    from PIL import Image

    from handwritesim.core.models import HandwritingParams
    from handwritesim.gui.main_window import MainWindow

    bg = tmp_path / "wide.png"
    Image.new("RGB", (5000, 2000), "white").save(bg)
    win = MainWindow(out_dir=tmp_path / "out")
    win._ui.lineEdit_2.setText(str(bg))
    params = win.collect_params()
    params.fixed_advance = 100
    preview = win._downsample_preview(params)
    scale = win._preview_max_width / 5000
    assert preview.fixed_advance == pytest.approx(100 * scale, rel=1e-6)


def test_line_region_aligns_to_baseline() -> None:
    """横线区域（valign=bottom）：文字压在框底那条线上，而不是浮在框顶。"""
    from PIL import Image
    from handwritesim.core.models import TextRegion
    import numpy as np
    from handwritesim.core.engine import HandwritingEngine

    import tempfile

    bg = str(Path(tempfile.mkdtemp()) / "bg.png")
    Image.new("RGB", (800, 600), "white").save(bg)
    text = "单行文字坐在基线上"
    p = HandwritingParams()
    p.font_path = str(_font())
    p.background_path = bg
    p.font_size = 36
    p.regions = [TextRegion(x=100, y=300, w=500, h=90, page=1, text=text, valign="bottom")]
    img = next(HandwritingEngine(seed=2).generate(p))
    ink = np.asarray(img.convert("L")) < 200
    rows = np.where(ink.any(axis=1))[0]
    assert rows.min() > 300, "不应贴在框顶"
    assert rows.max() <= 390
    assert rows.max() >= 380, "墨迹底边应贴近框底（基线）"

    # 默认 top 仍贴框顶
    p.regions = [TextRegion(x=100, y=300, w=500, h=90, page=1, text=text)]
    img = next(HandwritingEngine(seed=2).generate(p))
    ink = np.asarray(img.convert("L")) < 200
    rows = np.where(ink.any(axis=1))[0]
    assert rows.min() == pytest.approx(300, abs=3)
