"""PDF 底图手写区域自动识别测试（对齐 Rust 版 doc_render.rs 行为）。

覆盖：高亮像素判定、高亮框检测/合并/擦除、占位标签扫描与语法清理、
PDF 文本层字符提取（文字/字号/行距/缩进）、高亮框+标签区域合并与
角色分配、端到端 PDF 导入检测，以及区域绑定角色的引擎渲染。
"""

from __future__ import annotations

import os

import numpy as np
import pytest
from PIL import Image

from handwritesim.core.doc_render import (
    BoundingBox,
    ExtractedChar,
    HIGHLIGHT_MIN_FILL_RATIO,
    _detect_highlight_boxes_raw,
    _highlight_mask,
    classify_highlight_color,
    combine_page_regions,
    combine_page_regions_with_role_map,
    detect_highlight_boxes,
    document_to_page_images_with_regions,
    erase_highlight_boxes,
    extract_pdf_page_chars,
    extract_text_and_font_size_for_box,
    is_highlight_pixel,
    merge_close_boxes,
    pdf_to_images_with_regions,
    scan_text_tags,
    strip_tag_syntax,
)
from handwritesim.core.models import HandwritingParams, HandwritingRole, TextRegion


# ---------------------------------------------------------------------------
# 高亮像素与颜色分类
# ---------------------------------------------------------------------------
def test_highlight_pixel_classifier() -> None:
    # 标准高亮色
    assert is_highlight_pixel(255, 255, 0)     # 黄
    assert is_highlight_pixel(0, 255, 0)       # 绿
    assert is_highlight_pixel(0, 255, 255)     # 青
    assert is_highlight_pixel(255, 0, 255)     # 品红
    assert is_highlight_pixel(255, 105, 180)   # 粉红
    assert is_highlight_pixel(100, 180, 255)   # 浅蓝
    assert is_highlight_pixel(255, 80, 80)     # 浅红
    # 灰度/黑白背景与文字
    assert not is_highlight_pixel(255, 255, 255)
    assert not is_highlight_pixel(0, 0, 0)
    assert not is_highlight_pixel(30, 30, 30)
    assert not is_highlight_pixel(128, 128, 128)
    assert not is_highlight_pixel(240, 240, 240)
    assert not is_highlight_pixel(200, 205, 202)  # 轻微抗锯齿灰边


def test_highlight_mask_fast_path_matches_float_rule() -> None:
    """整数快速路径与旧浮点除法规则在 RGB / RGBA 上都逐像素一致。"""
    rng = np.random.default_rng(20261231)
    for channels in (3, 4):
        arr = rng.integers(0, 256, size=(48, 80, channels), dtype=np.uint8)
        # 边界样本：饱和度恰好 0.20、亮度恰好 120、灰度差恰好 30
        arr[0, 0, :3] = (120, 120, 96)
        arr[0, 1, :3] = (125, 125, 100)
        arr[0, 2, :3] = (100, 100, 70)
        mx = arr.max(axis=-1).astype(np.int16)
        mn = arr.min(axis=-1).astype(np.int16)
        diff = mx - mn
        expected = (diff >= 30) & (mx >= 120) & (diff / np.maximum(mx, 1) >= 0.20)
        assert np.array_equal(_highlight_mask(arr), expected), channels


def test_classify_highlight_color_names() -> None:
    assert classify_highlight_color(255, 255, 0) == "yellow"
    assert classify_highlight_color(0, 255, 0) == "green"
    assert classify_highlight_color(0, 255, 255) == "cyan"
    assert classify_highlight_color(255, 0, 255) == "magenta"
    assert classify_highlight_color(255, 105, 180) == "pink"
    assert classify_highlight_color(255, 80, 80) == "red"
    assert classify_highlight_color(80, 80, 255) == "blue"
    assert classify_highlight_color(100, 180, 255) == "cyan"  # gf>150 且 rf<150 优先判青


# ---------------------------------------------------------------------------
# 高亮框检测 / 合并 / 擦除
# ---------------------------------------------------------------------------
def test_detect_highlight_boxes_and_erase() -> None:
    img = Image.new("RGB", (400, 300), (255, 255, 255))
    arr = np.array(img)
    arr[60:90, 50:150] = (255, 255, 0)      # 黄 (50,60) 100x30
    arr[150:170, 200:280] = (0, 255, 255)   # 青 (200,150) 80x20
    arr[10:15, 10:15] = (255, 0, 0)         # 5x5 噪点（应被过滤）
    img = Image.fromarray(arr)

    boxes = detect_highlight_boxes(img)
    assert len(boxes) == 2, "应检测到 2 个有效高亮框并过滤噪点"

    b1 = next(b for b in boxes if b.min_x == 50 and b.min_y == 60)
    assert (b1.width(), b1.height()) == (100, 30)
    assert b1.highlight == "yellow"

    b2 = next(b for b in boxes if b.min_x == 200 and b.min_y == 150)
    assert (b2.width(), b2.height()) == (80, 20)
    assert b2.highlight == "cyan"

    # 擦除后高亮区域应变为纯白
    erase_highlight_boxes(img, boxes)
    out = np.asarray(img)
    assert (out[60:90, 50:150] == 255).all()
    assert (out[150:170, 200:280] == 255).all()


def test_highlight_pixel_excludes_dark_saturated_color() -> None:
    """深色高饱和插画/描边（如深红印章）不应被当作高亮底色。"""
    assert not is_highlight_pixel(110, 20, 20)
    assert not is_highlight_pixel(30, 90, 110)
    assert is_highlight_pixel(255, 255, 0)
    assert is_highlight_pixel(100, 180, 255)


def test_detect_highlight_boxes_rejects_compact_logos_with_text_boxes() -> None:
    """金色 logo / 彩色校徽是紧凑色块，不是高亮；只保留盖住文字或呈行带的框。"""
    arr = np.full((600, 400, 3), 255, dtype=np.uint8)
    # 金色镂空徽标（87x47，紧凑图案）
    arr[80:127, 100:187] = (218, 165, 32)
    arr[85:122, 105:182] = 255
    arr[95:112, 115:175] = (218, 165, 32)
    # 蓝色校徽（65x65，紧凑图案）
    arr[80:145, 250:315] = (30, 100, 200)
    arr[85:140, 255:310] = 255
    arr[105:120, 270:295] = (30, 100, 200)
    # 真实高亮行带（100x30）与带内文字
    arr[400:430, 50:150] = (255, 255, 0)
    arr[408:422, 60:70] = 0
    arr[408:422, 80:90] = 0
    img = Image.fromarray(arr)
    text_boxes = [
        (60.0, 408.0, 70.0, 422.0),
        (80.0, 408.0, 90.0, 422.0),
        (320.0, 90.0, 360.0, 110.0),  # 页眉正文，与徽标不重叠
    ]

    boxes = detect_highlight_boxes(img, text_boxes)
    assert len(boxes) == 1, f"只应检出真实高亮框，实际 {boxes}"
    assert (boxes[0].min_x, boxes[0].min_y, boxes[0].max_x, boxes[0].max_y) == (50, 400, 149, 429)
    assert boxes[0].highlight == "yellow"

    # 不传 text_boxes 时保持旧 API 行为不变
    assert len(detect_highlight_boxes(img)) >= 2


