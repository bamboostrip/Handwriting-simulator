"""框选文字区域（手写/打印混排）引擎测试。"""

from __future__ import annotations

import os
from pathlib import Path

# GUI 用例使用 offscreen 平台：无显示环境下也能创建 QApplication。
# 必须在导入 PySide6 之前设置（本项目其他 GUI 测试文件同策略）。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image

from handwritesim.core.engine import HandwritingEngine
from handwritesim.core.models import HandwritingParams, TextRegion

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


def _params(tmp_path: Path, text: str = "") -> HandwritingParams:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (400, 300), "white").save(bg)
    return HandwritingParams(
        text=text,
        font_path=_font(),
        background_path=str(bg),
        font_size=30,
        line_spacing=40,
        word_spacing=5,
    )


def _ink_mask(image: Image.Image) -> np.ndarray:
    """白底黑字的墨迹掩码。"""
    return np.asarray(image.convert("L")) < 128


def test_printed_region_ink_near_box(tmp_path: Path) -> None:
    """打印体区域（零扰动）的墨迹应落在框选矩形附近（允许标点悬挂等溢出）。"""
    params = _params(tmp_path)
    box = (60, 50, 200, 120)  # x, y, w, h
    params.regions = [
        TextRegion(x=box[0], y=box[1], w=box[2], h=box[3],
                   text="打印体测试文字", printed=True)
    ]
    image = HandwritingEngine(backend="fast", seed=7).render_preview(params)
    ink = _ink_mask(image)
    assert ink.any()
    ys, xs = np.nonzero(ink)
    slack = params.font_size * 2
    assert xs.min() >= box[0] - slack
    assert ys.min() >= box[1] - slack
    assert xs.max() <= box[0] + box[2] + slack
    assert ys.max() <= box[1] + box[3] + slack
    # 墨迹应与矩形相交（而不是整体飘到区域外）
    inner = ink[box[1]:box[1] + box[3], box[0]:box[0] + box[2]]
    assert inner.any()


def test_handwritten_region_renders(tmp_path: Path) -> None:
    """手写体区域应正常渲染出前景。"""
    params = _params(tmp_path)
    params.regions = [
        TextRegion(x=40, y=40, w=300, h=200, text="手写体区域内容")
    ]
    image = HandwritingEngine(backend="fast").render_preview(params)
    assert _ink_mask(image).any()


def test_region_and_main_text_coexist(tmp_path: Path) -> None:
    """主文字与框选区域应同时渲染：区域内、区域外都有墨迹。"""
    params = _params(tmp_path, "这是主文字，铺满页面边距区域。" * 10)
    box = (150, 100, 160, 90)
    params.regions = [
        TextRegion(x=box[0], y=box[1], w=box[2], h=box[3],
                   text="区域文字", printed=True)
    ]
    image = HandwritingEngine(backend="fast").render_preview(params)
    ink = _ink_mask(image)
    assert ink.any()
    inner = ink[box[1]:box[1] + box[3], box[0]:box[0] + box[2]]
    assert inner.any()
    # 区域外左上角应有主文字墨迹（首行基线在 top_margin + line_spacing ≈ 70）
    assert ink[71:100, 31:140].any()


def test_region_overflow_does_not_create_extra_pages(tmp_path: Path) -> None:
    """区域文字超出矩形时直接截断在所属单页，不应创建额外页面。"""
    params = _params(tmp_path)
    box = (50, 40, 180, 80)
    params.regions = [
        TextRegion(x=box[0], y=box[1], w=box[2], h=box[3],
                   text="很长的一段区域文字。" * 30)
    ]
    pages = list(HandwritingEngine(backend="fast").generate(params))
    assert len(pages) == 1
    ink = _ink_mask(pages[0])
    assert ink.any()
    inner = ink[box[1]:box[1] + box[3], box[0]:box[0] + box[2]]
    assert inner.any()


