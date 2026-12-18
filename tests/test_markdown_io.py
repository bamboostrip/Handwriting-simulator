"""Markdown 导入（对齐 Rust v0.6.3 markdown_io 的测试用例）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from handwritesim.core.markdown_io import MarkdownImport, load_markdown, parse_markdown
from handwritesim.core.models import Paragraph, TextRun


def texts(mi: MarkdownImport) -> list[str]:
    return [p.text for p in mi.paragraphs]


def runs(p: Paragraph) -> list[TextRun]:
    return list(p.runs or [])


def test_headings_paragraphs_quotes_and_lists() -> None:
    md = """# 标题一

## 标题二

正文第一段。
续行接在后面。

> 引用一段
> 引用第二行

- 第一项
- 第二项
  - 嵌套项

3. 第三
4. 第四
"""
    mi = parse_markdown(md, 40.0)
    assert mi.warnings == []
    t = texts(mi)
    assert t[0] == "标题一"
    assert runs(mi.paragraphs[0])[0].font_size == pytest.approx(64.0)
    assert runs(mi.paragraphs[1])[0].font_size == pytest.approx(56.0)
    assert t[2] == "正文第一段。续行接在后面。"
    assert mi.paragraphs[2].first_line_indent == 80.0
    assert t[3] == "＞ 引用一段引用第二行"
    assert mi.paragraphs[3].first_line_indent == 0.0
    assert t[4] == "· 第一项"
    assert t[5] == "· 第二项"
    assert t[6] == "　· 嵌套项"
    assert t[7] == "3. 第三"
    assert t[8] == "4. 第四"
    assert mi.paragraphs[4].first_line_indent == 0.0


def test_code_blocks_and_inline_code_keep_literal_text() -> None:
    md = '行内 `a*b*c` 代码。\n\n```rust\nfn main() {\n    println!("hi");\n}\n```\n'
    mi = parse_markdown(md, 36.0)
    t = texts(mi)
    assert t[0] == "行内 a*b*c 代码。"
    assert t[1] == 'fn main() {\n    println!("hi");\n}'
    assert runs(mi.paragraphs[1])[0].font_size is not None
    assert runs(mi.paragraphs[1])[0].font_size < 36.0
    assert all(r.no_math for r in runs(mi.paragraphs[1]))
    assert any(r.no_math and r.text == "a*b*c" for r in runs(mi.paragraphs[0]))
    assert mi.paragraphs[1].first_line_indent == 0.0


def test_formulas_are_preserved_with_warning_and_code_isolated() -> None:
    md = "质能方程 $E=mc^2$，以及 \\(a+b\\)。\n\n$$\n\\frac{a}{b}\n$$\n"
    mi = parse_markdown(md, 36.0)
    t = texts(mi)
    assert "\\(E=mc^2\\)" in t[0]
    assert "\\(a+b\\)" in t[0]
    assert t[1] == "\\[\\frac{a}{b}\\]"
    assert mi.paragraphs[1].align == "center"
    assert mi.paragraphs[1].first_line_indent == 0.0
    assert mi.warnings and all("公式" in w for w in mi.warnings)
    # 代码块 / 行内代码中的公式语法不触发 warning
    code_md = "行内 `$\\frac{$` 不应触发公式诊断。\n\n```latex\n\\[\na+b\n\\]\ninline $x$\n```\n"
    cm = parse_markdown(code_md, 30.0)
    assert cm.warnings == []
    assert texts(cm)[1] == "\\[\na+b\n\\]\ninline $x$"
    assert runs(cm.paragraphs[0])[1].no_math


def test_literal_dollars_and_code_are_never_scanned_as_math() -> None:
    md = """价格 \\$5 和 \\$6。

行内 `$z$` 与 `\\(w\\)` 代码。