def test_dense_text_highlight_survives_detection() -> None:
    """高亮上覆盖密集文字时连通域填充率会下降，不应被图案填充率过滤误杀。"""
    arr = np.full((300, 400, 3), 255, dtype=np.uint8)
    arr[60:90, 50:150] = (255, 255, 0)
    text_boxes = []
    for y in range(63, 88, 7):
        for x in range(53, 148, 9):
            arr[y:y + 5, x:x + 7] = 0
            text_boxes.append((float(x), float(y), float(x + 7), float(y + 5)))
    boxes = detect_highlight_boxes(Image.fromarray(arr), text_boxes)
    assert len(boxes) == 1
    assert (boxes[0].min_x, boxes[0].min_y, boxes[0].max_x, boxes[0].max_y) == (50, 60, 149, 89)


def _hollow_rect(arr: np.ndarray, y0: int, y1: int, x0: int, x1: int, rgb, ring: int = 5) -> None:
    """画一个镂空矩形（上下边 + 左右边，内部留白），模拟横幅式 logo / 带框线的装饰条。

    这类图形宽高比与高亮行带无异，但外接矩形大半留白：左右边贯穿每一行，
    每一行都「有内容」却只有两侧 2*ring 像素，按行密度仅 0.05~0.3；
    只有填充率能把它们和真正的色带（≥0.78）区分开。
    """
    arr[y0:y1, x0:x1] = rgb
    arr[y0 + ring:y1 - ring, x0 + ring:x1 - ring] = 255


def test_fill_ratio_rejects_wide_hollow_graphic_without_text_boxes() -> None:
    """text_boxes=None 路径：宽扁镂空图形被填充率过滤，真正的高亮带（内含深色文字像素）保留。"""
    arr = np.full((600, 400, 3), 255, dtype=np.uint8)
    # 宽扁镂空横幅 300x50（填充率 ≈0.23），宽高比 6 与行带无异
    _hollow_rect(arr, 40, 90, 50, 350, (30, 100, 200))
    # 真实高亮带 200x30，内有稀疏深色文字像素（填充率 ≈0.79）
    arr[200:230, 50:250] = (255, 255, 0)
    for x in range(60, 240, 20):
        arr[208:222, x:x + 10] = 0
    img = Image.fromarray(arr)

    kept = detect_highlight_boxes(img, None, min_fill_ratio=HIGHLIGHT_MIN_FILL_RATIO)
    assert len(kept) == 1, f"只应保留真实高亮带，实际 {kept}"
    assert (kept[0].min_x, kept[0].min_y, kept[0].max_x, kept[0].max_y) == (50, 200, 249, 229)
    assert kept[0].highlight == "yellow"

    # 默认不传阈值时保持旧行为：镂空横幅仍被检出
    assert len(detect_highlight_boxes(img)) == 2


def test_fill_ratio_cannot_reject_solid_block_but_aspect_ratio_does() -> None:
    """实心色块填充率为 1，填充率过滤在逻辑上拒绝不了它；紧凑实心块靠行带宽高比排除。"""
    arr = np.full((200, 200, 3), 255, dtype=np.uint8)
    arr[50:90, 50:90] = (255, 255, 0)  # 40x40 实心黄块（模拟实心 logo / 校徽）
    img = Image.fromarray(arr)

    # None 路径只看填充率：实心块填充率 1.0，仍被检出
    assert len(detect_highlight_boxes(img, None, min_fill_ratio=HIGHLIGHT_MIN_FILL_RATIO)) == 1
    # 给出文字框列表（可为空）后走行带形状判定：宽高比 1.0 < 2.8 被排除
    assert detect_highlight_boxes(img, [], min_fill_ratio=HIGHLIGHT_MIN_FILL_RATIO) == []


def test_fill_ratio_skips_text_covered_boxes_and_rejects_uncovered_hollow_graphic() -> None:
    """有文字信息时：盖住文字的框（哪怕填充率仅 0.49）不做填充率检查；
    未盖住文字的宽扁镂空图形被填充率排除；未盖住文字的实心空白高亮带保留。
    这是与 PR #4 原实现（对所有框一律过滤）的关键差异。
    """
    arr = np.full((300, 400, 3), 255, dtype=np.uint8)
    # 密集文字高亮 100x30：填充率 ≈0.49 < HIGHLIGHT_MIN_FILL_RATIO，但每个文字块都在框内
    arr[60:90, 50:150] = (255, 255, 0)
    text_boxes = []
    for y in range(63, 88, 7):
        for x in range(53, 148, 9):
            arr[y:y + 5, x:x + 7] = 0
            text_boxes.append((float(x), float(y), float(x + 7), float(y + 5)))
    # 宽扁镂空横幅 350x40（填充率 ≈0.27），宽高比 8.75、高度 ≤ 页高 15%，能过行带形状
    _hollow_rect(arr, 200, 240, 20, 370, (30, 100, 200))
    # 空白处的实心高亮带 200x30（填充率 1.0），未盖住任何文字
    arr[250:280, 20:220] = (0, 255, 255)
    img = Image.fromarray(arr)

    kept = detect_highlight_boxes(img, text_boxes, min_fill_ratio=HIGHLIGHT_MIN_FILL_RATIO)
    assert [(b.min_x, b.min_y, b.max_x, b.max_y, b.highlight) for b in kept] == [
        (50, 60, 149, 89, "yellow"),    # 盖住文字 → 不看填充率
        (20, 250, 219, 279, "cyan"),    # 未盖住文字 → 行带形状 + 填充率均通过
    ], f"实际 {kept}"
    # 默认不传阈值：镂空横幅凭行带形状漏过
    assert len(detect_highlight_boxes(img, text_boxes)) == 3


