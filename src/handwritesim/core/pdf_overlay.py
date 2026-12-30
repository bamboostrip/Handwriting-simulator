"""把墨迹层叠加到原始 PDF 页面（模板内容保持原样）。

位图导出（``img2pdf``）会把整页重新栅格化：矢量 logo、文字、表格线都变成
位图，页面尺寸还取决于像素与 DPI 的换算。文档模板本身来自 PDF 时，这里改用
叠加导出：

1. 打开原始 PDF，**不动任何已有内容**（矢量图形、字体、页面尺寸全部保留）；
2. 只输出模板选中的页（按给定顺序，可重复）；
3. 每页新增一个带 SMask 的 RGBA 图像 XObject（只有手写墨迹，其余透明），
   按 CropBox / Rotate 正确铺到可见页面上。

墨迹层由引擎在合成时直接累积（``ink.InkLayer``：字形覆盖率 × 真实墨色，
Porter-Duff over），本模块只负责把它写进 PDF。不再用「渲染页 − 底图」差集
反推 alpha：浅色墨写在深底上不会消失，抗锯齿的半透明边缘也能原样保留，
叠加结果与底色无关（PDF 查看器的底色渲染与引擎栅格化略有出入时边缘不出光晕）。
"""

from __future__ import annotations

import zlib
from pathlib import Path
from typing import Iterable, Sequence

from PIL import Image


def _image_xobject(pdf, layer: Image.Image):
    """RGBA 图层 → PDF 图像 XObject（RGB + SMask 透明度）。"""
    from pikepdf import Name, Stream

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


def _unique_xobject_name(resources, position: int) -> str:
    """在页面资源里挑一个不冲突的 XObject 名称（不含前导斜杠）。"""
    xobjects = resources.get("/XObject")
    existing = {str(key) for key in xobjects.keys()} if xobjects is not None else set()
    base = f"HwOverlay{position}"
    name = base
    suffix = 0
    while f"/{name}" in existing:
        suffix += 1
        name = f"{base}_{suffix}"
    return name


def _page_matrix(crop: Sequence[float], rotate: int) -> tuple[float, ...]:
    """按 CropBox 与 /Rotate 计算图像 XObject 的 ``cm`` 矩阵。

    PDF 图像空间的 (0, 0) 是左上角（绘制时落在单位正方形 y=1 一侧）；
    图像像素坐标 (col, row) 与用户空间 (x, y) 的映射随 /Rotate 变化，
    这里按 pdfium / 主流阅读器的显示方向给出 0/90/180/270 四种矩阵。
    """
    x0, y0, x1, y1 = (float(v) for v in crop)
    width = x1 - x0
    height = y1 - y0
    if rotate == 90:
        return (0.0, height, -width, 0.0, x1, y0)
    if rotate == 180:
        return (-width, 0.0, 0.0, -height, x1, y1)
    if rotate == 270:
        return (0.0, -height, width, 0.0, x0, y1)
    return (width, 0.0, 0.0, height, x0, y0)


def _draw_layer(pdf, page, layer: Image.Image, position: int) -> None:
    """把墨迹层铺到页面可见区域（CropBox + Rotate），原有内容不变。"""
    from pikepdf import Dictionary, Name, Stream

    # 资源可能继承自页面树或与其它页共享：复制一份再改，避免影响其它页
    base = page.resources
    resources = Dictionary(base) if base is not None else Dictionary()
    if base is not None and Name.XObject in base:
        resources[Name.XObject] = Dictionary(base[Name.XObject])
    else:
        resources[Name.XObject] = Dictionary()
    page.obj.Resources = resources

    name = _unique_xobject_name(resources, position)
    resources[Name.XObject][Name("/" + name)] = _image_xobject(pdf, layer)

    crop = [float(v) for v in page.cropbox]
    try:
        rotate = int(page.rotation or 0) % 360
    except Exception:  # noqa: BLE001 - 畸形 /Rotate 按不旋转处理
        rotate = 0
    if rotate not in (0, 90, 180, 270):
        rotate = 0
    a, b, c, d, e, f = _page_matrix(crop, rotate)
    content = (
        f"q {a:.6f} {b:.6f} {c:.6f} {d:.6f} {e:.6f} {f:.6f} cm "
        f"/{name} Do Q"
    ).encode("ascii")
    page.contents_add(Stream(pdf, content), prepend=False)


def overlay_pdf(
    source_pdf: str | Path,
    page_indices: Sequence[int],
    layers: Iterable[Image.Image],
    out_path: str | Path,
) -> Path:
    """把墨迹层叠加到 ``source_pdf`` 的指定页上并另存。

    ``page_indices`` 是源文档页码（**0 基**），与 ``layers`` 一一对应；
    输出 PDF 只包含这些页（按给定顺序，可重复），未选中的源页不会出现。
    整页透明的墨迹层会跳过，不添加无用 XObject。
    """
    import os
    import tempfile

    from pikepdf import Pdf

    source_pdf = Path(source_pdf)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    indices = [int(index) for index in page_indices]
    layer_list = list(layers)
    if len(layer_list) != len(indices):
        raise ValueError(
            f"墨迹层数量（{len(layer_list)}）与模板页数（{len(indices)}）不一致"
        )

    # 先写同目录临时文件再原子替换：支持「另存为」覆盖源 PDF 本身，
    # 也避免中途失败留下半个损坏文件。
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{out_path.stem}.", suffix=".pdf", dir=str(out_path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with Pdf.open(source_pdf) as source:
            source_pages = list(source.pages)
            for index in indices:
                if index < 0 or index >= len(source_pages):
                    raise ValueError(
                        f"模板页码越界：{index + 1}（源文档共 {len(source_pages)} 页）"
                    )
            out = Pdf.new()
            for index in indices:
                out.pages.append(source_pages[index])
            for position, layer in enumerate(layer_list):
                rgba = layer.convert("RGBA")
                if rgba.getchannel("A").getextrema()[1] == 0:
                    continue
                _draw_layer(out, out.pages[position], rgba, position)
            out.save(tmp_path, compress_streams=True)
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return out_path
