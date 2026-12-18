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