def test_fill_ratio_default_zero_preserves_legacy_results() -> None:
    """回归（差分对照，非恒真）：min_fill_ratio 默认/0.0 与 HEAD 行为逐框一致。

    HEAD 的 None 路径直接返回 _detect_highlight_boxes_raw；[] 路径在其上只做
    行带形状过滤。夹具里特意放一个 40x40 实心块，让 [] 路径确实比 raw 少一框。
    """
    arr = np.full((600, 400, 3), 255, dtype=np.uint8)
    _hollow_rect(arr, 40, 90, 50, 350, (30, 100, 200))
    arr[200:230, 50:250] = (255, 255, 0)
    for x in range(60, 240, 20):
        arr[208:222, x:x + 10] = 0
    arr[400:430, 50:150] = (0, 255, 255)
    arr[500:540, 50:90] = (255, 255, 0)  # 40x40 实心块：仅凭宽高比被 [] 路径排除
    img = Image.fromarray(arr)

    raw = _detect_highlight_boxes_raw(img)
    page_height = arr.shape[0]
    head_list_path = [
        b for b in raw
        if b.height() > 0 and b.width() / b.height() >= 2.8 and b.height() <= page_height * 0.15
    ]
    assert len(raw) == 4 and len(head_list_path) == 3, "夹具必须让两条 HEAD 路径结果不同"

    assert detect_highlight_boxes(img) == raw
    assert detect_highlight_boxes(img, None, min_fill_ratio=0.0) == raw
    assert detect_highlight_boxes(img, []) == head_list_path
    assert detect_highlight_boxes(img, [], min_fill_ratio=0.0) == head_list_path


def test_fill_ratio_rejects_outline_graphic_with_blank_interior() -> None:
    """按「有内容的行」计密度后，框线图形（上下边 + 左右边、中间整片空白）仍必须被拒：
    左右边贯穿每一行，每一行都算「有内容」，但每行只有两侧 10px，密度 ≈0.15。
    这是新公式与「把空白行剔出分母」之间必须守住的边界。"""
    arr = np.full((600, 400, 3), 255, dtype=np.uint8)
    _hollow_rect(arr, 100, 180, 50, 350, (30, 100, 200))  # 300x80 框线，内部 70x290 整片空白
    arr[400:430, 50:250] = (255, 255, 0)  # 真实高亮带 200x30
    img = Image.fromarray(arr)

    kept = detect_highlight_boxes(img, [], min_fill_ratio=HIGHLIGHT_MIN_FILL_RATIO)
    assert [(b.min_x, b.min_y, b.max_x, b.max_y, b.highlight) for b in kept] == [
        (50, 400, 249, 429, "yellow"),
    ], f"框线图形不应凭行带形状漏过，实际 {kept}"
    # 默认不传阈值：框线凭宽高比 3.75、高度 80 ≤ 页高 15%（90）漏过
    assert len(detect_highlight_boxes(img, [])) == 2


def test_fill_ratio_keeps_multiline_highlight_without_text_layer() -> None:
    """回归（reviewer 发现）：无文本层扫描件里 3 行同色高亮被 merge_close_boxes 合成
    一个段落框，行间留白不能进填充率分母——否则合并框填充率 ≈0.44 低于阈值被误拒，
    而 HEAD 凭行带形状是保留的。
    """
    arr = np.full((2000, 600, 3), 255, dtype=np.uint8)
    for top in (200, 265, 330):  # 3 行色带 30px、pitch 65px → 合并框 500x160
        arr[top:top + 30, 50:550] = (255, 255, 0)
        for x in range(60, 540, 20):  # 扫描件里被高亮的文字是栅格化的深色像素
            arr[top + 8:top + 22, x:x + 10] = 0
    img = Image.fromarray(arr)

    # HEAD 行为参考：凭行带形状（宽高比 3.1、高度 ≤ 页高 15%）整段保留
    legacy = detect_highlight_boxes(img, [])
    assert [(b.min_x, b.min_y, b.max_x, b.max_y) for b in legacy] == [(50, 200, 549, 359)]

    kept = detect_highlight_boxes(img, [], min_fill_ratio=HIGHLIGHT_MIN_FILL_RATIO)
    assert [(b.min_x, b.min_y, b.max_x, b.max_y, b.highlight) for b in kept] == [
        (50, 200, 549, 359, "yellow"),
    ], f"多行高亮合并框不应因行间留白被填充率误拒，实际 {kept}"


def test_pdf_import_wires_fill_ratio_threshold_into_detection(tmp_path, monkeypatch) -> None:
    """生产接线：pdf_to_images_with_regions 经模块全局名调用 detect_highlight_boxes，
    必须把 HIGHLIGHT_MIN_FILL_RATIO 传进去。否则常量被改坏（如置 0）时单元测试仍全绿、
    生产却已漏保护——本用例用 img2pdf 无文本层 PDF 走完整链路，既查传参也查结果。
    """
    import img2pdf

    import handwritesim.core.doc_render as doc_render

    arr = np.full((600, 400, 3), 255, dtype=np.uint8)
    _hollow_rect(arr, 40, 90, 50, 350, (30, 100, 200))  # 宽扁镂空横幅：仅凭填充率被拒
    arr[200:230, 50:250] = (255, 255, 0)  # 真实高亮带
    src = tmp_path / "wire_src.png"
    Image.fromarray(arr).save(src)
    pdf_path = tmp_path / "wire.pdf"
    pdf_path.write_bytes(img2pdf.convert([str(src)]))

    seen: list[float] = []
    real_detect = doc_render.detect_highlight_boxes

    def spy(img, text_boxes=None, *, min_fill_ratio=0.0):
        seen.append(min_fill_ratio)
        return real_detect(img, text_boxes, min_fill_ratio=min_fill_ratio)

    monkeypatch.setattr(doc_render, "detect_highlight_boxes", spy)
    paths, regions = pdf_to_images_with_regions(pdf_path, tmp_path / "out", dpi=72)

    assert seen, "pdf_to_images_with_regions 必须经过 detect_highlight_boxes"
    assert set(seen) == {HIGHLIGHT_MIN_FILL_RATIO}, f"实际传入的阈值 {seen}"
    assert len(paths) == 1
    # 结果层面同样钉住：镂空横幅不得成为区域，只有真实高亮带留下
    assert [r.highlight for r in regions] == ["yellow"], f"实际 {regions}"