def test_region_margin_shifts_text(tmp_path: Path) -> None:
    """设置区域内边距后，墨迹分布应发生偏移。"""
    p1 = _params(tmp_path)
    p1.regions = [
        TextRegion(x=40, y=40, w=300, h=100, text="边距测试文本", margin_left=0)
    ]
    img1 = HandwritingEngine(backend="fast", seed=42).render_preview(p1)

    p2 = _params(tmp_path)
    p2.regions = [
        TextRegion(x=40, y=40, w=300, h=100, text="边距测试文本", margin_left=50)
    ]
    img2 = HandwritingEngine(backend="fast", seed=42).render_preview(p2)

    m1 = _ink_mask(img1)
    m2 = _ink_mask(img2)
    assert not np.array_equal(m1, m2), "设置左边距后墨迹分布应发生改变"


def test_region_alignment_shifts_ink(tmp_path: Path) -> None:
    """居中与左对齐的区域墨迹质心应不同。"""
    def ink_centroid_x(align: str) -> float:
        params = _params(tmp_path)
        params.regions = [
            TextRegion(x=40, y=40, w=300, h=120, text="对齐测试", align=align)
        ]
        img = HandwritingEngine(backend="fast", seed=42).render_preview(params)
        mask = _ink_mask(img)
        ys, xs = np.nonzero(mask)
        assert len(xs) > 0
        return float(xs.mean())

    left_x = ink_centroid_x("left")
    center_x = ink_centroid_x("center")
    right_x = ink_centroid_x("right")
    assert center_x > left_x + 10.0, f"居中质心应偏右: left={left_x}, center={center_x}"
    assert right_x > center_x + 10.0, f"右对齐质心应更偏右: center={center_x}, right={right_x}"


def test_region_multi_paragraph_alignment(tmp_path: Path) -> None:
    """多段落排版信息应正常在区域内生效渲染。"""
    from handwritesim.core.models import Paragraph

    params = _params(tmp_path)
    params.regions = [
        TextRegion(
            x=40, y=40, w=300, h=200,
            text="你好\n张三",
            paragraphs=[
                Paragraph(text="你好", align="center", first_line_indent=0),
                Paragraph(text="张三", align="right", first_line_indent=0),
            ]
        )
    ]
    img = HandwritingEngine(backend="fast", seed=42).render_preview(params)
    assert _ink_mask(img).any(), "多段区域应成功渲染"


def test_region_overrides_change_output(tmp_path: Path) -> None:
    """设置覆盖项后渲染结果应不同；打印体下忽略扰动与错字类覆盖。"""
    base = _params(tmp_path)
    base.regions = [
        TextRegion(x=40, y=40, w=300, h=200, text="覆盖测试文字内容", font_size=28)
    ]
    base_img = HandwritingEngine(backend="fast", seed=42).render_preview(base)

    overridden = _params(tmp_path)
    overridden.regions = [
        TextRegion(
            x=40, y=40, w=300, h=200, text="覆盖测试文字内容",
            font_size=28,
            word_spacing=24,
            line_spacing=64,
            perturb_theta_sigma=0.3,
            miswrite_rate=0.5,
            color="#c81e1e",
        )
    ]
    over_img = HandwritingEngine(backend="fast", seed=42).render_preview(overridden)
    assert not np.array_equal(np.asarray(base_img), np.asarray(over_img)), "设置覆盖项后渲染结果应当不同"

    # 打印体忽略扰动类覆盖：带扰动覆盖的打印体 == 不带覆盖的打印体
    printed_plain = _params(tmp_path)
    printed_plain.regions = [
        TextRegion(x=40, y=40, w=300, h=200, text="打印体覆盖", printed=True, font_size=28)
    ]
    img_plain = HandwritingEngine(backend="fast", seed=42).render_preview(printed_plain)

    printed_overridden = _params(tmp_path)
    printed_overridden.regions = [
        TextRegion(
            x=40, y=40, w=300, h=200, text="打印体覆盖",
            printed=True, font_size=28,
            perturb_theta_sigma=0.5,
            miswrite_rate=0.9,
        )
    ]
    img_over = HandwritingEngine(backend="fast", seed=42).render_preview(printed_overridden)
    assert np.array_equal(np.asarray(img_plain), np.asarray(img_over)), "打印体应忽略扰动/错字类覆盖项"


