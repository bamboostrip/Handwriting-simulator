"""多页预览底图复用：同背景/尺寸命中、不同背景回退、像素逐页一致。"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from handwritesim.core import engine_fast
from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.models import HandwritingParams


def _font() -> str:
    for path in (r"C:\Windows\Fonts\simkai.ttf", r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        if os.path.exists(path):
            return path
    pytest.skip("未找到系统 CJK 字体")


def _long_params(tmp_path: Path) -> HandwritingParams:
    bg = tmp_path / "paper.png"
    Image.new("RGB", (420, 300), "white").save(bg)
    return HandwritingParams(
        font_path=_font(),
        background_path=str(bg),
        text="永国中一" * 120,  # 足够生成 10+ 页
        font_size=36,
        word_spacing=4,
        line_spacing=44,
        left_margin=20, right_margin=20, top_margin=20, bottom_margin=20,
        font_size_sigma=0, word_spacing_sigma=0, line_spacing_sigma=0,
        perturb_x_sigma=0, perturb_y_sigma=0, perturb_theta_sigma=0.0,
    )


def _render(params: HandwritingParams, seed: int = 17) -> tuple[list[np.ndarray], HandwritingEngine]:
    engine = HandwritingEngine(seed=seed)
    pages = list(engine.generate(params))
    return [np.asarray(p.convert("RGB")).copy() for p in pages], engine._impl  # type: ignore[attr-defined]


@pytest.fixture()
def no_cache(monkeypatch):
    monkeypatch.setattr(engine_fast, "_BG_CACHE_ENABLED", False)


def test_same_background_single_page_multipage_reuses_decode_pixel_identical(
    tmp_path: Path, monkeypatch
) -> None:
    params = _long_params(tmp_path)
    cached_pages, cached_engine = _render(params)
    assert len(cached_pages) >= 10, f"应至少 10 页，实际 {len(cached_pages)}"
    stats = cached_engine.background_cache_stats()
    assert stats["file_loads"] == 1, stats
    assert stats["resizes"] == 0, stats
    assert stats["cache_hits"] >= len(cached_pages), stats
    assert stats["entries"] >= 1

    # 关闭缓存回退旧路径（每页重新打开/转换）逐页逐像素对比。
    monkeypatch.setattr(engine_fast, "_BG_CACHE_ENABLED", False)
    uncached_pages, uncached_engine = _render(params)
    assert len(cached_pages) == len(uncached_pages)
    for i, (a, b) in enumerate(zip(cached_pages, uncached_pages)):
        assert np.array_equal(a, b), f"第 {i} 页像素变化"
    assert uncached_engine.background_cache_stats()["file_loads"] == 0


def test_background_pages_same_path_reused(tmp_path: Path) -> None:
    bg = tmp_path / "same.png"
    Image.new("RGB", (300, 200), "white").save(bg)
    params = _long_params(tmp_path)
    params.background_pages = [str(bg)] * 12
    params.text = "永国中一" * 100
    cached_pages, engine = _render(params)
    assert len(cached_pages) >= 10
    stats = engine.background_cache_stats()
    assert stats["file_loads"] == 1, stats
    assert stats["resizes"] == 0, stats
    assert stats["cache_hits"] >= len(cached_pages), stats


def test_different_backgrounds_and_sizes_match_uncached(tmp_path: Path, monkeypatch) -> None:
    bg0 = tmp_path / "p0.png"
    bg1 = tmp_path / "p1.png"
    bg2 = tmp_path / "p2.png"
    Image.new("RGB", (400, 300), (250, 250, 250)).save(bg0)
    Image.new("RGB", (500, 350), (235, 245, 255)).save(bg1)
    Image.new("RGB", (360, 260), (255, 245, 235)).save(bg2)
    params = _long_params(tmp_path)
    params.background_pages = [str(bg0), str(bg1), str(bg2)]
    params.background_path = str(bg0)
    params.text = "永国中一" * 60
    cached_pages, engine = _render(params)
    assert len(cached_pages) >= 3
    stats = engine.background_cache_stats()
    assert stats["file_loads"] == 3, stats  # 每种背景解码一次
    assert stats["resizes"] == 2, stats  # 第 2/3 页尺寸与首页不一致 -> 回退 LANCZOS
    # 每页都统一到首页尺寸
    assert all(p.shape == (300, 400, 3) for p in cached_pages)

    monkeypatch.setattr(engine_fast, "_BG_CACHE_ENABLED", False)
    uncached_pages, _ = _render(params)
    assert len(cached_pages) == len(uncached_pages)
    for a, b in zip(cached_pages, uncached_pages):
        assert np.array_equal(a, b)


def test_cache_invalidates_after_file_modification(tmp_path: Path) -> None:
    engine = HandwritingEngine(seed=1)
    bg = tmp_path / "mutating.png"
    Image.new("RGB", (80, 60), (255, 0, 0)).save(bg)
    params = HandwritingParams(font_path=_font(), background_path=str(bg), text="")
    # 用底层方法直接观察取页
    first = engine._impl._page_background(params, 0, (80, 60)).copy()  # type: ignore[attr-defined]
    assert first[0, 0].tolist() == [255, 0, 0]
    # 覆盖同路径文件并强制加 1 秒 mtime（避免文件系统时间戳粒度）
    Image.new("RGB", (80, 60), (0, 0, 255)).save(bg)
    st = os.stat(bg)
    os.utime(bg, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    second = engine._impl._page_background(params, 0, (80, 60)).copy()  # type: ignore[attr-defined]
    assert second[0, 0].tolist() == [0, 0, 255]
    stats = engine._impl.background_cache_stats()  # type: ignore[attr-defined]
    assert stats["file_loads"] == 2, stats


def test_cache_lru_is_bounded(tmp_path: Path) -> None:
    engine = HandwritingEngine(seed=1)
    paths: list[str] = []
    for i in range(12):
        p = tmp_path / f"b{i}.png"
        Image.new("RGB", (60, 40), (i * 10, 0, 0)).save(p)
        paths.append(str(p))
    params = HandwritingParams(font_path=_font(), background_path=paths[0], text="", background_pages=paths)
    for i in range(12):
        engine._impl._page_background(params, i, (60, 40))  # type: ignore[attr-defined]
    stats = engine._impl.background_cache_stats()  # type: ignore[attr-defined]
    assert stats["entries"] <= engine_fast._BG_CACHE_LIMIT == 8, stats


def test_clear_cache_keeps_pixel_identical(tmp_path: Path) -> None:
    params = _long_params(tmp_path)
    params.text = "永国中一" * 30
    engine = HandwritingEngine(seed=2)
    a = [np.asarray(p).copy() for p in engine.generate(params)]
    engine._impl.clear_background_cache()  # type: ignore[attr-defined]
    # 同一个 engine 实例重新生成：_rng 状态变化，因此新建同 seed engine 但使用已清空底层缓存的逻辑。
    engine2 = HandwritingEngine(seed=2)
    engine2._impl._bg_cache = {}  # type: ignore[attr-defined]
    engine2._impl._bg_cache_order = []  # type: ignore[attr-defined]
    b = [np.asarray(p).copy() for p in engine2.generate(params)]
    assert len(a) == len(b)
    for x, y in zip(a, b):
        assert np.array_equal(x, y)