```latex
\\[
a+b
\\]
inline $x$
```
"""
    mi = parse_markdown(md, 30.0)
    t = texts(mi)
    assert t[0] == "价格 $5 和 $6。"
    assert t[1] == "行内 $z$ 与 \\(w\\) 代码。"
    assert t[2] == "\\[\na+b\n\\]\ninline $x$"
    assert mi.warnings == []
    for p in mi.paragraphs:
        for r in runs(p):
            if not r.no_math and "\\(" in r.text:
                pytest.fail(f"非 no-math run 含公式：{r!r}")
    assert any(r.no_math and r.text == "$z$" for r in runs(mi.paragraphs[1]))
    assert all(r.no_math for r in runs(mi.paragraphs[2]))
    # 普通文本中的字面量 $ 也保护为 no-math 片段
    assert any(r.no_math and "$" in r.text for r in runs(mi.paragraphs[0]))


def test_formula_output_and_inline_display_split() -> None:
    mi = parse_markdown("$x$2 与 $$a$$ 结束", 30.0)
    t = texts(mi)
    assert t[0].startswith("\\(x\\)2"), t
    assert "\\[a\\]" in t
    assert any("结束" in s for s in t)
    assert mi.warnings


def test_multiline_escaped_display_math_is_collapsed_to_one_line() -> None:
    md = "\\[\na+b \\\\\nc+d\n\\]\n"
    mi = parse_markdown(md, 30.0)
    # 源码里的两个反斜杠（LaTeX 换行命令）必须原样保留，不能按 Markdown 转义压成一个。
    assert texts(mi) == ["\\[ a+b \\\\ c+d \\]"]
    assert mi.warnings


def test_tables_keep_columns_alignment_and_inline_math() -> None:
    md = """| 次数 | 摆长 $l$ | 周期 |
| ---: | :---: | :--- |
| 1 | 0.500 | 1.421 |
| 12 | 0.55 | 1.49 |
"""
    mi = parse_markdown(md, 30.0)
    t = texts(mi)
    assert len(t) == 4, t
    assert "次数" in t[0] and "摆长 \\(l\\)" in t[0] and "周期" in t[0]
    assert "┼" in t[1]
    assert t[2].lstrip().startswith("1") and "0.500" in t[2]
    assert t[3].lstrip().startswith("12") and "0.55" in t[3]
    assert mi.paragraphs[0].first_line_indent == 0.0
    col = lambda line, idx: line.split(" │ ")[idx]
    assert len(col(t[2], 0)) == len(col(t[3], 0))
    assert col(t[2], 0).startswith("   1")
    assert runs(mi.paragraphs[0])[0].font_size == pytest.approx(27.0)
    assert mi.warnings


def test_tables_keep_inline_code_spaces_and_escaped_delimiters() -> None:
    md = """| 表达式 | 说明 |
