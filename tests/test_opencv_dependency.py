"""OpenCV 依赖可用性（方格 / 网格线识别的前置能力）。

不是算法测试，只守住"依赖装得上、numpy ABI 对得上、常用算子能跑通"：
轮子与 numpy 版本错配时 `import cv2` 或首个算子调用就会抛 ImportError / 段错误，
这类问题若等到真正实现识别逻辑时才发现，排查成本很高。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")


def _grid_image(size: tuple[int, int] = (600, 800), gap: int = 100) -> np.ndarray:
    """合成一张白底灰线的方格纸（BGR）。"""
    height, width = size
    image = np.full((height, width, 3), 255, np.uint8)
    for y in range(0, height, gap):
        cv2.line(image, (0, y), (width, y), (150, 150, 150), 2)
    for x in range(0, width, gap):
        cv2.line(image, (x, 0), (x, height), (150, 150, 150), 2)
    return image


def test_opencv_importable_and_modern() -> None:
    """OpenCV 可导入且为 4.x / 5.x（Python 3.14 需要较新的轮子）。"""
    major = int(cv2.__version__.split(".")[0])
    assert major >= 4, f"OpenCV 版本过旧：{cv2.__version__}"


def test_core_ops_for_grid_detection() -> None:
    """方格识别常用的灰度 / 阈值 / 边缘 / 直线检测链路可用。"""
    image = _grid_image()
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    assert gray.shape == (600, 800)

    binary = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 10
    )
    assert binary.dtype == np.uint8
    # 线被反色成墨迹：应当有明显非零像素
    assert binary.mean() > 0.5

    edges = cv2.Canny(gray, 50, 150)
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 180, threshold=100, minLineLength=300, maxLineGap=5
    )
    assert lines is not None
    # OpenCV 4.x 返回 (N,1,4)、5.x 返回 (N,4)，统一 reshape 再遍历
    segments = np.asarray(lines).reshape(-1, 4)
    angles = []
    for x1, y1, x2, y2 in segments:
        angles.append(abs(np.degrees(np.arctan2(y2 - y1, x2 - x1))) % 180)
    assert any(a < 5 or a > 175 for a in angles), "未检出水平线"
    assert any(85 < a < 95 for a in angles), "未检出竖直线"


def test_morphology_and_contours_available() -> None:
    """闭运算补断线 + 轮廓查找（表格框提取常配套使用）。"""
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    closed = cv2.morphologyEx(
        cv2.cvtColor(_grid_image(), cv2.COLOR_BGR2GRAY), cv2.MORPH_CLOSE, kernel
    )
    contours, _hierarchy = cv2.findContours(
        closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    assert contours, "方格图上应至少检出一个轮廓"
