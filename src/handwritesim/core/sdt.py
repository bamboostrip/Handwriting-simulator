"""SDT 轨迹核心：读取每字一个 ``.npy`` 的自定义轨迹包并栅格化成字迹掩码。

对齐 Rust v0.6.3 ``core::sdt`` 的数据格式与绘制风格：

- 自定义包可以是 zip 或目录；zip 内允许 ``coords/`` 前缀；
- 每个 ``<小写十六进制码点>.npy`` 是 float32、C 顺序、二维 ``(N, 4..)``：
  前两列为相对 dx/dy 增量，第 4 列（下标 3）= 笔画结束，第 5 列（可选，下标 4）=
  整字结束；
- 轨迹只替换手写汉字的字形栅格化，未覆盖字符由引擎回退字体轮廓；打印体不走这里。

**轨迹包来源**：便携版随附 ``assets/sdt_trajectories.zip``；``sdt_pack_path``
为空时自动使用资产根目录中的该包，也可显式指定自定义 zip 或目录。单独运行
未携带 assets/ 的 exe 时没有内置包，启用且未指定自定义包会明确报错。
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .models import HandwritingParams
from .paths import resolve_sdt_pack_path

MAX_GLYPH_FILE_BYTES = 8 * 1024 * 1024
MAX_PACK_ENTRIES = 20000
MAX_PACK_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
GLYPH_CACHE_LIMIT = 4096


class SdtError(HandwritingParams.ValidationError):
    """SDT 轨迹包缺失、损坏或格式不受支持（按参数校验错误处理退出码）。"""


@dataclass
class SdtStyle:
    stroke_width: float = 16.0
    coordinate_jitter: float = 0.6
    jitter_correlation: float = 10.0
    width_jitter: float = 0.15
    taper: float = 0.30
    rotation_sigma_deg: float = 0.45


def _char_from_npy_name(name: str) -> str | None:
    lower = name.lower()
    if not lower.endswith(".npy"):
        return None
    stem = lower[:-4]
    if not stem or len(stem) > 6 or any(ch not in "0123456789abcdef" for ch in stem):
        return None
    try:
        code = int(stem, 16)
        ch = chr(code)
    except (ValueError, OverflowError):
        return None
    # 拒绝代理项/控制字符，避免奇怪的索引键。
    if 0xD800 <= code <= 0xDFFF or code == 0:
        return None
    return ch


def _validate_npy_array(arr: Any) -> np.ndarray:
    if not isinstance(arr, np.ndarray):
        raise SdtError("轨迹不是有效的 npy 数组")
    if arr.dtype != np.float32:
        raise SdtError(f"不支持的 npy dtype：{arr.dtype}（只支持 float32）")
    if arr.ndim != 2:
        raise SdtError(f"npy 轨迹必须是二维数组（当前 shape={arr.shape}）")
    if not arr.flags["C_CONTIGUOUS"]:
        raise SdtError("npy 轨迹只支持 C 顺序（不支持 Fortran order）")
    if arr.shape[1] < 4:
        raise SdtError(f"npy 轨迹列数不足 4（当前 {arr.shape[1]}）")
    if arr.shape[0] > MAX_GLYPH_FILE_BYTES // (arr.shape[1] * 4) + 1:
        raise SdtError("npy 轨迹行数异常")
    return arr


def parse_npy_bytes(data: bytes) -> list[np.ndarray]:
    """解析 ``.npy`` 字节为绝对坐标笔画列表；失败抛 SdtError。"""
    if not data:
        raise SdtError("轨迹文件为空")
    try:
        arr = np.load(io.BytesIO(data), allow_pickle=False)
    except Exception as exc:  # noqa: BLE001
        raise SdtError(f"解析 npy 失败：{exc}") from exc
    arr = _validate_npy_array(arr)
    x = 0.0
    y = 0.0
    strokes: list[np.ndarray] = []
    current: list[tuple[float, float]] = []
    cols = arr.shape[1]
    for row in arr:
        x += float(row[0])
        y += float(row[1])
        stroke_end = float(row[3]) == 1.0
        char_end = cols > 4 and float(row[4]) == 1.0
        if char_end:
            break
        current.append((x, y))
        if stroke_end and current:
            strokes.append(np.asarray(current, dtype=np.float32))
            current = []
    if current:
        strokes.append(np.asarray(current, dtype=np.float32))
    return strokes


def fit_strokes(strokes: list[np.ndarray], width: float, height: float, pad_ratio: float) -> list[np.ndarray]:
    """把整字轨迹按包围盒等比缩放、居中放进字形框。"""
    if not strokes:
        return []
    all_pts = np.concatenate([np.asarray(s, dtype=np.float32).reshape(-1, 2) for s in strokes], axis=0)
    if all_pts.size == 0 or not np.isfinite(all_pts).all():
        return []
    min_x = float(all_pts[:, 0].min())
    min_y = float(all_pts[:, 1].min())
    max_x = float(all_pts[:, 0].max())
    max_y = float(all_pts[:, 1].max())
    ex = max(max_x - min_x, 1e-4)
    ey = max(max_y - min_y, 1e-4)
    pad_x = max(width * pad_ratio, 0.5)
    pad_y = max(height * pad_ratio, 0.5)
    scale = min(max(width - 2.0 * pad_x, 1.0) / ex, max(height - 2.0 * pad_y, 1.0) / ey)
    if not math.isfinite(scale) or scale <= 0.0:
        return []
    used_x = ex * scale
    used_y = ey * scale
    off_x = (width - used_x) * 0.5
    off_y = (height - used_y) * 0.5
    fitted: list[np.ndarray] = []
    for stroke in strokes:
        # 中间运算用 float64：两个 float32 极值相减可能超出 float32 上限，
        # 若直接写回 float32 会溢出为 inf，后续重采样按 inf 弧长循环永不前进。
        pts = np.asarray(stroke, dtype=np.float64).reshape(-1, 2)
        out = np.empty_like(pts)
        out[:, 0] = (pts[:, 0] - min_x) * scale + off_x
        out[:, 1] = (pts[:, 1] - min_y) * scale + off_y
        if not np.isfinite(out).all():
            return []
        as32 = out.astype(np.float32)
        if not np.isfinite(as32).all():
            return []
        fitted.append(as32)
    return fitted


def resample_stroke(points: np.ndarray, spacing: float) -> np.ndarray:
    """按弧长等距重采样，保留首尾点（对应 Rust ``resample_stroke``）。"""
    pts = np.asarray(points, dtype=np.float32).reshape(-1, 2)
    if len(pts) <= 1:
        return pts.copy()
    if not np.isfinite(pts).all():
        # 非有限输入无法定义弧长；原样返回而不是进入 inf 步进死循环。
        return pts.copy()
    clean: list[tuple[float, float]] = []
    for x, y in pts:
        if clean:
            dx = float(x) - clean[-1][0]
            dy = float(y) - clean[-1][1]
            if dx * dx + dy * dy <= 1e-10:
                continue
        clean.append((float(x), float(y)))
    if len(clean) <= 1:
        return np.asarray(clean, dtype=np.float32)
    dist = [0.0]
    for i in range(1, len(clean)):
        dx = clean[i][0] - clean[i - 1][0]
        dy = clean[i][1] - clean[i - 1][1]
        dist.append(dist[-1] + math.hypot(dx, dy))
    total = dist[-1]
    if not math.isfinite(total):
        return np.asarray([clean[0]], dtype=np.float32)
    if total <= 1e-5:
        return np.asarray([clean[0]], dtype=np.float32)
    step = float(spacing)
    if not math.isfinite(step) or step <= 0.0:
        step = 0.1
    else:
        step = max(step, 0.1)
    out: list[tuple[float, float]] = []
    seg = 0
    s = 0.0
    while s < total:
        while seg + 2 < len(dist) and dist[seg + 1] < s:
            seg += 1
        d0 = dist[seg]
        d1 = dist[seg + 1]
        t = min(1.0, max(0.0, (s - d0) / (d1 - d0))) if d1 > d0 else 0.0
        out.append((clean[seg][0] + (clean[seg + 1][0] - clean[seg][0]) * t,
                    clean[seg][1] + (clean[seg + 1][1] - clean[seg][1]) * t))
        next_s = s + step
        if next_s <= s or not math.isfinite(next_s):
            break
        s = next_s
    last = clean[-1]
    if not out or math.hypot(out[-1][0] - last[0], out[-1][1] - last[1]) > 1e-4:
        out.append(last)
    return np.asarray(out, dtype=np.float32)


def smooth_noise(rng: np.random.Generator, count: int, sigma: float, correlation: float) -> np.ndarray:
    if count <= 0:
        return np.zeros(0, dtype=np.float32)
    if sigma <= 0.0:
        return np.zeros(count, dtype=np.float32)
    correlation = max(float(correlation), 1.0)
    span = max(count - 1, 1)
    knot_count = max(int(math.ceil(span / correlation)) + 1, 3)
    values = rng.normal(0.0, float(sigma), knot_count).astype(np.float32)
    out = np.empty(count, dtype=np.float32)
    for i in range(count):
        pos = i * (knot_count - 1) / span if count > 1 else 0.0
        i0 = min(int(math.floor(pos)), knot_count - 1)
        i1 = min(i0 + 1, knot_count - 1)
        t = pos - i0
        out[i] = values[i0] * (1.0 - t) + values[i1] * t
    return out


def glyph_seed(ch: str, em: float, left: float, top: float) -> int:
    """稳定字形随机种子（不依赖 Rust DefaultHasher 的具体值，只保证可复现）。"""
    h = hashlib.blake2b(digest_size=8)
    h.update(b"sdt")
    h.update(ch.encode("utf-8"))
    for v in (float(em), float(left), float(top)):
        h.update(struct.pack("<f", float(v)))
    return int.from_bytes(h.digest(), "little")


def draw_capsule(
    mask: np.ndarray,
    ax: float,
    ay: float,
    bx: float,
    by: float,
    radius: float,
) -> None:
    """把以 a-b 为轴线、半径 r 的胶囊并入 ``mask``（就地修改）。

    - ``mask`` 为 **bool**：按像素中心（``+0.5``）做硬判定 ``dist <= r``，与旧版逐像素一致；
    - ``mask`` 为 **uint8**：按 1 像素盒式滤波写入覆盖率 ``(r + 0.5 - dist) * 255``（钳制到
      0..255），笔画边缘得到一圈半透明过渡。同一像素被多个胶囊覆盖时取**最大值**——
      相邻笔段的圆头在关节处必然重叠，取 max 才能保持笔画粗细均匀（over 合成会让
      每个关节出现一圈更深的环）。

    包围盒按 ``± r + 0.5`` 取整，恰好覆盖所有覆盖率 > 0 的像素中心。
    """
    height, width = mask.shape[:2]
    r = float(radius)
    if width == 0 or height == 0 or not math.isfinite(r):
        return
    min_x = max(0, int(math.floor(min(ax, bx) - r - 0.5)))
    min_y = max(0, int(math.floor(min(ay, by) - r - 0.5)))
    max_x = min(width - 1, int(math.ceil(max(ax, bx) + r + 0.5)))
    max_y = min(height - 1, int(math.ceil(max(ay, by) + r + 0.5)))
    if max_x < min_x or max_y < min_y:
        return
    ys = np.arange(min_y, max_y + 1, dtype=np.float32) + 0.5
    xs = np.arange(min_x, max_x + 1, dtype=np.float32) + 0.5
    px, py = np.meshgrid(xs, ys)
    dx, dy = bx - ax, by - ay
    len2 = dx * dx + dy * dy
    if len2 > 1e-6:
        t = np.clip(((px - ax) * dx + (py - ay) * dy) / len2, 0.0, 1.0)
    else:
        t = np.zeros_like(px)
    qx = ax + t * dx
    qy = ay + t * dy
    ddx = px - qx
    ddy = py - qy
    dist2 = ddx * ddx + ddy * ddy
    window = mask[min_y : max_y + 1, min_x : max_x + 1]
    if window.dtype == np.bool_:
        window |= dist2 <= r * r
        return
    coverage = np.rint(np.clip((r + 0.5 - np.sqrt(dist2)) * 255.0, 0.0, 255.0))
    np.maximum(window, coverage.astype(window.dtype, copy=False), out=window)


# 向量化覆盖率路径每个分块的临时数组 ``(块段数, 高, 宽)`` 的元素上限（约 8 MB / float32 临时）
_COVERAGE_CHUNK_ELEMENTS = 2_000_000


def _draw_stroke_coverage(
    mask: np.ndarray,
    pts: np.ndarray,
    ws: np.ndarray,
    ox: float,
    oy: float,
) -> None:
    """uint8 覆盖率路径：把整条笔画的所有分段**按块向量化**，而不是逐胶囊调用 numpy。

    与逐胶囊 :func:`draw_capsule` 在数学上完全相同（每个分段各自
    ``rint(clip((r+0.5-dist)·255))`` 后对所有分段取 max；胶囊包围盒外的覆盖率恒为 0，
    不影响 max），算术语义也逐位镜像：分段参数先按 Python float（float64）计算再转
    float32 数组，与逐胶囊路径里弱标量在 float32 数组运算中的提升规则一致，因此结果
    逐像素相同。区别只在开销：笔画按 ``em/80`` 重采样，一条笔画有数百个只有几像素
    大小的胶囊，逐胶囊时 numpy 每次调用的固定开销占主导；这里把数百次调用摊成几次。
    零长段（``len2 <= 1e-6``）的分子恒为 0，除以 1 后 ``t=0``，与逐胶囊的 ``zeros_like``
    等价，只需防除零。

    分段按块处理，每块只在**自己的局部包围盒**上计算：常规字号下整条笔画就是一个块、
    一次算完；超大字号（包围盒很大）时块变小，但连续分段在空间上相邻，局部窗口同样
    很小，不会退化成"每次一段却算整个字形包围盒"。块大小按整条笔画包围盒估算，
    使 ``(块段数, 高, 宽)`` 临时数组不超过 ``_COVERAGE_CHUNK_ELEMENTS``。
    """
    height, width = mask.shape
    ax64 = pts[:-1, 0].astype(np.float64) + float(ox)
    ay64 = pts[:-1, 1].astype(np.float64) + float(oy)
    bx64 = pts[1:, 0].astype(np.float64) + float(ox)
    by64 = pts[1:, 1].astype(np.float64) + float(oy)
    r64 = np.maximum((ws[:-1].astype(np.float64) + ws[1:].astype(np.float64)) * 0.25, 0.5)
    # 进入数组运算前转 float32（镜像弱标量在 float32 数组运算中的提升）
    ax = ax64.astype(np.float32)[:, None, None]
    ay = ay64.astype(np.float32)[:, None, None]
    dx32 = (bx64 - ax64).astype(np.float32)
    dy32 = (by64 - ay64).astype(np.float32)
    len2_64 = (bx64 - ax64) * (bx64 - ax64) + (by64 - ay64) * (by64 - ay64)
    zero_len = len2_64 <= 1e-6
    # 逐胶囊实现对 len2 <= 1e-6 直接令 t=0（不除以 len2）；这里把 dx/dy 置零后
    # 分子恒为 0，t=0，二者逐位一致（仅把 len2 换成 1 时极小非零段分子并不为 0）。
    dx32[zero_len] = 0.0
    dy32[zero_len] = 0.0
    dx = dx32[:, None, None]
    dy = dy32[:, None, None]
    len2 = np.where(zero_len, 1.0, len2_64).astype(np.float32)[:, None, None]
    r_lim = (r64 + 0.5).astype(np.float32)[:, None, None]

    n = ax.shape[0]
    stroke_pad = float(r64.max()) + 0.5
    stroke_w = min(width, int(math.ceil(float(max(ax64.max(), bx64.max())) + stroke_pad))) - max(
        0, int(math.floor(float(min(ax64.min(), bx64.min())) - stroke_pad))
    ) + 1
    stroke_h = min(height, int(math.ceil(float(max(ay64.max(), by64.max())) + stroke_pad))) - max(
        0, int(math.floor(float(min(ay64.min(), by64.min())) - stroke_pad))
    ) + 1
    stroke_area = max(1, stroke_w * stroke_h)
    chunk = int(max(1, min(n, _COVERAGE_CHUNK_ELEMENTS // stroke_area)))
    for start in range(0, n, chunk):
        sl = slice(start, start + chunk)
        # 该块的局部包围盒：取整规则与 draw_capsule 一致（半径按块内最大值，是其各胶囊包围盒的超集）
        pad = float(r64[sl].max()) + 0.5
        min_x = max(0, int(math.floor(float(min(ax64[sl].min(), bx64[sl].min())) - pad)))
        min_y = max(0, int(math.floor(float(min(ay64[sl].min(), by64[sl].min())) - pad)))
        max_x = min(width - 1, int(math.ceil(float(max(ax64[sl].max(), bx64[sl].max())) + pad)))
        max_y = min(height - 1, int(math.ceil(float(max(ay64[sl].max(), by64[sl].max())) + pad)))
        if max_x < min_x or max_y < min_y:
            continue
        px = (np.arange(min_x, max_x + 1, dtype=np.float32) + np.float32(0.5))[None, None, :]
        py = (np.arange(min_y, max_y + 1, dtype=np.float32) + np.float32(0.5))[None, :, None]
        t = ((px - ax[sl]) * dx[sl] + (py - ay[sl]) * dy[sl]) / len2[sl]
        np.clip(t, 0.0, 1.0, out=t)
        ddx = px - (ax[sl] + t * dx[sl])
        ddy = py - (ay[sl] + t * dy[sl])
        dist = np.sqrt(ddx * ddx + ddy * ddy)
        cov = (r_lim[sl] - dist) * np.float32(255.0)
        np.clip(cov, 0.0, 255.0, out=cov)
        np.rint(cov, out=cov)
        window = mask[min_y : max_y + 1, min_x : max_x + 1]
        np.maximum(window, cov.max(axis=0), out=window, casting="unsafe")


def draw_variable_stroke(
    mask: np.ndarray,
    points: np.ndarray,
    widths: np.ndarray,
    offset: tuple[float, float],
) -> None:
    pts = np.asarray(points, dtype=np.float32).reshape(-1, 2)
    ws = np.asarray(widths, dtype=np.float32).reshape(-1)
    if len(pts) == 0:
        return
    ox, oy = offset
    if len(pts) == 1:
        draw_capsule(mask, pts[0, 0] + ox, pts[0, 1] + oy, pts[0, 0] + ox, pts[0, 1] + oy,
                     max(float(ws[0]) * 0.5, 0.5))
        return
    if mask.dtype != np.bool_:
        _draw_stroke_coverage(mask, pts, ws, float(ox), float(oy))
        return
    # bool 掩码：逐胶囊硬判定（旧路径，逐像素不变）
    for i in range(len(pts) - 1):
        r = max((float(ws[i]) + float(ws[i + 1])) * 0.25, 0.5)
        draw_capsule(
            mask,
            float(pts[i, 0]) + ox,
            float(pts[i, 1]) + oy,
            float(pts[i + 1, 0]) + ox,
            float(pts[i + 1, 1]) + oy,
            r,
        )


class SdtStore:
    """一个自定义轨迹包（zip 或目录）及按需字形缓存。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.style = SdtStyle()
        self._glyph_cache: dict[str, list[np.ndarray] | None] = {}
        self._zip: zipfile.ZipFile | None = None
        self._dir_index: dict[str, Path] = {}
        self._zip_index: dict[str, str] = {}
        if not self.path.exists():
            raise SdtError(f"SDT 轨迹包不存在：{self.path}")
        if self.path.is_dir():
            self._open_dir(self.path)
        else:
            self._open_zip(self.path)

    @classmethod
    def open(cls, path: str | Path) -> "SdtStore":
        return cls(path)

    def _open_dir(self, root: Path) -> None:
        index: dict[str, Path] = {}
        for scan in (root, root / "coords"):
            if not scan.is_dir():
                continue
            try:
                entries = list(os.scandir(scan))
            except OSError as exc:
                raise SdtError(f"读取 SDT 轨迹目录失败 {scan}：{exc}") from exc
            for entry in entries:
                if not entry.is_file() or not entry.name.lower().endswith(".npy"):
                    continue
                ch = _char_from_npy_name(entry.name)
                if ch is not None and ch not in index:
                    try:
                        size = entry.stat().st_size
                    except OSError:
                        continue
                    if size <= MAX_GLYPH_FILE_BYTES:
                        index[ch] = Path(entry.path)
        if not index:
            raise SdtError(f"SDT 轨迹目录里没有找到 <码点>.npy 轨迹文件：{root}")
        self._dir_index = index

    def _open_zip(self, path: Path) -> None:
        try:
            archive = zipfile.ZipFile(path, "r")
        except (zipfile.BadZipFile, OSError) as exc:
            raise SdtError(f"读取 SDT 轨迹包失败 {path}：{exc}") from exc
        index: dict[str, str] = {}
        total = 0
        infos = archive.infolist()
        if len(infos) > MAX_PACK_ENTRIES:
            archive.close()
            raise SdtError("SDT 轨迹包条目过多")
        for info in infos:
            if info.is_dir():
                continue
            total += int(info.file_size)
            if total > MAX_PACK_UNCOMPRESSED_BYTES:
                archive.close()
                raise SdtError("SDT 轨迹包解压后体积超过限制")
            if not info.filename.lower().endswith(".npy"):
                continue
            base = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
            ch = _char_from_npy_name(base)
            if ch is None:
                continue
            if info.file_size > MAX_GLYPH_FILE_BYTES:
                continue
            index[ch] = info.filename
        if not index:
            archive.close()
            raise SdtError(f"SDT 轨迹包里没有找到 <码点>.npy 轨迹文件：{path}")
        self._zip = archive
        self._zip_index = index

    def close(self) -> None:
        if self._zip is not None:
            try:
                self._zip.close()
            finally:
                self._zip = None

    def __del__(self) -> None:  # pragma: no cover - 解释器退出容错
        try:
            self.close()
        except Exception:
            pass

    def contains(self, ch: str) -> bool:
        return ch in self._dir_index or ch in self._zip_index

    def _read_bytes(self, ch: str) -> bytes | None:
        if ch in self._dir_index:
            p = self._dir_index[ch]
            try:
                if p.stat().st_size > MAX_GLYPH_FILE_BYTES:
                    return None
                return p.read_bytes()
            except OSError:
                return None
        name = self._zip_index.get(ch)
        if name is None or self._zip is None:
            return None
        try:
            info = self._zip.getinfo(name)
            if info.file_size > MAX_GLYPH_FILE_BYTES:
                return None
            with self._zip.open(info, "r") as fh:
                data = fh.read(MAX_GLYPH_FILE_BYTES + 1)
            if len(data) > MAX_GLYPH_FILE_BYTES:
                return None
            return data
        except Exception:
            # 损坏的 deflate 流可能抛 zlib.error/EOFError 等，不在上述常见异常内；
            # 单字轨迹读取失败必须回退字体，不能让整次渲染崩掉。
            return None

    def strokes(self, ch: str) -> list[np.ndarray] | None:
        cached = self._glyph_cache.get(ch, ...)
        if cached is not ...:
            return cached  # type: ignore[return-value]
        raw = self._read_bytes(ch)
        parsed: list[np.ndarray] | None
        if raw is None:
            parsed = None
        else:
            try:
                parsed = parse_npy_bytes(raw)
            except SdtError:
                parsed = None
        if len(self._glyph_cache) >= GLYPH_CACHE_LIMIT:
            self._glyph_cache.clear()
        self._glyph_cache[ch] = parsed
        return parsed

    def rasterize_char(
        self,
        ch: str,
        mask: np.ndarray,
        left: float,
        top: float,
        box_w: float,
        box_h: float,
        em_size: float,
    ) -> bool:
        """把该字轨迹画进 ``mask``；可用轨迹返回 True，未覆盖/坏轨迹返回 False。

        ``mask`` 为 bool 时硬边判定（旧版行为），为 uint8 时按 1 像素盒式滤波写入
        0..255 覆盖率（见 :func:`draw_capsule`）。
        """
        strokes = self.strokes(ch)
        if not strokes:
            return False
        if not isinstance(mask, np.ndarray) or mask.ndim != 2 or mask.size == 0:
            return False
        width = max(float(box_w), 1.0)
        height = max(float(box_h), 1.0)
        em = max(float(em_size), 1.0)
        style = self.style
        pen = max(style.stroke_width * em / 256.0, 0.5)
        fitted = fit_strokes(strokes, float(round(width)), float(round(height)), 0.045)
        if not fitted:
            return False
        offset = (float(round(left)), float(round(top)))
        seed = glyph_seed(ch, em, float(round(left)), float(round(top)))
        rng = np.random.default_rng(seed)
        spacing = max(em / 80.0, 0.5)
        jitter_scale = em / 256.0
        angle = math.radians(float(rng.normal(0.0, float(style.rotation_sigma_deg))))
        sin_a, cos_a = math.sin(angle), math.cos(angle)
        w = float(round(width))
        h = float(round(height))
        cw, chh = w * 0.5, h * 0.5
        for stroke in fitted:
            points = resample_stroke(stroke, spacing)
            if len(points) == 0:
                continue
            n = len(points)
            dx = points[:, 0] - cw
            dy = points[:, 1] - chh
            points[:, 0] = cw + dx * cos_a - dy * sin_a
            points[:, 1] = chh + dx * sin_a + dy * cos_a
            if style.coordinate_jitter > 0.0:
                sigma = style.coordinate_jitter * jitter_scale
                nx = smooth_noise(rng, n, sigma, style.jitter_correlation)
                ny = smooth_noise(rng, n, sigma, style.jitter_correlation)
                points[:, 0] += nx
                points[:, 1] += ny
            pressure = np.ones(n, dtype=np.float32)
            if style.width_jitter > 0.0:
                noise = smooth_noise(rng, n, style.width_jitter, style.jitter_correlation)
                global_p = float(np.clip(1.0 + rng.normal(0.0, float(style.width_jitter * 0.45)), 0.82, 1.18))
                pressure = (1.0 + noise) * global_p
            if n >= 4 and style.taper > 0.0:
                edge = max(2, min(n // 3, int(math.ceil(n * 0.16))))
                start = 1.0 - min(style.taper, 0.8)
                for k in range(edge):
                    t = k / (edge - 1) if edge > 1 else 0.0
                    ramp = start + (1.0 - start) * t
                    pressure[k] *= ramp
                    pressure[n - 1 - k] *= ramp
            widths = np.maximum(pen, 0.35) * np.clip(pressure, 0.62, 1.38)
            draw_variable_stroke(mask, points, widths, offset)
        return True


def open_for_params(params: Any) -> SdtStore | None:
    """按 HandwritingParams 的 sdt 字段打开轨迹包；关闭返回 None。

    空 ``sdt_pack_path`` 自动使用便携包随附的内置包；未携带内置包且未指定
    自定义路径时明确报错。
    """
    if not getattr(params, "sdt_enabled", False):
        return None
    pack = resolve_sdt_pack_path(str(getattr(params, "sdt_pack_path", "") or ""))
    if not pack:
        raise SdtError(
            "未找到内置 SDT 轨迹包（便携包应在 assets/sdt_trajectories.zip），"
            "请选择自定义轨迹包并填写 sdt_pack_path"
        )
    if not Path(pack).exists():
        raise SdtError(f"SDT 轨迹包不存在：{pack}")
    return SdtStore(pack)
