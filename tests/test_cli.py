"""命令行接口（CLI）单元测试。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image

from handwritesim import cli
from handwritesim.core import presets
from handwritesim.core.models import HandwritingParams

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


def _make_dummy_preset(tmp_path: Path, font_path: str) -> Path:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (400, 300), "white").save(bg)
    params = HandwritingParams(
        font_path=font_path,
        background_path=str(bg),
        font_size=42,
        line_spacing=50,
        word_spacing=8,
        left_margin=25,
    )
    preset_path = tmp_path / "test_preset.json"
    presets.save_json(params, preset_path)
    return preset_path


def test_cli_preset_without_font(tmp_path: Path) -> None:
    """已有 --preset 时无需提供 --font，文档示例 handwrite-cli --preset ... '文本' 应正常执行。"""
    font = _font()
    preset_file = _make_dummy_preset(tmp_path, font)
    out_dir = tmp_path / "out_preset"

    ret = cli.main(["--preset", str(preset_file), "测试预设文本", "--out", str(out_dir)])
    assert ret == 0
    generated = list(out_dir.glob("*.png"))
    assert len(generated) >= 1


def test_cli_preset_with_font_override(tmp_path: Path) -> None:
    """指定 --preset 的同时传入 --font，应以命令行显式指定的字体为准。"""
    font = _font()
    preset_file = _make_dummy_preset(tmp_path, font)
    out_dir = tmp_path / "out_override"

    ret = cli.main([
        "--preset", str(preset_file),
        "--font", font,
        "--font-size", "50",
        "测试覆盖字体与字号",
        "--out", str(out_dir),
    ])
    assert ret == 0
    assert len(list(out_dir.glob("*.png"))) >= 1


def test_cli_no_preset_with_font(tmp_path: Path) -> None:
    """不使用预设时，显式指定 --font 和文本即可生成。"""
    font = _font()
    out_dir = tmp_path / "out_direct"

    ret = cli.main(["--font", font, "直接生成文本", "--out", str(out_dir)])
    assert ret == 0
    assert len(list(out_dir.glob("*.png"))) >= 1


def test_cli_missing_font_fails(tmp_path: Path) -> None:
    """既无预设也未提供 --font 时应返回错误码 2。"""
    out_dir = tmp_path / "out_fail"
    ret = cli.main(["没有字体的文本", "--out", str(out_dir)])
    assert ret == 2


def test_cli_missing_text_fails(tmp_path: Path) -> None:
    """未提供文本时返回错误码 2。"""
    font = _font()
    ret = cli.main(["--font", font])
    assert ret == 2


def test_cli_preview_only(tmp_path: Path) -> None:
    """--preview-only 生成 preview.png。"""
    font = _font()
    preset_file = _make_dummy_preset(tmp_path, font)
    out_dir = tmp_path / "out_preview"

    ret = cli.main(["--preset", str(preset_file), "--preview-only", "预览测试", "--out", str(out_dir)])
    assert ret == 0
    assert (out_dir / "preview.png").is_file()


def test_cli_pdf_export(tmp_path: Path) -> None:
    """--pdf 导出 PDF 文件。"""
    font = _font()
    preset_file = _make_dummy_preset(tmp_path, font)
    pdf_out = tmp_path / "out.pdf"

    ret = cli.main(["--preset", str(preset_file), "--pdf", str(pdf_out), "PDF 导出测试"])
    assert ret == 0
    assert pdf_out.is_file()


def test_cli_detect_grid_json_on_real_paper(capsys) -> None:
    import json

    bg = Path(__file__).resolve().parent.parent / "backgrounds" / "红作文 格子.webp"
    if not bg.is_file():
        pytest.skip("缺少真实稿纸背景")
    ret = cli.main(["detect-grid", "--background", str(bg), "--json"])
    assert ret == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["cols"], data["rows"]) == (20, 20)
    assert abs(data["cell_w"] - 178.3) < 2.0
    assert abs(data["row_step"] - 292.7) < 2.0
    assert data["center"] is True
    assert 0.0 <= data["confidence"] <= 1.0
    assert data["image_size"] == list(Image.open(bg).size)
    # 输出可直接写回模型/预设并渲染
    from handwritesim.core.grid import GridLayout
    grid = GridLayout(
        x0=data["x0"], y0=data["y0"], cell_w=data["cell_w"],
        row_step=data["row_step"], cell_h=data["cell_h"],
        cols=data["cols"], rows=data["rows"], center=data["center"],
    )
    assert grid.is_valid()


def test_cli_detect_grid_rejects_lined_paper(capsys) -> None:
    bg = Path(__file__).resolve().parent.parent / "backgrounds" / "实线信纸.webp"
    if not bg.is_file():
        pytest.skip("缺少真实信纸背景")
    ret = cli.main(["detect-grid", "--background", str(bg)])
    assert ret == 1
    err = capsys.readouterr().err
    assert "未识别" in err and "手动填写" in err


def test_cli_detect_grid_missing_background(capsys, tmp_path: Path) -> None:
    ret = cli.main(["detect-grid", "--background", str(tmp_path / "missing.png")])
    assert ret == 2
    assert "背景图片不存在" in capsys.readouterr().err


def test_cli_detect_grid_corrupt_image_fails_cleanly(capsys, tmp_path: Path) -> None:
    bad = tmp_path / "not_an_image.png"
    bad.write_bytes(b"this is not an image")
    ret = cli.main(["detect-grid", "--background", str(bad)])
    assert ret == 1
    err = capsys.readouterr().err
    assert "识别" in err and "手动" in err


def test_cli_markdown_import_renders_and_prints_warnings(tmp_path: Path, capsys) -> None:
    md = tmp_path / "doc.md"
    md.write_text("# 标题\n\n正文与 `code`，以及 $x^2$。\n", encoding="utf-8")
    out_dir = tmp_path / "out_md"
    ret = cli.main([
        "--markdown", str(md), "--font", _font(), "--font-size", "36",
        "--out", str(out_dir),
    ])
    assert ret == 0
    captured = capsys.readouterr()
    assert "公式" in captured.err
    assert len(list(out_dir.glob("*.png"))) >= 1


def test_cli_markdown_missing_file_fails_cleanly(tmp_path: Path) -> None:
    ret = cli.main([
        "--markdown", str(tmp_path / "missing.md"), "--font", _font(),
        "--out", str(tmp_path / "out"),
    ])
    assert ret != 0


def test_cli_empty_markdown_does_not_fall_back_to_positional_text(tmp_path: Path, capsys) -> None:
    md = tmp_path / "empty.md"
    md.write_text("<!-- nothing -->\n\n<newpage>\n", encoding="utf-8")
    out_dir = tmp_path / "out_empty"
    ret = cli.main([
        "--markdown", str(md), "SHOULD_NOT_APPEAR", "--font", _font(), "--out", str(out_dir),
    ])
    assert ret == 2
    assert not list(out_dir.glob("*.png"))
    assert "没有可导入的正文内容" in capsys.readouterr().err


def test_cli_missing_preset_and_docx_return_clean_errors(tmp_path: Path, capsys) -> None:
    assert cli.main(["--preset", str(tmp_path / "missing.json"), "abc"]) == 2
    assert "读取预设失败" in capsys.readouterr().err
    assert cli.main(["--docx", str(tmp_path / "missing.docx"), "--font", _font()]) == 2
    assert "docx 导入失败" in capsys.readouterr().err


def test_cli_empty_docx_does_not_render_positional_text(tmp_path: Path, capsys) -> None:
    from docx import Document

    blank = tmp_path / "blank.docx"
    Document().save(blank)
    out_dir = tmp_path / "out_blank"
    ret = cli.main([
        "SHOULD_NOT_APPEAR", "--docx", str(blank), "--font", _font(),
        "--preview-only", "--out", str(out_dir),
    ])
    assert ret == 2
    assert not list(out_dir.glob("*.png"))
    assert "没有可导入的正文内容" in capsys.readouterr().err


def test_cli_invalid_auto_background_has_no_side_effect(tmp_path: Path, capsys) -> None:
    out_dir = tmp_path / "out_invalid_bg"
    ret = cli.main(["测试", "--font", _font(), "--width", "0", "--height", "10", "--out", str(out_dir)])
    assert ret == 2
    assert not (out_dir / "__background__.png").exists()
    assert "必须为正整数" in capsys.readouterr().err


def test_cli_explicit_background_invalidates_preset_grid(tmp_path: Path, monkeypatch) -> None:
    """CLI 覆盖成另一张背景时与 GUI 一致丢弃旧格距；同一路径可保留。"""
    from PIL import Image

    from handwritesim.core.grid import GridLayout

    font = tmp_path / "fake.ttf"
    font.write_bytes(b"placeholder")
    old_bg = tmp_path / "old.png"
    new_bg = tmp_path / "new.png"
    grid = GridLayout(x0=10, y0=10, cell_w=20, row_step=20, cell_h=20, cols=2, rows=2)
    preset = tmp_path / "grid.json"
    presets.save_json(
        HandwritingParams(
            font_path=str(font), background_path=str(old_bg), grid=grid,
        ),
        preset,
    )
    seen: list[HandwritingParams] = []

    class _FakeEngine:
        def render_preview(self, params: HandwritingParams):
            seen.append(params)
            return Image.new("RGB", (8, 8), "white")

    monkeypatch.setattr(cli, "HandwritingEngine", _FakeEngine)

    ret = cli.main([
        "--preset", str(preset), "--background", str(new_bg),
        "--preview-only", "--out", str(tmp_path / "out_new"), "测试",
    ])
    assert ret == 0
    assert seen[-1].background_path == str(new_bg)
    assert seen[-1].grid is None

    ret = cli.main([
        "--preset", str(preset), "--background", str(old_bg),
        "--preview-only", "--out", str(tmp_path / "out_same"), "测试",
    ])
    assert ret == 0
    assert seen[-1].grid == grid
