"""高性能引擎（FastEngine）专项测试。"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.models import (
    HandwritingParams,
    HandwritingRole,
    InkParams,
    Paragraph,
    TextRegion,
    TextRun,
)

_FONTS = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
)


def _font() -> str:
    for font in _FONTS:
        if os.path.exists(font):
            return font
    pytest.skip("未找到系统 CJK 字体")


def _ink_count(image: Image.Image) -> int:
    """白底上有墨的像素数：与墨色无关，任意覆盖率的抗锯齿边缘也计入。

    不能用 ``L < 128``：彩色墨（如 #123456，L≈46）的半透明边缘要到更高覆盖率
    才低于 128，几何完全相同的黑色与彩色字形会得到不同的计数。
    """
    return int(_ink_mask(np.asarray(image.convert("RGB"))).sum())


def _ink_mask(arr: np.ndarray) -> np.ndarray:
    """RGB 或灰度数组 → 有墨掩码（任一通道偏离白底 255）。"""
    if arr.ndim == 3:
        return (arr < 255).any(axis=2)
    return arr < 255


def _params(tmp_path: Path, text: str) -> HandwritingParams:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (400, 300), "white").save(bg)
    return HandwritingParams(
        text=text,
        font_path=_font(),
        background_path=str(bg),
        font_size=40,
        line_spacing=55,
        word_spacing=6,
        perturb_theta_sigma=0.05,
    )


def test_multi_page(tmp_path: Path) -> None:
    # 长文本应生成多页
    params = _params(tmp_path, "多页测试文本。" * 200)
    pages = list(HandwritingEngine(backend="fast").generate(params))
    assert len(pages) >= 2
    for page in pages:
        assert page.size == (400, 300)


def test_page_count_matches_handright(tmp_path: Path) -> None:
    params = _params(tmp_path, "多页测试文本。" * 50)
    fast_pages = list(HandwritingEngine(backend="fast").generate(params))
    handright_pages = list(HandwritingEngine(backend="handright").generate(params))
    assert len(fast_pages) == len(handright_pages)


def test_output_has_foreground(tmp_path: Path) -> None:
    params = _params(tmp_path, "测试")
    image = HandwritingEngine(backend="fast").render_preview(params)
    # 背景为白、字体为黑，应存在非白像素
    gray = np.asarray(image.convert("L"))
    assert gray.min() < 128


def test_save_all_multi(tmp_path: Path) -> None:
    params = _params(tmp_path, "多页测试。" * 200)
    out = tmp_path / "out"
    files = HandwritingEngine(backend="fast").save_all(params, out)
    assert len(files) >= 2
    assert all(Path(f).exists() for f in files)


def test_perturb_rotation_around_own_center() -> None:
    """旋转扰动应绕笔画自身包围盒中心，质心位移应在笔画尺寸量级。

    回归：曾将包围盒中心的 x/y 写反，导致笔画绕对角镜像点旋转，
    产生数十像素的整体错位。
    """
    from scipy import ndimage

    from handwritesim.core.engine_fast import _perturb_mask

    params = HandwritingParams(
        perturb_x_sigma=0, perturb_y_sigma=0, perturb_theta_sigma=0.05
    )
    mask = np.zeros((300, 400), dtype=bool)
    mask[240:260, 40:60] = True  # 远离对角线的两个笔画
    mask[40:60, 340:360] = True
    background = np.full((300, 400, 3), 255, dtype=np.uint8)

    canvas = _perturb_mask(mask, params, np.random.default_rng(42), background)
    fill = np.array(params.fill, dtype=np.uint8)
    out_mask = np.all(canvas == fill, axis=-1)

    labels_in, n_in = ndimage.label(mask)
    labels_out, n_out = ndimage.label(out_mask)
    assert n_out == n_in == 2

    cin = sorted(ndimage.center_of_mass(mask, labels_in, range(1, n_in + 1)))
    cout = sorted(ndimage.center_of_mass(out_mask, labels_out, range(1, n_out + 1)))
    for (iy, ix), (oy, ox) in zip(cin, cout):
        assert np.hypot(oy - iy, ox - ix) < 3


def _para_params(tmp_path: Path, paragraphs) -> HandwritingParams:
    params = _params(tmp_path, "占位")
    params.paragraphs = paragraphs
    return params


def test_paragraph_center_and_indent(tmp_path: Path) -> None:
    params = _para_params(tmp_path, [
        Paragraph("标题", align="center"),
        Paragraph("正文第一段", first_line_indent=60),
    ])
    image = HandwritingEngine(backend="fast").render_preview(params)
    assert image.size == (400, 300)
    gray = np.asarray(image.convert("L"))
    assert gray.min() < 128  # 有前景


def test_paragraph_multi_page(tmp_path: Path) -> None:
    params = _para_params(tmp_path, [
        Paragraph("标题", align="center"),
        Paragraph("很长的一段正文。" * 80),
    ])
    pages = list(HandwritingEngine(backend="fast").generate(params))
    assert len(pages) >= 2
    for page in pages:
        assert page.size == (400, 300)


def test_paragraph_center_is_centered(tmp_path: Path) -> None:
    """居中段落的每行内容应大致水平居中。"""
    params = _para_params(tmp_path, [Paragraph("标题居中", align="center")])
    image = HandwritingEngine(backend="fast").render_preview(params)
    gray = np.asarray(image.convert("L"))
    mask = gray < 128
    cols = np.where(mask.any(axis=0))[0]
    assert cols.size > 0
    center = (cols.min() + cols.max()) / 2.0
    assert abs(center - 200) < 20


def test_paragraph_rhythm_matches_plain(tmp_path: Path) -> None:
    """无格式段落的渲染应与纯文本路径逐行一致。

    回归：GUI 富文本化后所有文本走段落路径，而 _paragraph_pages
    曾在每段后额外叠加一整行行距，导致段间多出空行、首行偏高，
    预览与旧版纯文本样式不一致。
    """
    text = "思想汇报\n敬爱的党组织:\n时光荏苒，第四季度工作与学习已近尾声。"
    plain = _params(tmp_path, text)
    img_plain = HandwritingEngine(backend="fast", seed=7).render_preview(plain)

    para = _params(tmp_path, text)
    para.paragraphs = [Paragraph(line) for line in text.split("\n")]
    img_para = HandwritingEngine(backend="fast", seed=7).render_preview(para)

    a = np.asarray(img_plain.convert("L"))
    b = np.asarray(img_para.convert("L"))
    assert np.array_equal(a, b)


def test_paragraph_multipage_matches_plain(tmp_path: Path) -> None:
    """长文的段落路径应与纯文本路径逐页一致（首页不留空白）。

    回归：段落曾作为分页最小单位，下一段放不下整段时第一页底部
    留出大片空白，而纯文本路径是逐行流式填满页面的。
    """
    text = "思想汇报\n" + "第一段正文内容。" * 30 + "\n" + "第二段正文内容。" * 30
    plain = _params(tmp_path, text)
    pages_plain = list(HandwritingEngine(backend="fast", seed=7).generate(plain))

    para = _params(tmp_path, text)
    para.paragraphs = [Paragraph(line) for line in text.split("\n")]
    pages_para = list(HandwritingEngine(backend="fast", seed=7).generate(para))

    assert len(pages_para) == len(pages_plain) >= 2
    for a, b in zip(pages_plain, pages_para):
        assert np.array_equal(np.asarray(a.convert("L")), np.asarray(b.convert("L")))


def test_paragraph_empty_line_matches_plain(tmp_path: Path) -> None:
    """空段落应保留一行空行，与纯文本 \n\n 的行为一致。"""
    text = "第一行\n\n第二行"
    plain = _params(tmp_path, text)
    img_plain = HandwritingEngine(backend="fast", seed=7).render_preview(plain)

    para = _params(tmp_path, text)
    para.paragraphs = [Paragraph(line) for line in text.split("\n")]
    img_para = HandwritingEngine(backend="fast", seed=7).render_preview(para)

    a = np.asarray(img_plain.convert("L"))
    b = np.asarray(img_para.convert("L"))
    assert np.array_equal(a, b)


def test_paragraph_right_aligned(tmp_path: Path) -> None:
    """右对齐段落的每行右缘应贴近 width - right_margin。"""
    params = _para_params(tmp_path, [
        Paragraph("右对齐落款行", align="right"),
        Paragraph("汇报人：张三", align="right"),
    ])
    image = HandwritingEngine(backend="fast").render_preview(params)
    gray = np.asarray(image.convert("L"))
    mask = gray < 128
    rows = np.where(mask.any(axis=1))[0]
    assert rows.size > 0
    # 逐行检查右缘
    for y0, y1 in ((rows.min(), rows.max()),):
        band = mask[y0:y1 + 1]
        row_groups: list[tuple[int, int]] = []
        r = band.any(axis=1)
        s = None
        for i, v in enumerate(r):
            if v and s is None:
                s = i
            elif not v and s is not None:
                row_groups.append((s, i))
                s = None
        if s is not None:
            row_groups.append((s, len(r)))
        for g0, g1 in row_groups:
            cols = np.where(band[g0:g1].any(axis=0))[0]
            assert abs(int(cols.max()) - (400 - 30)) < 15


def test_paragraph_right_align_trailing_spaces(tmp_path: Path) -> None:
    """右对齐尾部空格应把文字从右缘顶进来（与 Word 行为一致）。

    回归：曾按墨迹右缘对齐且 GUI 收集时 strip 空格，
    导致右对齐段落后加空格仍顶着右边距渲染。
    """
    def right_edge(paras) -> int:
        params = _para_params(tmp_path, paras)
        image = HandwritingEngine(backend="fast", seed=7).render_preview(params)
        gray = np.asarray(image.convert("L"))
        cols = np.where((gray < 128).any(axis=0))[0]
        return int(cols.max())

    plain = right_edge([Paragraph("汇报人：张三", align="right")])
    spaced = right_edge([Paragraph("汇报人：张三    ", align="right")])
    assert spaced < plain - 10


def test_paragraph_float_margins_preview(tmp_path: Path) -> None:
    """预览降采样后边距为浮点，段落渲染不应报索引错误。

    回归：GUI 预览降采样把 top_margin 缩放为 float，_paragraph_pages
    用浮点 used 做 numpy 索引导致 IndexError。
    """
    params = _params(tmp_path, "占位")
    params.paragraphs = [Paragraph("标题", align="center"), Paragraph("正文内容。")]
    params.top_margin = 25.0
    params.bottom_margin = 25.0
    params.left_margin = 25.0
    params.right_margin = 25.0
    params.font_size = 30.0
    params.line_spacing = 40.0
    image = HandwritingEngine(backend="fast").render_preview(params)
    assert image.size == (400, 300)
    gray = np.asarray(image.convert("L"))
    assert gray.min() < 128


# ---------------------------------------------------------------------------
# 预览/导出随机一致性（seed 机制）
# ---------------------------------------------------------------------------
def test_same_seed_preview_matches_export(tmp_path: Path) -> None:
    """相同 seed 的独立引擎，预览（generate）与导出（save_all）应逐像素一致。

    回归：GUI 曾共享一个 seed=None 的引擎实例，预览消耗随机数序列后
    再导出，笔画扰动完全不同，导致预览满意但导出对不上。
    """
    params = _params(tmp_path, "预览与导出一致性测试。" * 40)

    # 模拟 GUI 预览：新引擎 + seed，渲染全部页
    preview_pages = list(HandwritingEngine(backend="fast", seed=2024).generate(params))
    # 模拟 GUI 导出：另一个新引擎 + 相同 seed
    out = tmp_path / "export"
    files = HandwritingEngine(backend="fast", seed=2024).save_all(params, out)
    export_pages = [Image.open(f) for f in files]

    assert len(export_pages) == len(preview_pages) >= 2
    for a, b in zip(preview_pages, export_pages):
        assert np.array_equal(np.asarray(a.convert("L")), np.asarray(b.convert("L")))


def test_same_seed_paragraph_preview_matches_export(tmp_path: Path) -> None:
    """段落路径下，相同 seed 的预览与导出同样逐像素一致。"""
    params = _para_params(tmp_path, [
        Paragraph("标题", align="center"),
        Paragraph("正文段落内容。" * 60),
    ])

    preview_pages = list(HandwritingEngine(backend="fast", seed=42).generate(params))
    out = tmp_path / "export"
    files = HandwritingEngine(backend="fast", seed=42).save_all(params, out)
    export_pages = [Image.open(f) for f in files]

    assert len(export_pages) == len(preview_pages) >= 2
    for a, b in zip(preview_pages, export_pages):
        assert np.array_equal(np.asarray(a.convert("L")), np.asarray(b.convert("L")))


def test_different_seed_gives_different_strokes(tmp_path: Path) -> None:
    """不同 seed 应产生不同笔画，保证预览刷新能获得新随机效果。"""
    params = _params(tmp_path, "随机性差异测试文本。" * 5)
    a = np.asarray(
        HandwritingEngine(backend="fast", seed=1).render_preview(params).convert("L")
    )
    b = np.asarray(
        HandwritingEngine(backend="fast", seed=2).render_preview(params).convert("L")
    )
    assert not np.array_equal(a, b)


def test_large_font_size_sigma_does_not_crash(tmp_path: Path) -> None:
    """font_size_sigma 较大时（高斯扰动 <= 0）字号被下限钳制为 1，不崩溃。"""
    params = _params(tmp_path, "超大字号扰动测试文本，确保不发生字号为0崩溃。")
    params.font_size_sigma = 100
    pages = list(HandwritingEngine(backend="fast", seed=12345).generate(params))
    assert len(pages) >= 1

    # 段落排版路径
    params_para = _para_params(tmp_path, [
        Paragraph("段落超大字号扰动测试", align="center"),
        Paragraph("正文内容。" * 10),
    ])
    params_para.font_size_sigma = 100
    para_pages = list(HandwritingEngine(backend="fast", seed=12345).generate(params_para))
    assert len(para_pages) >= 1


def test_single_plain_run_renders_when_paragraph_text_field_is_empty(tmp_path: Path) -> None:
    """单 Run 默认角色样式未覆盖时也不能被 _is_mixed 回落 plain 后丢字。"""
    params = _params(tmp_path, "")
    params.font_size_sigma = 0
    params.perturb_x_sigma = params.perturb_y_sigma = 0
    params.perturb_theta_sigma = 0.0
    params.paragraphs = [
        Paragraph(text="", runs=[TextRun(text="永国", role_id=0)])
    ]
    main = np.asarray(
        HandwritingEngine(seed=3).render_preview(params).convert("L")
    )
    assert int((main < 128).sum()) > 100

    params.paragraphs = None
    params.regions = [
        TextRegion(
            x=10,
            y=10,
            w=240,
            h=90,
            text="",
            font_size=40,
            paragraphs=[Paragraph(text="", runs=[TextRun(text="永国", role_id=0)])],
        )
    ]
    region_img = np.asarray(
        HandwritingEngine(seed=3).render_preview(params).convert("L")
    )
    assert int((region_img < 128).sum()) > 100

    # runs=[] 时应像 plain 实现一样回退 Paragraph.text（区域内容检测也一致）
    params.paragraphs = [Paragraph(text="永国", runs=[])]
    params.regions = None
    empty_runs_main = np.asarray(
        HandwritingEngine(seed=3).render_preview(params).convert("L")
    )
    assert int((empty_runs_main < 128).sum()) > 100
    params.paragraphs = None
    params.regions = [
        TextRegion(
            x=10,
            y=10,
            w=240,
            h=90,
            text="",
            font_size=40,
            paragraphs=[Paragraph(text="永国", runs=[])],
        )
    ]
    empty_runs_region = np.asarray(
        HandwritingEngine(seed=3).render_preview(params).convert("L")
    )
    assert int((empty_runs_region < 128).sum()) > 100


def test_region_paragraph_only_counts_as_content_for_export_validation(tmp_path: Path) -> None:
    params = _params(tmp_path, "")
    params.paragraphs = None
    params.regions = [
        TextRegion(
            x=10,
            y=10,
            w=200,
            h=80,
            text="",
            paragraphs=[Paragraph(text="", runs=[TextRun(text="永", role_id=0)])],
        )
    ]
    params.validate(require_text=True)


def test_oversized_indent_and_narrow_canvas_make_progress(tmp_path: Path) -> None:
    """首字放不下时也不能零进度重排同一行（旧实现会无限循环/分页）。"""
    # 窄区域 + 居中 + 2em 首行缩进：缩进超过可用宽，应退回左边界并正常出墨。
    params = _params(tmp_path, "")
    params.regions = [
        TextRegion(
            x=119,
            y=36,
            w=66,
            h=62,
            text="永国中一" * 6,
            font_size=32,
            align="center",
            indent_em=2.0,
        )
    ]
    preview = HandwritingEngine(seed=8).render_preview(params)
    assert preview.size == (400, 300)
    assert int((np.asarray(preview.convert("L")) < 128).sum()) > 0

    # 混排段落超大 first_line_indent：应忽略缩进而不是首行反复空转。
    params = _params(tmp_path, "")
    params.paragraphs = [
        Paragraph(
            text="永国中一永国",
            align="center",
            first_line_indent=1000,
            runs=[
                TextRun(text="永国", role_id=0),
                TextRun(text="中一永国", role_id=1),
            ],
        )
    ]
    mixed = np.asarray(HandwritingEngine(seed=8).render_preview(params).convert("L"))
    assert int((mixed < 128).sum()) > 100

    # 纯文本左边距大于画布宽：每行至少消费一个字并有限分页，不能 start 永远为 0。
    params = _params(tmp_path, "永国中一")
    params.left_margin = 380
    params.right_margin = 0
    params.font_size = 40
    params.line_spacing = 55
    pages = list(HandwritingEngine(seed=8).generate(params))
    assert 1 <= len(pages) <= 4
    assert all(page.size == (400, 300) for page in pages)


def test_first_line_not_fitting_tiny_page_still_consumes_text(tmp_path: Path) -> None:
    """背景太矮或行距/上边距过大时，每页也必须至少消费一个字符，有限分页。"""
    bg = tmp_path / "tiny.png"
    Image.new("RGB", (100, 20), "white").save(bg)
    params = HandwritingParams(
        text="永国中一",
        font_path=_font(),
        background_path=str(bg),
        font_size=20,
        top_margin=30,
        bottom_margin=5,
        left_margin=5,
        right_margin=5,
        line_spacing=40,
    )
    pages = list(HandwritingEngine(seed=1).generate(params))
    assert 1 <= len(pages) <= 4
    assert all(page.size == (100, 20) for page in pages)


def test_zero_font_size_is_a_validation_error(tmp_path: Path) -> None:
    """全局字号 0 应在校验阶段拒绝，而不是让引擎在 Pillow truetype 处抛裸 ValueError。"""
    params = _params(tmp_path, "永")
    params.font_size = 0
    with pytest.raises(HandwritingParams.ValidationError, match="font_size"):
        params.validate()

    # 区域/角色字号 0 表示继承，但 (0, 1) 的小数不能让 Pillow 取整成 0 字号。
    params = _params(tmp_path, "")
    params.regions = [
        TextRegion(x=5, y=5, w=80, h=40, text="永", font_size=0.5)
    ]
    with pytest.raises(HandwritingParams.ValidationError, match="至少 1"):
        params.validate(require_text=False)


def test_paragraph_leading_blank_lines_advance_pages_like_plain_text(tmp_path: Path) -> None:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (200, 150), "white").save(bg)
    base = dict(
        font_path=_font(), background_path=str(bg), font_size=30, line_spacing=20,
        top_margin=10, bottom_margin=10, left_margin=10, right_margin=10,
        word_spacing_sigma=0, line_spacing_sigma=0, font_size_sigma=0,
        perturb_x_sigma=0, perturb_y_sigma=0, perturb_theta_sigma=0,
    )
    text = "\n\n\n\n永"

    def inks(params):
        return [_ink_count(im) for im in HandwritingEngine(seed=1).generate(params)]

    plain = inks(HandwritingParams(**base, text=text))
    para = inks(HandwritingParams(**base, paragraphs=[Paragraph(text=text)]))
    mixed = inks(HandwritingParams(**base, paragraphs=[Paragraph(text="", runs=[TextRun(text=text, role_id=0, color="#123456")])]))
    assert plain == para == mixed
    assert len(plain) >= 2 and plain[-1] > 0


def test_tight_line_spacing_keeps_last_paragraph_line(tmp_path: Path) -> None:
    """msyh 字形 top bearing 大于半行距时，最后一行带不能被归属逻辑丢弃。"""
    bg = tmp_path / "bg.png"
    Image.new("RGB", (300, 260), "white").save(bg)
    font = r"C:\Windows\Fonts\msyh.ttc"
    if not os.path.exists(font):
        pytest.skip("未找到 msyh.ttc")
    base = dict(
        font_path=font, background_path=str(bg), font_size=40, line_spacing=0, word_spacing=0,
        top_margin=30, bottom_margin=30, left_margin=30, right_margin=30,
        word_spacing_sigma=0, line_spacing_sigma=0, font_size_sigma=0,
        perturb_x_sigma=0, perturb_y_sigma=0, perturb_theta_sigma=0,
    )
    text = "gggg\ngggg\ngggg\ngggg"

    def ink(params):
        return _ink_count(HandwritingEngine(seed=1).render_preview(params))

    plain = ink(HandwritingParams(**base, text=text))
    para = ink(HandwritingParams(**base, paragraphs=[Paragraph(text=text)]))
    mixed = ink(HandwritingParams(**base, paragraphs=[Paragraph(text="", runs=[TextRun(text=text, role_id=0, color="#123456")])]))
    assert plain > 0 and para == plain and mixed == plain


def test_role0_single_run_keeps_custom_color_printed_semantics_and_region_layers(tmp_path: Path) -> None:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (400, 300), "white").save(bg)
    roles = [
        HandwritingRole(id=0, color="#cc0000", printed=True),
        HandwritingRole(id=1, color="#333333", printed=True),
    ]
    params = HandwritingParams(
        font_path=_font(), background_path=str(bg), font_size=40, roles=roles,
        word_spacing_sigma=10, line_spacing_sigma=10, font_size_sigma=10,
        perturb_x_sigma=10, perturb_y_sigma=10, perturb_theta_sigma=0.5, miswrite_rate=0.5,
        ink=InkParams(enabled=True, elasticity=1.0, density_jitter=0.5),
        paragraphs=[Paragraph(text="", runs=[TextRun(text="永永", role_id=0)])],
    )
    a1 = np.asarray(HandwritingEngine(seed=1).render_preview(params).convert("RGB"))
    a2 = np.asarray(HandwritingEngine(seed=2).render_preview(params).convert("RGB"))
    assert np.array_equal(a1, a2), "打印角色 0 的单 Run 必须零扰动且不进入 ink"
    assert int(((a1 == [204, 0, 0]).all(axis=2)).sum()) > 100

    # 打印区域的多 Run 段落在分层后仍保留各 Run 颜色。
    params = HandwritingParams(
        font_path=_font(), background_path=str(bg), font_size=40,
        regions=[TextRegion(
            x=10, y=10, w=360, h=180, font_size=40, printed=True,
            paragraphs=[Paragraph(runs=[
                TextRun("永", role_id=0, color="#cc0000"),
                TextRun("国", role_id=0, color="#0044cc"),
            ])],
        )],
    )
    rgb = np.asarray(HandwritingEngine(seed=1).render_preview(params).convert("RGB"))
    assert int(((rgb == [204, 0, 0]).all(axis=2)).sum()) > 50
    assert int(((rgb == [0, 68, 204]).all(axis=2)).sum()) > 50


def test_tight_miswrite_above_keeps_all_lines_in_paragraph_paths(tmp_path: Path) -> None:
    font = r"C:\Windows\Fonts\msyh.ttc"
    if not os.path.exists(font):
        pytest.skip("未找到 msyh.ttc")
    bg = tmp_path / "bg.png"
    Image.new("RGB", (320, 300), "white").save(bg)
    base = dict(
        font_path=font, background_path=str(bg), font_size=40, line_spacing=0, word_spacing=0,
        top_margin=20, bottom_margin=20, left_margin=20, right_margin=20,
        word_spacing_sigma=0, line_spacing_sigma=0, font_size_sigma=0,
        perturb_x_sigma=0, perturb_y_sigma=0, perturb_theta_sigma=0,
        miswrite_rate=1.0, miswrite_rewrite_mode="above", miswrite_strikeout_style="line",
    )
    text = "gggg\ngggg\ngggg\ngggg"
    plain = np.asarray(HandwritingEngine(seed=1).render_preview(HandwritingParams(**base, text=text)).convert("L"))
    para = np.asarray(HandwritingEngine(seed=1).render_preview(
        HandwritingParams(**base, paragraphs=[Paragraph(text=text)])
    ).convert("L"))
    mix = _ink_mask(np.asarray(HandwritingEngine(seed=1).render_preview(
        HandwritingParams(**base, paragraphs=[Paragraph(runs=[TextRun(text=text, role_id=0, color="#123456")])])
    ).convert("RGB")))
    # 抗锯齿下允许 ±1 级：零行距 + Above 小字会让「上一行字形 × 本行小字 × 本行字形」
    # 三层半透明墨迹重叠。纯文本在整页画布按全局顺序逐层混合，段落路径先在行内画布
    # 混好再叠到页上；整数取整不满足结合律，f(a1, f(a2, a3)) 与 f(f(a1, a2), a3) 相差 1 级。
    assert int(np.abs(plain.astype(int) - para.astype(int)).max()) <= 1, (
        "逐行画布必须保留与纯文本相同的 Above 小字与全部行（抗锯齿取整允许 ±1）"
    )
    # 二值路径没有中间取整，仍要求逐像素一致
    plain_bin = np.asarray(HandwritingEngine(seed=1).render_preview(
        HandwritingParams(**dict(base, antialias=False), text=text)).convert("L"))
    para_bin = np.asarray(HandwritingEngine(seed=1).render_preview(
        HandwritingParams(**dict(base, antialias=False), paragraphs=[Paragraph(text=text)])).convert("L"))
    assert np.array_equal(plain_bin, para_bin), "二值路径逐行画布与纯文本必须逐像素一致"
    ys = np.flatnonzero(_ink_mask(plain).any(axis=1))
    ysm = np.flatnonzero(mix.any(axis=1))
    assert ysm.size and abs(int(ys[0]) - int(ysm[0])) <= 2 and abs(int(ys[-1]) - int(ysm[-1])) <= 2
    assert int(mix.sum()) >= int(_ink_mask(plain).sum())


def test_role_word_spacing_applies_to_single_mixed_and_region_local_roles(tmp_path: Path) -> None:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (420, 240), "white").save(bg)
    roles = [
        HandwritingRole(id=0, color="#000000", word_spacing=0),
        HandwritingRole(id=2, color="#cc0000", word_spacing=0),
        HandwritingRole(id=3, color="#0044cc", word_spacing=0),
    ]
    base = dict(
        font_path=_font(), background_path=str(bg), font_size=40, roles=roles,
        word_spacing=0, word_spacing_sigma=0, line_spacing_sigma=0, font_size_sigma=0,
        perturb_x_sigma=0, perturb_y_sigma=0, perturb_theta_sigma=0,
    )

    def bbox_x(paragraph):
        p = HandwritingParams(**base, paragraphs=[paragraph])
        arr = np.asarray(HandwritingEngine(seed=1).render_preview(p).convert("RGB"))
        xs = np.flatnonzero((arr < 250).any(axis=(0, 2)))
        return int(xs[0]), int(xs[-1])

    narrow = bbox_x(Paragraph(runs=[TextRun("国国国国", role_id=2)]))
    roles[1].word_spacing = 80
    wide = bbox_x(Paragraph(runs=[TextRun("国国国国", role_id=2)]))
    assert wide[1] - wide[0] > narrow[1] - narrow[0] + 100

    roles[1].word_spacing = 0
    roles[2].word_spacing = 0
    mixed_narrow = bbox_x(Paragraph(runs=[TextRun("国", role_id=2), TextRun("国国", role_id=3)]))
    roles[2].word_spacing = 80
    mixed_wide = bbox_x(Paragraph(runs=[TextRun("国", role_id=2), TextRun("国国", role_id=3)]))
    assert mixed_wide[1] - mixed_wide[0] > mixed_narrow[1] - mixed_narrow[0] + 50

    # 区域分层路径读取的角色 sigma 必须是已按区域字号缩放并合并覆盖后的 rp 值。
    roles2 = [HandwritingRole(id=0), HandwritingRole(id=2, color="#cc0000", perturb_x_sigma=8, perturb_y_sigma=8)]
    region = TextRegion(
        x=5, y=5, w=300, h=120, role_id=2, font_size=20, text="",
        perturb_x_sigma=4, perturb_y_sigma=4, perturb_theta_sigma=0,
        font_size_sigma=0, word_spacing_sigma=0, line_spacing_sigma=0,
        paragraphs=[Paragraph(runs=[TextRun("永国中一", role_id=2)])],
    )
    params = HandwritingParams(
        font_path=_font(), background_path=str(bg), font_size=40, roles=roles2, regions=[region],
    )
    from handwritesim.core.engine_fast import FastEngine

    rp = FastEngine(seed=1)._region_params(params, region)
    rp_role = next(r for r in rp.roles if r.id == 2)
    assert rp_role.perturb_x_sigma == pytest.approx(2.0)
    assert rp_role.perturb_y_sigma == pytest.approx(2.0)


def test_region_ink_seed_unchanged_by_empty_or_other_page_regions(tmp_path: Path) -> None:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (400, 300), "white").save(bg)
    base = dict(
        font_path=_font(), background_path=str(bg), font_size=40,
        word_spacing_sigma=0, line_spacing_sigma=0, font_size_sigma=0,
        perturb_x_sigma=0, perturb_y_sigma=0, perturb_theta_sigma=0,
        ink=InkParams(enabled=True, elasticity=0.0, density_jitter=0.6, dry_brush_probability=0.0),
    )
    a = np.asarray(HandwritingEngine(seed=1).render_preview(HandwritingParams(**base, text="永国中一" * 4)).convert("RGB"))
    for regions in (
        [TextRegion(x=10, y=10, w=100, h=50, text="   ")],
        [TextRegion(x=10, y=10, w=100, h=50, text="永", page=2)],
    ):
        b = np.asarray(HandwritingEngine(seed=1).render_preview(
            HandwritingParams(**base, text="永国中一" * 4, regions=regions)
        ).convert("RGB"))
        assert np.array_equal(a, b)


def test_region_perturb_spills_on_page_and_model_bounds(tmp_path: Path) -> None:
    font = r"C:\Windows\Fonts\simhei.ttf"
    if not os.path.exists(font):
        pytest.skip("未找到 simhei.ttf")
    bg = tmp_path / "bg.png"
    Image.new("RGB", (500, 400), "white").save(bg)
    base = dict(
        font_path=font, background_path=str(bg), font_size=40,
        word_spacing_sigma=0, line_spacing_sigma=0, font_size_sigma=0,
    )
    region = TextRegion(
        x=150, y=120, w=120, h=60, text="一", font_size=40, word_spacing=0, line_spacing=10,
        perturb_x_sigma=35, perturb_y_sigma=35, perturb_theta_sigma=0.5,
    )
    arr = np.asarray(HandwritingEngine(seed=5).render_preview(
        HandwritingParams(**base, text="", regions=[region])
    ).convert("L"))
    assert int((arr < 250).sum()) > 100
    arr_ink = np.asarray(HandwritingEngine(seed=5).render_preview(
        HandwritingParams(**base, text="", regions=[region], ink=InkParams(enabled=True, elasticity=0.0, density_jitter=0.01, dry_brush_probability=0.0))
    ).convert("L"))
    assert int((arr_ink < 250).sum()) > 100

    good_kw = dict(base)
    good_kw["background_path"] = ""
    good = HandwritingParams(**good_kw, text="永", background_pages=[str(bg)])
    good.validate()
    bad_region = HandwritingParams(**base, text="", regions=[TextRegion(x=1, y=1, w=50, h=50, text="永", page=2001)])
    with pytest.raises(HandwritingParams.ValidationError, match="2000"):
        bad_region.validate()
    bad_run = HandwritingParams(**base, paragraphs=[Paragraph(runs=[TextRun(text="国", role_id=1, font_size="abc")])])
    with pytest.raises(HandwritingParams.ValidationError, match="font_size"):
        bad_run.validate()
    bad_text = HandwritingParams(**base, text=123)
    with pytest.raises(HandwritingParams.ValidationError, match="text"):
        bad_text.validate()