def test_erase_highlight_boxes_scopes_residual_cleanup() -> None:
    """残留清理只在高亮框附近进行，不能抹掉页面别处的同色 logo。"""
    arr = np.full((300, 400, 3), 255, dtype=np.uint8)
    # 高亮框 + 框外 2px 溢色
    arr[60:90, 50:150] = (255, 255, 0)
    arr[58:60, 60:140] = (255, 255, 0)
    # 页面另一处的金色 logo（同色系高饱和图案）
    arr[10:50, 250:320] = (218, 165, 32)
    arr[15:45, 255:315] = 255
    arr[25:35, 270:300] = (218, 165, 32)

    box = BoundingBox(50, 60, 149, 89, "yellow")
    erase_highlight_boxes(arr, [box])

    assert (arr[58:90, 50:150] == 255).all(), "高亮框及近处溢色应被清白"
    assert (arr[25:35, 270:300] == (218, 165, 32)).all(), "远处同色 logo 必须保留"


def test_merge_four_consecutive_line_highlight_boxes() -> None:
    """4 行间距 25px 的连续同色高亮框应合并为 1 个段落包围盒。"""
    boxes = [BoundingBox(100, 50 + i * 45, 400, 70 + i * 45, "yellow") for i in range(4)]
    merged = merge_close_boxes(boxes)
    assert len(merged) == 1
    assert (merged[0].min_x, merged[0].max_x) == (100, 400)
    assert (merged[0].min_y, merged[0].max_y) == (50, 205)
    assert merged[0].highlight == "yellow"


def test_merge_does_not_swallow_across_unhighlighted_lines() -> None:
    """回归：间隔 109px（跨一行未高亮内容）的同色高亮框不应被累计大框吞并。"""
    boxes = [BoundingBox(100, 50 + i * 45, 400, 70 + i * 45, "yellow") for i in range(4)]
    boxes.append(BoundingBox(150, 314, 350, 334, "yellow"))
    merged = merge_close_boxes(boxes)
    assert len(merged) == 2
    assert merged[0].max_y == 205
    assert merged[1].min_y == 314


# ---------------------------------------------------------------------------
# 占位标签
# ---------------------------------------------------------------------------
def test_scan_text_tags() -> None:
    m1 = scan_text_tags(list("请在此处手写：{{ 签名 }}，祝好！"))
    assert [x.inner_text for x in m1] == ["签名"]

    m2 = scan_text_tags(list("意见：【同意批准】 日期：【2026-09-02】"))
    assert [x.inner_text for x in m2] == ["同意批准", "2026-09-02"]

    m3 = scan_text_tags(list("空标签：{{}} 以及未闭合标签 {{ 未闭合"))
    assert [x.inner_text for x in m3] == [""]


def test_strip_tag_syntax() -> None:
    assert strip_tag_syntax("纯文本内容") == "纯文本内容"
    assert strip_tag_syntax("{{ 签名 }}") == "签名"
    assert strip_tag_syntax("{{手写:张三}}") == "张三"
    assert strip_tag_syntax("{{手写1: 李四}}") == "李四"
    assert strip_tag_syntax("{{打印: 2026-09-02}}") == "2026-09-02"
    assert strip_tag_syntax("【同意批准】") == "同意批准"
    assert strip_tag_syntax("【手写：王五】") == "王五"
    assert strip_tag_syntax("{{}}") == ""
    assert strip_tag_syntax("【】") == ""
    assert strip_tag_syntax("   {{  审核通过  }}   ") == "审核通过"
    assert strip_tag_syntax("前缀 {{手写:内容}} 后缀") == "前缀 内容 后缀"
    assert strip_tag_syntax("前缀 【手写：结论】 后缀") == "前缀 结论 后缀"


# ---------------------------------------------------------------------------
# 框内文字与字号提取
# ---------------------------------------------------------------------------
def _line_chars(text: str, x0: float, y0: float, size: float, step: float = 35.0):
    return [
        ExtractedChar(ch, x0 + k * step, y0, x0 + k * step + 30.0, y0 + 30.0, size)
        for k, ch in enumerate(text)
    ]


def test_extract_text_and_font_size_for_box() -> None:
    scale = 200.0 / 72.0
    chars = [
        *_line_chars("张三", 100.0, 50.0, 12.0, step=25.0),
        ExtractedChar("外", 500.0, 500.0, 520.0, 520.0, 10.0),
    ]
    text, fs, _, _ = extract_text_and_font_size_for_box(
        chars, BoundingBox(95, 45, 150, 75), scale
    )
    assert text == "张三"
    assert fs == round(12.0 * scale)

    # 空高亮框
    text2, _, _, _ = extract_text_and_font_size_for_box(
        chars, BoundingBox(300, 300, 350, 330), scale
    )
    assert text2 == ""


def test_extract_sorts_characters_reading_order() -> None:
    """乱序的多行字符应按阅读顺序还原（行间换行、行内从左到右）。"""
    chars = [
        ExtractedChar("行", 90.0, 139.0, 105.0, 155.0, 12.0),
        ExtractedChar("一", 70.0, 101.0, 85.0, 116.0, 12.0),
        ExtractedChar("第", 50.0, 100.0, 65.0, 115.0, 12.0),
        ExtractedChar("二", 70.0, 141.0, 85.0, 156.0, 12.0),
        ExtractedChar("行", 90.0, 99.0, 105.0, 114.0, 12.0),
        ExtractedChar("第", 50.0, 140.0, 65.0, 155.0, 12.0),
    ]
    text, _, _, _ = extract_text_and_font_size_for_box(
        chars, BoundingBox(45, 95, 110, 160), 1.0
    )
    assert text == "第一行\n第二行"


def test_extract_multiline_line_spacing_and_indent() -> None:
    """多行提取应检测行距（pitch - 字号）与首行缩进（em）。"""
    chars = [
        *_line_chars("第一行", 120.0, 35.0, 30.0),   # 首行缩进 60px = 2em
        *_line_chars("第二行", 60.0, 75.0, 30.0),
        *_line_chars("第三行", 60.0, 115.0, 30.0),
    ]
    text, fs, ls, indent = extract_text_and_font_size_for_box(
        chars, BoundingBox(50, 30, 250, 150), 1.0
    )
    assert text == "第一行\n第二行\n第三行"
    assert fs == 30
    assert abs(ls - 10.0) < 1e-3  # pitch 40 - 字号 30
    assert indent == 2.0