def test_region_same_seed_preview_matches_export(tmp_path: Path) -> None:
    """相同 seed 下，区域渲染的预览与导出应逐像素一致。"""
    params = _params(tmp_path, "主文字内容。" * 20)
    params.regions = [
        TextRegion(x=30, y=30, w=200, h=100, text="区域一"),
        TextRegion(x=240, y=150, w=130, h=110, text="区域二",
                   printed=True, font_size=24),
    ]
    preview_pages = list(HandwritingEngine(backend="fast", seed=99).generate(params))
    out = tmp_path / "export"
    files = HandwritingEngine(backend="fast", seed=99).save_all(params, out)
    export_pages = [Image.open(f) for f in files]
    assert len(export_pages) == len(preview_pages)
    for a, b in zip(preview_pages, export_pages):
        assert np.array_equal(np.asarray(a.convert("L")), np.asarray(b.convert("L")))


def test_region_only_passes_validation(tmp_path: Path) -> None:
    """只有框选区域、没有主文字时也应通过校验。"""
    params = _params(tmp_path)
    params.regions = [TextRegion(x=10, y=10, w=100, h=60, text="仅区域")]
    params.validate(require_text=True)  # 不抛异常即通过


def test_region_missing_font_fails_validation(tmp_path: Path) -> None:
    """区域独立字体文件不存在时应报校验错误。"""
    params = _params(tmp_path)
    params.regions = [
        TextRegion(x=10, y=10, w=100, h=60, text="字",
                   font_path=str(tmp_path / "nope.ttf"))
    ]
    with pytest.raises(HandwritingParams.ValidationError):
        params.validate(require_text=True)


def test_region_bad_rect_fails_validation(tmp_path: Path) -> None:
    """宽高非正的区域应报校验错误。"""
    params = _params(tmp_path)
    params.regions = [TextRegion(x=10, y=10, w=0, h=60, text="字")]
    with pytest.raises(HandwritingParams.ValidationError):
        params.validate(require_text=True)


def test_region_on_requested_page(tmp_path: Path) -> None:
    """区域应渲染在指定页：page=2 的区域不出现在第一页。"""
    params = _params(tmp_path)  # 无主文字，页数完全由区域决定
    box1 = (40, 40, 220, 100)
    box2 = (200, 150, 170, 110)
    params.regions = [
        TextRegion(x=box1[0], y=box1[1], w=box1[2], h=box1[3],
                   text="第一页区域", printed=True),
        TextRegion(x=box2[0], y=box2[1], w=box2[2], h=box2[3],
                   text="第二页区域", printed=True, page=2),
    ]
    pages = list(HandwritingEngine(backend="fast").generate(params))
    assert len(pages) >= 2
    ink0 = _ink_mask(pages[0])
    ink1 = _ink_mask(pages[1])

    def inner(ink, box):
        return ink[box[1]:box[1] + box[3], box[0]:box[0] + box[2]]

    assert inner(ink0, box1).any(), "第一页区域未出现在第一页"
    assert not inner(ink0, box2).any(), "第二页区域不应提前出现在第一页"
    assert inner(ink1, box2).any(), "第二页区域未出现在第二页"
    assert not inner(ink1, box1).any(), "第一页区域不应延续到第二页"


