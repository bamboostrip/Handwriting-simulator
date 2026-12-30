"""SDT 自定义轨迹包：解析、zip/目录、损坏包拒绝、栅格化确定性（不内置上游包）。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import numpy as np
import pytest

from handwritesim.core.sdt import (
    MAX_GLYPH_FILE_BYTES,
    SdtError,
    SdtStore,
    draw_capsule,
    fit_strokes,
    open_for_params,
    parse_npy_bytes,
    resample_stroke,
)
from handwritesim.core.models import HandwritingParams


def _npy_bytes(rows, cols: int = 5) -> bytes:
    arr = np.asarray(rows, dtype=np.float32)
    assert arr.shape[1] == cols
    buf = io.BytesIO()
    np.save(buf, arr, allow_pickle=False)
    return buf.getvalue()


def _make_store_dir(tmp_path: Path) -> Path:
    d = tmp_path / "pack"
    d.mkdir()
    rows = [
        [0.0, 0.0, 0.0, 0.0, 0.0],
        [50.0, 0.0, 0.0, 0.0, 0.0],
        [50.0, 0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 0.0, 1.0],
    ]
    (d / "4e00.npy").write_bytes(_npy_bytes(rows))
    rows2 = [
        [0.0, 0.0, 0.0, 0.0, 0.0],
        [30.0, 10.0, 0.0, 0.0, 0.0],
        [10.0, 30.0, 0.0, 0.0, 0.0],
        [20.0, -10.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0, 1.0],
    ]
    (d / "4e8c.npy").write_bytes(_npy_bytes(rows2))
    return d


def test_parse_npy_splits_strokes_and_honours_char_end() -> None:
    rows = [
        [1.0, 0.0, 0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0, 1.0, 0.0],
        [0.0, 1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0, 1.0],
        [5.0, 5.0, 0.0, 1.0, 1.0],
    ]
    strokes = parse_npy_bytes(_npy_bytes(rows))
    assert len(strokes) == 2
    assert strokes[0].tolist() == [[1.0, 0.0], [2.0, 0.0]]
    assert strokes[1].tolist() == [[2.0, 1.0]]


def test_parse_npy_accepts_four_columns_without_char_end() -> None:
    rows = [[1.0, 0.0, 0.0, 0.0], [1.0, 1.0, 0.0, 1.0], [0.0, 0.0, 0.0, 0.0]]
    strokes = parse_npy_bytes(_npy_bytes(rows, cols=4))
    assert len(strokes) == 2
    assert strokes[0].tolist() == [[1.0, 0.0], [2.0, 1.0]]
    assert strokes[1].tolist() == [[2.0, 1.0]]


def test_parse_npy_rejects_fortran_order() -> None:
    arr = np.asfortranarray(np.zeros((3, 4), dtype=np.float32))
    buf = io.BytesIO()
    np.save(buf, arr)
    with pytest.raises(SdtError, match="C 顺序"):
        parse_npy_bytes(buf.getvalue())


def test_parse_rejects_bad_npy_dtype_shape_and_truncated() -> None:
    with pytest.raises(SdtError):
        parse_npy_bytes(b"not a npy file")
    with pytest.raises(SdtError):
        parse_npy_bytes(b"")
    # float64 不支持
    buf = io.BytesIO()
    np.save(buf, np.zeros((2, 5), dtype=np.float64), allow_pickle=False)
    with pytest.raises(SdtError, match="float32"):
        parse_npy_bytes(buf.getvalue())
    # 列数不足
    buf = io.BytesIO()
    np.save(buf, np.zeros((2, 3), dtype=np.float32), allow_pickle=False)
    with pytest.raises(SdtError, match="列数不足"):
        parse_npy_bytes(buf.getvalue())
    # 二维以下
    buf = io.BytesIO()
    np.save(buf, np.zeros((5,), dtype=np.float32), allow_pickle=False)
    with pytest.raises(SdtError, match="二维"):
        parse_npy_bytes(buf.getvalue())


def test_directory_store_loads_and_renders_strokes(tmp_path: Path) -> None:
    store = SdtStore(_make_store_dir(tmp_path))
    assert store.contains("一")
    assert not store.contains("三")
    strokes = store.strokes("一")
    assert strokes is not None and len(strokes) == 1
    w, h = 120, 80
    mask = np.zeros((h, w), dtype=bool)
    rendered = store.rasterize_char("一", mask, 10.0, 20.0, 80.0, 40.0, 80.0)
    assert rendered is True
    assert mask.any()
    ys = np.flatnonzero(mask.any(axis=1))
    assert int(ys.max() - ys.min()) < 15, "横线轨迹应集中在字形框中部"
    # 未覆盖字符返回 False，不修改 mask
    mask2 = np.zeros((h, w), dtype=bool)
    assert store.rasterize_char("三", mask2, 0, 0, 80, 40, 80) is False
    assert not mask2.any()


def test_rasterize_is_deterministic(tmp_path: Path) -> None:
    store = SdtStore(_make_store_dir(tmp_path))
    w = h = 100
    a = np.zeros((h, w), dtype=bool)
    b = np.zeros((h, w), dtype=bool)
    assert store.rasterize_char("二", a, 5.0, 5.0, 80.0, 80.0, 80.0)
    assert store.rasterize_char("二", b, 5.0, 5.0, 80.0, 80.0, 80.0)
    assert a.any()
    assert np.array_equal(a, b)


def _capsule_reference(px: np.ndarray, py: np.ndarray, ax: float, ay: float, bx: float, by: float, r: float) -> np.ndarray:
    """独立复算像素中心到线段的距离与 1px 盒式滤波覆盖率（float32，与实现同精度）。"""
    dx, dy = bx - ax, by - ay
    len2 = dx * dx + dy * dy
    if len2 > 1e-6:
        t = np.clip(((px - ax) * dx + (py - ay) * dy) / len2, 0.0, 1.0)
    else:
        t = np.zeros_like(px)
    dist = np.hypot(px - (ax + t * dx), py - (ay + t * dy))
    return np.rint(np.clip((r + 0.5 - dist) * np.float32(255.0), 0.0, 255.0)).astype(np.int32)


@pytest.mark.parametrize(
    "segment, has_solid",
    [
        ((10.3, 12.7, 60.2, 30.9, 1.2), True),
        # 半径 0.5 的 1px 竖线恰压在两列像素之间：两列各 50%，没有完全覆盖的像素（能量守恒）
        ((5.0, 5.0, 5.0, 40.0, 0.5), False),
        ((20.0, 20.0, 21.0, 21.0, 3.0), True),
    ],
)
def test_draw_capsule_uint8_coverage_matches_bool_threshold(segment, has_solid) -> None:
    """uint8 掩码：覆盖率 ≥128 的像素集合与 bool 硬判定相同；边缘 1..254；值可独立复算。"""
    ax, ay, bx, by, r = segment
    h = w = 80
    m_bool = np.zeros((h, w), dtype=bool)
    m_u8 = np.zeros((h, w), dtype=np.uint8)
    draw_capsule(m_bool, ax, ay, bx, by, r)
    draw_capsule(m_u8, ax, ay, bx, by, r)
    assert m_bool.any()
    assert (int(m_u8.max()) == 255) if has_solid else (int(m_u8.max()) == 128), (
        f"r={r}: 最大覆盖率应为 {'255' if has_solid else '128（两列各半）'}，实际 {int(m_u8.max())}"
    )
    assert np.array_equal(m_u8 >= 128, m_bool), "半覆盖阈值必须与硬判定一致"
    partial = (m_u8 > 0) & (m_u8 < 255)
    assert partial.any(), "uint8 掩码应有半透明边缘"
    # 覆盖率 >0 的像素只能在硬判定集合外 1 像素内（包围盒 ±r+0.5 的设计依据）
    from scipy import ndimage

    assert not (m_u8 > 0)[~ndimage.binary_dilation(m_bool)].any()
    # 独立复算
    ys, xs = np.nonzero(m_u8)
    expect = _capsule_reference(xs.astype(np.float32) + np.float32(0.5), ys.astype(np.float32) + np.float32(0.5), ax, ay, bx, by, r)
    assert int(np.abs(m_u8[ys, xs].astype(np.int32) - expect).max()) <= 1


def test_draw_capsule_uint8_collinear_joint_does_not_darken() -> None:
    """相邻共线胶囊在关节处取 max：结果与一条整段胶囊一致，不会像 over 合成那样出现深环。"""
    two = np.zeros((40, 80), dtype=np.uint8)
    draw_capsule(two, 5.0, 20.0, 40.0, 20.0, 2.0)
    draw_capsule(two, 40.0, 20.0, 75.0, 20.0, 2.0)
    one = np.zeros((40, 80), dtype=np.uint8)
    draw_capsule(one, 5.0, 20.0, 75.0, 20.0, 2.0)
    assert int(np.abs(two.astype(np.int32) - one.astype(np.int32)).max()) <= 1
    # bool 掩码仍是 OR 语义
    two_b = np.zeros((40, 80), dtype=bool)
    draw_capsule(two_b, 5.0, 20.0, 40.0, 20.0, 2.0)
    draw_capsule(two_b, 40.0, 20.0, 75.0, 20.0, 2.0)
    one_b = np.zeros((40, 80), dtype=bool)
    draw_capsule(one_b, 5.0, 20.0, 75.0, 20.0, 2.0)
    assert np.array_equal(two_b, one_b) and np.array_equal(two >= 128, two_b)


def test_rasterize_char_uint8_mask_has_partial_edges_and_bool_stays_hard(tmp_path: Path) -> None:
    """rasterize_char 按 mask.dtype 分流：bool 硬边（旧版行为），uint8 覆盖率；两者阈值一致。"""
    store = SdtStore(_make_store_dir(tmp_path))
    h = w = 100
    m_bool = np.zeros((h, w), dtype=bool)
    m_u8 = np.zeros((h, w), dtype=np.uint8)
    assert store.rasterize_char("二", m_bool, 5.0, 5.0, 80.0, 80.0, 80.0)
    assert store.rasterize_char("二", m_u8, 5.0, 5.0, 80.0, 80.0, 80.0)
    assert m_bool.any() and m_u8.max() == 255
    assert ((m_u8 > 0) & (m_u8 < 255)).any(), "uint8 掩码应带半透明边缘"
    assert np.array_equal(m_u8 >= 128, m_bool), "多胶囊取 max / 取 OR 后阈值仍应一致"
    m_u8b = np.zeros((h, w), dtype=np.uint8)
    assert store.rasterize_char("二", m_u8b, 5.0, 5.0, 80.0, 80.0, 80.0)
    assert np.array_equal(m_u8, m_u8b), "uint8 路径同样确定"
    # 未覆盖字符不修改 uint8 掩码
    m3 = np.zeros((h, w), dtype=np.uint8)
    assert store.rasterize_char("三", m3, 0, 0, 80, 40, 80) is False
    assert not m3.any()


@pytest.mark.parametrize("chunk_elements", [None, 500])
def test_vectorized_stroke_coverage_matches_per_capsule_bitwise(monkeypatch, chunk_elements) -> None:
    """整条笔画向量化的 uint8 路径必须与逐胶囊 draw_capsule 逐位相同（含零长段、变宽、多块分块）。"""
    import handwritesim.core.sdt as sdt_module
    from handwritesim.core.sdt import _draw_stroke_coverage, draw_variable_stroke

    if chunk_elements is not None:
        # 极小预算：强制多块 + 每块局部包围盒的代码路径
        monkeypatch.setattr(sdt_module, "_COVERAGE_CHUNK_ELEMENTS", chunk_elements)
    rng = np.random.default_rng(0)
    for case, n in enumerate([2, 3, 5, 17, 40, 60, 120, 600]):
        pts = (np.cumsum(rng.normal(0.0, 1.5, (n, 2)), axis=0) + 30.0).astype(np.float32)
        if n > 4:
            pts[3] = pts[2]  # 零长段
        ws = rng.uniform(0.8, 3.0, n).astype(np.float32)
        offset = (float(rng.integers(-5, 6)), float(rng.integers(-5, 6)))
        per = np.zeros((90, 90), dtype=np.uint8)
        for i in range(n - 1):
            r = max((float(ws[i]) + float(ws[i + 1])) * 0.25, 0.5)
            draw_capsule(
                per,
                float(pts[i, 0]) + offset[0], float(pts[i, 1]) + offset[1],
                float(pts[i + 1, 0]) + offset[0], float(pts[i + 1, 1]) + offset[1],
                r,
            )
        vec = np.zeros((90, 90), dtype=np.uint8)
        _draw_stroke_coverage(vec, pts, ws, offset[0], offset[1])
        assert per.any(), f"case {case}: 参考实现应有墨"
        assert np.array_equal(per, vec), (
            f"case {case} (n={n}): 向量化与逐胶囊不一致，最大差 {int(np.abs(per.astype(int) - vec.astype(int)).max())}"
        )
        # 公开入口按 dtype 分流到同一实现
        via_public = np.zeros((90, 90), dtype=np.uint8)
        draw_variable_stroke(via_public, pts, ws, offset)
        assert np.array_equal(via_public, per)
    # 600 段的用例覆盖了分块循环（90×90 包围盒下块大小约 246）
    # 整条笔画完全在掩码外（无操作、不报错）与跨越边界（裁剪一致）
    pts = np.array([[200.0, 200.0], [260.0, 230.0], [300.0, 210.0]], dtype=np.float32)
    ws = np.array([2.0, 2.0, 2.0], dtype=np.float32)
    for offset, expect_ink in (((0.0, 0.0), False), ((-250.0, -180.0), True)):
        per = np.zeros((90, 90), dtype=np.uint8)
        vec = np.zeros((90, 90), dtype=np.uint8)
        for i in range(len(pts) - 1):
            r = max((float(ws[i]) + float(ws[i + 1])) * 0.25, 0.5)
            draw_capsule(per, float(pts[i, 0]) + offset[0], float(pts[i, 1]) + offset[1],
                         float(pts[i + 1, 0]) + offset[0], float(pts[i + 1, 1]) + offset[1], r)
        _draw_stroke_coverage(vec, pts, ws, offset[0], offset[1])
        assert np.array_equal(per, vec)
        assert bool(per.any()) is expect_ink


def test_vectorized_stroke_coverage_near_zero_segment_matches_per_capsule() -> None:
    """len2 落在 (0, 1e-6] 的极短段：逐胶囊令 t=0，向量化同样必须逐位一致。"""
    from handwritesim.core.sdt import _draw_stroke_coverage

    rng = np.random.default_rng(5)
    for _ in range(30):
        base = rng.uniform(15, 70, 2).astype(np.float32)
        d = rng.normal(0, 1, 2).astype(np.float32)
        d = d / np.linalg.norm(d) * np.float32(5e-4)
        pts = np.array([base, base + d, base + d + np.array([6.0, 4.0], dtype=np.float32)], dtype=np.float32)
        ws = np.array([2.0, 2.0, 2.0], dtype=np.float32)
        per = np.zeros((90, 90), dtype=np.uint8)
        for i in range(len(pts) - 1):
            r = max((float(ws[i]) + float(ws[i + 1])) * 0.25, 0.5)
            draw_capsule(per, float(pts[i, 0]), float(pts[i, 1]),
                         float(pts[i + 1, 0]), float(pts[i + 1, 1]), r)
        vec = np.zeros((90, 90), dtype=np.uint8)
        _draw_stroke_coverage(vec, pts, ws, 0.0, 0.0)
        assert np.array_equal(per, vec)
def test_zip_store_reads_coords_prefixed_entries(tmp_path: Path) -> None:
    dirp = tmp_path / "packdir"
    dirp.mkdir()
    store_dir = dirp / "4e00.npy"
    rows = [[0.0, 0.0, 0.0, 0.0, 0.0], [50.0, 0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 0.0, 1.0]]
    store_dir.write_bytes(_npy_bytes(rows))
    zip_path = tmp_path / "pack.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("coords/4e00.npy", _npy_bytes(rows))
        zf.writestr("readme.txt", "not a glyph")
    store = SdtStore.open(zip_path)
    assert store.contains("一")
    strokes = store.strokes("一")
    assert strokes is not None and len(strokes) == 1 and strokes[0].shape == (2, 2)
    mask = np.zeros((80, 100), dtype=bool)
    assert store.rasterize_char("一", mask, 5, 5, 80, 50, 70)
    assert mask.any()
    store.close()


def test_bad_or_empty_packs_are_rejected(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(SdtError, match="没有找到"):
        SdtStore(empty)
    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"not a zip")
    with pytest.raises(SdtError, match="读取 SDT 轨迹包失败"):
        SdtStore(bad_zip)
    with pytest.raises(SdtError, match="不存在"):
        SdtStore(tmp_path / "missing.zip")
    # 空 zip
    empty_zip = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty_zip, "w") as zf:
        zf.writestr("readme.txt", "x")
    with pytest.raises(SdtError, match="没有找到"):
        SdtStore(empty_zip)


def test_sdt_error_is_a_validation_error_for_cli_exit_code(tmp_path: Path) -> None:
    bad = tmp_path / "broken.zip"
    bad.write_bytes(b"not a zip")
    assert issubclass(SdtError, HandwritingParams.ValidationError)
    with pytest.raises(HandwritingParams.ValidationError):
        SdtStore(bad)


def test_corrupt_glyph_in_store_falls_back_without_crash(tmp_path: Path) -> None:
    d = tmp_path / "corrupt"
    d.mkdir()
    (d / "4e00.npy").write_bytes(b"broken")
    store = SdtStore(d)
    assert store.contains("一")
    assert store.strokes("一") is None
    mask = np.zeros((20, 20), dtype=bool)
    assert store.rasterize_char("一", mask, 0, 0, 20, 20, 20) is False


def test_oversized_glyph_file_is_ignored(tmp_path: Path) -> None:
    d = tmp_path / "big"
    d.mkdir()
    good = _npy_bytes([[0, 0, 0, 1, 1.0]])
    (d / "4e8c.npy").write_bytes(good)
    (d / "4e00.npy").write_bytes(b"\0" * (MAX_GLYPH_FILE_BYTES + 1))
    store = SdtStore(d)
    assert store.strokes("一") is None
    # 合法小字形仍可加载
    assert store.strokes("二") is not None


def test_coords_subdirectory_is_scanned(tmp_path: Path) -> None:
    root = tmp_path / "root"
    coords = root / "coords"
    coords.mkdir(parents=True)
    rows = [[0.0, 0.0, 0.0, 1.0, 1.0]]
    rows = [[0.0, 0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0, 1.0]]
    (coords / "4e00.npy").write_bytes(_npy_bytes(rows))
    store = SdtStore(root)
    assert store.contains("一")
    strokes = store.strokes("一")
    assert strokes is not None and strokes[0].shape == (1, 2)


def test_open_for_params_disabled_none_and_empty_path_uses_bundled_pack(tmp_path: Path, monkeypatch) -> None:
    assert open_for_params(HandwritingParams(sdt_enabled=False)) is None
    # 空路径默认使用便携包随附的 assets/sdt_trajectories.zip。
    bundled = open_for_params(HandwritingParams(sdt_enabled=True, sdt_pack_path=""))
    assert bundled is not None and bundled.contains("一") and bundled.contains("永")
    assert len(bundled.strokes("永") or []) == 4
    d = _make_store_dir(tmp_path)
    store = open_for_params(HandwritingParams(sdt_enabled=True, sdt_pack_path=str(d)))
    assert store is not None and store.contains("一")
    with pytest.raises(SdtError, match="不存在"):
        open_for_params(HandwritingParams(sdt_enabled=True, sdt_pack_path=str(tmp_path / "no.zip")))
    # 单文件 exe 不带 assets/ 时没有内置包，必须明确报错而不是静默回退字体。
    monkeypatch.setattr("handwritesim.core.paths.bundled_sdt_pack_path", lambda: "")
    with pytest.raises(SdtError, match="未找到内置 SDT 轨迹包"):
        open_for_params(HandwritingParams(sdt_enabled=True, sdt_pack_path=""))


def test_model_validation_accepts_bundled_pack_and_reports_missing_bundle(monkeypatch) -> None:
    from handwritesim.core.paths import bundled_sdt_pack_path

    path = Path(bundled_sdt_pack_path())
    assert path.is_file() and path.name == "sdt_trajectories.zip"
    params = HandwritingParams(sdt_enabled=True, sdt_pack_path="")
    # 校验启用 SDT 所需的背景；使用仓库自带背景避免依赖临时文件。
    params.background_path = str(Path(__file__).resolve().parent.parent / "backgrounds" / "红作文 格子.webp")
    params.validate(require_text=False)
    monkeypatch.setattr("handwritesim.core.paths.bundled_sdt_pack_path", lambda: "")
    with pytest.raises(HandwritingParams.ValidationError, match="未找到内置 SDT 轨迹包"):
        params.validate(require_text=False)


def test_extreme_finite_trajectory_does_not_overflow_or_hang_resample() -> None:
    strokes = [np.asarray([[3.2e38, 0.0], [-3.2e38, 0.0]], dtype=np.float32)]
    fitted = fit_strokes(strokes, 30.0, 30.0, 0.1)
    for stroke in fitted:
        assert np.isfinite(stroke).all()
    # 非有限输入直接返回，不进入以 inf 为弧长终点的死循环。
    pts = np.asarray([[0.0, 0.0], [np.inf, 1.0]], dtype=np.float32)
    out = resample_stroke(pts, 1.0)
    assert out.shape[1] == 2
