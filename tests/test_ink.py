"""墨迹级后处理（ink.py）核心算法测试。"""

from __future__ import annotations

import numpy as np
import pytest

from handwritesim.core.ink import (
    apply_and_blend,
    blend_alpha,
    effect_seed,
    ink_bands,
    ink_bbox,
    postprocess_alpha,
    warp_elastic,
)
from handwritesim.core.models import InkParams


def _style(**kwargs) -> InkParams:
    base = dict(
        enabled=True,
        elasticity=0.0,
        density_jitter=0.0,
        dry_brush_probability=0.0,
        dry_brush_min_opacity=0.6,
    )
    base.update(kwargs)
    return InkParams(**base)


def test_disabled_is_exact_passthrough_and_blend_formula() -> None:
    effects = InkParams()  # enabled=False
    alpha = np.zeros((8, 8), dtype=np.uint8)
    alpha[3, 4] = 255
    canvas = np.full((8, 8, 3), 255, dtype=np.uint8)
    apply_and_blend(alpha, effects, 36.0, (10, 20, 30), canvas, seed=1)
    assert canvas[3, 4].tolist() == [10, 20, 30]
    assert canvas[0, 0].tolist() == [255, 255, 255]

    # 半透明：整数四舍五入混合公式。
    canvas2 = np.full((4, 4, 3), 100, dtype=np.uint8)
    a = np.zeros((4, 4), dtype=np.uint8)
    a[1, 1] = 128
    blend_alpha(a, (200, 50, 0), canvas2)
    expect = [(200 * 128 + 100 * 127 + 127) // 255, (50 * 128 + 100 * 127 + 127) // 255, (0 + 100 * 127 + 127) // 255]
    assert canvas2[1, 1].tolist() == expect
    assert canvas2[0, 0].tolist() == [100, 100, 100]


def test_blend_alpha_offset_and_out_of_bounds_clipping() -> None:
    alpha = np.full((4, 4), 255, dtype=np.uint8)
    canvas = np.full((10, 10, 3), 255, dtype=np.uint8)
    blend_alpha(alpha, (1, 2, 3), canvas, ox=8, oy=8)
    assert canvas[8:10, 8:10, 0].tolist() == [[1, 1], [1, 1]]
    assert canvas[7, 7, 0] == 255
    # 负偏移只画可见部分
    canvas2 = np.full((10, 10, 3), 255, dtype=np.uint8)
    blend_alpha(alpha, (1, 2, 3), canvas2, ox=-2, oy=-2)
    assert canvas2[0:2, 0:2, 0].tolist() == [[1, 1], [1, 1]]
    assert canvas2[2, 2, 0] == 255
    # 完全在外不崩溃
    blend_alpha(alpha, (1, 2, 3), canvas2, ox=100, oy=-100)


def test_blend_alpha_validates_shapes() -> None:
    with pytest.raises(ValueError):
        blend_alpha(np.zeros((2, 2), dtype=np.uint8), (1, 2, 3), np.zeros((4, 4), dtype=np.uint8))
    with pytest.raises(TypeError):
        blend_alpha(np.zeros((2, 2), dtype=np.float32), (1, 2, 3), np.zeros((4, 4, 3), dtype=np.uint8))


def test_ink_bbox_and_bands_split_lines() -> None:
    alpha = np.zeros((10, 8), dtype=np.uint8)
    alpha[1:3, 2] = 255
    alpha[1:3, 5] = 255
    alpha[5:7, 2] = 255
    alpha[5:7, 5] = 255
    assert ink_bbox(alpha) == (2, 1, 6, 7)
    assert ink_bands(alpha) == [(2, 1, 6, 3), (2, 5, 6, 7)]
    assert ink_bbox(np.zeros((4, 4), dtype=np.uint8)) is None
    assert ink_bands(np.zeros((4, 4), dtype=np.uint8)) == []


def test_density_and_dry_brush_deterministic_and_bounds() -> None:
    w, h = 48, 20
    base_alpha = np.zeros((h, w), dtype=np.uint8)
    base_alpha[4:14, 4:40] = 255

    # 概率 0：不触发飞白；密度单独也可产生半透明。
    effects = _style(density_jitter=0.3, dry_brush_probability=0.0, dry_brush_min_opacity=0.3)
    a1 = postprocess_alpha(base_alpha, effects, 32.0, seed=42)
    a2 = postprocess_alpha(base_alpha, effects, 32.0, seed=42)
    assert np.array_equal(a1, a2), "同 seed 应确定"
    assert np.any((a1 > 0) & (a1 < 255)), "浓淡应产生半透明"
    # 概率 0 不应让 alpha 区域扩散/改变轮廓
    assert set(np.unique(a1)) <= set(np.unique(a1)) and np.all(a1[base_alpha == 0] == 0)

    # 概率 1：必触发（同 seed 确定），有更多低透明度纹理。
    eff1 = _style(dry_brush_probability=1.0, dry_brush_min_opacity=0.4)
    b1 = postprocess_alpha(base_alpha, eff1, 32.0, seed=7)
    b2 = postprocess_alpha(base_alpha, eff1, 32.0, seed=7)
    assert np.array_equal(b1, b2)
    assert np.any(b1 < 255) and np.any(b1 > 0)
    assert np.all(b1[base_alpha == 0] == 0)
    # 只设 min_opacity=1 时飞白不产生效果（is_active 也应为真当概率>0 且 min<1 才进入）。
    no_dry = _style(dry_brush_probability=1.0, dry_brush_min_opacity=1.0)
    assert no_dry.is_active() is False
    assert np.array_equal(postprocess_alpha(base_alpha, no_dry, 32.0, 7), base_alpha)


def test_density_changes_between_lines_and_is_seeded_per_band() -> None:
    alpha = np.zeros((48, 40), dtype=np.uint8)
    alpha[2:10, 4:36] = 255
    alpha[30:38, 4:36] = 255
    effects = _style(density_jitter=0.5)
    out = postprocess_alpha(alpha, effects, 28.0, seed=123)
    bands = ink_bands(alpha)
    assert len(bands) == 2
    b0 = out[bands[0][1]:bands[0][3], bands[0][0]:bands[0][2]]
    b1 = out[bands[1][1]:bands[1][3], bands[1][0]:bands[1][2]]
    assert b0.shape == b1.shape
    assert not np.array_equal(b0, b1), "不同行带应独立取相位"
    # 两带不应互相污染
    assert np.all(out[10:30] == 0)


def test_elasticity_moves_ink_but_keeps_it_local_and_deterministic() -> None:
    w = h = 64
    alpha = np.zeros((h, w), dtype=np.uint8)
    alpha[28:36, 28:36] = 255
    before = alpha.copy()
    canvas = np.full((h, w, 3), 255, dtype=np.uint8)
    effects = _style(elasticity=1.0)
    apply_and_blend(alpha, effects, 64.0, (0, 0, 0), canvas, seed=7)
    assert not np.array_equal(canvas[..., 0], np.where(before > 0, 0, 255))
    assert canvas[..., 0].min() == 0
    # 变形只在附近，远处保持白色
    assert np.all(canvas[:10, :, 0] == 255) and np.all(canvas[-10:, :, 0] == 255)
    canvas2 = np.full((h, w, 3), 255, dtype=np.uint8)
    apply_and_blend(alpha, effects, 64.0, (0, 0, 0), canvas2, seed=7)
    assert np.array_equal(canvas, canvas2)


def test_elasticity_strength_zero_no_change() -> None:
    alpha = np.zeros((20, 20), dtype=np.uint8)
    alpha[5:8, 5:8] = 255
    rng = np.random.default_rng(1)
    out = warp_elastic(alpha, ink_bbox(alpha), 20.0, 0.0, rng)
    assert np.array_equal(out, alpha)


def test_effect_seed_stable_tagged() -> None:
    a = effect_seed(123, "main", 0, 1)
    b = effect_seed(123, "main", 0, 1)
    c = effect_seed(123, "main", 1, 1)
    assert a == b and a != c
    assert 0 <= a < 2**64
    assert effect_seed("seed", "region", 2, 0) == effect_seed("seed", "region", 2, 0)


def test_empty_alpha_and_bad_shape() -> None:
    effects = _style(density_jitter=0.3, dry_brush_probability=1.0)
    canvas = np.full((5, 5, 3), 255, dtype=np.uint8)
    apply_and_blend(np.zeros((5, 5), dtype=np.uint8), effects, 20.0, (0, 0, 0), canvas, 1)
    assert np.all(canvas == 255)
    with pytest.raises(ValueError):
        postprocess_alpha(np.zeros((2, 2, 2), dtype=np.uint8), effects, 20.0, 1)
    with pytest.raises(TypeError):
        postprocess_alpha(np.zeros((4, 4), dtype=np.float32), effects, 20.0, 1)


def test_printed_paths_not_part_of_this_module() -> None:
    """模块只处理传入 alpha；打印体过滤由引擎负责，这里验证直通写法。"""
    alpha = np.zeros((6, 6), dtype=np.uint8)
    alpha[2, 2] = 255
    canvas = np.full((6, 6, 3), 250, dtype=np.uint8)
    blend_alpha(alpha, (51, 51, 51), canvas)
    assert canvas[2, 2].tolist() == [51, 51, 51]
    assert canvas[2, 3].tolist() == [250, 250, 250]