def test_region_page_with_multi_page_main_text(tmp_path: Path) -> None:
    """多页主文字 + 第 3 页区域：总页数覆盖区域末页，区域只落在第 3 页起。"""
    params = _params(tmp_path, "主文字内容。" * 120)  # 足够多页
    params.regions = [
        TextRegion(x=30, y=200, w=340, h=80, text="第三页才出现的落款",
                   printed=True, page=3)
    ]
    pages = list(HandwritingEngine(backend="fast").generate(params))
    assert len(pages) >= 3
    for index in (0, 1):
        ink = _ink_mask(pages[index])
        inner = ink[200:280, 30:370]
        # 前两页该矩形内可能有主文字墨迹，但打印体区域整体不应出现——
        # 用"区域内墨迹行数明显少于一整行高度"做宽松判定不可靠，
        # 这里直接对比：第三页同位置墨迹必须显著多于前两页
        ink3 = _ink_mask(pages[2])
        assert int(ink3[200:280, 30:370].sum()) > int(ink[200:280, 30:370].sum())


def test_region_page_validation(tmp_path: Path) -> None:
    """页码必须从 1 开始。"""
    params = _params(tmp_path)
    params.regions = [TextRegion(x=10, y=10, w=100, h=60, text="字", page=0)]
    with pytest.raises(HandwritingParams.ValidationError):
        params.validate(require_text=True)


def test_region_empty_text_skipped(tmp_path: Path) -> None:
    """空白文字的区域应被跳过，不参与渲染与页数计算。"""
    params = _params(tmp_path)
    params.regions = [
        TextRegion(x=10, y=10, w=100, h=60, text="   "),
        TextRegion(x=10, y=100, w=100, h=100, text="有效区域"),
    ]
    image = HandwritingEngine(backend="fast").render_preview(params)
    assert _ink_mask(image).any()


def test_region_clamped_to_page(tmp_path: Path) -> None:
    """超出背景边界的区域应被钳制，不崩溃也不产生越界索引。"""
    params = _params(tmp_path)
    params.regions = [
        TextRegion(x=350, y=250, w=200, h=150, text="越界区域"),
        TextRegion(x=0, y=0, w=5000, h=5000, text="超大区域"),
    ]
    image = HandwritingEngine(backend="fast").render_preview(params)
    assert image.size == (400, 300)


def test_region_model_defaults_and_has_overrides() -> None:
    """测试 TextRegion 默认值与 has_overrides 判定。"""
    from handwritesim.core.models import Paragraph

    r = TextRegion(x=10, y=10, w=100, h=50, text="默认区域")
    assert r.align == "left"
    assert r.indent_em == 0.0
    assert r.paragraphs is None
    assert r.margin_top is None
    assert r.margin_bottom is None
    assert r.margin_left is None
    assert r.margin_right is None
    assert r.word_spacing is None
    assert r.color is None
    assert not r.has_overrides()

    # 设置内边距
    r_margin = TextRegion(x=10, y=10, w=100, h=50, margin_left=10)
    assert r_margin.has_overrides()

    # 设置覆盖项
    r_color = TextRegion(x=10, y=10, w=100, h=50, color="#ff0000")
    assert r_color.has_overrides()

    r_miswrite = TextRegion(x=10, y=10, w=100, h=50, miswrite_rate=0.05)
    assert r_miswrite.has_overrides()

    r_para = TextRegion(
        x=10, y=10, w=100, h=50,
        paragraphs=[Paragraph(text="第1段", align="center", first_line_indent=20)]
    )
    assert len(r_para.paragraphs) == 1


