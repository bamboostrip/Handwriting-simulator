"""Markdown 导入 GUI：确认取消、正文替换、样式/代码 no_math 经编辑器往返。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from handwritesim.gui.main_window import MainWindow

_FONTS = (
    r"C:\Windows\Fonts\simkai.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
)


def _font() -> str:
    for f in _FONTS:
        if os.path.exists(f):
            return f
    pytest.skip("未找到系统 CJK 字体")


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def panel_settings(tmp_path: Path, monkeypatch):
    import handwritesim.gui.theme as theme_module

    monkeypatch.setattr(
        theme_module,
        "_panel_settings",
        lambda: QSettings(str(tmp_path / "panel.ini"), QSettings.Format.IniFormat),
    )


@pytest.fixture()
def window(qapp, tmp_path: Path):
    win = MainWindow(out_dir=tmp_path / "out")
    win._ui.lineEdit.setText(_font())
    bg = tmp_path / "bg.png"
    Image.new("RGB", (700, 700), "white").save(bg)
    win._ui.lineEdit_2.setText(str(bg))
    yield win
    win.close()


def _md_file(tmp_path: Path) -> Path:
    path = tmp_path / "sample.md"
    path.write_text(
        "# 标题\n\n"
        "正文与 `code` 以及 $x^2$。\n\n"
        "```python\nprint('hi')\n```\n",
        encoding="utf-8",
    )
    return path


def test_markdown_import_requires_confirmation_when_existing_content(window, tmp_path, monkeypatch) -> None:
    window._ui.textEdit.setPlainText("原始正文保留")
    md = _md_file(tmp_path)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *a, **k: (str(md), "Markdown (*.md)")
    )
    questions: list[tuple] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *a, **k: questions.append(a) or QMessageBox.StandardButton.No,
    )
    window._import_markdown()
    assert len(questions) == 1
    assert "Markdown" in str(questions[0][1])
    assert window._ui.textEdit.toPlainText() == "原始正文保留"


def test_markdown_import_apply_keeps_heading_size_and_no_math_roundtrip(window, tmp_path, monkeypatch) -> None:
    md = _md_file(tmp_path)
    window._ui.textEdit.setPlainText("将被覆盖")
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *a, **k: (str(md), "Markdown (*.md)")
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *a, **k: QMessageBox.StandardButton.Yes,
    )
    infos: list[tuple] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *a, **k: infos.append(a) or QMessageBox.StandardButton.Ok,
    )
    window._import_markdown()
    editor_text = window._ui.textEdit.toPlainText()
    assert "标题" in editor_text and "正文与 code 以及" in editor_text
    assert "print('hi')" in editor_text
    assert infos and "公式" in str(infos[0][2])
    params = window.collect_params()
    assert params.paragraphs
    heading = params.paragraphs[0]
    assert heading.text == "标题"
    assert heading.runs and heading.runs[0].font_size == pytest.approx(57.6)  # 36*1.6，经编辑器不截断
    # 代码块 no_math 经 QTextCharFormat 往返保留
    code_paras = [p for p in params.paragraphs if "print('hi')" in p.text]
    assert code_paras
    code_para = code_paras[0]
    assert code_para.runs and all(r.no_math for r in code_para.runs if r.text.strip())
    # 行内代码 no_math run 未被编辑器丢弃
    body = next(p for p in params.paragraphs if "正文与 code" in p.text)
    assert any("code" in r.text and r.no_math for r in (body.runs or []))
    # 编辑器尺寸降低时 Heading 仍按 run 字号渲染（_scaled_run 保留 1 位小数）
    window._preview_max_width = 350  # 1400 -> 350，scale = 0.25 触发降采样
    big_bg = tmp_path / "big.png"
    Image.new("RGB", (1400, 1400), "white").save(big_bg)
    params.background_path = str(big_bg)
    preview = window._downsample_preview(params)
    assert preview.paragraphs[0].runs[0].font_size == pytest.approx(round(57.6 * 0.25, 1))
    assert preview.paragraphs[0].runs[0].no_math is False


def test_markdown_import_without_existing_content_no_confirm_and_cancel_dialog(
    window, tmp_path, monkeypatch
) -> None:
    md = _md_file(tmp_path)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *a, **k: (str(md), "Markdown (*.md)")
    )
    questions: list = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: questions.append(a) or QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: QMessageBox.StandardButton.Ok)
    window._import_markdown()
    assert questions == []
    assert "标题" in window._ui.textEdit.toPlainText()
    # 再次导入时已有正文 -> 必须确认；取消文件选择不改内容
    window._import_markdown()
    assert len(questions) == 1
    before = window._ui.textEdit.toPlainText()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: ("", ""))
    window._import_markdown()
    assert window._ui.textEdit.toPlainText() == before


def test_plain_paragraph_after_styled_heading_code_does_not_inherit_format(window) -> None:
    """回归：insertBlock 沿用段末字符格式，标题/代码字号和 no_math 会泄漏到后续普通段。"""
    from handwritesim.core.markdown_io import parse_markdown

    md = (
        "# 标题\n\n普通正文一。\n\n## 二级标题\n\n普通正文二。\n\n"
        "```python\nprint(1)\n```\n\n结尾普通段。\n"
    )
    imported = parse_markdown(md, 36)
    window._set_paragraphs(imported.paragraphs)
    got = window._collect_paragraphs()
    assert [p.text for p in got] == [p.text for p in imported.paragraphs]
    by_text = {p.text: p for p in got}
    assert by_text["标题"].runs and by_text["标题"].runs[0].font_size == pytest.approx(57.6)
    assert by_text["二级标题"].runs and by_text["二级标题"].runs[0].font_size == pytest.approx(50.4)
    for plain in ("普通正文一。", "普通正文二。", "结尾普通段。"):
        p = by_text[plain]
        assert not p.runs, (plain, p.runs)
    assert by_text["print(1)"].runs and by_text["print(1)"].runs[0].no_math is True


def test_single_styled_run_without_font_size_is_not_flattened_by_editor_roundtrip(window) -> None:
    """单一默认角色 Run 即使未改字号，只要带字体/加粗等样式也不能退化成无 Run 纯文本。"""
    from handwritesim.core.models import Paragraph, TextRun

    window._set_paragraphs(
        [
            Paragraph(
                text="",
                runs=[
                    TextRun(
                        text="永国",
                        role_id=0,
                        font_family="楷体",
                        font_file="example.ttf",
                    )
                ],
            )
        ]
    )
    got = window._collect_paragraphs()
    assert got and got[0].runs
    run = got[0].runs[0]
    assert run.font_family == "楷体"
    assert run.font_file == "example.ttf"


def test_multiline_code_block_stays_one_paragraph_through_editor(window) -> None:
    """多行代码块的硬换行不能被 Qt 拆成多个 Paragraph（否则续行缩进/段落边界会变）。"""
    from handwritesim.core.markdown_io import parse_markdown

    imported = parse_markdown("前文\n\n```python\nprint(1)\nprint(2)\n```\n\n后文\n", 36)
    window._set_paragraphs(imported.paragraphs)
    got = window._collect_paragraphs()
    assert [p.text for p in got] == [p.text for p in imported.paragraphs]
    code = next(p for p in got if "print(1)" in p.text)
    assert code.text == "print(1)\nprint(2)"
    assert code.runs and len(code.runs) == 1
    assert code.runs[0].no_math is True
    assert code.runs[0].font_size == pytest.approx(30.6)


def test_run_colors_survive_editor_roundtrip_without_merging(window) -> None:
    from handwritesim.core.models import Paragraph, TextRun

    window._set_paragraphs([
        Paragraph(runs=[
            TextRun(text="RED", role_id=0, color="#cc0000"),
            TextRun(text="BLACK", role_id=0, color=None),
        ])
    ])
    got = window._collect_paragraphs()
    assert got and got[0].runs and len(got[0].runs) == 2
    assert got[0].runs[0].color == "#cc0000"
    assert got[0].runs[1].color is None


def test_empty_run_list_falls_back_to_paragraph_text_in_editor(window) -> None:
    from handwritesim.core.models import Paragraph, TextRun

    window._set_paragraphs([Paragraph(text="保留文字", runs=[TextRun(text="")])])
    got = window._collect_paragraphs()
    assert got and got[0].plain_text() == "保留文字"