def test_resolve_font_size_falls_back_when_raw_inflated() -> None:
    """raw 字号被嵌入字体矩阵放大（如 Word 中文 PDF 返回 221 而实际 10.5pt）
    时，应回退到全角字符紧包围盒高度估计，而不是产生 20 倍字号。"""
    from handwritesim.core.doc_render import _resolve_font_size_px

    scale = 200.0 / 72.0
    # loose 高 21.12pt、tight 高 10.18pt、raw 字号 221（Word 等线字体实测值）
    chars = [
        ExtractedChar("张", 0, 0, 21.12, 21.12, 221.0, glyph_h_pt=10.18),
        ExtractedChar("三", 25, 0, 46.12, 21.12, 221.0, glyph_h_pt=10.19),
        ExtractedChar("丰", 50, 0, 71.12, 21.12, 221.0, glyph_h_pt=10.15),
    ]
    fs = _resolve_font_size_px(chars, scale)
    assert fs == round(10.19 * scale)  # ≈28px，而非 221×scale≈614

    # raw 字号与包围盒一致（常规 PDF）时保持原值
    chars_ok = [
        ExtractedChar("H", 0, 0, 18, 26.78, 24.0, glyph_h_pt=17.3),
        ExtractedChar("i", 20, 0, 30, 26.78, 24.0, glyph_h_pt=11.9),
    ]
    assert _resolve_font_size_px(chars_ok, scale) == round(24.0 * scale)

    # raw 轻度偏大（pdfium-render 场景，仍在可信区间）+ 存在全角字符：
    # 取 min(raw, 全角紧包围盒) —— 宁可略小也不放不下（与 Rust 版对齐）
    chars_slight = [
        ExtractedChar("张", 0, 0, 21.12, 21.12, 11.16, glyph_h_pt=10.18),
        ExtractedChar("三", 25, 0, 46.12, 21.12, 11.16, glyph_h_pt=10.19),
    ]
    assert _resolve_font_size_px(chars_slight, scale) == round(10.19 * scale)


# ---------------------------------------------------------------------------
# 高亮框 + 标签区域合并与角色分配
# ---------------------------------------------------------------------------
def test_combine_page_regions() -> None:
    scale = 200.0 / 72.0
    highlight_boxes = [
        BoundingBox(50, 100, 250, 140, "yellow"),
        BoundingBox(300, 500, 400, 530, "cyan"),
    ]
    tag_regions = [
        TextRegion(x=60, y=105, w=80, h=20, text="请签名", page=1, font_size=28),
        TextRegion(x=100, y=300, w=120, h=25, text="独立标签", page=1, font_size=24),
    ]
    page_chars = [
        ExtractedChar(ch, 60 + k * 25, 105, 80 + k * 25, 125, 12.0)
        for k, ch in enumerate("请签名")
    ]

    combined = combine_page_regions(highlight_boxes, tag_regions, page_chars, 1, scale)
    assert len(combined) == 3

    # 1. 与字符重叠的高亮框：使用高亮框尺寸 + 提取的文字/字号，分配角色 2
    r1 = next(r for r in combined if r.x == 50 and r.y == 100)
    assert (r1.w, r1.h) == (201, 41)
    assert r1.text == "请签名"
    assert r1.page == 1
    assert r1.font_size == round(12.0 * scale)
    assert r1.role_id == 2
    assert r1.highlight == "yellow"

    # 2. 独立标签（未与高亮框重叠）：默认角色 0
    r2 = next(r for r in combined if r.x == 100 and r.y == 300)
    assert r2.text == "独立标签"
    assert r2.font_size == 24
    assert r2.role_id == 0
    assert r2.highlight is None

    # 3. 无文字高亮框：分配角色 3
    r3 = next(r for r in combined if r.x == 300 and r.y == 500)
    assert r3.text == ""
    assert r3.role_id == 3
    assert r3.highlight == "cyan"


def test_combine_allocates_same_role_for_same_color_across_pages() -> None:
    """同一高亮颜色跨页应映射到同一角色（color_map 为共享状态）。"""
    color_map: dict[str, int] = {}
    next_role_id = [2]
    page1 = combine_page_regions_with_role_map(
        [BoundingBox(10, 10, 100, 40, "yellow")], [], [], 1, 1.0, color_map, next_role_id
    )
    page2 = combine_page_regions_with_role_map(
        [BoundingBox(10, 10, 100, 40, "yellow"), BoundingBox(10, 60, 100, 90, "green")],
        [], [], 2, 1.0, color_map, next_role_id,
    )
    assert page1[0].role_id == 2
    assert page2[0].role_id == 2   # 黄色跨页复用角色 2
    assert page2[1].role_id == 3   # 绿色新分配角色 3


# ---------------------------------------------------------------------------
# PDF 文本层提取（手工构造带文本的 PDF）
# ---------------------------------------------------------------------------
def _make_text_pdf(path) -> str:
    """构造带两行 Helvetica 文本（24pt / 12pt）的最小 PDF。"""
    content = (
        b"BT /F1 24 Tf 72 700 Td (Hello World) Tj ET\n"
        b"BT /F1 12 Tf 72 650 Td (Small) Tj ET"
    )
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(bytes(out))
    doc.save(str(path))
    doc.close()
    return str(path)


def test_extract_pdf_page_chars_text_and_font_size(tmp_path) -> None:
    import pypdfium2 as pdfium

    pdf = _make_text_pdf(tmp_path / "text.pdf")
    doc = pdfium.PdfDocument(pdf)
    try:
        page = doc[0]
        chars = extract_pdf_page_chars(page, dpi=72)
        # 零尺寸控制符（\r\n）应被过滤，只留下可见字符
        text = "".join(c.ch for c in chars)
        assert text.replace(" ", "") == "HelloWorldSmall"
        hello = [c for c in chars if c.font_size_pt == 24.0]
        small = [c for c in chars if c.font_size_pt == 12.0]
        assert len(hello) == 11 and len(small) == 5
        # 坐标原点在左上：Hello(基线 700) 在 Small(基线 650) 上方
        assert min(c.min_y for c in hello) < min(c.min_y for c in small)
        # 72dpi 下像素坐标与 PDF 点一致
        first = hello[0]
        assert first.min_x == pytest.approx(72.0, abs=1.0)

        # 框住 Hello World 的包围盒 -> 提取文本与字号
        box = BoundingBox(60, 60, 220, 100)  # y: 792-722=70 .. 792-695=97
        text2, fs, _, _ = extract_text_and_font_size_for_box(chars, box, 1.0)
        assert text2 == "Hello World"
        assert fs == 24
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# 端到端：img2pdf 生成的高亮色块页 -> 检测 + 擦除 + 角色分配
# ---------------------------------------------------------------------------
def _system_font() -> str:
    for candidate in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
    ):
        if os.path.exists(candidate):
            return candidate
    pytest.skip("未找到系统 CJK 字体")