def test_region_model_validation(tmp_path: Path) -> None:
    """测试 TextRegion 各新增字段的参数校验。"""
    params = _params(tmp_path)

    # 非法对齐方式
    params.regions = [TextRegion(x=10, y=10, w=100, h=60, text="字", align="invalid")]
    with pytest.raises(HandwritingParams.ValidationError, match="对齐方式"):
        params.validate(require_text=True)

    # 负数边距
    params.regions = [TextRegion(x=10, y=10, w=100, h=60, text="字", margin_top=-5)]
    with pytest.raises(HandwritingParams.ValidationError, match="margin_top"):
        params.validate(require_text=True)

    # 非法颜色
    params.regions = [TextRegion(x=10, y=10, w=100, h=60, text="字", color="12345")]
    with pytest.raises(HandwritingParams.ValidationError, match="颜色值"):
        params.validate(require_text=True)

    # 非法错字率
    params.regions = [TextRegion(x=10, y=10, w=100, h=60, text="字", miswrite_rate=1.5)]
    with pytest.raises(HandwritingParams.ValidationError, match="miswrite_rate"):
        params.validate(require_text=True)

    # 非法涂改方式
    params.regions = [TextRegion(x=10, y=10, w=100, h=60, text="字", miswrite_strikeout_style="wave")]
    with pytest.raises(HandwritingParams.ValidationError, match="涂改方式"):
        params.validate(require_text=True)

    # 合法全参验证
    params.regions = [
        TextRegion(
            x=10, y=10, w=100, h=60, text="字",
            align="center",
            indent_em=2.0,
            margin_top=10, margin_bottom=10, margin_left=10, margin_right=10,
            word_spacing=6, line_spacing=50,
            word_spacing_sigma=1, line_spacing_sigma=1, font_size_sigma=1,
            perturb_x_sigma=1, perturb_y_sigma=1, perturb_theta_sigma=0.02,
            miswrite_rate=0.1, miswrite_strikeout_style="slash",
            color="#003366",
        )
    ]
    params.validate(require_text=True)


def test_region_model_serialization(tmp_path: Path) -> None:
    """测试包含扩展字段的 TextRegion 序列化与反序列化。"""
    from handwritesim.core.models import Paragraph

    p = _params(tmp_path)
    p.regions = [
        TextRegion(
            x=15, y=25, w=120, h=80, text="测试",
            align="right",
            indent_em=1.5,
            paragraphs=[Paragraph(text="行1", align="right", first_line_indent=15)],
            margin_left=8,
            color="#1a1a8c",
        )
    ]
    d = p.to_dict()
    restored = HandwritingParams.from_dict(d)
    assert len(restored.regions) == 1
    r = restored.regions[0]
    assert r.x == 15
    assert r.align == "right"
    assert r.indent_em == 1.5
    assert r.margin_left == 8
    assert r.color == "#1a1a8c"
    assert len(r.paragraphs) == 1
    assert r.paragraphs[0].text == "行1"


def test_region_paragraph_runs_survive_serialization_roundtrip() -> None:
    """区域段落里的 runs 经 to_dict/from_dict 后必须仍是 TextRun，不能退化成 dict。"""
    from handwritesim.core.models import Paragraph, TextRun

    params = HandwritingParams(
        regions=[
            TextRegion(
                x=10,
                y=10,
                w=120,
                h=80,
                text="",
                paragraphs=[
                    Paragraph(
                        text="",
                        align="center",
                        runs=[
                            TextRun(text="永", role_id=0, font_size=30, no_math=True),
                            TextRun(text="国", role_id=1, color="#aa0000", bold=True),
                        ],
                    )
                ],
            )
        ]
    )
    restored = HandwritingParams.from_dict(params.to_dict()).regions[0]
    para = restored.paragraphs[0]
    assert all(isinstance(run, TextRun) for run in para.runs)
    assert para.plain_text() == "永国"
    assert para.runs[0].no_math is True and para.runs[0].font_size == 30
    assert para.runs[1].role_id == 1 and para.runs[1].color == "#aa0000"


# ---------------------------------------------------------------------------
# GUI：表格单元格区域徽标 + 整表字体（对齐 Rust 0.5.0 RegionList/RegionDialog）
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def qapp():
    """模块级 QApplication（offscreen），GUI 用例共享。"""
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture()
def panel_settings(tmp_path: Path, monkeypatch):
    """把右栏折叠态的 QSettings 指向临时 INI，避免污染真实注册表。"""
    from PySide6.QtCore import QSettings

    import handwritesim.gui.theme as theme_module

    ini = tmp_path / "panel-settings.ini"
    monkeypatch.setattr(
        theme_module,
        "_panel_settings",
        lambda: QSettings(str(ini), QSettings.Format.IniFormat),
    )
    return ini


