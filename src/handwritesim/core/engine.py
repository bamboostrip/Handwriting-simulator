"""手写生成引擎。

默认使用高性能的 numpy/scipy 引擎（FastEngine）以满足实时预览需求；
保留基于 handright 的经典引擎作为可选后端（backend="handright"）。
GUI 与 CLI 均复用本模块。
"""

from __future__ import annotations

import logging
import math
import tempfile
from pathlib import Path
from typing import Callable, Iterator, Sequence

import img2pdf
from PIL import Image

from .engine_fast import FastEngine
from .export import save_pages
from .models import HandwritingParams
from .pdf_overlay import overlay_pdf

logger = logging.getLogger(__name__)


def _write_raster_pdf(images: Sequence[Image.Image], out_path: Path, dpi: float) -> Path:
    """把整页位图以 ``dpi`` 嵌入 PDF（img2pdf 无损直嵌）。"""
    with tempfile.TemporaryDirectory() as tmp:
        png_paths: list[Path] = []
        for index, image in enumerate(images):
            png = Path(tmp) / f"{index}.png"
            image.save(png, dpi=(dpi, dpi))
            png_paths.append(png)
        if not png_paths:
            raise RuntimeError("未生成任何页面")
        out_path.write_bytes(img2pdf.convert(png_paths))
    return out_path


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

    def generate_with_ink_layers(
        self,
        params: HandwritingParams,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Iterator[tuple[Image.Image, Image.Image]]:
        """逐页产出 ``(渲染页, RGBA 墨迹层)``，供 PDF 模板叠加导出或外部比对。

        墨迹层由引擎合成时直接累积（字形覆盖率 × 真实墨色），满足
        ``页面 == over(墨迹层, 底图)``；无墨迹的页产出全透明层。
        仅快速后端支持；``cancel_check`` 返回 True 时在页间抛出 InterruptedError。
        """
        method = getattr(self._impl, "generate_with_ink_layers", None)
        if method is None:
            raise TypeError("当前渲染后端不支持生成墨迹层")
        return method(params, cancel_check)

    def save_all(
        self,
        params: HandwritingParams,
        out_dir: str | Path,
        cancel_check: Callable[[], bool] | None = None,
    ) -> list[Path]:
        """将全部手写图导出到 out_dir，返回生成的文件路径列表。

        cancel_check: 可选的协作取消回调；返回 True 时在页间抛出 InterruptedError。
        """
        return save_pages(self.generate(params), out_dir, cancel_check)

    def save_pdf(
        self,
        params: HandwritingParams,
        out_path: str | Path,
        dpi: float | None = None,
        cancel_check: Callable[[], bool] | None = None,
        *,
        template: tuple[str, Sequence[int]] | None = None,
    ) -> Path:
        """将全部手写页导出为 PDF。

        ``template=(源 PDF, [源页序号...])``（**0 基**）时走**矢量叠加导出**：
        把只有墨迹的透明层盖到原始 PDF 页面上，模板的矢量内容、字体、页面
        尺寸全部原样保留——除了手写内容，导出的 PDF 与模板一致。仅输出模板
        选中的页（按给定顺序，可重复）。页数对不上（文字溢出到模板之外）或
        源文件不可用时自动退回位图导出，避免页序错乱或导出失败。

        没有模板信息时走位图方案：页物理尺寸 = 像素 / DPI；dpi 缺省时取
        ``params.background_dpi``（默认 300 DPI），使 200/150 DPI 空白纸张与
        文档底图按真实物理尺寸导出；每页 PNG 以 pHYs DPI 元数据嵌入，
        img2pdf 无损直嵌（Flate）。

        cancel_check: 可选的协作取消回调；返回 True 时在页间抛出 InterruptedError。
        """
        dpi = float(params.background_dpi if dpi is None else dpi)
        if not math.isfinite(dpi) or dpi <= 0:
            raise ValueError(f"PDF 导出 DPI 必须是正数：{dpi!r}")
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        if template is not None and hasattr(self._impl, "generate_with_ink_layers"):
            source, indices = template
            index_list = [int(i) for i in indices]
            if _overlay_template_ready(source, index_list):
                rendered: list[Image.Image] = []
                layers: list[Image.Image] = []
                try:
                    # 墨迹层由引擎合成时直接累积（覆盖率 × 真实墨色），
                    # 同时保留渲染页供页数不符 / 叠加失败时回退位图。
                    for page, layer in self._impl.generate_with_ink_layers(
                        params, cancel_check
                    ):
                        rendered.append(page)
                        layers.append(layer)
                except InterruptedError:
                    raise
                except Exception as exc:  # noqa: BLE001 - 墨迹层失败退回位图
                    logger.warning("生成墨迹层失败，回退位图导出：%s", exc)
                    rendered, layers = [], []
                if cancel_check is not None and cancel_check():
                    raise InterruptedError("导出已取消")
                if layers:
                    if len(layers) == len(index_list):
                        try:
                            return overlay_pdf(source, index_list, layers, out_path)
                        except Exception as exc:  # noqa: BLE001 - 叠加失败退回位图
                            logger.warning("矢量叠加导出失败，回退位图导出：%s", exc)
                    # 页数对不上（文字溢出模板页数）或叠加失败：用已渲染页面写位图。
                    return _write_raster_pdf(
                        rendered, out_path, dpi
                    )

        with tempfile.TemporaryDirectory() as tmp:
            png_paths: list[Path] = []
            for index, image in enumerate(self.generate(params)):
                if cancel_check is not None and cancel_check():
                    raise InterruptedError("导出已取消")
                png = Path(tmp) / f"{index}.png"
                image.save(png, dpi=(dpi, dpi))
                png_paths.append(png)
            if cancel_check is not None and cancel_check():
                raise InterruptedError("导出已取消")
            if not png_paths:
                raise RuntimeError("未生成任何页面")
            out_path.write_bytes(img2pdf.convert(png_paths))
        return out_path


def _overlay_template_ready(source: str, indices: list[int]) -> bool:
    """叠加导出前置检查：源 PDF 可打开且所有页码都在范围内。

    先校验再渲染，避免「渲染完才发现模板不可用」导致随机源被消耗一次、
    回退位图与预览扰动不一致。
    """
    if not indices:
        return False
    path = Path(source)
    if not path.is_file():
        return False
    try:
        import pikepdf

        with pikepdf.Pdf.open(path) as pdf:
            count = len(pdf.pages)
    except Exception:  # noqa: BLE001 - 打不开的源文件直接退回位图
        return False
    return all(0 <= index < count for index in indices)