| --- | --- |
| `a  b` | \\(x^2+y^2\\) |
"""
    mi = parse_markdown(md, 30.0)
    t = texts(mi)
    assert len(t) == 3, t
    assert "a  b" in t[2]
    assert "\\(x^2+y^2\\)" in t[2]
    assert any(r.no_math and "a  b" in r.text for r in runs(mi.paragraphs[2]))
    assert any((not r.no_math) and "\\(x^2+y^2\\)" in r.text for r in runs(mi.paragraphs[2]))
    assert mi.warnings


def test_images_links_and_basic_html() -> None:
    md = """![装置图](fig/a.png) 与 [链接文字](https://example.com)。

<br>第二行<br/>

<noindent>这一段不缩进。<br>仍然不缩进。

<p>这是新的一段。</p>

<newpage>

<img src="alt=x.png" alt="照片">
"""
    mi = parse_markdown(md, 36.0)
    t = texts(mi)
    assert t[0] == "［图片：装置图］ 与 链接文字。"
    assert t[1] == "第二行"
    assert t[2] == "这一段不缩进。\n仍然不缩进。"
    assert mi.paragraphs[2].first_line_indent == 0.0
    assert t[3] == "这是新的一段。"
    assert t[4] == "［图片：照片］"
    assert mi.warnings == ["已忽略 <newpage>：当前版本不支持强制分页"]
    md2 = "<noindent>第一段\n\n第二段\n"
    mi2 = parse_markdown(md2, 36.0)
    assert mi2.paragraphs[0].first_line_indent == 0.0
    assert mi2.paragraphs[1].first_line_indent == 72.0


def test_task_lists_footnote_style_empty_bom_and_crlf() -> None:
    mi = parse_markdown("- [ ] 未完成\n- [x] 已完成\n", 30.0)
    assert texts(mi) == ["[ ] 未完成", "[x] 已完成"]
    empty = parse_markdown("  \n\n", 30.0)
    assert empty.paragraphs == []
    mi = parse_markdown("\ufeff# 题目\r\n\r\n正文\r\n", 30.0)
    assert texts(mi) == ["题目", "正文"]


def test_latin_soft_break_keeps_space() -> None:
    assert texts(parse_markdown("hello\nworld\n", 30.0)) == ["hello world"]


def test_loose_task_list_and_continuation_paragraphs() -> None:
    md = "- [ ] 未完成\n\n  继续写\n\n- [x] 已完成\n"
    mi = parse_markdown(md, 30.0)
    assert texts(mi) == ["[ ] 未完成", "　继续写", "[x] 已完成"]


def test_ordered_task_list_keeps_numbers() -> None:
    mi = parse_markdown("1. [ ] 第一\n2. [x] 第二\n", 30.0)
    assert texts(mi) == ["1. [ ] 第一", "2. [x] 第二"]


def test_html_quoted_gt_and_closing_tags() -> None:
    md = """前文<br title="x > y">后文

<img alt="a > b" src="x.png" />

<noindent>第一段</noindent>

第二段
"""
    mi = parse_markdown(md, 36.0)
    t = texts(mi)
    assert t[0] == "前文\n后文"
    assert t[1] == "［图片：a > b］"
    assert t[2] == "第一段"
    assert t[3] == "第二段"
    assert mi.paragraphs[2].first_line_indent == 0.0
    assert mi.paragraphs[3].first_line_indent == 72.0


def test_block_emitters_keep_list_and_quote_prefixes() -> None:
    md = """1. $$
x^2
$$
2. 后

> ```
> code
> ```

> ---

- ```
  lone
  ```
- item
"""
    mi = parse_markdown(md, 30.0)
    t = texts(mi)
    assert t[0] == "1. \\[x^2\\]", t
    assert t[1] == "2. 后", t
    assert t[2] == "＞ code", t
    assert t[3] == "＞ ────────", t
    assert t[4] == "· lone", t
    assert t[5] == "· item", t


def test_headings_lists_and_tables_do_not_fabricate_styles() -> None:
    mi = parse_markdown("# 标题\n\n正文\n\n- 项\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n", 36.0)
    heading = mi.paragraphs[0]
    assert heading.align == "left" and heading.first_line_indent == 0.0
    assert runs(heading)[0].font_size == pytest.approx(57.6)
    assert runs(heading)[0].role_id == 0
    assert runs(heading)[0].bold is False
    # 正文纯文本不强制创建 runs
    assert mi.paragraphs[1].runs is None
    assert mi.paragraphs[1].first_line_indent == 72.0
    # 表格字号 36*0.9=32.4（前面依次是标题、正文、列表，表格首行在下标 3）
    table_header = next(p for p in mi.paragraphs if "│" in p.text)
    assert runs(table_header)[0].font_size == pytest.approx(32.4)


def test_indented_code_block_and_no_math_run() -> None:
    md = "段落\n\n    code $x$\n    line2\n\n后续\n"
    mi = parse_markdown(md, 30.0)
    assert texts(mi) == ["段落", "code $x$\nline2", "后续"]
    assert runs(mi.paragraphs[1])[0].no_math is True
    assert runs(mi.paragraphs[1])[0].font_size == pytest.approx(25.5)
    assert mi.warnings == []


def test_load_markdown_utf8_bom_and_errors(tmp_path: Path) -> None:
    path = tmp_path / "doc.md"
    path.write_bytes(b"\xef\xbb\xbf# Title\r\n\r\nBody\r\n")
    imported = load_markdown(path, 36)
    assert texts(imported) == ["Title", "Body"]
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ValueError, match="UTF-8"):
        load_markdown(bad, 36)
    with pytest.raises(ValueError, match="读取 Markdown"):
        load_markdown(tmp_path / "missing.md", 36)


def test_empty_and_invalid_font_size_fallbacks() -> None:
    assert parse_markdown("", 36).paragraphs == []
    mi = parse_markdown("正文", 0)
    assert mi.paragraphs[0].first_line_indent == 72.0
    mi2 = parse_markdown("hello", float("nan"))
    assert texts(mi2) == ["hello"]


def test_paragraph_with_code_and_link_roundtrips_no_math_flags() -> None:
    mi = parse_markdown("前 `code` 后 [link](u) 尾\n", 36)
    p = mi.paragraphs[0]
    assert p.text == "前 code 后 link 尾"
    assert [(r.text, r.no_math) for r in runs(p)] == [
        ("前 ", False), ("code", True), (" 后 link 尾", False)
    ]


def test_inline_html_p_and_newpage_split_paragraphs() -> None:
    mi = parse_markdown("前文<p>后文</p>尾文", 36)
    assert texts(mi) == ["前文", "后文", "尾文"]
    assert all(p.first_line_indent == 72.0 for p in mi.paragraphs)
    assert mi.warnings == []

    mi2 = parse_markdown("前文<newpage>后文", 36)
    assert texts(mi2) == ["前文", "后文"]
    assert mi2.warnings == ["已忽略 <newpage>：当前版本不支持强制分页"]

    # 只在代码 span / 行内公式之外拆段
    mi3 = parse_markdown("`<p>不拆</p>` 正常，$a <p> b$ 与 \\(c<p>d\\) 结束。", 36)
    assert len(mi3.paragraphs) == 1, texts(mi3)
    assert "<p>不拆</p>" in mi3.paragraphs[0].text
    assert "\\(a <p> b\\)" in mi3.paragraphs[0].text
    assert "\\(c<p>d\\)" in mi3.paragraphs[0].text


def test_autolinks_keep_visible_text() -> None:
    mi = parse_markdown("见 <https://example.com/a?x=1> 和 <user@example.com>。", 36)
    assert texts(mi) == ["见 https://example.com/a?x=1 和 user@example.com。"]
    assert mi.warnings == []


def test_underscore_and_triple_emphasis_markers_are_stripped() -> None:
    md = "这是 _斜体_ 和 __粗体__ 与 ***斜粗***，~~删除~~ 与单 ~ 保留，snake_case_name 不变。"
    mi = parse_markdown(md, 36)
    assert texts(mi) == [
        "这是 斜体 和 粗体 与 斜粗，删除 与单 ~ 保留，snake_case_name 不变。"
    ]


def test_setext_headings_are_mapped_to_heading_sizes() -> None:
    mi = parse_markdown("一级标题\n===\n\n二级标题\n---\n\n正文", 36)
    assert texts(mi) == ["一级标题", "二级标题", "正文"]
    assert runs(mi.paragraphs[0])[0].font_size == pytest.approx(57.6)
    assert runs(mi.paragraphs[1])[0].font_size == pytest.approx(50.4)
    assert mi.paragraphs[1].align == "left"
    assert mi.paragraphs[1].first_line_indent == 0.0
    assert mi.paragraphs[2].first_line_indent == 72.0
    assert mi.warnings == []


def test_atx_closing_hashes_only_stripped_when_space_separated() -> None:
    mi = parse_markdown("# C#\n\n## 带 # 的标题 #\n", 36)
    assert texts(mi) == ["C#", "带 # 的标题"]
    assert runs(mi.paragraphs[0])[0].font_size == pytest.approx(57.6)
    assert runs(mi.paragraphs[1])[0].font_size == pytest.approx(50.4)


def test_display_math_markers_in_html_attributes_and_link_urls_are_literal() -> None:
    md = '<img alt="$$图$$" src="x.png">\n\n[链接](https://example.test/a/$$b$$) 与 $c$。\n'
    mi = parse_markdown(md, 36)
    t = texts(mi)
    assert t[0] == "［图片：$$图$$］"
    assert "$$b$$" not in t[1]  # 链接只保留 label；URL 不得拆段
    assert t[1].startswith("链接 与 ")
    assert "\\(c\\)" in t[1]
    assert len(mi.paragraphs) == 2
    assert all("尚未支持公式渲染" in w for w in mi.warnings)
    assert len(mi.warnings) == 1 and "c" in mi.warnings[0]


def test_indented_line_does_not_interrupt_paragraph_into_code_block() -> None:
    mi = parse_markdown("第一行\n    缩进继续\n\n    code\n", 36)
    assert len(mi.paragraphs) == 2
    assert "第一行" in mi.paragraphs[0].text and "缩进继续" in mi.paragraphs[0].text
    assert mi.paragraphs[0].runs is None  # 段落续行，不是 no_math 代码块
    assert mi.paragraphs[1].text == "code"
    assert mi.paragraphs[1].runs and all(r.no_math for r in mi.paragraphs[1].runs)


def test_comparison_angle_brackets_do_not_swallow_display_math_or_p_tags() -> None:
    mi = parse_markdown("1 < 2 $$x$$ 3 > 2", 36)
    assert [p.text for p in mi.paragraphs] == ["1 < 2", "\\[x\\]", "3 > 2"]
    assert mi.paragraphs[1].align == "center"
    assert len(mi.warnings) == 1

    mi2 = parse_markdown("甲 < 乙 <p>丙</p> 丁 > 戊", 36)
    assert [p.text for p in mi2.paragraphs] == ["甲 < 乙", "丙", "丁 > 戊"]
    assert mi2.warnings == []

    mi3 = parse_markdown("1 < 2 > 0，<123@example.com>", 36)
    assert texts(mi3) == ["1 < 2 > 0，123@example.com"]

    # 无空格的字母比较式同样不是 HTML 标签（`<y $$z$$ >`、`<b <p>` 均非法标签）。
    mi4 = parse_markdown("x<y $$z$$ >w", 36)
    assert texts(mi4) == ["x<y", "\\[z\\]", ">w"]
    assert mi4.paragraphs[1].align == "center"
    assert len(mi4.warnings) == 1

    mi5 = parse_markdown("a<b <p>丙</p> c>d", 36)
    assert texts(mi5) == ["a<b", "丙", "c>d"]
    assert mi5.warnings == []

    # 真正的标签（含带引号属性、闭合标签、注释和声明）仍被识别。
    mi6 = parse_markdown('<a href="$$x$$">$$y$$</a>\n\n<img alt="a <p> b">', 36)
    assert texts(mi6)[0] == "\\[y\\]"
    assert texts(mi6)[-1] == "［图片：a <p> b］"
    assert len(mi6.warnings) == 1


def test_table_body_stops_at_following_block_start() -> None:
    md = "| A | B |\n| --- | --- |\n| 1 | 2 |\n# 标题 | 仍应是标题\n\n正文"
    mi = parse_markdown(md, 36)
    t = texts(mi)
    assert any("1" in s and "2" in s for s in t[:4])
    heading = next(p for p in mi.paragraphs if p.text == "标题 | 仍应是标题")
    assert heading.runs and heading.runs[0].font_size == pytest.approx(57.6)
    assert texts(mi)[-1] == "正文"


def test_mismatched_table_column_counts_are_not_treated_as_table() -> None:
    """GFM 表头与分隔行列数不等时不构成表；不能强行补列伪装成表格。"""
    mi = parse_markdown("foo | bar\n---\n\n正文", 36)
    assert texts(mi) == ["foo | bar", "正文"]
    # 回退为普通 Setext 二级标题（下一行 --- 是合法的标题下划线）。
    assert runs(mi.paragraphs[0])[0].font_size == pytest.approx(50.4)

    mi2 = parse_markdown("a | b\n| --- |\n", 36)
    assert texts(mi2) == ["a | b | --- |"]


def test_table_body_extra_cells_are_truncated_to_header_columns() -> None:
    """数据行比表头多出的单元格不应凭空扩展出新列。"""
    mi = parse_markdown("| A | B |\n| --- | --- |\n| 1 | 2 | 3 |\n| x |\n", 36)
    assert texts(mi) == ["A │ B", "──┼──", "1 │ 2", "x │  "]


def test_literal_emphasis_markers_and_inline_code_space_edges() -> None:
    assert texts(parse_markdown("a * b * c", 36)) == ["a * b * c"]
    assert texts(parse_markdown("_private_var", 36)) == ["_private_var"]
    assert texts(parse_markdown("*a \\* b*", 36)) == ["a * b"]
    assert texts(parse_markdown("`  a`", 36)) == ["  a"]
    assert texts(parse_markdown("`a  `", 36)) == ["a  "]
    # 代码 span 的尾部反斜杠/空格属于代码内容，不触发硬换行或裁切。
    mi = parse_markdown("`a\\`\nb\n", 36)
    assert mi.paragraphs[0].runs and mi.paragraphs[0].runs[0].text == "a\\"
    mi2 = parse_markdown("`a  `\nb\n", 36)
    assert mi2.paragraphs[0].runs and mi2.paragraphs[0].runs[0].text == "a  "
    # 两个源码反斜杠 + 换行 = 一个字面反斜杠 + 软换行，不是硬换行。
    assert texts(parse_markdown("a\\\\\nb\n", 36)) == ["a\\ b"]


def test_unclosed_display_math_multiline_comment_and_standalone_noindent() -> None:
    mi = parse_markdown("$$ budget\n\n# Next\n\nBody\n", 36)
    assert texts(mi) == ["$$ budget", "Next", "Body"]
    assert mi.paragraphs[1].runs and mi.paragraphs[1].runs[0].font_size == pytest.approx(57.6)
    assert mi.warnings == []

    mi2 = parse_markdown("<!--\ncomment\n# hidden\n-->\nvisible\n", 36)
    assert texts(mi2) == ["visible"]
    assert mi2.warnings == []

    mi3 = parse_markdown("<noindent>\n\n第二段\n", 36)
    assert texts(mi3) == ["第二段"]
    assert mi3.paragraphs[0].first_line_indent == 0.0


def test_table_display_math_and_code_bracket_in_link_label() -> None:
    mi = parse_markdown("| 公式 | 值 |\n| --- | --- |\n| $$x^2$$ | 1 |\n", 36)
    assert texts(mi)[-1].startswith("\\[x^2\\] │ 1")
    assert any("x^2" in w for w in mi.warnings)

    mi2 = parse_markdown("[`a]b`](https://example.test)", 36)
    assert texts(mi2) == ["a]b"]
    assert mi2.paragraphs[0].runs and mi2.paragraphs[0].runs[0].no_math is True


def test_nested_emphasis_link_title_continuations_and_table_escapes() -> None:
    assert texts(parse_markdown("**a *b***", 36)) == ["a b"]
    assert texts(parse_markdown("*a **b***", 36)) == ["a b"]
    assert texts(parse_markdown('[x](u "a ( b")', 36)) == ["x"]
    assert texts(parse_markdown('[x](u "a ) b")', 36)) == ["x"]
    assert texts(parse_markdown("hello\n  world\n", 36)) == ["hello world"]
    assert texts(parse_markdown("第一行\n  第二行", 36)) == ["第一行第二行"]
    assert texts(parse_markdown("> 引用\n续行\n", 36)) == ["＞ 引用续行"]
    mi = parse_markdown("| A |\n| --- |\n| `a\\|b` |\n", 36)
    assert texts(mi)[-1] == "a|b"


def test_img_alt_attr_autolink_apostrophe_and_huge_ordered_marker() -> None:
    mi = parse_markdown("<img title=\"x alt='wrong' y\" alt=\"right\">", 36)
    assert texts(mi) == ["［图片：right］"]
    assert texts(parse_markdown("<https://example.com/it's>", 36)) == ["https://example.com/it's"]
    huge = "1" * 4301 + ". x\n"
    assert texts(parse_markdown(huge, 36)) == ["1" * 4301 + ". x"]


def test_reference_links_and_shortcut_references_are_resolved() -> None:
    assert texts(parse_markdown("[x][id]\n\n[id]: /u", 36)) == ["x"]
    assert texts(parse_markdown("[x][]\n\n[x]: /u", 36)) == ["x"]
    assert texts(parse_markdown("[x]\n\n[x]: /u", 36)) == ["x"]
    assert texts(parse_markdown("![图][id]\n\n[id]: /u", 36)) == ["［图片：图］"]
    assert texts(parse_markdown("[x][missing]\n", 36)) == ["[x][missing]"]


def test_reference_definition_in_paragraph_is_visible_text_not_swallowed() -> None:
    md = "参见下面的链接\n[Python]: https://python.org\n\n详情见 [Python]。"
    assert texts(parse_markdown(md, 36)) == [
        "参见下面的链接[Python]: https://python.org",
        "详情见 [Python]。",
    ]
    # 真正的块级定义（空行后）继续生效，且不会污染一次新的解析。
    assert texts(parse_markdown("参见\n\n[Python]: https://python.org\n\n[Python]", 36)) == [
        "参见", "Python",
    ]
    # 代码块与 HTML 注释里的形似定义既不可见，也不应注册成引用。
    code = parse_markdown("```\n[a]: /u\n```\n\n[a]\n", 36)
    assert texts(code) == ["[a]: /u", "[a]"]
    comment = parse_markdown("<!--\n[a]: /u\n-->\n\n[a]\n", 36)
    assert texts(comment) == ["[a]"]
    # Setext 下划线 "===" 结束标题后，下一行定义可以正常注册（与 Rust 一致）；
    # 单独一行的 "===" 只是普通段落，不能误把定义吞掉。
    assert texts(parse_markdown("标题\n===\n[id]: /u\n\n[id]\n", 36)) == ["标题", "id"]
    assert texts(parse_markdown("===\n[id]: /u\n\n[id]\n", 36)) == ["=== [id]: /u", "[id]"]
    # 表格后无空行的定义行在 Rust/pulldown-cmark 中显示为表格数据，不注册为定义；
    # 保持这一可见行为，避免把该行从表格中静默删除。
    table_def = parse_markdown("| a | b |\n| --- | --- |\n| 1 | 2 |\n[id]: /u\n\n[id]\n", 36)
    assert "[id]: /u" in texts(table_def)[-2]
    assert texts(table_def)[-1] == "[id]"


def test_math_source_backslashes_are_preserved_in_all_forms() -> None:
    md = (
        r"行内 $\{x\}$、$a\,b$、$P\!$、$a\_b$、$a\%b$ 与 \(c\,d\)。"
        "\n\n$$\n\\{x\\}\n$$\n\n"
        r"\[P\,\!\]" + "\n"
    )
    mi = parse_markdown(md, 36)
    t = texts(mi)
    assert r"行内 \(\{x\}\)、\(a\,b\)、\(P\!\)、\(a\_b\)、\(a\%b\) 与 \(c\,d\)。" == t[0]
    assert t[1] == r"\[\{x\}\]"
    assert t[2] == r"\[P\,\!\]"
    assert any(r"\{x\}" in w for w in mi.warnings)
    assert any(r"a\,b" in w for w in mi.warnings)


def test_list_ragged_sibling_indent_is_same_level_and_deep_nesting_still_works() -> None:
    md = "- a\n - b\n  - c\n   - d\n"
    assert texts(parse_markdown(md, 36)) == ["· a", "· b", "· c", "· d"]
    mi = parse_markdown("1. a\n  2. b\n\n   3. c\n", 36)
    assert texts(mi) == ["1. a", "2. b", "3. c"]
    # 达到当前项的内容列才算嵌套；ragged sibling 之后继续按新基准判断。
    assert texts(parse_markdown("- a\n - b\n    - c\n", 36)) == ["· a", "· b", "　· c"]
    assert texts(parse_markdown("- a\n  - b\n    - c\n", 36)) == ["· a", "　· b", "　　· c"]
    # 缩进 4 格超出顶层标记上限、又未达到当前项内容列：是 d 的 lazy continuation，
    # 不能再多出项目符号；缩进 5 格达到 d 的内容列才成为它的嵌套子项。
    ladder = "".join(" " * i + f"- {chr(97 + i)}\n" for i in range(6))
    assert texts(parse_markdown(ladder, 36)) == ["· a", "· b", "· c", "· d - e", "　· f"]
    ordered_ladder = "".join(" " * i + f"{i + 1}. {chr(97 + i)}\n" for i in range(6))
    assert texts(parse_markdown(ordered_ladder, 36)) == ["1. a", "2. b", "3. c", "4. d 5. e 6. f"]


def test_unclosed_link_targets_are_linear_and_keep_text() -> None:
    import time

    cases = [
        ("](" * 16000, "](" * 16000),
        ("[a](" * 16000, "[a](" * 16000),
        ("![a](" * 16000, "![a](" * 16000),
        ("[a" * 20000 + "\n\n[id]: /u", "[a" * 20000),
        ("[" * 4000 + "a" + "]" * 4000 + "\n\n[a]: /u", "[" * 4000 + "a" + "]" * 4000),
    ]
    for source, expected in cases:
        started = time.perf_counter()
        mi = parse_markdown(source, 36)
        elapsed = time.perf_counter() - started
        assert texts(mi) == [expected]
        # 旧实现逐候选回溯扫描，这些输入分别会卡住数十秒到数分钟；
        # 预计算配对后均为线性，5 秒阈值留足慢机余量。
        assert elapsed < 5.0


def test_link_bracket_pairing_preserves_nested_escape_code_and_quote_cases() -> None:
    assert texts(parse_markdown("[a[b]c](u)", 36)) == ["a[b]c"]
    assert texts(parse_markdown(r"[a\]b](u)", 36)) == ["a]b"]
    assert texts(parse_markdown("[x](foo(bar)baz)", 36)) == ["x"]
    assert texts(parse_markdown('He said "see [x](u)."', 36)) == ['He said "see x."']
    assert texts(parse_markdown("[a](" * 3 + ")", 36)) == ["[a]([a](a"]


def test_excessive_nesting_is_reported_as_parse_error() -> None:
    with pytest.raises(ValueError, match="嵌套层级过深"):
        parse_markdown("> " * 1500 + "x\n", 36)


def test_lone_backtick_in_opaque_inline_region_does_not_break_following_links() -> None:
    """注释/公式/自动链接里的落单反引号不能干扰后续链接的方括号预配对。"""
    assert texts(parse_markdown("前言 <!-- ` --> 见 [文档](https://e.com) 与 `代码`", 36)) == [
        "前言  见 文档 与 代码",
    ]
    mi = parse_markdown("价格 $a`b$ 元，见 [文档](https://e.com) 与 `代码`", 36)
    assert texts(mi) == ["价格 \\(a`b\\) 元，见 文档 与 代码"]
    assert any("a`b" in w for w in mi.warnings)
    assert texts(parse_markdown(r"前言 \(a`b\) 见 [文档](https://e.com) 与 `代码`", 36)) == [
        "前言 \\(a`b\\) 见 文档 与 代码",
    ]
    assert texts(parse_markdown("前言 <!-- ` --> 见 ![图](https://e.com/a.png) 与 `代码`", 36)) == [
        "前言  见 ［图片：图］ 与 代码",
    ]
    assert texts(parse_markdown("前言 <https://a.test/`> 见 [文档](https://e.com) 与 `代码`", 36)) == [
        "前言 https://a.test/` 见 文档 与 代码",
    ]
    # 行内 HTML 标签属性里的反引号同样属于不透明区域。
    assert texts(parse_markdown('前言 <span title="`"> 见 [文档](https://e.com) 与 `代码`', 36)) == [
        "前言  见 文档 与 代码",
    ]


def test_single_line_leading_html_comment_preserves_trailing_text() -> None:
    assert texts(parse_markdown("<!-- 注释 --> 正文内容", 36)) == ["正文内容"]
    assert texts(parse_markdown("# 标题\n<!-- 注释 --> 正文内容", 36)) == ["标题", "正文内容"]
    assert texts(parse_markdown("<!--a--><!--b-->正文", 36)) == ["正文"]
    # 注释后面的 # 不是块级标题（注释在行首，后续内容仍是同行段落）。
    assert texts(parse_markdown("<!-- 注释 --> # 仍是正文", 36)) == ["# 仍是正文"]
    # 纯注释行仍隐藏；多行注释块行为不变。
    assert texts(parse_markdown("<!-- 纯注释 -->\n正文", 36)) == ["正文"]
    assert texts(parse_markdown("<!--\n隐藏\n# 也隐藏\n-->\n可见", 36)) == ["可见"]