@pytest.fixture()
def panel_window(qapp, panel_settings, tmp_path: Path, monkeypatch):
    """隔离 QSettings 且关闭启动更新检查的空主窗口。"""
    import handwritesim.gui.main_window as mw_module
    from handwritesim.gui.main_window import MainWindow

    monkeypatch.setattr(mw_module, "is_auto_check_enabled", lambda: False)
    win = MainWindow(out_dir=tmp_path / "out")
    yield win
    win.close()


def test_region_list_table_badge(panel_window) -> None:
    """表格单元格区域列表项带「表N·」前缀，普通区域无前缀。"""
    from handwritesim.core.models import TextRegion

    panel_window._regions = [
        TextRegion(x=10, y=10, w=100, h=40, text="表格单元格", table_index=2),
        TextRegion(x=10, y=60, w=100, h=40, text="普通区域"),
    ]
    panel_window._refresh_region_list()

    lst = panel_window._ui.region_list
    assert lst.count() == 2
    assert lst.item(0).text().startswith("表2·")
    assert lst.item(1).text().startswith("2. ")
    assert "表" not in lst.item(1).text()
    # 既有行为保留：组头计数与「首次生成区域自动展开」
    section = panel_window._ui.sections["regions"]
    assert "文字区域（2）" in section.header_text()
    assert section.is_collapsed() is False


def test_apply_font_to_table_only_same_table(panel_window, monkeypatch) -> None:
    """整表字体只写回同 table_index 的区域，返回条数并刷新列表/预览。"""
    from handwritesim.core.models import TextRegion

    same_table = [
        TextRegion(x=10, y=10 + i * 30, w=100, h=20, text=f"格{i}", table_index=2)
        for i in range(3)
    ]
    outsider = TextRegion(
        x=10, y=200, w=100, h=20, text="表外", font_path="old.ttf", font_size=18
    )
    panel_window._regions = [*same_table, outsider]

    refresh_calls: list[int] = []
    original_refresh = panel_window._refresh_region_list

    def spy_refresh() -> None:
        refresh_calls.append(1)
        original_refresh()

    monkeypatch.setattr(panel_window, "_refresh_region_list", spy_refresh)
    panel_window._preview_timer.stop()

    applied = panel_window.apply_font_to_table(2, "table-font.ttf", 28)

    assert applied == 3
    assert all(r.font_path == "table-font.ttf" and r.font_size == 28 for r in same_table)
    assert outsider.font_path == "old.ttf"
    assert outsider.font_size == 18
    assert refresh_calls == [1]          # 区域列表已刷新
    assert panel_window._preview_timer.isActive()  # 预览防抖已触发


def test_edit_region_passes_table_context(panel_window, monkeypatch) -> None:
    """双击编辑区域时：表格区域传入 table_index 与整表字体回调，普通区域为 None。"""
    from PySide6.QtWidgets import QDialog

    import handwritesim.gui.main_window as mw_module
    from handwritesim.core.models import TextRegion

    panel_window._regions = [
        TextRegion(x=10, y=10, w=100, h=40, text="格", table_index=2),
        TextRegion(x=10, y=60, w=100, h=40, text="普通"),
    ]
    panel_window._refresh_region_list()

    captured: list[dict[str, object]] = []

    class _FakeDialog:
        def __init__(self, parent=None, **kwargs) -> None:
            captured.append(kwargs)

        def exec(self) -> int:
            return int(QDialog.DialogCode.Rejected)

    monkeypatch.setattr(mw_module, "RegionDialog", _FakeDialog)
    panel_window._edit_region(panel_window._ui.region_list.item(0))
    panel_window._edit_region(panel_window._ui.region_list.item(1))

    assert captured[0]["table_index"] == 2
    assert callable(captured[0]["on_apply_table_font"])
    assert captured[1]["table_index"] is None
    assert captured[1]["on_apply_table_font"] is None

    # 回调把字体参数委托给 apply_font_to_table（此处替换为记录函数）
    delegated: list[tuple[int, str, int]] = []
    monkeypatch.setattr(
        panel_window,
        "apply_font_to_table",
        lambda table_index, font_path, font_size: delegated.append(
            (table_index, font_path, font_size)
        )
        or 0,
    )
    callback = captured[0]["on_apply_table_font"]
    callback("new.ttf", 26)
    assert delegated == [(2, "new.ttf", 26)]


