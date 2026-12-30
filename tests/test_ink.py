"""墨迹级后处理（ink.py）核心算法测试。"""

from __future__ import annotations

import numpy as np
import pytest

from handwritesim.core.ink import (
    InkLayer,
    apply_and_blend,
    blend_alpha,
    blend_alpha_at,
    effect_seed,
    ink_bands,
    ink_bbox,
    over_coverage,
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


# ---------------------------------------------------------------------------
# 稀疏混合与 RGBA 墨迹层（抗锯齿合成路径）
# ---------------------------------------------------------------------------
def test_blend_alpha_at_matches_dense_without_duplicates() -> None:
    rng = np.random.default_rng(0)
    bg = rng.integers(0, 256, (20, 30, 3), dtype=np.uint8)
    dense = np.zeros((20, 30), dtype=np.uint8)
    ys = np.array([1, 1, 4, 4, 9, 15, 15, 19])
    xs = np.array([2, 28, 3, 29, 10, 0, 29, 5])
    cov = np.array([255, 1, 128, 64, 200, 7, 99, 250], dtype=np.uint8)
    dense[ys, xs] = cov
    a = bg.copy()
    b = bg.copy()
    blend_alpha(dense, (10, 200, 30), a)
    blend_alpha_at(b, ys, xs, cov, (10, 200, 30))
    assert np.array_equal(a, b)


def test_blend_alpha_at_duplicate_positions_take_max_coverage() -> None:
    bg = np.full((4, 4, 3), 255, dtype=np.uint8)
    a = bg.copy()
    b = bg.copy()
    # 同一目标位置两次命中：先低后高 / 先高后低，结果都应是"高覆盖率"那一次
    blend_alpha_at(a, np.array([1, 1]), np.array([2, 2]), np.array([40, 200], dtype=np.uint8), (0, 0, 0))
    blend_alpha_at(b, np.array([1, 1]), np.array([2, 2]), np.array([200, 40], dtype=np.uint8), (0, 0, 0))
    assert np.array_equal(a, b)
    assert a[1, 2].tolist() == [(0 * 200 + 255 * 55 + 127) // 255] * 3
    # bool 掩码视为完全覆盖；0 覆盖率不触碰画布
    c = bg.copy()
    blend_alpha_at(c, np.array([3, 0]), np.array([3, 0]), np.array([True, False]), (9, 9, 9))
    assert c[3, 3].tolist() == [9, 9, 9] and c[0, 0].tolist() == [255, 255, 255]


def test_blend_alpha_at_validates_shapes() -> None:
    with pytest.raises(ValueError):
        blend_alpha_at(np.zeros((4, 4), dtype=np.uint8), np.array([0]), np.array([0]), np.array([1], dtype=np.uint8), (1, 2, 3))
    with pytest.raises(ValueError):
        blend_alpha_at(np.zeros((4, 4, 3), dtype=np.uint8), np.array([0, 1]), np.array([0]), np.array([1, 2], dtype=np.uint8), (1, 2, 3))
    with pytest.raises(TypeError):
        blend_alpha_at(np.zeros((4, 4, 3), dtype=np.uint8), np.array([0]), np.array([0]), np.array([1.0], dtype=np.float32), (1, 2, 3))


def test_over_coverage_matches_pil_blend_on_l_canvas() -> None:
    """over_coverage 必须与 PIL draw.bitmap 在 "L" 画布上的混合逐值一致（跨行重叠拼接依赖此性质）。"""
    from PIL import Image, ImageDraw

    for dst_v in (0, 1, 77, 128, 200, 254, 255):
        img = Image.new("L", (256, 1), dst_v)
        ImageDraw.Draw(img).bitmap((0, 0), Image.fromarray(np.arange(256, dtype=np.uint8)[None, :], "L"), fill=255)
        got = np.asarray(img, dtype=np.int64)[0]
        exp = over_coverage(np.full(256, dst_v, dtype=np.uint8), np.arange(256, dtype=np.uint8))
        assert np.array_equal(got, exp), f"dst={dst_v}"


def test_ink_layer_over_invariant_and_unpremultiply() -> None:
    rng = np.random.default_rng(1)
    bg = rng.integers(0, 256, (30, 40, 3), dtype=np.uint8)
    canvas = bg.copy()
    layer = InkLayer(canvas.shape[:2])
    assert layer.is_empty()
    for fill in [(0, 0, 0), (240, 240, 240), (200, 30, 90)]:
        ys = rng.integers(0, 30, 1500)
        xs = rng.integers(0, 40, 1500)
        cov = rng.integers(0, 256, 1500, dtype=np.uint8)
        blend_alpha_at(canvas, ys, xs, cov, fill, ink=layer)
    img = np.asarray(layer.to_image())
    assert img.shape == (30, 40, 4) and not layer.is_empty()
    a = img[..., 3:4].astype(np.int32)
    over = (img[..., :3].astype(np.int32) * a + bg.astype(np.int32) * (255 - a) + 127) // 255
    # 本例刻意制造极端重叠（~4500 次命中落在 1200 像素上，三层异色墨叠同一像素）：
    # 画布路径 3 步取整 + 墨迹层预乘 3 步 + 反预乘 1 步 + over 1 步，整数误差上界 ±2。
    # 真实文字渲染几乎不出现三层异色重叠，实测 ≤1（见 test_pdf_fidelity）。
    assert int(np.abs(over - canvas.astype(np.int32)).max()) <= 2
    # alpha=0 处 RGB 必须为 0（反预乘不残留底色）
    assert np.all(img[img[..., 3] == 0, :3] == 0)


def test_ink_layer_single_contributor_is_exact() -> None:
    """单贡献者像素：RGB 精确等于墨色，alpha 精确等于覆盖率；浅墨深底不丢。"""
    bg = np.full((10, 10, 3), 30, dtype=np.uint8)
    canvas = bg.copy()
    layer = InkLayer((10, 10))
    ys = np.arange(10)
    xs = np.arange(10)
    cov = np.arange(0, 250, 25, dtype=np.uint8)
    blend_alpha_at(canvas, ys, xs, cov, (240, 240, 240), ink=layer)
    img = np.asarray(layer.to_image())
    assert img[np.arange(10), np.arange(10), 3].tolist() == cov.tolist()
    assert np.all(img[np.arange(1, 10), np.arange(1, 10), :3] == 240), "有覆盖率的像素 RGB 精确等于墨色"
    assert np.all(img[0, 0, :3] == 0), "cov=0 处 RGB 为 0"
    assert canvas[0, 0].tolist() == [30, 30, 30]  # cov=0 不触碰
    # cov=225：画布按整数公式混合，而墨迹层保持纯墨色 + 覆盖率
    mixed = (240 * 225 + 30 * 30 + 127) // 255
    assert canvas[9, 9].tolist() == [mixed] * 3 and mixed == 215


def test_ink_layer_composite_dense_and_bounds() -> None:
    layer = InkLayer((8, 8))
    alpha = np.zeros((4, 4), dtype=np.uint8)
    alpha[1, 1] = 200
    layer.composite_dense(alpha, (1, 2, 3), ox=2, oy=2)
    assert layer.alpha[3, 3] == 200
    # 越界部分安全裁剪，负偏移只画可见部分
    layer.composite_dense(np.full((4, 4), 100, dtype=np.uint8), (9, 9, 9), ox=-2, oy=-2)
    assert layer.alpha[0, 0] == 100 and layer.alpha[1, 1] == 100
    layer.composite_dense(np.full((4, 4), 100, dtype=np.uint8), (9, 9, 9), ox=100, oy=100)
    with pytest.raises(ValueError):
        InkLayer((0, 5))
    with pytest.raises(IndexError):
        layer.composite_at(np.array([8]), np.array([0]), np.array([1], dtype=np.uint8), (0, 0, 0))


def test_ink_layer_light_ink_overlap_does_not_wrap_rgb() -> None:
    """浅色墨两次半覆盖叠加：预乘值不得超出 255*alpha，反预乘不能溢出回绕成 0。"""
    bg = np.full((4, 4, 3), 30, dtype=np.uint8)
    canvas = bg.copy()
    layer = InkLayer((4, 4))
    ys = np.array([1])
    xs = np.array([1])
    blend_alpha_at(canvas, ys, xs, np.array([127], dtype=np.uint8), (255, 255, 255), ink=layer)
    blend_alpha_at(canvas, ys, xs, np.array([254], dtype=np.uint8), (255, 255, 255), ink=layer)
    img = np.asarray(layer.to_image())
    assert int(img[1, 1, 3]) == 254
    assert img[1, 1, :3].tolist() == [255, 255, 255], "白墨重叠边缘不得回绕成黑色"
    # 页面与 over(墨迹层, 底图) 仍一致
    a = int(img[1, 1, 3])
    over = (img[1, 1, :3].astype(np.int32) * a + bg[1, 1].astype(np.int32) * (255 - a) + 127) // 255
    assert int(np.abs(over - canvas[1, 1].astype(np.int32)).max()) <= 1