def _make_highlight_pdf(tmp_path, blocks_per_page):
    """blocks_per_page: 每页的高亮色块列表 [(y0, y1, x0, x1, rgb), ...]。"""
    import img2pdf

    src_paths = []
    for i, blocks in enumerate(blocks_per_page):
        arr = np.full((300, 400, 3), 255, dtype=np.uint8)
        for y0, y1, x0, x1, rgb in blocks:
            arr[y0:y1, x0:x1] = rgb
        p = tmp_path / f"hl_src_{i}.png"
        Image.fromarray(arr).save(p)
        src_paths.append(str(p))
    pdf_path = tmp_path / "hl.pdf"
    pdf_path.write_bytes(img2pdf.convert(src_paths))
    return str(pdf_path)


def test_pdf_to_images_with_regions_end_to_end(tmp_path) -> None:
    pdf = _make_highlight_pdf(tmp_path, [
        [(60, 90, 50, 150, (255, 255, 0)), (150, 170, 200, 320, (180, 255, 180))],
        [(100, 140, 80, 300, (0, 255, 255))],
    ])
    paths, regions = pdf_to_images_with_regions(pdf, tmp_path / "out", dpi=72)

    assert len(paths) == 2
    assert [r.highlight for r in regions] == ["yellow", "green", "cyan"]
    assert [r.role_id for r in regions] == [2, 3, 4]
    assert [r.page for r in regions] == [1, 1, 2]
    # 区域按从上到下排序
    assert [r.y for r in regions if r.page == 1] == sorted(r.y for r in regions if r.page == 1)

    # 输出底图中高亮被擦除为纯白
    out0 = np.asarray(Image.open(paths[0]).convert("RGB"))
    assert (out0[60:90, 50:150] == 255).all()
    assert (out0[150:170, 200:320] == 255).all()
    out1 = np.asarray(Image.open(paths[1]).convert("RGB"))
    assert (out1[100:140, 80:300] == 255).all()


def _make_logo_and_highlight_pdf(path) -> str:
    """构造带文本层、彩色徽标和真实高亮的 PDF（72 dpi，页面 612x792）。"""
    content = (
        b"q\n"
        # 金色镂空 logo：图像坐标 x 72..150, y 52..92（78x40，紧凑色块）
        b"0.855 0.647 0.125 rg 72 700 78 40 re f\n"
        b"1 1 1 rg 76 704 70 32 re f\n"
        b"0.855 0.647 0.125 rg 90 712 40 16 re f\n"
        # 蓝色校徽：图像坐标 x 200..256, y 36..92（56x56，紧凑色块）
        b"0.118 0.392 0.784 rg 200 700 56 56 re f\n"
        b"1 1 1 rg 204 704 48 48 re f\n"
        b"0.118 0.392 0.784 rg 215 718 26 20 re f\n"
        # 黄色高亮行带：图像坐标 x 72..372, y 164..192
        b"1 1 0 rg 72 600 300 28 re f\n"
        b"Q\n"
        b"BT /F1 10 Tf 330 715 Td (Header) Tj ET\n"
        b"BT /F1 12 Tf 80 608 Td (Please write here) Tj ET\n"
    )
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(bytes(out))
    doc.save(str(path))
    doc.close()
    return str(path)


def test_pdf_to_images_with_regions_preserves_colored_logo(tmp_path) -> None:
    """真实 PDF 导入：金色 logo / 蓝色校徽必须保留，不被误当高亮擦白或生成区域。"""
    pdf = _make_logo_and_highlight_pdf(tmp_path / "logo_and_highlight.pdf")
    paths, regions = pdf_to_images_with_regions(pdf, tmp_path / "out", dpi=72)

    assert len(paths) == 1
    assert len(regions) == 1, f"只应为真实高亮生成 1 个区域，实际 {regions}"
    assert regions[0].highlight == "yellow"

    out = np.asarray(Image.open(paths[0]).convert("RGB"))
    # 徽标内部实心块仍为原色
    gold = np.array([218, 165, 32])
    blue = np.array([30, 100, 200])
    assert np.any((np.abs(out[64:78, 92:128].astype(int) - gold) < 20).all(axis=-1)), (
        "金色 logo 不应被擦白"
    )
    assert np.any((np.abs(out[56:74, 217:239].astype(int) - blue) < 20).all(axis=-1)), (
        "蓝色校徽不应被擦白"
    )
    # 真实高亮（含文字）被完整擦白
    assert (out[164:192, 72:372] == 255).all(), "真实高亮区域必须被擦白"


def test_doc_render_preserves_raw_page_images(tmp_path) -> None:
    out_dir = tmp_path / "out"
    pdf = _make_highlight_pdf(tmp_path, [
        [(60, 90, 50, 150, (255, 255, 0))],
        [(100, 140, 80, 300, (0, 255, 255))],
    ])
    paths, regions = pdf_to_images_with_regions(pdf, out_dir, dpi=96, prefix="page")

    assert len(paths) == 2
    raw_path_0 = out_dir / "page_0_raw.png"
    raw_path_1 = out_dir / "page_1_raw.png"
    assert raw_path_0.exists(), f"Expected raw page image {raw_path_0} to exist"
    assert raw_path_1.exists(), f"Expected raw page image {raw_path_1} to exist"

    # raw 图像保留了原高亮像素（非白色）
    raw0_arr = np.asarray(Image.open(raw_path_0).convert("RGB"))
    assert not (raw0_arr[60:90, 50:150] == 255).all()
    assert np.allclose(raw0_arr[70:80, 60:140], [255, 255, 0], atol=10)

    # 抹白图像 paths[0] 对应的高亮区域已被抹为纯白
    erased0_arr = np.asarray(Image.open(paths[0]).convert("RGB"))
    assert (erased0_arr[60:90, 50:150] == 255).all()

    # 第 2 页验证
    raw1_arr = np.asarray(Image.open(raw_path_1).convert("RGB"))
    assert not (raw1_arr[100:140, 80:300] == 255).all()
    assert np.allclose(raw1_arr[110:130, 90:290], [0, 255, 255], atol=10)

    erased1_arr = np.asarray(Image.open(paths[1]).convert("RGB"))
    assert (erased1_arr[100:140, 80:300] == 255).all()


def test_document_import_unsupported_type(tmp_path) -> None:
    with pytest.raises(ValueError):
        document_to_page_images_with_regions(tmp_path / "a.txt", tmp_path)


