"""核心引擎测试。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.models import HandwritingParams, Paragraph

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


def _params(tmp_path: Path) -> HandwritingParams:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (600, 400), "white").save(bg)
    return HandwritingParams(
        text="测试手写模拟",
        font_path=_font(),
        background_path=str(bg),
        font_size=40,
        line_spacing=55,
        word_spacing=6,
    )


def test_generate(tmp_path: Path) -> None:
    params = _params(tmp_path)
    images = list(HandwritingEngine().generate(params))
    assert len(images) >= 1
    assert images[0].size == (600, 400)


def test_render_preview(tmp_path: Path) -> None:
    params = _params(tmp_path)
    image = HandwritingEngine().render_preview(params)
    assert image.mode in ("RGB", "RGBA")
    assert image.size == (600, 400)


def test_save_all(tmp_path: Path) -> None:
    params = _params(tmp_path)
    out = tmp_path / "out"
    files = HandwritingEngine().save_all(params, out)
    assert files
    assert all(Path(f).exists() for f in files)


def _engine_with_fake_pages(monkeypatch, backend: str):
    """把后端的页面生成换成固定 5 页的假序列（不依赖字体），返回 (门面, 后端, 已生成页数记录)。"""
    engine = HandwritingEngine(backend=backend)
    impl = engine._impl
    produced: list[int] = []

    def fake_pages(self, params):
        for index in range(5):
            produced.append(index)
            yield Image.new("RGB", (4, 4), "white")

    # FastEngine.save_all 走 generate_pages，HandrightEngine 没有该方法（raising=False 跳过）
    monkeypatch.setattr(type(impl), "generate", fake_pages, raising=False)
    monkeypatch.setattr(type(impl), "generate_pages", fake_pages, raising=False)
    return engine, impl, produced


@pytest.mark.parametrize("backend", ["fast", "handright"])
@pytest.mark.parametrize("entry", ["facade", "backend"])
def test_save_all_cancel_check_stops_between_pages(
    tmp_path: Path, monkeypatch, backend: str, entry: str
) -> None:
    """门面与两个后端的 save_all 共用同一导出循环：页间取消语义完全一致。"""
    engine, impl, produced = _engine_with_fake_pages(monkeypatch, backend)
    target = engine if entry == "facade" else impl
    out = tmp_path / "out"
    with pytest.raises(InterruptedError, match="导出已取消"):
        target.save_all(HandwritingParams(), out, cancel_check=lambda: len(produced) >= 2)
    assert len(produced) == 2, "取消后不得继续渲染后续页"
    assert [p.name for p in out.iterdir()] == ["0.png"], "已取出的当前页丢弃、不再落盘"


@pytest.mark.parametrize("backend", ["fast", "handright"])
@pytest.mark.parametrize("entry", ["facade", "backend"])
def test_save_all_rejects_empty_output(
    tmp_path: Path, monkeypatch, backend: str, entry: str
) -> None:
    engine, impl, _ = _engine_with_fake_pages(monkeypatch, backend)
    empty = lambda self, params: iter(())  # noqa: E731
    monkeypatch.setattr(type(impl), "generate", empty, raising=False)
    monkeypatch.setattr(type(impl), "generate_pages", empty, raising=False)
    target = engine if entry == "facade" else impl
    with pytest.raises(RuntimeError, match="未生成任何图片"):
        target.save_all(HandwritingParams(), tmp_path / "out")


def test_validate_requires_text(tmp_path: Path) -> None:
    params = HandwritingParams(text="", font_path=_font(), background_path=str(tmp_path / "x.png"))
    with pytest.raises(HandwritingParams.ValidationError):
        params.validate()


def test_validate_missing_font(tmp_path: Path) -> None:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (10, 10), "white").save(bg)
    params = HandwritingParams(text="x", font_path=str(tmp_path / "nope.ttf"), background_path=str(bg))
    with pytest.raises(HandwritingParams.ValidationError, match="字体"):
        params.validate()


def test_paragraphs_roundtrip_dict() -> None:
    p = Paragraph("标题", align="center", first_line_indent=60)
    params = HandwritingParams(paragraphs=[p])
    restored = HandwritingParams.from_dict(params.to_dict())
    assert restored.paragraphs == [p]


def test_paragraphs_default_none() -> None:
    assert HandwritingParams().paragraphs is None


def test_validate_allows_paragraphs_without_text(tmp_path: Path) -> None:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (10, 10), "white").save(bg)
    params = HandwritingParams(
        text="",
        paragraphs=[Paragraph("标题", align="center")],
        font_path=_font(),
        background_path=str(bg),
    )
    params.validate()  # 段落模式下 text 可为空