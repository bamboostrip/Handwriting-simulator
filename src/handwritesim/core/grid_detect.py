"""方格 / 横线识别（无 Qt 依赖，基于 OpenCV）。

用途：给「背景与底图」窗口的文档模板页做格线检测，识别结果两用——
① 校准排版（按格距设置边距 / 行距 / 字号 / 字距，让手写正好落格）；
② 按格（或按行）生成可编辑的文字区域。

算法（形态学 + 投影，比霍夫直线稳）：
1. 灰度 + 自适应阈值把纸面反色成"墨迹"掩膜；
2. **横线先行**：用「页宽 × 最短线段比例」的一维长核开运算抽出横线，
   长核同时把文字、印章等短笔画整段滤掉；
3. **按横线切行带**：稿纸常是「一行 75px 方格 + 30px 行间空隙」的交替结构，
   相邻横线间距一大一小。只有"大间距"才是行带，小间距是行间留白；
4. **竖线按行带高度取核**：竖线往往只有一个行带高（如 75px）。若沿用页宽长核
   会被整段抹掉——这正是普通方格纸能识别、行带式稿纸识别不出的原因。
   故竖线核长 = 行带高度 × 0.6，投影支撑度也按行带总高度归一化；
5. 按格距 / 行带高度的规整程度判定「方格」还是「横线」。

局限：不做倾斜校正（扫描件歪斜时应先摆正）；表格线会被当格线识别，属预期行为。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image

# 识别类型
MODES: tuple[tuple[str, str], ...] = (
    ("自动", "auto"),
    ("方格", "grid"),
    ("横线", "lines"),
)

VALID_MODES = frozenset(value for _name, value in MODES)


def _cv2():
    """延迟导入 cv2：没装 OpenCV 时给出可读错误，而不是导入本模块就失败。"""
    try:
        import cv2  # noqa: PLC0415 - 延迟导入，避免拖慢应用启动
    except ImportError as exc:  # pragma: no cover - 依赖缺失时的兜底
        raise RuntimeError(
            "格线识别需要 OpenCV，请先安装：uv add opencv-python-headless"
        ) from exc
    return cv2


@dataclass(frozen=True)
class GridParams:
    """识别参数（界面上的滑杆 / 数字框一一对应）。"""

    mode: str = "auto"              # auto（自动判断）/ grid（只找方格）/ lines（只找横线）
    block_size: int = 25            # 自适应阈值窗口（奇数，越大越抗噪、越吃细节）
    threshold_c: int = 10           # 阈值偏移常量（越大越容易把浅线当墨迹）
    min_segment_ratio: float = 0.45  # 横线最短长度 / 页宽（开运算长核比例）
    peak_ratio: float = 0.35        # 投影峰值阈值（横线按页宽、竖线按行带高度归一）
    merge_tol: int = 8              # 相邻线合并容差（px）
    min_gap: int = 24               # 最小格距（px），小于此值的"线"多为文字/噪点
    max_regions: int = 600          # 生成区域数上限，防止整页格纸刷出上千个区域

    def normalized(self) -> "GridParams":
        """夹取到可用区间（界面手输也不至于把内存吃满）。"""
        block = int(self.block_size) | 1  # 强制奇数
        return GridParams(
            mode=self.mode if self.mode in VALID_MODES else "auto",
            block_size=min(max(block, 3), 199),
            threshold_c=min(max(int(self.threshold_c), 0), 60),
            min_segment_ratio=min(max(float(self.min_segment_ratio), 0.1), 0.95),
            peak_ratio=min(max(float(self.peak_ratio), 0.05), 0.95),
            merge_tol=min(max(int(self.merge_tol), 0), 60),
            min_gap=min(max(int(self.min_gap), 5), 400),
            max_regions=min(max(int(self.max_regions), 1), 5000),
        )


@dataclass
class GridResult:
    """一页的识别结果。坐标均为该页原始像素坐标。"""

    kind: str = "none"                 # "grid" | "lines" | "none"
    size: tuple[int, int] = (0, 0)     # (宽, 高)
    horizontal: list[int] = field(default_factory=list)  # 横线 y 坐标
    vertical: list[int] = field(default_factory=list)    # 竖线 x 坐标
    bands: list[tuple[int, int]] = field(default_factory=list)  # 方格行带 (y0, y1)
    left: int = 0
    right: int = 0
    top: int = 0
    bottom: int = 0
    cell_w: float = 0.0
    cell_h: float = 0.0                # 格子高度（行带高度），不是行距
    row_pitch: float = 0.0             # 相邻行带顶部的间距（含行间空隙）

    @property
    def ok(self) -> bool:
        return self.kind != "none"

    @property
    def rows(self) -> int:
        """可写行数：方格取行带数，横线取线间行数。"""
        if self.kind == "grid":
            return len(self.bands) or max(0, len(self.horizontal) - 1)
        if self.kind == "lines":
            return max(0, len(self.horizontal))
        return 0

    @property
    def cols(self) -> int:
        return max(0, len(self.vertical) - 1) if self.kind == "grid" else 0

    @property
    def cell_count(self) -> int:
        return self.rows * self.cols if self.kind == "grid" else self.rows

    def describe(self) -> str:
        """一行摘要，显示在页面列表 / 预览下方。"""
        if self.kind == "grid":
            return f"方格 {round(self.cell_w)}×{round(self.cell_h)}px · {self.cols}×{self.rows} 格"
        if self.kind == "lines":
            return f"横线 {len(self.horizontal)} 条 · 行距 {round(self.cell_h)}px"
        return "未识别到格线"

    # ------------------------------------------------------------------
    def layout_hint(self) -> dict[str, int]:
        """把格线换算成排版参数（供主界面「校准排版」使用）。

        - 方格：字号 ≈ 格高 × 0.78；行距 = **行带间距 − 字号**（引擎行距不含字高；
          行带式稿纸的行带间距 = 格高 + 行间空隙，不能直接用格高）；字距 = 格宽 − 字号。
          边距做了两处补偿：① 引擎首行会额外走一个行距，故上边距预先减去它；
          ② 左右各内缩半个「格宽 − 字号」，让字居中在格子里。
        - 横线：线是书写基线，首行文字在第一条线上方，故上边距要减一个行高。
        """
        if not self.ok:
            return {}
        width, height = self.size
        if self.kind == "grid":
            font = int(round(self.cell_h * 0.78))
            font = min(max(font, 8), 300)
            pitch = int(round(self.row_pitch or self.cell_h))
            pad_x = max(0, int(round((self.cell_w - font) / 2)))
            pad_y = max(0, int(round((self.cell_h - font) / 2)))
            # 引擎首行落笔点 = top_margin + (line_spacing + font_size) - font_size，
            # 即比 top_margin 多走一个「行距」；这里倒推回去，让首行墨迹正好落在
            # 第一条行带内（否则每行都会低 1/3 格、压到格线和行间空隙上）。
            top_line = int(self.bands[0][0]) if self.bands else int(self.top)
            hint: dict[str, int] = {
                "font_size": font,
                "line_spacing": max(0, pitch - font),
                "word_spacing": max(0, int(round(self.cell_w)) - font),
                # 等距落格：每字固定推进一格宽，标点/宽字都不会跑偏
                "fixed_advance": max(0, int(round(self.cell_w))),
                "top_margin": max(0, top_line + pad_y - (pitch - font)),
                # 左右：起笔内缩半个「格宽 - 字号」，让字居中在格子里而不是压在格线上
                "left_margin": max(0, int(self.vertical[0]) + pad_x) if self.vertical else 0,
                # 下边距不再加 pad：引擎按「页高 - 下边距 - 字号」限制末行起点，
                # 多加会把最后一行挤出网格
                "bottom_margin": max(0, int(height - self.bottom)),
            }
        else:
            font = int(round(self.cell_h * 0.62))
            font = min(max(font, 8), 300)
            hint = {
                "font_size": font,
                "line_spacing": max(0, int(round(self.cell_h)) - font),
                "top_margin": max(0, int(self.top - self.cell_h)),
                "bottom_margin": max(0, int(height - self.bottom)),
            }
        hint.setdefault("left_margin", max(0, int(self.left)))
        hint["right_margin"] = max(0, int(width - self.right))
        return hint


def _peaks(
    profile: np.ndarray, ratio: float, merge_tol: int, min_gap: int
) -> list[int]:
    """从投影曲线里取线位置：先按阈值切连续段，再合并过近的峰。"""
    if profile.size == 0:
        return []
    above = profile >= float(ratio)
    positions: list[tuple[float, int]] = []
    index = 0
    n = len(above)
    while index < n:
        if not above[index]:
            index += 1
            continue
        end = index
        while end + 1 < n and above[end + 1]:
            end += 1
        segment = profile[index : end + 1]
        # 一段连续高值取峰值位置（通常就是线中心）
        offset = int(np.argmax(segment))
        positions.append((float(segment[offset]), index + offset))
        index = end + 1

    # 合并相邻峰：保留更强的一条
    merged: list[tuple[float, int]] = []
    for support, pos in positions:
        if merged and pos - merged[-1][1] <= max(1, merge_tol):
            if support > merged[-1][0]:
                merged[-1] = (support, pos)
            continue
        merged.append((support, pos))

    # 按最小格距过滤：过近的两条视为同一条
    filtered: list[tuple[float, int]] = []
    for support, pos in merged:
        if filtered and pos - filtered[-1][1] < max(1, min_gap):
            if support > filtered[-1][0]:
                filtered[-1] = (support, pos)
            continue
        filtered.append((support, pos))
    return [pos for _support, pos in filtered]


def _regular(gaps: list[float]) -> bool:
    """格距是否规整（方差不超过中位数的 25%）。"""
    if len(gaps) < 2:
        return False
    median = float(np.median(gaps))
    if median <= 0:
        return False
    return all(abs(gap - median) <= max(4.0, median * 0.25) for gap in gaps)


def _build_bands(lines: list[int]) -> list[tuple[int, int]]:
    """按横线切「行带」：返回可写行的 (y0, y1) 列表。

    两种版式：
    - 连续方格纸：相邻两条横线围出一行（间距均匀）；
    - 行带式稿纸：一行占两条横线（格高 75px），行与行之间有更小的空隙（30px），
      此时只有「大间距」才是行带，小间距是行间留白，不能把两半都当行。
    """
    if len(lines) < 2:
        return []
    gaps = [b - a for a, b in zip(lines, lines[1:])]
    median = float(np.median(gaps))
    small = [g for g in gaps if g < median]
    big = [g for g in gaps if g >= median]
    alternating = bool(small and big) and float(np.median(big)) >= 1.5 * float(
        np.median(small)
    )
    if alternating:
        return [(a, b) for a, b, gap in zip(lines, lines[1:], gaps) if gap >= median]
    return list(zip(lines, lines[1:]))


def grid_params_from_ui(
    *,
    mode: str,
    block_size: int,
    threshold_c: int,
    segment_percent: int,
    peak_percent: int,
    merge_tol: int,
    min_gap: int,
    max_regions: int = 600,
) -> GridParams:
    """界面百分比 → GridParams（0~100 的滑杆值换成 0~1 的比例）。"""
    return GridParams(
        mode=mode,
        block_size=block_size,
        threshold_c=threshold_c,
        min_segment_ratio=segment_percent / 100.0,
        peak_ratio=peak_percent / 100.0,
        merge_tol=merge_tol,
        min_gap=min_gap,
        max_regions=max_regions,
    ).normalized()


def detect_grid(image: Image.Image, params: GridParams | None = None) -> GridResult:
    """识别一页的格线。"""
    cv2 = _cv2()
    p = (params or GridParams()).normalized()
    gray = np.asarray(image.convert("L"))
    height, width = gray.shape
    result = GridResult(size=(width, height))
    if height < 20 or width < 20:
        return result

    ink = cv2.adaptiveThreshold(
        gray,
        255,
        cv2.ADAPTIVE_THRESH_MEAN_C,
        cv2.THRESH_BINARY_INV,
        max(3, p.block_size),
        p.threshold_c,
    )
    # ---- 1. 横线（长核，滤掉文字）----
    span = max(10, int(width * p.min_segment_ratio))
    kernel_h = cv2.getStructuringElement(cv2.MORPH_RECT, (span, 1))
    horizontal_mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel_h)
    h_profile = (horizontal_mask > 0).sum(axis=1) / float(width)
    horizontal = _peaks(h_profile, p.peak_ratio, p.merge_tol, p.min_gap)

    # ---- 2. 按横线切行带，竖线核长跟着行带走 ----
    bands = _build_bands(horizontal)
    band_heights = [b - a for a, b in bands]
    band_height = float(np.median(band_heights)) if band_heights else 0.0
    kernel_v_len = (
        max(10, int(band_height * 0.6))
        if band_height
        else max(10, int(height * 0.06))
    )
    vertical: list[int] = []
    if p.mode != "lines" and len(horizontal) >= 2:
        kernel_v = cv2.getStructuringElement(cv2.MORPH_RECT, (1, kernel_v_len))
        vertical_mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel_v)
        # 竖线只存在于行带内：支撑度按行带总高度归一，
        # 否则行数少的页面（支撑度被整页高度稀释）会被判成没有竖线
        band_total = sum(band_heights) or int(height * 0.5)
        v_profile = (vertical_mask > 0).sum(axis=0) / float(max(1, band_total))
        vertical = _peaks(v_profile, p.peak_ratio, p.merge_tol, p.min_gap)

    gaps_h = list(np.diff(horizontal)) if len(horizontal) >= 2 else []
    gaps_v = list(np.diff(vertical)) if len(vertical) >= 2 else []
    grid_like = (
        len(horizontal) >= 2
        and len(vertical) >= 2
        and len(bands) >= 2
        and _regular([int(g) for g in gaps_v])
        and _regular([int(h) for h in band_heights])
    )

    if p.mode == "grid":
        kind = "grid" if grid_like else "none"
    elif p.mode == "lines":
        kind = "lines" if len(horizontal) >= 2 else "none"
    else:
        kind = "grid" if grid_like else ("lines" if len(horizontal) >= 2 else "none")

    if kind == "none":
        return result

    ys, xs = np.nonzero(horizontal_mask)
    line_left = int(xs.min()) if xs.size else 0
    line_right = int(xs.max()) if xs.size else width - 1

    result.kind = kind
    result.horizontal = [int(v) for v in horizontal]
    result.top = int(horizontal[0])
    result.bottom = int(horizontal[-1])
    if kind == "grid":
        result.vertical = [int(v) for v in vertical]
        result.bands = [(int(a), int(b)) for a, b in bands]
        result.cell_h = band_height
        result.cell_w = float(np.median(gaps_v)) if gaps_v else 0.0
        tops = [a for a, _b in result.bands]
        result.row_pitch = (
            float(np.median(np.diff(tops))) if len(tops) >= 2 else band_height
        )
        result.left = int(vertical[0])
        result.right = int(vertical[-1])
    else:
        result.cell_h = float(np.median(gaps_h)) if gaps_h else 0.0
        result.row_pitch = result.cell_h
        result.left = line_left
        result.right = line_right
    return result


def regions_from_grid(
    result: GridResult,
    page: int,
    *,
    pad: int = 2,
    limit: int = 600,
    per_row: bool = False,
) -> list:
    """按识别结果生成文字区域（空文本，供用户逐格 / 逐行填写）。

    - 方格：默认每个单元格一个区域（行主序：先第一行从左到右）；
      ``per_row=True`` 时每个行带一个区域（横向铺满），适合作文纸整行书写。
    - 横线：两条线之间为一行，横向铺满识别到的线区宽度。
    超过 ``limit`` 时只取前 ``limit`` 个（调用方负责提示）。
    """
    from .models import TextRegion

    if not result.ok:
        return []
    half = max(0, int(pad))
    regions: list = []
    if result.kind == "grid":
        # 手工构造的 GridResult 可能没填 bands：按横线补一份，保持兼容
        bands = result.bands or _build_bands(result.horizontal)
        for y0_line, y1_line in bands:
            y0 = y0_line + half
            y1 = y1_line - half
            if y1 - y0 < 4:
                continue
            if per_row:
                # 整行一个区域：从左边界铺到右边界
                regions.append(
                    TextRegion(
                        x=result.left + half,
                        y=y0,
                        w=max(1, result.right - result.left - 2 * half),
                        h=y1 - y0,
                        page=page,
                    )
                )
                if len(regions) >= limit:
                    return regions
                continue
            for col in range(len(result.vertical) - 1):
                x0 = result.vertical[col] + half
                x1 = result.vertical[col + 1] - half
                if x1 - x0 < 4:
                    continue
                regions.append(
                    TextRegion(x=x0, y=y0, w=x1 - x0, h=y1 - y0, page=page)
                )
                if len(regions) >= limit:
                    return regions
        return regions

    # 横线：线是基线，行落在相邻两条线之间（首行用第一条线上方一个行高）
    height_gap = result.cell_h if result.cell_h > 0 else 0
    boundaries = [int(result.horizontal[0] - height_gap)] + list(result.horizontal)
    for i in range(1, len(boundaries)):
        y0 = boundaries[i - 1] + half
        y1 = boundaries[i] - half
        if y1 - y0 < 4:
            continue
        regions.append(
            TextRegion(x=result.left, y=y0, w=max(1, result.right - result.left), h=y1 - y0, page=page)
        )
        if len(regions) >= limit:
            break
    return regions