def test_pdf_no_highlight_yields_no_regions(tmp_path) -> None:
    """白底纯文本 PDF（无高亮无标签）不应产生区域。"""
    pdf = _make_text_pdf(tmp_path / "plain.pdf")
    paths, regions = pdf_to_images_with_regions(pdf, tmp_path / "out", dpi=72)
    assert len(paths) == 1
    assert regions == []


# ---------------------------------------------------------------------------
# 区域绑定角色的引擎渲染
# ---------------------------------------------------------------------------
def _region_engine_params(tmp_path, roles=None):
    bg = tmp_path / "bg.png"
    Image.new("RGB", (600, 500), "white").save(bg)
    return HandwritingParams(
        font_path=_system_font(),
        background_path=str(bg),
        font_size=36,
        line_spacing=97,  # 模拟整页预设的大行距
        roles=roles,
    )


def test_region_inherits_role_attributes(tmp_path) -> None:
    """区域未显式指定的字体/颜色/字号/扰动应继承绑定的角色。"""
    from handwritesim.core.engine_fast import FastEngine

    params = _region_engine_params(tmp_path, roles=[
        HandwritingRole(id=0, name="默认手写"),
        HandwritingRole(id=1, name="打印体", printed=True),
        HandwritingRole(
            id=2, name="高亮角色", font_path=_system_font(),
            font_size=26, color="#ff0000", printed=False,
            word_spacing=5, line_spacing=30,
        ),
    ])
    region = TextRegion(x=10, y=10, w=200, h=40, text="继承测试", role_id=2)
    engine = FastEngine(seed=1)
    rp = engine._region_params(params, region)
    assert rp.font_path == params.roles[2].font_path
    assert rp.color == "#ff0000"
    assert rp.font_size == 26
    assert rp.word_spacing == 5
    # 角色行距优先于自然行距推断
    assert rp.line_spacing == 30


def test_region_role_printed_zero_perturbation(tmp_path) -> None:
    """绑定打印体角色的区域应零扰动：不同 seed 输出完全一致。"""
    from handwritesim.core.engine import HandwritingEngine

    def render(seed) -> np.ndarray:
        params = _region_engine_params(tmp_path, roles=[
            HandwritingRole(id=0, name="默认手写"),
            HandwritingRole(id=1, name="打印体", printed=True, color="#333333"),
        ])
        params.regions = [
            TextRegion(x=50, y=50, w=300, h=60, text="打印角色区域", role_id=1)
        ]
        return np.asarray(
            HandwritingEngine(backend="fast", seed=seed).render_preview(params).convert("RGB")
        )

    a = render(11)
    b = render(22)
    assert np.array_equal(a, b), "打印体角色区域零扰动，跨 seed 应逐像素一致"
    assert (a != 255).any(), "区域应有墨迹"


def test_small_region_layout_produces_visible_ink(tmp_path) -> None:
    """矮单行区域在整页大行距预设下仍应在框内出墨（首行基线修复）。"""
    from handwritesim.core.engine import HandwritingEngine

    params = _region_engine_params(tmp_path)
    params.regions = [
        TextRegion(x=10, y=10, w=200, h=44, text="思想汇报", printed=True)
    ]
    img = HandwritingEngine(backend="fast", seed=5).render_preview(params)
    ink = np.asarray(img.convert("L")) < 128
    inner = ink[10:54, 10:210]
    assert inner.any(), "矮区域 (h=44, font_size=36) 内应生成有效墨迹"


def test_multiline_region_renders_with_clean_line_spacing(tmp_path) -> None:
    """多行区域的行间应有清晰分隔（自然行距，不继承整页 97px 行距）。"""
    from handwritesim.core.engine import HandwritingEngine

    params = _region_engine_params(tmp_path)
    params.regions = [
        TextRegion(
            x=20, y=20, w=320, h=150,
            text="第一行测试内容\n第二行排版内容\n第三行验证内容",
            printed=True,
        )
    ]
    img = HandwritingEngine(backend="fast", seed=42).render_preview(params)
    ink = np.asarray(img.convert("L")) < 128
    inner = ink[20:170, 20:340]
    assert inner.any()
    rows_with_ink = inner.any(axis=1)
    # 统计连续墨迹带数量 = 3 行
    bands = 0
    prev = False
    for v in rows_with_ink:
        if v and not prev:
            bands += 1
        prev = v
    assert bands == 3, f"3 行文本应产生 3 个墨迹带，实际 {bands}"


# ---------------------------------------------------------------------------
# 区域扰动比例缩放 / 行距盒高收敛 / 末行保留（对齐 Rust 暂存修复）
# ---------------------------------------------------------------------------
def test_region_noise_sigma_scaled_by_font_ratio(tmp_path) -> None:
    """小字号区域的噪声 σ 应按 区域字号/主字号 比例缩小，避免字被"摇散"。"""
    from handwritesim.core.engine_fast import FastEngine

    params = _region_engine_params(tmp_path)
    params.font_size = 100
    params.word_spacing_sigma = 8
    params.line_spacing_sigma = 8
    params.font_size_sigma = 8
    params.perturb_x_sigma = 8
    params.perturb_y_sigma = 8

    region = TextRegion(x=10, y=10, w=300, h=40, text="小字号区域", font_size=25)
    rp = FastEngine(seed=1)._region_params(params, region)
    assert rp.font_size == 25
    assert rp.word_spacing_sigma == pytest.approx(2.0)   # 8 × 25/100
    assert rp.line_spacing_sigma == pytest.approx(2.0)
    assert rp.font_size_sigma == pytest.approx(2.0)
    assert rp.perturb_x_sigma == pytest.approx(2.0)
    assert rp.perturb_y_sigma == pytest.approx(2.0)
    # 均值类参数不缩放
    assert rp.word_spacing == params.word_spacing

    # 字号与主字号一致时不缩放
    region_same = TextRegion(x=10, y=10, w=300, h=60, text="同字号", font_size=100)
    rp2 = FastEngine(seed=1)._region_params(params, region_same)
    assert rp2.perturb_x_sigma == 8


def test_region_sigma_scaling_zero_for_printed(tmp_path) -> None:
    """打印体区域 σ 已清零，比例缩放后仍为零。"""
    from handwritesim.core.engine_fast import FastEngine

    params = _region_engine_params(tmp_path)
    params.font_size = 100
    params.perturb_x_sigma = 8
    region = TextRegion(x=0, y=0, w=300, h=40, text="打印", font_size=25, printed=True)
    rp = FastEngine(seed=1)._region_params(params, region)
    assert rp.perturb_x_sigma == 0
    assert rp.font_size_sigma == 0


