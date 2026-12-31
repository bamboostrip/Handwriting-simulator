"""文字区域纵向对齐（valign）与「手动框选」移除回归。

整页手动框选 / 横线基线 UI 已按产品决策移除；这里保留其底层区域贴底语义的测试，
并锁定手动框选入口不会回归。
"""

from __future__ import annotations

import importlib.util
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image, ImageDraw
from PySide6 import QtWidgets
from PySide6.QtWidgets import QApplication

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.engine_fast import _bottom_align_shift, _shift_mask_down
from handwritesim.core.models import HandwritingParams, TextRegion
from handwritesim.gui.main_window import MainWindow

_FONTS = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
)


def _font() -> str:
    for font in _FONTS:
        if os.path.exists(font):
            return font
    pytest.skip("未找到系统 CJK 字体")


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _page(path, size: tuple[int, int] = (1000, 1400)) -> str:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for y in range(100, size[1] - 50, 100):
        draw.line([(60, y), (size[0] - 60, y)], fill=(120, 120, 120), width=3)
    image.save(path)
    return str(path)


def test_valign_default_and_serialization(tmp_path) -> None:
    """旧预设/旧构造缺省 valign='top'，非法值被校验拒绝。"""
    assert TextRegion(x=0, y=0, w=10, h=10, text="字").valign == "top"
    old = {"x": 0, "y": 0, "w": 10, "h": 10, "text": "字"}
    assert TextRegion(**old).valign == "top"

    params = HandwritingParams(
        font_path=_font(),
        background_path=_page(tmp_path / "bg.png"),
        text="正文",
        regions=[TextRegion(x=1, y=2, w=30, h=30, text="签名", valign="bottom")],
    )
    params.validate()
    restored = HandwritingParams.from_dict(params.to_dict())
    assert restored.regions[0].valign == "bottom"

    bad = HandwritingParams.from_dict(params.to_dict())
    bad.regions[0].valign = "middle"
    with pytest.raises(HandwritingParams.ValidationError, match="纵向对齐方式"):
        bad.validate()


def test_bottom_align_helpers() -> None:
    """贴底偏移只下移不裁首行；空掩码不产生位移。"""
    mask = np.zeros((50, 20), dtype=bool)
    assert _bottom_align_shift(mask, 40) == 0
    mask[10:15, :] = True
    assert _bottom_align_shift(mask, 40) == 25  # 14 -> 39
    assert _bottom_align_shift(mask, 10) == 0   # 首行已超过框高，不再下移

    shifted = _shift_mask_down(mask, 25, 40)
    assert shifted.shape == (40, 20)
    assert np.array_equal(np.flatnonzero(shifted.any(axis=1)), np.array([35, 36, 37, 38, 39]))
    assert _shift_mask_down(mask, 0, 10).shape == (10, 20)


def test_baseline_region_ink_sticks_to_bottom(tmp_path) -> None:
    """格子「每行一个」生成的贴底区域（valign=bottom）墨迹底边贴住框底。"""
    bg = _page(tmp_path / "bg.png", (400, 300))
    box = (40, 40, 220, 90)
    base = HandwritingParams(
        font_path=_font(),
        background_path=bg,
        font_size=30,
        line_spacing=40,
        word_spacing=5,
    )
    top_region = TextRegion(x=box[0], y=box[1], w=box[2], h=box[3],
                            text="手写基线测试", printed=True)
    bottom_region = TextRegion(x=box[0], y=box[1], w=box[2], h=box[3],
                               text="手写基线测试", printed=True, valign="bottom")
    engine = HandwritingEngine(backend="fast", seed=11)

    p_top = HandwritingParams(**{**base.to_dict(), "regions": [top_region]})
    p_top.validate(require_text=False)
    p_bottom = HandwritingParams(**{**base.to_dict(), "regions": [bottom_region]})
    p_bottom.validate(require_text=False)
    img_top = engine.render_preview(p_top)
    img_bottom = engine.render_preview(p_bottom)

    ink_top = np.asarray(img_top.convert("L")) < 128
    ink_bottom = np.asarray(img_bottom.convert("L")) < 128
    assert ink_top.any() and ink_bottom.any()
    y_top = np.nonzero(ink_top[box[1]:box[1] + box[3], box[0]:box[0] + box[2]])[0].max() + box[1]
    y_bottom = (
        np.nonzero(ink_bottom[box[1]:box[1] + box[3], box[0]:box[0] + box[2]])[0].max()
        + box[1]
    )
    assert y_bottom > y_top + 20
    assert abs(y_bottom - (box[1] + box[3] - 1)) <= 4


def test_manual_region_dialog_removed(qapp) -> None:
    """整页手动框选 / 横线工具已移除：模块、入口按钮与跟踪状态都不应存在。"""
    assert importlib.util.find_spec("handwritesim.gui.manual_region_dialog") is None
    win = MainWindow()
    try:
        assert win.findChild(QtWidgets.QPushButton, "btn_manual_regions") is None
        assert not hasattr(win, "_manual_regions")
    finally:
        win.close()