def test_region_dialog_font_controls_enabled_for_handwriting(qapp) -> None:
    """手写体下字体选择也应可用，文案为「字体文件」（不再限打印体）。"""
    from handwritesim.gui.region_dialog import RegionDialog

    dlg = RegionDialog(printed=False)
    try:
        assert dlg.label_font.text() == "字体文件"
        assert dlg.edit_font.isEnabled() is True
        assert dlg.btn_font.isEnabled() is True
        # 非表格区域不显示整表字体入口
        assert dlg.btn_apply_table_font is None
    finally:
        dlg.close()


def test_region_dialog_apply_font_to_table_button(qapp, monkeypatch) -> None:
    """表格区域显示整表字体按钮：点击回调当前字体+字号，且不关闭对话框。"""
    from PySide6.QtWidgets import QMessageBox

    from handwritesim.gui.region_dialog import RegionDialog

    messages: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda parent, title, text, *args, **kwargs: messages.append(text),
    )

    applied: list[tuple[str, int]] = []

    def fake_apply(font_path: str, font_size: int) -> int:
        applied.append((font_path, font_size))
        return 5

    font_path = r"C:\Windows\Fonts\msyh.ttc"
    dlg = RegionDialog(
        font_path=font_path,
        font_size=30,
        table_index=3,
        on_apply_table_font=fake_apply,
    )
    try:
        assert dlg.btn_apply_table_font is not None
        assert dlg.btn_apply_table_font.text() == "此字体应用到整张表格"
        dlg.btn_apply_table_font.click()
        assert applied == [(font_path, 30)]
        assert messages == ["已将字体应用到表格 3 的 5 个单元格"]
        assert dlg.result() == 0  # 未 accept/reject：对话框保持打开
    finally:
        dlg.close()


def test_region_dialog_apply_table_font_without_callback(qapp, monkeypatch) -> None:
    """未配置整表字体回调时点击按钮给出提示而非静默失败。"""
    from PySide6.QtWidgets import QMessageBox

    from handwritesim.gui.region_dialog import RegionDialog

    messages: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda parent, title, text, *args, **kwargs: messages.append(text),
    )

    dlg = RegionDialog(table_index=4)
    try:
        assert dlg.btn_apply_table_font is not None
        dlg.btn_apply_table_font.click()
        assert messages and "未提供" in messages[0]
    finally:
        dlg.close()


def test_region_dialog_validates_font_file_for_handwriting(
    qapp, monkeypatch, tmp_path: Path
) -> None:
    """手写体区域的字体文件存在性校验同样生效（原先只在打印体校验）。"""
    from PySide6.QtWidgets import QMessageBox

    from handwritesim.gui.region_dialog import RegionDialog

    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda parent, title, text, *args, **kwargs: warnings.append(text),
    )

    dlg = RegionDialog(printed=False, font_path=str(tmp_path / "missing.ttf"))
    try:
        dlg.text_edit.setPlainText("内容")
        dlg._on_accept()
        assert warnings and "字体文件不存在" in warnings[0]
        assert dlg.result() == 0  # 校验失败不关闭对话框
    finally:
        dlg.close()
