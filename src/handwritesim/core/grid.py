"""格子对齐数据模型与背景格线识别（对齐 Rust v0.6.3 ``core::grid``）。

坐标一律使用**背景原图像素**。预览降采样时由调用方把全部几何值乘以
缩放比例；本模块的检测函数返回原图坐标。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from PIL import Image

from .grid_constants import GRID_REGION_LIMIT

# 收尾标点（不允许出现在行首）；除预设 end_chars 外，常见全角收尾标点一律挤末格。
CLOSING_PUNCTUATION: str = "，。、；：！？）》」』】”’…—·"

# 识别工作宽度上限（缩略图坐标）。
DETECT_MAX_WIDTH = 1100
# 1px 浮点容差，保证预览缩放与导出判定一致。
_FIT_EPS = 1.0


@dataclass
class GridLayout:
    """格子排版参数（坐标单位：背景原图像素）。

    第 ``(row, col)`` 个格子的左上角为
    ``(x0 + col * cell_w, y0 + row * row_step)``。
    """

    x0: float = 0.0        # 第 1 格左边界
    y0: float = 0.0        # 第 1 行格子顶边
    cell_w: float = 0.0    # 格宽 = 横向步进
    row_step: float = 0.0  # 行步进（相邻行格子顶边距离，含行间空隙）
    cell_h: float = 0.0    # 格子高；0 = 与 row_step 相同
    cols: int = 0          # 0 = 按画布宽度自动推算
    rows: int = 0          # 0 = 按画布高度自动推算
    center: bool = True    # True = 字形居中；False = 贴格子左边界落笔

    def is_usable(self) -> bool:
        """格宽、行步进/格高至少一个可用（用于排版前的快速判断）。"""
        return _finite(self.cell_w) and _finite(self.row_step) and _finite(self.cell_h) and (
            self.cell_w > 1.0 and max(self.row_step, self.cell_h) > 1.0
        )

    def is_valid(self) -> bool:
        """完整参数校验，与 Rust ``GridLayout::is_valid`` 同口径。"""
        numeric = (self.x0, self.y0, self.cell_w, self.row_step, self.cell_h)
        if not all(_finite(v) for v in numeric):
            return False
        if self.x0 < 0.0 or self.y0 < 0.0 or self.cell_h < 0.0:
            return False
        if not self.is_usable():
            return False
        if not _valid_count(self.cols) or not _valid_count(self.rows):
            return False
        if not isinstance(self.center, bool):
            return False
        return True

    def validation_error(self) -> str | None:
        """返回首个可读的校验错误；合法时返回 None。"""
        numeric = {
            "x0": self.x0,
            "y0": self.y0,
            "cell_w": self.cell_w,
            "row_step": self.row_step,
            "cell_h": self.cell_h,
        }
        names = {
            "x0": "格子起点 X",
            "y0": "格子起点 Y",
            "cell_w": "格宽",
            "row_step": "行步进",
            "cell_h": "格高",
        }
        for name, value in numeric.items():
            if not _finite(value):
                return f"{names[name]}必须是有限数值"
        if self.x0 < 0.0 or self.y0 < 0.0:
            return "格子起点不能为负"
        if self.cell_h < 0.0:
            return "格高不能为负"
        if self.cell_w <= 1.0:
            return "格宽必须大于 1 像素"
        if max(self.row_step, self.cell_h) <= 1.0:
            return "行步进和格高至少有一个大于 1 像素"
        for name, value in (("cols", self.cols), ("rows", self.rows)):
            if not _valid_count(value):
                return f"{'列数' if name == 'cols' else '行数'}必须是 0~500 的整数"
        if not isinstance(self.center, bool):
            return "居中开关必须是布尔值"
        return None

    def validate(self) -> None:
        """非法时抛 ValueError（用于 HandwritingParams.validate 汇总提示）。"""
        error = self.validation_error()
        if error:
            raise ValueError(error)

    def scaled(self, scale: float) -> "GridLayout":
        """返回几何值按比例缩放后的新布局（保留浮点，不取整）。"""
        return GridLayout(
            x0=float(self.x0) * scale,
            y0=float(self.y0) * scale,
            cell_w=float(self.cell_w) * scale,
            row_step=float(self.row_step) * scale,
            cell_h=float(self.cell_h) * scale,
            cols=self.cols,
            rows=self.rows,
            center=self.center,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "x0": float(self.x0),
            "y0": float(self.y0),
            "cell_w": float(self.cell_w),
            "row_step": float(self.row_step),
            "cell_h": float(self.cell_h),
            "cols": int(self.cols),
            "rows": int(self.rows),
            "center": bool(self.center),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "GridLayout":
        if isinstance(data, GridLayout):
            return data
        if not isinstance(data, dict):
            raise ValueError("grid 必须是对象或 null")
        allowed = {f for f in cls.__dataclass_fields__}
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise ValueError(f"grid 包含未知字段：{', '.join(unknown)}")
        return cls(**data)


@dataclass
class GridDetection:
    """背景格子识别结果（尺寸均为背景原图像素）。"""

    grid: GridLayout
    vertical_lines: int
    horizontal_lines: int
    confidence: float
    image_size: tuple[int, int]


@dataclass
class GridMetrics:
    """一页格子排版的实际几何（行列已按画布裁剪）。"""

    cell_w: float
    cell_h: float
    row_step: float
    cols: int
    rows: int


def _finite(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return bool(np.isfinite(float(value)))


def _valid_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 500


def is_closing_punct(ch: str, end_chars: str = "") -> bool:
    """字符是否属于收尾标点（预设 end_chars 与固定常用集合取并集）。"""
    return bool(ch) and (ch in (end_chars or "") or ch in CLOSING_PUNCTUATION)


def grid_metrics(grid: GridLayout, width: int, height: int) -> GridMetrics | None:
    """计算实际落格几何；显式行列也不能超出画布可容纳范围。

    与原 Python 引擎不同，本方法只做纯几何裁剪，不读取页边距/字距/行距，
    与 Rust ``grid_metrics`` 保持一致（1px 浮点容差）。
    """
    if not grid.is_usable() or width <= 0 or height <= 0:
        return None
    cell_w = max(float(grid.cell_w), 1.0)
    cell_h = float(grid.cell_h) if float(grid.cell_h) > 1.0 else 0.0
    row_step = (
        float(grid.row_step)
        if float(grid.row_step) > 1.0
        else (cell_h if cell_h > 1.0 else cell_w)
    )
    if cell_h <= 1.0:
        cell_h = row_step
    usable_cols = (
        max(1, int((float(width) + _FIT_EPS - float(grid.x0)) / cell_w))
        if float(width) + _FIT_EPS >= float(grid.x0) + cell_w
        else 0
    )
    usable_rows = (
        max(1, int((float(height) + _FIT_EPS - float(grid.y0) - cell_h) / row_step) + 1)
        if float(height) + _FIT_EPS >= float(grid.y0) + cell_h
        else 0
    )
    cols = min(int(grid.cols), usable_cols) if grid.cols > 0 else usable_cols
    rows = min(int(grid.rows), usable_rows) if grid.rows > 0 else usable_rows
    if cols <= 0 or rows <= 0:
        return None
    return GridMetrics(cell_w=cell_w, cell_h=cell_h, row_step=row_step, cols=cols, rows=rows)


# ---------------------------------------------------------------------------
# 校准排版与格子区域生成（不依赖 Qt；供 GUI / CLI / 测试复用）
# ---------------------------------------------------------------------------

# 推荐字号占格高/格宽的比例：留出格线与笔画扰动余量，避免字形溢出格子。
GRID_FONT_RATIO = 0.75
# 单次批量生成文字区域的数量上限（防止整页方格一次生成数千个区域拖慢界面）。


@dataclass
class GridCalibration:
    """「校准排版」结果：以识别出的格子为准，给出推荐字号与逐页上边距。"""

    grid: GridLayout
    font_size: int
    page_top_margins: list[float] | None = None
    notes: list[str] = field(default_factory=list)


def recommended_grid_font_size(grid: GridLayout) -> int:
    """按格宽/格高推荐能放进格子的字号（约 0.75 格）；无效格子返回 0。"""
    cell_w = float(grid.cell_w)
    cell_h = float(grid.cell_h) if float(grid.cell_h) > 1.0 else float(grid.row_step)
    if not (_finite(cell_w) and _finite(cell_h)) or cell_w <= 1.0 or cell_h <= 1.0:
        return 0
    return min(4096, max(1, int(round(min(cell_w, cell_h) * GRID_FONT_RATIO))))


def _grids_compatible(a: GridLayout, b: GridLayout) -> bool:
    """两页识别结果是否属于同一版式（除起点 Y 外的几何一致，2% / 2px 容差）。"""

    def close(x: float, y: float) -> bool:
        return abs(float(x) - float(y)) <= max(2.0, 0.02 * max(abs(float(x)), abs(float(y))))

    ah = float(a.cell_h) if float(a.cell_h) > 1.0 else float(a.row_step)
    bh = float(b.cell_h) if float(b.cell_h) > 1.0 else float(b.row_step)
    return (
        close(a.x0, b.x0)
        and close(a.cell_w, b.cell_w)
        and close(a.row_step, b.row_step)
        and close(ah, bh)
        and int(a.cols) == int(b.cols)
    )


def calibrate_grid(detections: Sequence[GridDetection | None]) -> GridCalibration | None:
    """把逐页识别结果整理成一次校准：首页为基准，逐页 y0 不同则写逐页上边距。

    - 第一页必须识别成功，否则返回 None（由界面提示手填或重试）。
    - 多页时其余页也必须识别成功且格宽/格高/行步进/起点 X 与首页一致；
      否则退回首页单页校准并给出 notes，不写入不可靠的逐页上边距。
    - 逐页上边距存在差异时把行数设为 0（自动），让每页按各自起点计算可用行数。
    """
    if not detections:
        return None
    first = detections[0]
    if first is None or not first.grid.is_valid():
        return None
    base = first.grid
    notes: list[str] = []
    page_margins: list[float] | None = None
    rows = base.rows

    if len(detections) > 1:
        valid = [d for d in detections if d is not None and d.grid.is_valid()]
        if (
            len(valid) == len(detections)
            and all(d.image_size == first.image_size for d in valid)
            and all(_grids_compatible(base, d.grid) for d in valid)
        ):
            y0s = [float(d.grid.y0) for d in valid]
            if max(y0s) - min(y0s) > 0.5:
                page_margins = y0s
                rows = 0
                notes.append(f"检测到 {len(detections)} 页格线起点不同，已启用逐页上边距")
        else:
            notes.append("部分页未识别到一致格子，仅按首页校准（未启用逐页上边距）")

    grid = replace(base, rows=rows)
    return GridCalibration(
        grid=grid,
        font_size=recommended_grid_font_size(grid),
        page_top_margins=page_margins,
        notes=notes,
    )


def grid_region_count(
    grid: GridLayout,
    width: int,
    height: int,
    *,
    y0: float | None = None,
    per_row: bool = False,
) -> int:
    """按格子几何估算某页会生成多少文字区域（每格一个 / 每行一个）。"""
    if not grid.is_valid() or width <= 0 or height <= 0:
        return 0
    top = float(grid.y0) if y0 is None else float(y0)
    if top < 0:
        return 0
    metrics = grid_metrics(replace(grid, y0=top), width, height)
    if metrics is None:
        return 0
    return metrics.rows * (1 if per_row else metrics.cols)


def regions_from_grid(
    grid: GridLayout,
    width: int,
    height: int,
    *,
    page: int = 1,
    y0: float | None = None,
    per_row: bool = False,
    limit: int | None = None,
) -> list[Any]:
    """按 GridLayout 批量生成文字区域（TextRegion），每格一个或每行一个。

    y0 指定该页首行格子顶边（逐页上边距）；None 用 grid.y0。
    limit 给出时最多返回这么多个区域（供跨页累计时截断）。
    坐标为背景原图像素；区域字体/颜色留空继承主设置。
    """
    from .models import TextRegion

    if not grid.is_valid() or width <= 0 or height <= 0:
        return []
    if limit is not None and limit <= 0:
        return []
    top = float(grid.y0) if y0 is None else float(y0)
    if top < 0:
        return []
    metrics = grid_metrics(replace(grid, y0=top), width, height)
    if metrics is None:
        return []

    def _span(start: float, end: float, bound: int) -> tuple[int, int]:
        a = max(0, min(int(round(start)), bound - 1))
        b = max(a + 1, min(int(round(end)), bound))
        return a, b

    regions: list[Any] = []
    for row in range(metrics.rows):
        row_top = top + row * metrics.row_step
        y, y_end = _span(row_top, row_top + metrics.cell_h, height)
        if per_row:
            x, x_end = _span(float(grid.x0), float(grid.x0) + metrics.cols * metrics.cell_w, width)
            regions.append(
                TextRegion(
                    x=x, y=y, w=x_end - x, h=y_end - y,
                    page=page, align="left", valign="bottom",
                )
            )
            if limit is not None and len(regions) >= limit:
                return regions
        else:
            for col in range(metrics.cols):
                cell_left = float(grid.x0) + col * metrics.cell_w
                x, x_end = _span(cell_left, cell_left + metrics.cell_w, width)
                regions.append(
                    TextRegion(
                        x=x, y=y, w=x_end - x, h=y_end - y,
                        page=page, align="center", valign="top",
                    )
                )
                if limit is not None and len(regions) >= limit:
                    return regions
    return regions


# ---------------------------------------------------------------------------
# 背景格线识别（Rust detect_grid 的 Pillow/NumPy 移植，不依赖 OpenCV）
# ---------------------------------------------------------------------------

def _as_rgb_image(background: str | Path | Image.Image | np.ndarray) -> Image.Image:
    if isinstance(background, Image.Image):
        return background.convert("RGB")
    if isinstance(background, np.ndarray):
        arr = background
        if arr.ndim == 2:
            return Image.fromarray(arr.astype(np.uint8), mode="L").convert("RGB")
        if arr.ndim == 3 and arr.shape[2] >= 3:
            return Image.fromarray(arr[:, :, :3].astype(np.uint8), mode="RGB")
        raise ValueError("背景数组应为二维灰度或三维 RGB")
    with Image.open(background) as image:
        return image.convert("RGB")


def _shrink_for_detect(image: Image.Image) -> Image.Image:
    w, h = image.size
    if w <= DETECT_MAX_WIDTH:
        return image
    nh = max(1, round(h * (DETECT_MAX_WIDTH / w)))
    return image.resize((DETECT_MAX_WIDTH, nh), Image.Resampling.LANCZOS)


def _line_scores(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """按亮度阈值统计每列/每行的格线像素数（返回 int64 一维数组）。"""
    dark = gray < 205.0
    return dark.sum(axis=0, dtype=np.int64), dark.sum(axis=1, dtype=np.int64)


def _pick_lines(scores: np.ndarray, span: int) -> list[float]:
    """在一维得分里挑线：连续过阈值段取峰值作为线心。"""
    min_score = max(span * 0.25, 2.0)
    centers: list[float] = []
    n = int(scores.size)
    i = 0
    while i < n:
        if float(scores[i]) >= min_score:
            j = i
            while j + 1 < n and float(scores[j + 1]) >= min_score:
                j += 1
            best = i
            for k in range(i, j + 1):
                if scores[k] > scores[best]:
                    best = k
            centers.append(float(best))
            i = j + 1
        else:
            i += 1
    return centers


def _median_gap(centers: list[float]) -> float:
    if len(centers) < 2:
        return 0.0
    gaps = [b - a for a, b in zip(centers, centers[1:]) if b - a > 1.0]
    if not gaps:
        return 0.0
    gaps.sort()
    return float(gaps[len(gaps) // 2])


def _round_half_away(value: float) -> int:
    return int(np.floor(value + 0.5)) if value >= 0.0 else -int(np.floor(-value + 0.5))


def _regular_run(centers: list[float], pitch: float) -> list[tuple[float, int]]:
    """从线心序列里挑出等间距的一撮，漏线按格线序号补回。"""
    if len(centers) < 2 or pitch <= 1.0:
        return []
    best: list[tuple[float, int]] = []
    for start in range(min(3, len(centers))):
        run: list[tuple[float, int]] = [(centers[start], 0)]
        last = centers[start]
        index = 0
        for c in centers[start + 1 :]:
            d = c - last
            if d <= pitch * 0.5:
                continue
            k = max(1, _round_half_away(d / pitch))
            if abs(d - k * pitch) <= pitch * 0.2:
                index += k
                run.append((c, index))
                last = c
        if len(run) > len(best):
            best = run
    return best


def _fit_line(points: list[tuple[float, float]]) -> tuple[float, float, float] | None:
    """最小二乘拟合 y = intercept + slope * x，返回 (截距, 斜率, 最大残差)。"""
    if len(points) < 2:
        return None
    xs = np.asarray([p[0] for p in points], dtype=np.float64)
    ys = np.asarray([p[1] for p in points], dtype=np.float64)
    mean_x = float(xs.mean())
    mean_y = float(ys.mean())
    denom = float(np.sum((xs - mean_x) ** 2))
    if denom <= 1e-6:
        return None
    slope = float(np.sum((xs - mean_x) * (ys - mean_y)) / denom)
    intercept = mean_y - slope * mean_x
    max_res = float(np.max(np.abs(ys - (intercept + slope * xs))))
    return intercept, slope, max_res


def _grid_from_centers(centers: list[float]) -> tuple[float, float, int, int, float] | None:
    """线心序列是否落在一张等距网格上。

    返回 ``(起点, 步进, 格数, 实际检测到的线数, 最大残差)``；
    漏线按步进序号还原，实际检测线数仍按检测到的根数返回。
    """
    pitch = _median_gap(centers)
    if pitch <= 1.0:
        return None
    run = _regular_run(centers, pitch)
    if len(run) < 4:
        return None
    intervals = run[-1][1]
    if intervals == 0:
        return None
    points = [(float(idx), c) for c, idx in run]
    fit = _fit_line(points)
    if fit is None:
        return None
    x0, fitted_pitch, max_res = fit
    if fitted_pitch <= 1.0 or max_res > max(fitted_pitch * 0.08, 1.5):
        return None
    return max(x0, 0.0), fitted_pitch, int(intervals), len(run), max_res


def _band_is_cell(gray: np.ndarray, xs: list[float], y0: int, y1: int) -> bool:
    """两条相邻横线之间是否有竖线贯穿（判断它是否为格子行）。"""
    h, w = gray.shape
    if y1 <= y0 + 1 or not xs:
        return False
    y_mid = min((y0 + y1) // 2, max(h - 1, 0))
    hit = 0
    seen = 0
    for x in xs:
        xi = _round_half_away(x)
        if xi < 0 or xi >= w:
            continue
        seen += 1
        x0 = max(0, xi - 2)
        x1 = min(w - 1, xi + 2)
        if bool(np.any(gray[y_mid, x0 : x1 + 1] < 205.0)):
            hit += 1
    return seen > 0 and hit * 100 >= seen * 60


def detect_grid(
    background: str | Path | Image.Image | np.ndarray,
) -> GridDetection | None:
    """从背景图识别等距稿纸格子；失败返回 ``None``。

    只有横线的信纸、横线不等距的稿纸、纯白纸以及花纹照片都会返回 ``None``，
    由调用方提示用户手填或更换稿纸，绝不强行套用中位数步进。
    """
    # 输入不可读/格式损坏是错误，不是“这张纸没有格子”；让调用方显示真实原因。
    # 正常解码后识别不到等距格子仍返回 None，由调用方提示手填。
    image = _as_rgb_image(background)
    src_w, src_h = image.size
    if src_w < 40 or src_h < 40:
        return None
    small = _shrink_for_detect(image)
    w, h = small.size
    scale_x = float(src_w) / float(w)
    scale_y = float(src_h) / float(h)
    gray = np.asarray(small.convert("L"), dtype=np.float64)
    col_scores, row_scores = _line_scores(gray)
    xs = _pick_lines(col_scores, h)
    ys = _pick_lines(row_scores, w)

    gx = _grid_from_centers(xs)
    if gx is None:
        return None
    x0_s, pitch_x, cols, detected_x, max_res_x = gx
    if cols < 5 or len(ys) < 4:
        return None
    n_y = len(ys)
    xs_kept = [c for c, _ in _regular_run(xs, pitch_x)]
    if not xs_kept:
        return None

    # 逐条横带判定：带内有竖线 = 格子行；没有 = 行间空隙。
    cell_bands: list[tuple[float, float]] = []
    for a, b in zip(ys, ys[1:]):
        if b - a < 4.0:
            continue
        if _band_is_cell(gray, xs_kept, _round_half_away(a), _round_half_away(b)):
            cell_bands.append((a, b))

    if len(cell_bands) >= 2:
        tops = [b[0] for b in cell_bands]
        pitch_y0 = _median_gap(tops)
        if pitch_y0 <= 1.0:
            return None
        run_y = _regular_run(tops, pitch_y0)
        if len(run_y) < 2:
            return None
        intervals_y = run_y[-1][1]
        if intervals_y == 0:
            return None
        fit_y = _fit_line([(float(idx), c) for c, idx in run_y])
        if fit_y is None:
            return None
        y0_fit, row_step_s, max_res_y = fit_y
        y0_s = max(y0_fit, 0.0)
        if row_step_s <= 1.0 or max_res_y > max(row_step_s * 0.08, 1.5):
            return None
        heights = [
            b - a
            for a, b in cell_bands
            if any(abs(c - a) < 0.01 for c, _ in run_y)
        ]
        if not heights:
            heights = [b - a for a, b in cell_bands]
        heights.sort()
        cell_h_s = heights[len(heights) // 2]
        if cell_h_s <= 1.0:
            return None
        max_h_dev = max(abs(hh - cell_h_s) for hh in heights)
        if max_h_dev > max(cell_h_s * 0.15, 2.0):
            return None
        rows_fit = intervals_y + 1
    else:
        # 没有“格子行”特征：按横线间距当行步进（同样要求等距）。
        pitch_y = _median_gap(ys)
        if pitch_y <= 1.0:
            return None
        run_y = _regular_run(ys, pitch_y)
        if len(run_y) < 4:
            return None
        intervals_y = run_y[-1][1]
        if intervals_y == 0:
            return None
        fit_y = _fit_line([(float(idx), c) for c, idx in run_y])
        if fit_y is None:
            return None
        y0_fit, row_step_s, max_res_y = fit_y
        y0_s = max(y0_fit, 0.0)
        if row_step_s <= 1.0 or max_res_y > max(row_step_s * 0.08, 1.5):
            return None
        cell_h_s = row_step_s
        rows_fit = intervals_y

    # 只保留完整落在画布内的格子行，避免“消费了字符却画不出来”。
    avail = float(h) - y0_s - cell_h_s
    if avail < 0.0:
        return None
    max_fit_rows = int(np.floor(avail / row_step_s)) + 1
    rows = min(rows_fit, max(0, max_fit_rows))
    if rows <= 0:
        return None

    cell_w = pitch_x * scale_x
    cell_h = cell_h_s * scale_y
    row_step = row_step_s * scale_y
    if cell_w < 8.0 or row_step < 8.0:
        return None
    # 与 Rust 精度一致：缩放回原图后仍必须通过参数校验。
    grid = GridLayout(
        x0=max(x0_s * scale_x, 0.0),
        y0=max(y0_s * scale_y, 0.0),
        cell_w=cell_w,
        row_step=row_step,
        cell_h=cell_h,
        cols=int(cols),
        rows=int(rows),
        center=True,
    )
    if not grid.is_valid():
        return None

    # 置信度：线条数量 + 格高/行步进比例 + 纵横等距拟合残差。
    line_factor = float(np.clip((min(detected_x, 24) - 5.0) / 15.0, 0.0, 1.0))
    ratio = (
        min(row_step_s / cell_h_s, cell_h_s / row_step_s) if cell_h_s > 0.0 else 0.0
    )
    regularity = 1.0 - max(max_res_x / pitch_x, max_res_y / row_step_s) / 0.08
    confidence = float(
        np.clip(0.6 * line_factor + 0.2 * ratio + 0.2 * np.clip(regularity, 0.0, 1.0), 0.0, 1.0)
    )
    return GridDetection(
        grid=grid,
        vertical_lines=int(detected_x),
        horizontal_lines=int(n_y),
        confidence=confidence,
        image_size=(int(src_w), int(src_h)),
    )
