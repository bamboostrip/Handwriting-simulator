"""把墨迹层叠加到原始 PDF 页面上（模板内容保持原样）。

位图导出（``img2pdf``）会把整页重新栅格化：矢量 logo、文字、表格线都变成
位图，页面尺寸还取决于像素与 DPI 的换算——和模板「除了手写区域之外完全一致」
的要求相去甚远。这里改用叠加：

1. 打开原始 PDF，**不动任何已有内容**（矢量图形、字体、页面尺寸全部保留）；
2. 每页新增一个带 SMask 的 RGBA 图像 XObject（只有手写墨迹，其余透明）；
3. 在内容流末尾追加 ``q w 0 0 h 0 0 cm /HwN Do Q``，把墨迹铺满整页。

墨迹层由「渲染结果 − 底图」得到：引擎把笔画以纯色写入底图（掩码合成，
无抗锯齿混合），因此这个差集恰好是笔画覆盖的像素，颜色取渲染结果，
即为墨迹原色（含多角色分色）。
"""

from __future__ import annotations

import zlib
from pathlib import Path
from typing import Iterable, Iterator, Sequence

import numpy as np
import pikepdf
from pikepdf import Dictionary, Name, Stream
from PIL import Image

# 差集低于该值视为噪声（预览降采样会产生 1~2 级误差）
_MIN_INK_DELTA = 10


def ink_layer(rendered: Image.Image, background: np.ndarray) -> Image.Image:
    """由「渲染页 − 底图」得到透明墨迹层（RGBA）。"""
    rgb = rendered.convert("RGB")
    canvas = np.asarray(rgb, dtype=np.int16)
    diff = np.clip(background.astype(np.int16) - canvas, 0, 255)
    peak = diff.max(axis=2).astype(np.float32)
    # 引擎按**覆盖率**混合墨色，所以差值本身就是"覆盖率 × 墨色对比度"。
    # 用页面上最大差值（= 完全覆盖处的对比度）做归一，得到 0..255 的 alpha：
    # 实心笔画正好 255，笔画边缘按覆盖率半透明 —— 导出到 PDF 后边缘才是平滑的。
    # 若像早期版本那样只判"有没有变化"（二值 alpha），抗锯齿边缘会被整片丢掉，
    # 放大或打印就是锯齿。
    contrast = float(peak.max()) if peak.size else 0.0
    if contrast < _MIN_INK_DELTA:
        alpha = np.zeros(peak.shape, dtype=np.uint8)
    else:
        alpha = np.clip(peak * (255.0 / contrast), 0, 255).astype(np.uint8)
        alpha[alpha < _MIN_INK_DELTA] = 0
    rgba = np.dstack([np.asarray(rgb, dtype=np.uint8), alpha])
    return Image.fromarray(rgba, mode="RGBA")


def ink_layers(engine_impl, params) -> Iterator[Image.Image]:
    """逐页产出墨迹层（与 ``generate`` 的页序一致）。"""
    for index, rendered in enumerate(engine_impl.generate(params)):
        background = engine_impl.page_background(params, index)
        yield ink_layer(rendered, background)


def _image_xobject(pdf: pikepdf.Pdf, layer: Image.Image) -> Stream:
    """RGBA 图层 → PDF 图像 XObject（RGB + SMask 透明度）。"""
    rgba = layer.convert("RGBA")
    rgb = rgba.convert("RGB")
    alpha = rgba.getchannel("A")

    xobj = Stream(pdf, zlib.compress(rgb.tobytes()))
    xobj.Type = Name.XObject
    xobj.Subtype = Name.Image
    xobj.Width, xobj.Height = rgb.size
    xobj.ColorSpace = Name.DeviceRGB
    xobj.BitsPerComponent = 8
    xobj.Filter = Name.FlateDecode

    smask = Stream(pdf, zlib.compress(alpha.tobytes()))
    smask.Type = Name.XObject
    smask.Subtype = Name.Image
    smask.Width, smask.Height = alpha.size
    smask.ColorSpace = Name.DeviceGray
    smask.BitsPerComponent = 8
    smask.Filter = Name.FlateDecode
    xobj.SMask = smask
    return xobj


def _draw_layer(pdf: pikepdf.Pdf, page, xobj: Stream, name: str) -> None:
    """把图层铺满该页（页面原有内容与页面尺寸都不变）。"""
    if Name.Resources not in page.obj:
        page.obj.Resources = Dictionary()
    resources = page.obj.Resources
    if Name.XObject not in resources:
        resources.XObject = Dictionary()
    resources.XObject[Name(f"/{name}")] = xobj

    box = page.mediabox
    width = float(box[2]) - float(box[0])
    height = float(box[3]) - float(box[1])
    content = f"q {width:.4f} 0 0 {height:.4f} 0 0 cm /{name} Do Q".encode()
    page.contents_add(Stream(pdf, content), prepend=False)


def overlay_pdf(
    source_pdf: str | Path,
    page_indices: Sequence[int],
    layers: Iterable[Image.Image],
    out_path: str | Path,
) -> Path:
    """把墨迹层叠加到 ``source_pdf`` 的指定页上并另存。

    ``page_indices`` 是源文档页码（0 基），与 ``layers`` 一一对应；
    输出 PDF **只包含这些页**（按给定顺序，可重复），未被选中的源页不会出现，
    因此页序、页数与「背景与底图」里的模板完全一致。
    """
    source_pdf = Path(source_pdf)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    layer_list = list(layers)

    with pikepdf.Pdf.open(source_pdf) as source:
        source_pages = list(source.pages)
        out = pikepdf.Pdf.new()
        # 只输出模板选中的页（按模板页序，可重复），未选中的源页不出现
        picked = [
            source_pages[index]
            for index in page_indices
            if 0 <= index < len(source_pages)
        ]
        for page in picked:
            out.pages.append(page)
        for position, layer in enumerate(layer_list[: len(picked)]):
            if layer.getextrema()[3][1] == 0:  # 整页透明（无字）：不必添加图层
                continue
            xobj = _image_xobject(out, layer)
            _draw_layer(out, out.pages[position], xobj, f"Hw{position}")
        out.save(out_path, compress_streams=True)
    return out_path