def test_region_line_spacing_converges_to_fit_box(tmp_path) -> None:
    """多行区域的行距超过盒高容纳上限时应收敛（内容完整优先于行距还原）。"""
    from handwritesim.core.engine_fast import FastEngine

    params = _region_engine_params(tmp_path)
    params.font_size = 36
    region = TextRegion(
        x=20, y=20, w=320, h=110,          # 3 行 × 36 号字刚好放下：上限行距 110/3-36
        text="第一行\n第二行\n第三行",
        line_spacing=30,                    # 显式大行距放不下：3×36+2×30=168 > 110
    )
    rp = FastEngine(seed=1)._region_params(params, region)
    assert rp.line_spacing == pytest.approx(110 / 3 - 36, abs=1e-6)

    # 行距本身放得下时不收紧
    region_ok = TextRegion(
        x=20, y=20, w=320, h=200, text="第一行\n第二行\n第三行", line_spacing=10
    )
    rp2 = FastEngine(seed=1)._region_params(params, region_ok)
    assert rp2.line_spacing == 10


def test_region_last_line_not_dropped_with_bottom_margin(tmp_path) -> None:
    """下边距把行距判定推严时，末行仍应渲染（排版画布 4 倍盒高 + 裁剪回盒内）。

    盒高 140、下边距 10：第三行绘制基线 104 > limit(140-10-36)，
    旧行为（排版高度=盒高）会把末行分页丢弃，只剩 2 行。
    """
    from handwritesim.core.engine import HandwritingEngine

    params = _region_engine_params(tmp_path)
    params.regions = [
        TextRegion(
            x=20, y=20, w=320, h=140,
            text="第一行\n第二行\n第三行",
            printed=True,
            margin_bottom=10,
        )
    ]
    img = HandwritingEngine(backend="fast", seed=9).render_preview(params)
    ink = np.asarray(img.convert("L")) < 128
    inner = ink[20:160, 20:340]
    rows_with_ink = inner.any(axis=1)
    bands = 0
    prev = False
    for v in rows_with_ink:
        if v and not prev:
            bands += 1
        prev = v
    assert bands == 3, f"带下边距的 3 行区域不应丢行，实际墨迹带 {bands} 个"
    # 墨迹不得越出盒底（画布 4 倍盒高的越界墨迹被裁剪回盒内）
    assert not ink[160:, 20:340].any()


def test_preview_downsample_preserves_region_role_binding(_qapp, tmp_path) -> None:
    """预览降采样重建 TextRegion 时应保留 role_id/highlight（预览与导出角色一致）。"""
    from handwritesim.gui.main_window import MainWindow

    bg = tmp_path / "wide_bg.png"
    Image.new("RGB", (5000, 1600), "white").save(bg)  # 超过预览最大宽度触发降采样
    win = MainWindow(out_dir=tmp_path / "out")
    win._ui.lineEdit.setText(_system_font())
    win._ui.lineEdit_2.setText(str(bg))
    win._regions = [
        TextRegion(x=100, y=100, w=400, h=80, text="区域文字",
                   role_id=2, highlight="yellow", font_size=30)
    ]
    params = win.collect_params()
    preview = win._downsample_preview(params)
    assert preview is not params
    r = preview.regions[0]
    assert r.role_id == 2
    assert r.highlight == "yellow"
    assert r.font_size == pytest.approx(30 * (win._preview_max_width / 5000), abs=1)


# ---------------------------------------------------------------------------
# GUI 冒烟：导入高亮 PDF -> 区域填充 + 角色同步 + 对话框角色下拉
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def _qapp():
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        pytest.skip("PySide6 不可用")
    return QApplication.instance() or QApplication([])


def test_gui_import_document_populates_regions_and_roles(_qapp, tmp_path, monkeypatch) -> None:
    from PySide6.QtWidgets import QMessageBox

    from handwritesim.gui.main_window import MainWindow

    pdf = _make_highlight_pdf(tmp_path, [
        [(60, 90, 50, 300, (255, 255, 0)), (150, 170, 200, 380, (180, 255, 180))],
    ])
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    win = MainWindow(out_dir=out_dir)
    win._ui.lineEdit.setText(_system_font())

    monkeypatch.setattr(
        "handwritesim.gui.main_window.QFileDialog.getOpenFileName",
        staticmethod(lambda *a, **k: (pdf, "")),
    )
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(
        QMessageBox,
        "exec",
        lambda self: setattr(
            self,
            "_clicked_btn",
            next(
                (b for b in self.buttons() if "提取填空框" in b.text()),
                self.defaultButton(),
            ),
        )
        or 0,
    )
    monkeypatch.setattr(
        QMessageBox, "clickedButton", lambda self: getattr(self, "_clicked_btn", None)
    )

    win._import_document()

    # 背景 & 多页底图状态
    assert win._doc_pages and len(win._doc_pages) == 1
    assert win._ui.lineEdit_2.text() == win._doc_pages[0]

    # 区域已填充并按高亮色绑定角色
    assert len(win._regions) == 2
    assert [r.highlight for r in win._regions] == ["yellow", "green"]
    assert [r.role_id for r in win._regions] == [2, 3]
    role2 = next(r for r in win._roles if r.id == 2)
    role3 = next(r for r in win._roles if r.id == 3)
    assert role2.highlight == "yellow" and "黄色" in role2.name
    assert role3.highlight == "green" and "绿色" in role3.name

    # 区域列表标签显示角色名
    labels = [win._ui.region_list.item(i).text() for i in range(win._ui.region_list.count())]
    assert any(role2.name in t for t in labels)

    # RegionDialog 角色下拉回填与回读
    from handwritesim.gui.region_dialog import RegionDialog

    dlg = RegionDialog(
        win, roles=win._roles, role_id=2, text="测试", page=1,
        main_font_size=36,
    )
    assert dlg.region_role_id == 2
    # 切到打印体角色 -> 样式联动为打印体
    idx = dlg.combo_role.findData(1)
    dlg.combo_role.setCurrentIndex(idx)
    assert dlg.region_role_id == 1
    assert dlg.region_printed is True

    # 渲染链路：collect_params 后区域携带 role_id，引擎可渲染
    from handwritesim.core.engine import HandwritingEngine

    win._ui.textEdit.setPlainText("")
    params = win.collect_params()
    assert [r.role_id for r in params.regions or []] == [2, 3]
    for region in params.regions or []:
        region.text = "填入文字"
    pages = list(HandwritingEngine(backend="fast", seed=3).generate(params))
    assert len(pages) == 1
    assert (np.asarray(pages[0].convert("L")) < 128).any()
