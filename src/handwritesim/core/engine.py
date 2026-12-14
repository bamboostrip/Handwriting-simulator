"""手写生成引擎。

默认使用高性能的 numpy/scipy 引擎（FastEngine）以满足实时预览需求；
保留基于 handright 的经典引擎作为可选后端（backend="handright"）。
GUI 与 CLI 均复用本模块。
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Iterator, Sequence

import img2pdf
from PIL import Image

from .engine_fast import FastEngine
from .models import HandwritingParams
from .pdf_overlay import ink_layers, overlay_pdf


class HandwritingEngine:
    """手写生成引擎（默认高性能后端）。"""

    def __init__(self, backend: str = "fast", seed: object | None = None) -> None:
        if backend == "fast":
            self._impl: object = FastEngine(seed)
        elif backend == "handright":
            from .engine_handright import HandrightEngine

            self._impl = HandrightEngine(seed)
        else:
            raise ValueError(f"未知后端：{backend!r}，可选 'fast' / 'handright'")

    def render_preview(self, params: HandwritingParams) -> Image.Image:
        """仅渲染第一张，用于 GUI 预览。"""
        return self._impl.render_preview(params)

    def generate(self, params: HandwritingParams) -> Iterator[Image.Image]:
        """生成手写图序列（惰性迭代）。"""
        return self._impl.generate(params)

    def save_all(self, params: HandwritingParams, out_dir: str | Path) -> list[Path]:
        """将全部手写图导出到 out_dir，返回生成的文件路径列表。"""
        return self._impl.save_all(params, out_dir)

    def save_pdf(
        self,
        params: HandwritingParams,
        out_path: str | Path,
        dpi: float | None = None,
        *,
        template: tuple[str, Sequence[int]] | None = None,
    ) -> Path:
        """将全部手写页导出为 PDF。

        ``template=(源 PDF, [源页序号...])`` 时走**叠加导出**：把只有墨迹的透明层
        铺到原始 PDF 页面上，模板的矢量内容、字体、页面尺寸全部原样保留——
        除了手写内容，导出的 PDF 与模板逐字节一致。

        没有模板信息时退回位图方案：页物理尺寸 = 像素 / DPI，
        每页 PNG 以 pHYs DPI 元数据嵌入，img2pdf 无损直嵌（Flate）。
        DPI 缺省时优先用 ``params.background_dpi``（文档底图为 200 DPI），
        否则按 300 DPI；**用错会让页面尺寸整体缩放**。
        """
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if template is not None and hasattr(self._impl, "page_background"):
            source, indices = template
            layers = list(ink_layers(self._impl, params))
            if len(layers) == len(indices) and Path(source).is_file():
                return overlay_pdf(source, indices, layers, out_path)
            # 页数对不上（文字溢出到模板之外）时退回位图，避免页序错乱

        resolved = float(dpi or params.background_dpi or 300.0)
        with tempfile.TemporaryDirectory() as tmp:
            png_paths: list[Path] = []
            for index, image in enumerate(self.generate(params)):
                png = Path(tmp) / f"{index}.png"
                image.save(png, dpi=(resolved, resolved))
                png_paths.append(png)
            if not png_paths:
                raise RuntimeError("未生成任何页面")
            out_path.write_bytes(img2pdf.convert(png_paths))
        return out_path
