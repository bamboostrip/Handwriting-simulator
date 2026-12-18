"""原生 Markdown 导入：Markdown → 现有 ``Paragraph`` / ``TextRun`` IR。

对齐 Rust v0.6.3 ``core::markdown_io``，但不引入第三方 Markdown 依赖：

- 标题（按级别放大字号）、正文（默认首行缩进 2em）、引用、分隔线；
- 有序/无序/任务列表（可嵌套）；可保留列表前缀与续行缩进；
- 围栏/缩进代码块（字号 ×0.85、整段 ``no_math``）与行内代码；
- 表格（按显示宽度等宽文本近似，字号 ×0.9，保留对齐与行内代码空格）；
- 图片占位（``［图片：alt］``）、链接保留文字、基础 HTML；
- 行内/块级公式识别：Python 本轮未接公式排版，**保留公式源码并给出 warning**；
  代码块/行内代码/HTML 属性/转义 ``\\$`` 中的 ``$`` 不会被误判成公式，
  代码类 run 的 ``no_math=True`` 为后续公式扫描直接生效。
- ``<newpage>`` 忽略并 warning，不做强制分页。

粗体/斜体/删除线在现有 IR 没有字形级样式，按 Rust 约定去掉标记保留文字；标题只映射
字号覆盖，不伪造打印体或其它不存在的样式。
"""

from __future__ import annotations

import html as _html
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .models import Paragraph, TextRun

BODY_INDENT_EM = 2.0
CODE_FONT_SCALE = 0.85
TABLE_FONT_SCALE = 0.9
NEWPAGE_WARNING = "已忽略 <newpage>：当前版本不支持强制分页"
MATH_WARNING_PREFIX = "尚未支持公式渲染，已保留公式源码："


@dataclass
class MarkdownImport:
    """Markdown 导入结果；``paragraphs`` 可直接放入 HandwritingParams。"""

    paragraphs: list[Paragraph] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def heading_scale(level: int) -> float:
    return {1: 1.6, 2: 1.4, 3: 1.25}.get(level, 1.12)


def char_display_width(ch: str) -> int:
    """等宽近似宽度：全角/CJK/emoji 记 2，组合符记 0，其它记 1。"""
    if not ch:
        return 0
    if unicodedata.combining(ch):
        return 0
    code = ord(ch)
    if (
        0x1100 <= code <= 0x115F
        or 0x2E80 <= code <= 0xA4CF
        or 0xAC00 <= code <= 0xD7A3
        or 0xF900 <= code <= 0xFAFF
        or 0xFE10 <= code <= 0xFE19
        or 0xFE30 <= code <= 0xFE6F
        or 0xFF00 <= code <= 0xFF60
        or 0xFFE0 <= code <= 0xFFE6
        or 0x1F300 <= code <= 0x1FAFF
        or 0x20000 <= code <= 0x3FFFD
        or unicodedata.east_asian_width(ch) in ("W", "F")
    ):
        return 2
    return 1


def display_width(text: str) -> int:
    return sum(char_display_width(c) for c in text)


def _font_size_scaled(base: float, scale: float) -> float:
    return max(1.0, round(base * scale, 1))


def _single_line_math(src: str) -> str:
    return " ".join(src.split())


def _matching_paren_ends(text: str) -> dict[int, int]:
    """一次扫描得到每个未转义 ``(`` 的配对 ``)``；用于线性跳过链接目的地。

    逐个 ``](`` 向后找配对括号会在重复的未闭合序列上退化为二次复杂度。
    """
    matches: dict[int, int] = {}
    stack: list[int] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            matches[stack.pop()] = i
        i += 1
    return matches


def _mask_inline_opaque(text: str, *, allow_html: bool) -> str:
    """把行内解析会整体跳过的区域替换为等长空格，保留所有下标。

    注释、公式、自动链接和 HTML 标签内部的反引号/方括号不是 Markdown 语法；
    方括号预扫描必须先遮掉它们，否则其中的落单反引号会把后面的正常链接
    误并进一个“代码 span”。转义与完整代码 span 留给后续扫描跳过。
    """
    if (
        "`" not in text
        and "\\" not in text
        and "$" not in text
        and (not allow_html or "<" not in text)
    ):
        return text
    chars = list(text)
    n = len(text)
    last_gt = text.rfind(">") if allow_html else -1

    def hide(start: int, end: int) -> None:
        chars[start:end] = [" "] * (end - start)

    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\":
            if i + 1 < n and text[i + 1] in "([":
                close = ")" if text[i + 1] == "(" else "]"
                j = text.find("\\" + close, i + 2)
                if j != -1:
                    hide(i, j + 2)
                    i = j + 2
                    continue
            if i + 1 < n and text[i + 1] == "\n":
                i += 2
                continue
            if i + 1 < n and text[i + 1] in r"!\"#$%&'()*+,-./:;<=>?@[\]^_`{|}~\\":
                i += 2
                continue
            i += 1
            continue
        if ch == "`":
            run = 1
            while i + run < n and text[i + run] == "`":
                run += 1
            close = _MarkdownParser._find_backtick_close(text, i + run, run)
            i = (close + run) if close is not None else (i + run)
            continue
        if ch == "$":
            if i + 1 < n and text[i + 1] == "$":
                end = text.find("$$", i + 2)
                if end != -1 and _single_line_math(text[i + 2 : end]):
                    hide(i, end + 2)
                    i = end + 2
                    continue
                i += 2
                continue
            j = i + 1
            found = -1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "$":
                    found = j
                    break
                j += 1
            if found != -1:
                inner = text[i + 1 : found]
                if inner and not inner[0].isspace() and not inner[-1].isspace():
                    hide(i, found + 1)
                    i = found + 1
                    continue
            i += 1
            continue
        if ch == "<" and allow_html:
            if text.startswith("<!--", i):
                end = text.find("-->", i + 4)
                if end != -1:
                    hide(i, end + 3)
                    i = end + 3
                    continue
            end = _find_tag_end(text, i + 1) if i < last_gt else None
            if end is not None and _looks_like_angle_markup(text, i, end):
                hide(i, end + 1)
                i = end + 1
                continue
        i += 1
    return "".join(chars)


def _matching_bracket_ends(text: str, *, allow_html: bool = True) -> dict[int, int]:
    """一次扫描得到方括号配对，跳过主循环视为不透明的区域、转义与代码 span。"""
    text = _mask_inline_opaque(text, allow_html=allow_html)
    matches: dict[int, int] = {}
    stack: list[int] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "`":
            run = 1
            while i + run < n and text[i + run] == "`":
                run += 1
            close = _MarkdownParser._find_backtick_close(text, i + run, run)
            i = (close + run) if close is not None else (i + run)
            continue
        if ch == "[":
            stack.append(i)
        elif ch == "]" and stack:
            matches[stack.pop()] = i
        i += 1
    return matches


def _matching_destination_ends(text: str) -> tuple[dict[int, int], bytearray]:
    """配对链接目的地的圆括号（忽略空白后引号 title 内的括号）。

    返回 ``(open_to_close, inside_quote)``。引号状态从整段文本开头推演；若某个
    候选 ``(`` 位于全局引号区间内，调用方会回退到独立的短扫描并用共享预算限界。
    """
    matches: dict[int, int] = {}
    inside_quote = bytearray(len(text))
    stack: list[int] = []
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            inside_quote[i] = 1
            if ch == "\\":
                if i + 1 < n:
                    inside_quote[i + 1] = 1
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\":
            i += 2
            continue
        if ch in "\"'" and i > 0 and text[i - 1].isspace():
            quote = ch
            i += 1
            continue
        if ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            matches[stack.pop()] = i
        i += 1
    return matches, inside_quote


def _image_placeholder(alt: str) -> str:
    label = " ".join(alt.split())
    return f"［图片：{label}］" if label else "［图片］"


def _extract_attr(tag: str, attr: str) -> str | None:
    """按属性边界读取标签属性，忽略其它属性引号内的伪 ``alt=`` 文本。"""
    m0 = re.match(r"\s*<\s*[A-Za-z][A-Za-z0-9-]*", tag)
    pos = m0.end() if m0 else 0
    n = len(tag)
    while pos < n:
        while pos < n and tag[pos].isspace():
            pos += 1
        if pos >= n or tag[pos] in "/>":
            break
        m = re.match(r"[A-Za-z_:][A-Za-z0-9_.:-]*", tag[pos:])
        if not m:
            pos += 1
            continue
        name = m.group(0)
        pos += m.end()
        while pos < n and tag[pos].isspace():
            pos += 1
        value: str | None = None
        if pos < n and tag[pos] == "=":
            pos += 1
            while pos < n and tag[pos].isspace():
                pos += 1
            if pos < n and tag[pos] in "\"'":
                quote = tag[pos]
                pos += 1
                end = tag.find(quote, pos)
                if end == -1:
                    value = tag[pos:]
                    pos = n
                else:
                    value = tag[pos:end]
                    pos = end + 1
            else:
                mv = re.match(r"[^\s\"'=<>`]+", tag[pos:])
                if mv:
                    value = mv.group(0)
                    pos += mv.end()
                else:
                    value = ""
        if name.lower() == attr.lower() and value is not None:
            return value
    return None


def _find_tag_end(text: str, start: int) -> int | None:
    """从 ``<`` 后寻找标签的 ``>``，跳过引号里的 ``>``。"""
    i = start
    n = len(text)
    while i < n:
        gt = text.find(">", i)
        if gt == -1:
            return None
        qpos = -1
        q = ""
        for quote in ('"', "'"):
            k = text.find(quote, i, gt)
            while k != -1 and k < gt:
                back = k - 1
                while back >= i and text[back] in " \t\r\n":
                    back -= 1
                # 属性引号只在 `=` 后开启；自动链接里的撇号（如 /it's）
                # 或普通正文引号不能把后面的 > 藏掉。
                if back >= i and text[back] == "=":
                    if qpos == -1 or k < qpos:
                        qpos = k
                        q = quote
                    break
                k = text.find(quote, k + 1, gt)
        if qpos == -1:
            return gt
        q = text[qpos]
        qend = text.find(q, qpos + 1)
        if qend == -1:
            return None
        i = qend + 1
    return None


_URI_AUTOLINK_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*")
_EMAIL_AUTOLINK_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
)

# CommonMark 的原始 HTML 标签语法。仅看 `<` 后首字符是否为字母不够：
# `x<y $$z$$ >w`、`x<y <p>丙</p>` 里的 `<y ... >` 不是合法标签，必须按
# 比较符号处理，否则中间的公式/段落标记会被整段吞掉。
_HTML_ATTR = (
    r"[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"(?:\s*=\s*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?"
)
_HTML_OPEN_TAG_RE = re.compile(
    r"<[A-Za-z][A-Za-z0-9-]*(?:\s+" + _HTML_ATTR + r")*\s*/?>",
    re.DOTALL,
)
_HTML_CLOSE_TAG_RE = re.compile(r"</[A-Za-z][A-Za-z0-9-]*\s*>", re.DOTALL)
_HTML_DECL_RE = re.compile(r"<![A-Za-z][^>]*>", re.DOTALL)
_HTML_PI_RE = re.compile(r"<\?.*?\?>", re.DOTALL)
_HTML_CDATA_RE = re.compile(r"<!\[CDATA\[.*?\]\]>", re.DOTALL)


def _looks_like_angle_markup(text: str, start: int, end: int) -> bool:
    """判断 ``<...>`` 是否可能是 HTML 标签或自动链接。

    ``1 < 2 $$x$$ 3 > 2`` 这类比较式里的 ``<`` 之后是空白，不能把整段吞成
    无效 HTML 标签；否则夹在中间的公式/``<p>`` 等标记会被漏掉。
    """
    if start + 1 >= end:
        return False
    raw = text[start : end + 1]
    if (
        _HTML_OPEN_TAG_RE.fullmatch(raw)
        or _HTML_CLOSE_TAG_RE.fullmatch(raw)
        or _HTML_DECL_RE.fullmatch(raw)
        or _HTML_PI_RE.fullmatch(raw)
        or _HTML_CDATA_RE.fullmatch(raw)
    ):
        return True
    inner = text[start + 1 : end].strip()
    return bool(_URI_AUTOLINK_RE.fullmatch(inner) or _EMAIL_AUTOLINK_RE.fullmatch(inner))


@dataclass
class _InlineFlags:
    noindent: bool = False
    noindent_after_body: bool = False
    used_html: bool = False


class _MarkdownParser:
    def __init__(self, font_size: float) -> None:
        self.font_size = font_size
        self.warnings: list[str] = []
        self._link_refs: dict[str, str] = {}

    # ---- warning -----------------------------------------------------------
    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def warn_math(self, source: str) -> None:
        self.warn(MATH_WARNING_PREFIX + source)

    # ---- top-level ---------------------------------------------------------
    def parse(self, source: str) -> MarkdownImport:
        text = source.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        lines = self._collect_link_reference_definitions(lines)
        paragraphs = self._parse_blocks(lines, depth=0)
        return MarkdownImport(paragraphs=paragraphs, warnings=list(self.warnings))

    def _collect_link_reference_definitions(self, lines: list[str]) -> list[str]:
        """收集顶层 ``[label]: url "title"`` 引用定义并从块流中隐藏。

        定义只能从块首开始，不能打断已有段落。这里跟踪顶层段落的开启状态：
        段落中间的形似定义行必须留给行内解析作为可见文字，不能整行吞掉。
        列表项、引用段落和普通段落的即时续行都保守视为段落开启，宁可把
        缩进定义留作文字，也不误删正文。
        """
        refs: dict[str, str] = {}
        out: list[str] = []
        fence_char = ""
        fence_len = 0
        in_comment = False
        paragraph_open = False
        for line in lines:
            stripped = line.lstrip(" ")
            if in_comment:
                out.append(line)
                if "-->" in line:
                    in_comment = False
                continue
            if fence_char:
                out.append(line)
                fm = re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line)
                if fm:
                    fence_char = ""
                continue
            if not line.strip():
                out.append(line)
                paragraph_open = False
                continue
            if self._indent_of(line) < 4 and stripped.startswith("<!--"):
                out.append(line)
                if "-->" not in stripped[4:]:
                    in_comment = True
                    paragraph_open = False
                else:
                    # 单行注释闭合后若同一行还有正文，该行开启了普通段落，
                    # 不能把下一行紧邻的引用定义误当块首定义吞掉。
                    paragraph_open = bool(stripped.split("-->", 1)[1].strip())
                continue
            fm = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
            if fm:
                fence_char = fm.group(1)[0]
                fence_len = len(fm.group(1))
                out.append(line)
                paragraph_open = False
                continue
            indent = self._indent_of(line)
            if indent >= 4:
                # 段落内缩进 4 格是续行；块首才是缩进代码。两种情况下都不收集定义。
                out.append(line)
                continue
            if not paragraph_open:
                dm = re.match(
                    r"""^ {0,3}\[([^\[\]\n]+)\]:[ \t]*(?:<([^<>\n]+)>|(\S+))(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^)\n]*\)))?[ \t]*$""",
                    line,
                )
                if dm:
                    label = " ".join(dm.group(1).strip().split()).casefold()
                    url = dm.group(2) if dm.group(2) is not None else dm.group(3)
                    if label and label not in refs:
                        refs[label] = url
                    # 定义不是可见段落；空行等效，保持前后段落边界。
                    out.append("")
                    continue
            out.append(line)
            # 以下块自身结束，或段落在下一行仍可被打断；普通段落/列表项/引用行
            # 的即时续行则保持开启，防止段中的定义样式文字被预处理误吞。
            leaf_block = (
                re.fullmatch(r"<newpage\s*/?>", stripped, re.IGNORECASE)
                or re.match(r"^#{1,6}(?:[ \t]+|$)", stripped)
                or self._is_hr(stripped)
                # Setext 的 "===" 只有作为已有段落的第二行时才是叶块下划线；
                # 单独一行 "===" 仍是普通段落，不能误把下一行的定义吞掉。
                or (
                    paragraph_open
                    and bool(re.fullmatch(r" {0,3}=+[ \t]*", line))
                )
            )
            paragraph_open = not leaf_block
        self._link_refs = refs
        return out

    # ---- indentation helpers ----------------------------------------------
    @staticmethod
    def _indent_of(line: str) -> int:
        return len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip(" "))

    @staticmethod
    def _strip_indent(line: str, amount: int) -> str:
        """去掉最多 amount 个前导空格（tab 按 4 空格近似展开）。"""
        expanded = line.expandtabs(4)
        i = 0
        while i < amount and i < len(expanded) and expanded[i] == " ":
            i += 1
        return expanded[i:]

    @staticmethod
    def _list_match(line: str):
        # CommonMark 有序列表标记最多 9 位数字；超长数字串是普通正文，也避免
        # Python 对超长十进制整数的 ValueError 上限。
        return re.match(r"^( *)([-+*]|\d{1,9}[.)])([ \t]+)(.*)$", line)

    @staticmethod
    def _is_hr(line: str) -> bool:
        s = line.strip()
        if len(s) < 3:
            return False
        c = s[0]
        if c not in "*-_":
            return False
        compact = s.replace(" ", "").replace("\t", "")
        return len(compact) >= 3 and all(ch == c for ch in compact)

    @staticmethod
    def _is_table_delimiter(line: str) -> bool:
        s = line.strip()
        # 与 pulldown-cmark 的 scan_table_head 一致：分隔行必须同时含 `|` 与 `-`，
        # 单独一行 `---` 属于 Setext 下划线，不能当单列表格分隔行。
        if "|" not in s or "-" not in s:
            return False
        cells = _split_table_cells(s)
        if not cells:
            return False
        for cell in cells:
            c = cell.strip()
            if not re.fullmatch(r":?-{1,}:?", c):
                return False
        return True

    def _is_table_start(self, lines: list[str], i: int) -> bool:
        """表头与分隔行都要有竖线且列数一致；列数不一致按普通段落处理。"""
        if i + 1 >= len(lines) or "|" not in lines[i]:
            return False
        if not self._is_table_delimiter(lines[i + 1]):
            return False
        header_cells = _split_table_cells(lines[i].strip())
        delim_cells = _split_table_cells(lines[i + 1].strip())
        return len(header_cells) == len(delim_cells)

    # ---- block parsing -----------------------------------------------------
    def _parse_blocks(self, lines: list[str], *, depth: int = 0) -> list[Paragraph]:
        out: list[Paragraph] = []
        i = 0
        n = len(lines)
        noindent_next = False
        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            stripped = line.lstrip(" ")
            indent = self._indent_of(line)

            # 原始 HTML 注释块（可在块首跨多行）：隐藏内容不能当 Markdown 解析。
            if indent < 4 and stripped.startswith("<!--"):
                if "-->" in stripped[4:]:
                    # 单行注释后的同行正文仍属于可见内容，交给下面的行内解析；
                    # 只有纯注释行才整行跳过。
                    if not stripped.split("-->", 1)[1].strip():
                        i += 1
                        continue
                else:
                    i += 1
                    while i < n and "-->" not in lines[i]:
                        i += 1
                    if i < n:
                        i += 1
                    continue
                # 单行注释带尾随正文：不 continue，继续按普通段落解析原行，
                # _parse_inline 会跳过注释本身并保留后面的文字。

            # 缩进代码块（4 空格）——在其它块识别之前处理。
            if indent >= 4:
                code_lines: list[str] = []
                while i < n:
                    cur = lines[i]
                    if cur.strip() and self._indent_of(cur) < 4:
                        break
                    if not cur.strip():
                        # 只有后面仍是缩进代码时才把空行纳入代码
                        j = i + 1
                        while j < n and not lines[j].strip():
                            j += 1
                        if j < n and self._indent_of(lines[j]) >= 4:
                            code_lines.append("")
                            i += 1
                            continue
                        break
                    code_lines.append(self._strip_indent(cur, 4))
                    i += 1
                content = "\n".join(code_lines).rstrip("\n")
                if content.strip():
                    out.append(self._styled_paragraph(content, "left", CODE_FONT_SCALE, force_no_math=True))
                continue

            # <newpage> 作为独立行
            if re.fullmatch(r"<newpage\s*/?>", stripped, flags=re.IGNORECASE):
                self.warn(NEWPAGE_WARNING)
                i += 1
                continue

            # ATX 标题（闭合 # 只在空白分隔时剥离，`# C#` 保留末尾 #）
            m = re.match(r"^(#{1,6})(?:[ \t]+(.*?))?[ \t]*$", stripped)
            if m:
                level = len(m.group(1))
                raw_after = stripped[len(m.group(1)) :].strip()
                raw_heading = re.sub(r"[ \t]+#+[ \t]*$", "", raw_after).strip()
                if re.fullmatch(r"#+", raw_heading):
                    raw_heading = ""
                size = _font_size_scaled(self.font_size, heading_scale(level))
                ps, noindent_next = self._inline_paragraphs(
                    raw_heading,
                    default_indent=0.0,
                    run_font_size=size,
                    noindent_next=False,
                )
                out.extend(ps)
                i += 1
                continue

            # 围栏代码块
            fence_match = re.match(r"^(`{3,}|~{3,})(.*)$", stripped)
            if fence_match:
                fence = fence_match.group(1)
                fch = fence[0]
                flen = len(fence)
                strip_n = min(indent, 3)
                code_lines = []
                i += 1
                while i < n:
                    cur = lines[i]
                    mclose = re.match(rf"^ {{0,3}}{re.escape(fch)}{{{flen},}}[ \t]*$", cur)
                    if mclose:
                        i += 1
                        break
                    code_lines.append(self._strip_indent(cur, strip_n) if strip_n else cur)
                    i += 1
                content = "\n".join(code_lines).rstrip("\n")
                if content.strip():
                    out.append(self._styled_paragraph(content, "left", CODE_FONT_SCALE, force_no_math=True))
                noindent_next = False
                continue

            # 引用
            if stripped.startswith(">"):
                quote_lines: list[str] = []
                while i < n:
                    s = lines[i].lstrip(" ")
                    if s.startswith(">"):
                        rest = s[1:]
                        if rest.startswith(" "):
                            rest = rest[1:]
                        quote_lines.append(rest)
                        i += 1
                    elif (
                        lines[i].strip()
                        and quote_lines
                        and quote_lines[-1].strip()
                        and not self._is_block_start(lines, i)
                    ):
                        # CommonMark lazy continuation：引用段落下一行省略 >
                        # 且不是新块/空行时仍归属该引用段落。
                        quote_lines.append(lines[i].lstrip(" \t"))
                        i += 1
                    else:
                        break
                inner = self._parse_blocks(quote_lines, depth=depth)
                for p in inner:
                    self._apply_prefix(p, "＞ ", "＞ ", prefer_cont=False)
                out.extend(inner)
                continue

            # 分隔线（必须在列表之前判断 ---）
            if self._is_hr(stripped):
                if stripped.startswith(">"):
                    pass
                p = Paragraph(text="────────", align="center", first_line_indent=0.0, runs=None)
                out.append(p)
                i += 1
                noindent_next = False
                continue

            # 列表
            if self._list_match(line):
                parsed, i = self._parse_list(lines, i, depth=depth)
                out.extend(parsed)
                continue

            # 块级公式（以 $$ 开头，可能跨行）
            if stripped.startswith("$$"):
                parsed_display = self._parse_display_math_block(lines, i)
                if parsed_display is not None:
                    blocks, new_i = parsed_display
                    out.extend(blocks)
                    i = new_i
                    continue

            # 表格：表头 + 分隔行
            if self._is_table_start(lines, i):
                parsed, i = self._parse_table(lines, i)
                out.extend(parsed)
                continue

            # Setext 标题（下一行 === / ---）
            setext = self._detect_setext(lines, i)
            if setext is not None:
                raw_heading, underline, next_i = setext
                level = 1 if underline.startswith("=") else 2
                size = _font_size_scaled(self.font_size, heading_scale(level))
                ps, noindent_next = self._inline_paragraphs(
                    raw_heading,
                    default_indent=0.0,
                    run_font_size=size,
                    noindent_next=False,
                )
                out.extend(ps)
                i = next_i
                continue

            # 普通段落：直到空行或另一个块开始
            para_lines: list[str] = [lines[i]]
            i += 1
            while i < n and lines[i].strip():
                # 缩进 4 空格的行不能中断段落（只有从块首开始才算缩进代码）。
                if self._indent_of(lines[i]) < 4 and self._is_block_start(lines, i):
                    break
                # 续行行首缩进是块级 Markdown 缩进，不是可见空格；去掉它，
                # 由软换行按中西文规则决定是否补一个连接空格。
                para_lines.append(lines[i].lstrip(" \t"))
                i += 1
            raw = "\n".join(para_lines).strip()
            if not raw:
                continue

            # 行内 $$…$$：CommonMark math 视作独立块级公式（前后文字拆段）。
            pieces = self._split_inline_display_math(raw)
            if len(pieces) == 1:
                ps, noindent_next = self._inline_paragraphs(
                    raw,
                    default_indent=self.font_size * BODY_INDENT_EM,
                    noindent_next=noindent_next,
                )
                out.extend(ps)
            else:
                for kind, content in pieces:
                    if kind == "display":
                        # 公式源码保持原样：Markdown 的反斜杠转义规则不能应用到
                        # LaTeX 命令（\, \{ \! 百分号/下划线转义等）上。
                        src = _single_line_math(content)
                        if not src:
                            continue
                        self.warn_math(src)
                        out.append(Paragraph(text=f"\\[{src}\\]", align="center", first_line_indent=0.0, runs=None))
                        noindent_next = False
                    else:
                        content = content.strip()
                        if not content:
                            continue
                        ps, noindent_next = self._inline_paragraphs(
                            content,
                            default_indent=self.font_size * BODY_INDENT_EM,
                            noindent_next=noindent_next,
                        )
                        out.extend(ps)
        return out

    def _detect_setext(self, lines: list[str], i: int) -> tuple[str, str, int] | None:
        """从 i 起识别「段落实行 + ===/--- 下划线」的 Setext 标题。"""
        j = i
        n = len(lines)
        para_lines: list[str] = []
        while j < n and lines[j].strip():
            if j > i and re.fullmatch(r" {0,3}(=+|-+)[ \t]*", lines[j]):
                raw = "\n".join(para_lines).strip()
                if raw:
                    return raw, lines[j].strip(), j + 1
                return None
            if j > i and self._indent_of(lines[j]) < 4 and self._is_block_start(lines, j):
                return None
            para_lines.append(lines[j])
            j += 1
        return None

    def _inline_paragraphs(
        self,
        raw: str,
        *,
        default_indent: float,
        run_font_size: float | None = None,
        noindent_next: bool = False,
    ) -> tuple[list[Paragraph], bool]:
        """行内解析并按 HTML ``<p>`` / ``<newpage>`` 拆成多个段落。"""
        result: list[Paragraph] = []
        for segment in self._split_inline_html_blocks(raw):
            segment = segment.strip()
            if not segment:
                continue
            spans, flags = self._parse_inline(segment)
            if not any(text for text, _ in spans):
                if flags.noindent or flags.noindent_after_body:
                    noindent_next = True
                continue
            if run_font_size is not None:
                indent = 0.0
            else:
                indent = 0.0 if (noindent_next or flags.noindent) else default_indent
            result.append(
                self._paragraph_from_spans(
                    spans, "left", indent, run_font_size=run_font_size
                )
            )
            noindent_next = bool(flags.noindent_after_body)
        return result, noindent_next

    def _split_inline_html_blocks(self, raw: str) -> list[str]:
        """在代码 span 之外按 ``<p>`` / ``</p>`` / ``<newpage>`` 切段。"""
        segments: list[str] = []
        last = 0
        i = 0
        n = len(raw)
        paren_ends = _matching_paren_ends(raw) if "](" in raw else {}
        while i < n:
            ch = raw[i]
            if ch == "\\":
                if i + 1 < n and raw[i + 1] in "([":
                    close = "\\)" if raw[i + 1] == "(" else "\\]"
                    end_math = raw.find(close, i + 2)
                    i = (end_math + 2) if end_math != -1 else (i + 2)
                    continue
                i += 2
                continue
            if ch == "$":
                if i + 1 < n and raw[i + 1] == "$":
                    end_display = raw.find("$$", i + 2)
                    i = (end_display + 2) if end_display != -1 else (i + 2)
                    continue
                j = i + 1
                while j < n:
                    if raw[j] == "\\":
                        j += 2
                        continue
                    if raw[j] == "$":
                        break
                    j += 1
                if j < n and raw[j] == "$":
                    i = j + 1
                    continue
                i += 1
                continue
            if ch == "]" and i + 1 < n and raw[i + 1] == "(":
                target_end = paren_ends.get(i + 1)
                if target_end is not None:
                    i = target_end + 1
                    continue
            if ch == "`":
                run = 1
                while i + run < n and raw[i + run] == "`":
                    run += 1
                end = self._find_backtick_close(raw, i + run, run)
                i = (end + run) if end is not None else (i + run)
                continue
            if ch == "<":
                if raw.startswith("<!--", i):
                    end_comment = raw.find("-->", i + 4)
                    i = (end_comment + 3) if end_comment != -1 else (i + 4)
                    continue
                end = _find_tag_end(raw, i + 1)
                if end is not None and _looks_like_angle_markup(raw, i, end):
                    inner = raw[i + 1 : end].strip()
                    closing = inner.startswith("/")
                    core = inner.lstrip("/").strip().rstrip("/").strip()
                    name = re.split(r"[\s/>]", core, maxsplit=1)[0].lower() if core else ""
                    if name == "p" or (name == "newpage" and not closing):
                        if i > last:
                            segments.append(raw[last:i])
                        if name == "newpage":
                            self.warn(NEWPAGE_WARNING)
                        i = end + 1
                        last = i
                        continue
                    i = end + 1
                    continue
            i += 1
        if last < n:
            segments.append(raw[last:])
        elif not segments and last == 0:
            segments.append(raw)
        return segments

    def _is_block_start(self, lines: list[str], i: int) -> bool:
        line = lines[i]
        if not line.strip():
            return True
        stripped = line.lstrip(" ")
        if self._indent_of(line) >= 4:
            return True
        if re.fullmatch(r"<newpage\s*/?>", stripped, re.IGNORECASE):
            return True
        if re.match(r"^#{1,6}(?:[ \t]+|$)", stripped):
            return True
        if stripped.startswith("<!--"):
            return True
        if re.match(r"^(`{3,}|~{3,})", stripped):
            return True
        if stripped.startswith(">"):
            return True
        if self._is_hr(stripped):
            return True
        if self._list_match(line):
            return True
        if stripped.startswith("$$"):
            return True
        if self._is_table_start(lines, i):
            return True
        return False

    # ---- display math ------------------------------------------------------
    def _emit_display_math(self, content: str) -> Paragraph | None:
        src = _single_line_math(content)
        if not src:
            return None
        self.warn_math(src)
        return Paragraph(text=f"\\[{src}\\]", align="center", first_line_indent=0.0, runs=None)

    def _parse_display_math_block(self, lines: list[str], i: int) -> tuple[list[Paragraph], int] | None:
        out: list[Paragraph] = []
        # 计算开头 $$ 后剩余内容（保留空格）
        after_open = lines[i].lstrip(" ")[2:]
        # 单行闭合：$$...$$
        if "$$" in after_open:
            content, remainder = after_open.split("$$", 1)
            p = self._emit_display_math(content)
            if p is not None:
                out.append(p)
            i += 1
            if remainder.strip():
                ps, _ = self._inline_paragraphs(
                    remainder,
                    default_indent=self.font_size * BODY_INDENT_EM,
                )
                out.extend(ps)
            return out, i
        content_lines = [after_open]
        i += 1
        n = len(lines)
        remainder = ""
        closed = False
        while i < n:
            cur = lines[i]
            if "$$" in cur:
                before, remainder = cur.split("$$", 1)
                if before:
                    content_lines.append(before)
                i += 1
                closed = True
                break
            content_lines.append(cur)
            i += 1
        if not closed:
            # 未闭合的 `$$` 只是普通文本，不能吞掉其后的标题/正文。
            return None
        p = self._emit_display_math("\n".join(content_lines))
        if p is not None:
            out.append(p)
        if remainder.strip():
            ps, _ = self._inline_paragraphs(
                remainder,
                default_indent=self.font_size * BODY_INDENT_EM,
            )
            out.extend(ps)
        return out, i

    def _split_inline_display_math(self, raw: str) -> list[tuple[str, str]]:
        """查找不在代码/转义里的行内 ``$$…$$``，拆成 文本/公式 块。"""
        hits: list[tuple[int, int, str]] = []
        i = 0
        n = len(raw)
        paren_ends = _matching_paren_ends(raw) if "](" in raw else {}
        while i < n:
            ch = raw[i]
            if ch == "`":
                run = 1
                while i + run < n and raw[i + run] == "`":
                    run += 1
                end = self._find_backtick_close(raw, i + run, run)
                if end is not None:
                    i = end + run
                    continue
                i += run
                continue
            if raw.startswith("<!--", i):
                end_comment = raw.find("-->", i + 4)
                if end_comment != -1:
                    i = end_comment + 3
                    continue
            if ch == "<":
                tag_end = _find_tag_end(raw, i + 1)
                if tag_end is not None and _looks_like_angle_markup(raw, i, tag_end):
                    # HTML 标签/属性里的 $$ 不是公式（如 <img alt="$$x$$">）。
                    i = tag_end + 1
                    continue
            if ch == "]" and i + 1 < n and raw[i + 1] == "(":
                # 链接目的地里的 $$ 同样按 URL 字面量跳过。
                target_end = paren_ends.get(i + 1)
                if target_end is not None:
                    i = target_end + 1
                    continue
            if ch == "\\":
                if i + 1 < n and raw[i + 1] in "([":
                    close = "\\)" if raw[i + 1] == "(" else "\\]"
                    end_math = raw.find(close, i + 2)
                    i = (end_math + 2) if end_math != -1 else (i + 2)
                    continue
                i += 2
                continue
            if ch == "$" and not raw.startswith("$$", i):
                j = i + 1
                while j < n:
                    if raw[j] == "\\":
                        j += 2
                        continue
                    if raw[j] == "$":
                        break
                    j += 1
                if j < n and raw[j] == "$":
                    inner = raw[i + 1 : j]
                    if inner and not inner[0].isspace() and not inner[-1].isspace():
                        i = j + 1
                        continue
                i += 1
                continue
            if raw.startswith("$$", i):
                j = raw.find("$$", i + 2)
                if j != -1:
                    hits.append((i, j + 2, raw[i + 2 : j]))
                    i = j + 2
                    continue
            i += 1
        if not hits:
            return [("text", raw)]
        pieces: list[tuple[str, str]] = []
        last = 0
        for start, end, src in hits:
            if start > last:
                pieces.append(("text", raw[last:start]))
            pieces.append(("display", src))
            last = end
        if last < len(raw):
            pieces.append(("text", raw[last:]))
        return pieces

    @staticmethod
    def _find_backtick_close(text: str, start: int, run: int) -> int | None:
        i = start
        n = len(text)
        while i < n:
            if text[i] == "`":
                j = i
                while j < n and text[j] == "`":
                    j += 1
                if j - i == run:
                    return i
                i = j
            else:
                i += 1
        return None

    # ---- lists -------------------------------------------------------------
    def _parse_list(self, lines: list[str], i: int, *, depth: int) -> tuple[list[Paragraph], int]:
        first_m = self._list_match(lines[i])
        assert first_m is not None
        base_indent = len(first_m.group(1))
        marker0 = first_m.group(2)
        content_indent = max(
            base_indent + 1, base_indent + len(marker0) + len(first_m.group(3))
        )
        ordered = marker0[0].isdigit()
        current = int(re.match(r"\d+", marker0).group(0)) if ordered else 1
        out: list[Paragraph] = []
        n = len(lines)
        list_depth = depth + 1
        cont_prefix = "　" * list_depth

        while i < n:
            # 跳过列表项之间的空行
            while i < n and not lines[i].strip():
                i += 1
            if i >= n:
                break
            m = self._list_match(lines[i])
            if m is None:
                break
            # 紧随当前项的 1–3 空格标记若未达到当前项的内容列，就是同级新项，
            # 不是嵌套。每处理一项都更新边界，ragged sibling 的缩进基准随之变化。
            marker_indent = len(m.group(1))
            if marker_indent < base_indent or marker_indent > 3 or marker_indent >= content_indent:
                break
            mk = m.group(2)
            if mk[0].isdigit() != ordered:
                break
            base_indent = marker_indent
            prefix_len = marker_indent + len(mk) + len(m.group(3))
            content_indent = max(base_indent + 1, prefix_len)
            first_rest = m.group(4)
            item_lines: list[str] = []
            # 任务列表标记：- [ ] / - [x]（有序项保留序号）
            task: bool | None = None
            tm = re.match(r"^\[([ xX])\](?:\s+|$)(.*)$", first_rest)
            if tm:
                task = tm.group(1).lower() == "x"
                first_rest = tm.group(2)
            item_lines.append(first_rest)
            i += 1
            while i < n:
                cur = lines[i]
                if not cur.strip():
                    # 空行后若是缩进续行（非同级 marker），属于当前项；否则本项结束。
                    j = i + 1
                    while j < n and not lines[j].strip():
                        j += 1
                    if j >= n:
                        i = j
                        break
                    nxt = lines[j]
                    if self._indent_of(nxt) >= content_indent:
                        # 嵌套/续行：保留一个空行供递归解析生成段落分隔
                        item_lines.append("")
                        i += 1
                        continue
                    i = j
                    break
                nm_sibling = self._list_match(cur)
                ind = self._indent_of(cur)
                if nm_sibling is not None and ind < content_indent:
                    if ind < base_indent or ind <= 3:
                        break
                    # 4 空格以上不能开启顶层同级项，但缩进又没达到当前项的内容列：
                    # 这是当前项的 lazy continuation（如阶梯缩进的 "- e"），不是新项目。
                    # 转义标记首字符/分隔符，交给行内解析还原为可见文字，避免递归时
                    # 被误认成新的列表项。
                    mk_lazy = nm_sibling.group(2)
                    if mk_lazy[0].isdigit():
                        lazy_line = (
                            mk_lazy[:-1] + "\\" + mk_lazy[-1]
                            + nm_sibling.group(3) + nm_sibling.group(4)
                        )
                    else:
                        lazy_line = "\\" + mk_lazy + nm_sibling.group(3) + nm_sibling.group(4)
                    item_lines.append(lazy_line)
                    i += 1
                    continue
                if ind < base_indent:
                    break
                if ind == base_indent:
                    # 列表项内懒续行（例如 1. $$ 后未缩进的公式行）：不是同级新项、
                    # 也不是明显的外层新块时，继续属于当前项。
                    if self._is_lazy_list_break(cur):
                        break
                    item_lines.append(cur)
                    i += 1
                    continue
                dedented = self._strip_indent(cur, content_indent)
                item_lines.append(dedented)
                i += 1

            inner = self._parse_blocks(item_lines, depth=list_depth)

            if ordered:
                marker = f"{current}. "
                if task is not None:
                    marker = f"{current}. [x] " if task else f"{current}. [ ] "
                current += 1
            else:
                if task is not None:
                    marker = "[x] " if task else "[ ] "
                else:
                    marker = "· "

            for idx, p in enumerate(inner):
                if idx == 0:
                    self._apply_prefix(p, marker, cont_prefix, prefer_cont=False)
                elif not getattr(p, "_md_list_cont", False):
                    self._apply_prefix(p, cont_prefix, cont_prefix, prefer_cont=True)
                    try:
                        setattr(p, "_md_list_cont", True)
                    except Exception:
                        pass
            out.extend(inner)
        return out, i

    # ---- tables ------------------------------------------------------------
    def _is_lazy_list_break(self, line: str) -> bool:
        """列表项内未缩进行是否明显开启了一个外层新块（``$$`` 与普通续行不算）。"""
        stripped = line.lstrip(" ")
        if not stripped.strip():
            return True
        if re.match(r"^#{1,6}(?:[ \t]+|$)", stripped):
            return True
        if re.match(r"^(`{3,}|~{3,})", stripped):
            return True
        if stripped.startswith(">"):
            return True
        if self._is_hr(stripped):
            return True
        if re.fullmatch(r"<newpage\s*/?>", stripped, re.IGNORECASE):
            return True
        if self._indent_of(line) >= 4:
            return True
        return False

    def _parse_table(self, lines: list[str], i: int) -> tuple[list[Paragraph], int]:
        header_cells = [c.strip() for c in _split_table_cells(lines[i].strip())]
        delim_cells = [c.strip() for c in _split_table_cells(lines[i + 1].strip())]
        n = len(lines)
        i += 2
        body_rows: list[list[str]] = []
        while i < n and lines[i].strip() and "|" in lines[i]:
            if self._is_block_start(lines, i) and not lines[i].lstrip().startswith("|"):
                # 允许无前导 | 的表格行；仅明显的其他块才中断
                break
            body_rows.append([c.strip() for c in _split_table_cells(lines[i].strip())])
            i += 1
        # GFM：列数由表头（与分隔行）决定；数据行少则补空单元格，多出的单元格忽略。
        ncols = len(header_cells)
        if ncols == 0:
            return [], i
        aligns: list[str] = []
        for cidx in range(ncols):
            spec = delim_cells[cidx] if cidx < len(delim_cells) else "---"
            if spec.startswith(":") and spec.endswith(":"):
                aligns.append("center")
            elif spec.endswith(":"):
                aligns.append("right")
            else:
                aligns.append("left")
        rows = [header_cells] + body_rows
        # 先解析每个单元格的 inline spans，再按显示宽度补齐
        parsed_rows: list[list[list[tuple[str, bool]]]] = []
        cell_widths = [1] * ncols
        for row in rows:
            parsed_cells: list[list[tuple[str, bool]]] = []
            for cidx in range(ncols):
                raw_cell = row[cidx] if cidx < len(row) else ""
                spans, _flags = self._parse_inline(raw_cell.strip())
                plain = "".join(s for s, _ in spans)
                cell_widths[cidx] = max(cell_widths[cidx], display_width(plain))
                parsed_cells.append(spans)
            parsed_rows.append(parsed_cells)

        table_size = _font_size_scaled(self.font_size, TABLE_FONT_SCALE)
        out: list[Paragraph] = []

        def make_row(row_spans: list[list[tuple[str, bool]]]) -> Paragraph:
            final_spans: list[tuple[str, bool]] = []
            for cidx, spans in enumerate(row_spans):
                if cidx:
                    final_spans.append((" │ ", False))
                width = cell_widths[cidx]
                plain = "".join(s for s, _ in spans)
                pad = max(0, width - display_width(plain))
                align = aligns[cidx]
                if align == "right":
                    left, right = pad, 0
                elif align == "center":
                    left = pad // 2
                    right = pad - left
                else:
                    left, right = 0, pad
                if left:
                    final_spans.append((" " * left, False))
                final_spans.extend(spans)
                if right:
                    final_spans.append((" " * right, False))
            return self._paragraph_from_spans(
                final_spans, "left", 0.0, run_font_size=table_size
            )

        for ridx, row_spans in enumerate(parsed_rows):
            out.append(make_row(row_spans))
            if ridx == 0:
                sep = "─┼─".join("─" * max(1, (w + 1) // 2) for w in cell_widths)
                out.append(self._styled_paragraph(sep, "left", TABLE_FONT_SCALE, force_no_math=False))
        return out, i

    # ---- paragraph constructors -------------------------------------------
    def _paragraph_from_spans(
        self,
        spans: list[tuple[str, bool]],
        align: str,
        indent: float,
        *,
        run_font_size: float | None = None,
    ) -> Paragraph:
        # 合并相邻同属性 span；去掉全空首尾 span。
        merged: list[tuple[str, bool]] = []
        for text, no_math in spans:
            if not text:
                continue
            if merged and merged[-1][1] == no_math:
                merged[-1] = (merged[-1][0] + text, no_math)
            else:
                merged.append((text, no_math))
        full_text = "".join(s for s, _ in merged)
        need_runs = run_font_size is not None or any(nm for _, nm in merged)
        runs = None
        if need_runs:
            runs = [
                TextRun(
                    text=s,
                    role_id=0,
                    font_size=run_font_size if run_font_size is not None else None,
                    no_math=nm,
                )
                for s, nm in merged
                if s
            ]
        return Paragraph(text=full_text, align=align, first_line_indent=indent, runs=runs)

    def _styled_paragraph(
        self,
        raw: str,
        align: str,
        scale: float,
        *,
        force_no_math: bool,
    ) -> Paragraph:
        size = _font_size_scaled(self.font_size, scale)
        spans: list[tuple[str, bool]] = [(raw, force_no_math)]
        return self._paragraph_from_spans(spans, align, 0.0, run_font_size=size)

    # ---- prefixing ---------------------------------------------------------
    def _apply_prefix(
        self,
        p: Paragraph,
        prefix: str,
        cont_prefix: str,
        *,
        prefer_cont: bool,
    ) -> None:
        """给段落/代码/表格/公式加引用或列表前缀，并把缩进归零。"""
        if not prefix:
            p.first_line_indent = 0.0
            return
        is_code = (
            p.runs is not None
            and len(p.runs) > 0
            and all(r.no_math for r in p.runs)
            and "\n" in p.text
        )
        if is_code:
            lines = p.text.split("\n")
            if prefer_cont:
                new_lines = [prefix + ln for ln in lines]
            else:
                new_lines = [prefix + lines[0]] + [cont_prefix + ln for ln in lines[1:]]
            new_text = "\n".join(new_lines)
            p.text = new_text
            p.runs = [
                TextRun(
                    text=new_text,
                    role_id=0,
                    font_size=p.runs[0].font_size if p.runs else None,
                    no_math=True,
                )
            ]
        else:
            p.text = prefix + p.text
            if p.runs:
                first = p.runs[0]
                first.text = prefix + first.text
            # 纯文本段（runs=None）修改 text 即可；所有样式字段不变。
        p.first_line_indent = 0.0
        # 引用/列表内的居中公式与分隔线按 Rust 语义改为左对齐。
        if p.align == "center":
            p.align = "left"

    # ---- inline parsing ----------------------------------------------------
    def _parse_inline(self, raw: str) -> tuple[list[tuple[str, bool]], _InlineFlags]:
        flags = _InlineFlags()
        spans: list[list] = []  # [text, no_math]
        state = {"has_body": False}

        def add(text: str, no_math: bool = False) -> None:
            if not text:
                return
            if spans and spans[-1][1] == no_math:
                spans[-1][0] += text
            else:
                spans.append([text, no_math])
            if text.strip():
                state["has_body"] = True

        def tail_char() -> str | None:
            for text, _ in reversed(spans):
                if text:
                    return text[-1]
            return None

        def last_char() -> str | None:
            for text, _ in reversed(spans):
                if text:
                    return text[-1]
            return None

        def parse_sequence(s: str, allow_html: bool = True) -> None:
            i = 0
            n = len(s)
            last_gt = s.rfind(">")
            last_close_bracket = s.rfind("]")
            last_link_target = s.rfind("](")
            possible_closer_cache: dict[str, bool] = {}
            link_brackets = _matching_bracket_ends(s, allow_html=allow_html) if "[" in s else {}
            if "[" in s and "](" in s:
                destination_ends, destination_quoted = _matching_destination_ends(s)
            else:
                destination_ends, destination_quoted = {}, bytearray()
            # 仅在全局引号区间内需要回退逐个扫描；共享预算把该回退也限制为 O(n)。
            link_scan_budget = [max(4096, 8 * n)]

            def has_possible_closer(marker_char: str) -> bool:
                cached = possible_closer_cache.get(marker_char)
                if cached is not None:
                    return cached
                found = False
                for pos, char in enumerate(s):
                    if char != marker_char:
                        continue
                    if pos > 0 and s[pos - 1] == marker_char:
                        continue  # 只看连续标记串的首字符
                    if pos == 0 or s[pos - 1].isspace():
                        continue
                    backslashes = 0
                    k = pos - 1
                    while k >= 0 and s[k] == "\\":
                        backslashes += 1
                        k -= 1
                    if backslashes % 2 == 0:
                        found = True
                        break
                possible_closer_cache[marker_char] = found
                return found
            while i < n:
                ch = s[i]
                # ---- 反斜杠：公式定界符 / 转义 / 硬换行 ----
                if ch == "\\":
                    if i + 1 < n and s[i + 1] in "([":
                        close = ")" if s[i + 1] == "(" else "]"
                        j = s.find("\\" + close, i + 2)
                        if j != -1:
                            inner = s[i + 2 : j].replace("\r", " ").replace("\n", " ")
                            if inner.strip():
                                out = "\\(" + inner + "\\)" if close == ")" else "\\[" + inner + "\\]"
                                add(out)
                                self.warn_math(_single_line_math(inner))
                                i = j + 2
                                continue
                    if i + 1 < n and s[i + 1] == "\n":
                        if state["has_body"]:
                            add("\n")
                        i += 2
                        continue
                    if i + 1 < n and s[i + 1] in r"!\"#$%&'()*+,-./:;<=>?@[\]^_`{|}~\\":
                        # 转义的字面量 $ 同样包进 no_math（避免未来公式扫描误配）。
                        add(s[i + 1], s[i + 1] == "$")
                        i += 2
                        continue
                    add("\\")
                    i += 1
                    continue

                # ---- 行内代码 ----
                if ch == "`":
                    run = 1
                    while i + run < n and s[i + run] == "`":
                        run += 1
                    end = self._find_backtick_close(s, i + run, run)
                    if end is not None:
                        code = s[i + run : end].replace("\n", " ")
                        if len(code) >= 2 and code.startswith(" ") and code.endswith(" ") and code.strip(" "):
                            code = code[1:-1]
                        if code:
                            add(code, True)
                        i = end + run
                        continue
                    add("`" * run)
                    i += run
                    continue

                # ---- 图片 / 链接 ----
                if ch == "!" and i + 1 < n and s[i + 1] == "[":
                    parsed = (
                        self._parse_bracket_target(
                            s, i + 2, bracket_matches=link_brackets,
                            destination_ends=destination_ends,
                            destination_quoted=destination_quoted,
                            budget=link_scan_budget,
                        )
                        if i + 1 < last_close_bracket and i < last_link_target
                        else None
                    )
                    if parsed is not None:
                        alt_raw, after = parsed
                        alt_spans, _ = self._parse_inline(alt_raw)
                        alt_text = "".join(t for t, _ in alt_spans)
                        add(_image_placeholder(alt_text))
                        i = after
                        continue
                    ref_parsed = self._parse_reference_link(
                        s, i + 2, bracket_matches=link_brackets, budget=link_scan_budget
                    )
                    if ref_parsed is not None:
                        alt_raw, _url, after = ref_parsed
                        alt_spans, _ = self._parse_inline(alt_raw)
                        alt_text = "".join(t for t, _ in alt_spans)
                        add(_image_placeholder(alt_text))
                        i = after
                        continue
                if ch == "[":
                    # 脚注引用保留字面量
                    if i + 1 < n and s[i + 1] == "^":
                        fm = re.match(r"\[\^([^\]]+)\]", s[i:])
                        if fm:
                            add(fm.group(0))
                            i += fm.end()
                            continue
                    parsed = (
                        self._parse_bracket_target(
                            s, i + 1, bracket_matches=link_brackets,
                            destination_ends=destination_ends,
                            destination_quoted=destination_quoted,
                            budget=link_scan_budget,
                        )
                        if i < last_close_bracket and i < last_link_target
                        else None
                    )
                    if parsed is not None:
                        label_raw, after = parsed
                        parse_sequence(label_raw, allow_html=False)
                        i = after
                        continue
                    ref_parsed = self._parse_reference_link(
                        s, i + 1, bracket_matches=link_brackets, budget=link_scan_budget
                    )
                    if ref_parsed is not None:
                        label_raw, _url, after = ref_parsed
                        parse_sequence(label_raw, allow_html=False)
                        i = after
                        continue

                # ---- 行内公式 ----
                if ch == "$":
                    if i + 1 < n and s[i + 1] == "$":
                        # 独立块之外仍见到 $$（典型是表格单元格/标题/链接文字）：
                        # 成对时按显示公式源码保留并 warning（Rust 表格单元格行为）。
                        end_display = s.find("$$", i + 2)
                        if end_display != -1:
                            src = _single_line_math(s[i + 2 : end_display])
                            if src:
                                self.warn_math(src)
                                add(f"\\[{src}\\]")
                                i = end_display + 2
                                continue
                        # 找不到闭合或内容为空：按字面保护，留给后续公式扫描。
                        add("$$", True)
                        i += 2
                        continue
                    # 找下一个未转义 $
                    j = i + 1
                    found = -1
                    while j < n:
                        if s[j] == "\\":
                            j += 2
                            continue
                        if s[j] == "$":
                            found = j
                            break
                        j += 1
                    if found != -1:
                        inner = s[i + 1 : found]
                        if inner and not inner[0].isspace() and not inner[-1].isspace():
                            src = _single_line_math(inner)
                            add("\\(" + src + "\\)")
                            self.warn_math(src)
                            i = found + 1
                            continue
                    # 字面量 $：包入 no_math，避免未来公式扫描误配
                    add("$", True)
                    i += 1
                    continue

                # ---- HTML ----
                if ch == "<" and allow_html:
                    if s.startswith("<!--", i):
                        end = s.find("-->", i + 4)
                        if end != -1:
                            i = end + 3
                            continue
                    end = _find_tag_end(s, i + 1) if i < last_gt else None
                    if end is not None and not _looks_like_angle_markup(s, i, end):
                        end = None
                    if end is not None:
                        tag = s[i + 1 : end].strip()
                        # CommonMark 自动链接：<https://…> / <mailto:…> / <user@example.com>
                        if not tag.startswith("/") and (
                            _URI_AUTOLINK_RE.fullmatch(tag)
                            or _EMAIL_AUTOLINK_RE.fullmatch(tag)
                        ):
                            add(tag)
                            i = end + 1
                            continue
                        low = tag.lower()
                        closing = low.startswith("/")
                        name = low.lstrip("/").strip()
                        name = re.split(r"[\s/>]", name, maxsplit=1)[0] if name else ""
                        if name == "br" and not closing:
                            if state["has_body"]:
                                add("\n")
                        elif name == "img" and not closing:
                            alt = _extract_attr(tag, "alt") or ""
                            add(_image_placeholder(_html.unescape(alt)))
                        elif name == "noindent" and not closing:
                            flags.used_html = True
                            if state["has_body"]:
                                flags.noindent_after_body = True
                            else:
                                flags.noindent = True
                        elif name == "newpage" and not closing:
                            self.warn(NEWPAGE_WARNING)
                        elif name == "p":
                            flags.used_html = True
                        # 其它 HTML 标签：剥离标签本身，保留标签内文本。
                        i = end + 1
                        continue

                # ---- 强调 / 删除线：去掉标记保留文字 ----
                if ch in "*_~":
                    run_end = i
                    while run_end < n and s[run_end] == ch:
                        run_end += 1
                    run = run_end - i
                    # 只支持 1..3 个 `*`/`_` 与恰好 2 个 `~`；其余整段保留字面量。
                    if run > 3 or (ch == "~" and run != 2):
                        add(s[i:run_end])
                        i = run_end
                        continue
                    marker = ch * run
                    before_open = s[i - 1] if i > 0 else ""
                    after_open = s[run_end] if run_end < n else ""
                    opener = bool(after_open) and not after_open.isspace()
                    if opener and ch == "_" and before_open.isalnum() and after_open.isalnum():
                        opener = False
                    if opener and not has_possible_closer(ch):
                        opener = False
                    # 找到未被转义、且满足 right-flanking 的闭合标记；跳过代码 span。
                    close = -1
                    k = run_end
                    while opener and k < n:
                        if s[k] == "\\":
                            k += 2
                            continue
                        if s[k] == "`":
                            kr = k
                            while kr < n and s[kr] == "`":
                                kr += 1
                            c = self._find_backtick_close(s, kr, kr - k)
                            k = (c + (kr - k)) if c is not None else kr
                            continue
                        if s.startswith(marker, k):
                            before_close = s[k - 1] if k > 0 else ""
                            close_run_end = k + run
                            while close_run_end < n and s[close_run_end] == ch:
                                close_run_end += 1
                            after_close = s[close_run_end] if close_run_end < n else ""
                            valid_close = bool(before_close) and not before_close.isspace()
                            if valid_close and ch == "_" and before_close.isalnum() and after_close.isalnum():
                                valid_close = False
                            if valid_close:
                                # 嵌套闭合：外层 run=2 遇 *** 时用最后两个标记闭合，
                                # 前面多出的 * 留给内层强调配对（**a *b*** -> a b）。
                                close = k + (close_run_end - k - run)
                                break
                            k = close_run_end
                            continue
                        k += 1
                    if close != -1:
                        inner = s[run_end:close]
                        parse_sequence(inner, allow_html=allow_html)
                        i = close + run
                        continue
                    add(s[i:run_end])
                    i = run_end
                    continue

                # ---- 软换行 / 硬换行 ----
                if ch == "\n":
                    prev = last_char()
                    nxt = s[i + 1] if i + 1 < n else None
                    # CommonMark 行尾两个以上空格 = 硬换行；但代码 span 内的空格/
                    # 反斜杠是代码内容，不能从代码 span 上裁掉。反斜杠硬换行由
                    # 上面的 `\\\n` 分支直接处理；此处的 `prev == "\\"` 只可能是
                    # 转义出的字面反斜杠（例如源码 `a\\\\` 行尾），应保留并软换行。
                    trailing_spaces = 0
                    if spans and not spans[-1][1]:
                        txt = spans[-1][0]
                        trailing_spaces = len(txt) - len(txt.rstrip(" "))
                    if trailing_spaces >= 2:
                        spans[-1][0] = spans[-1][0].rstrip(" ")
                        if not spans[-1][0]:
                            spans.pop()
                        if state["has_body"]:
                            add("\n")
                    else:
                        prev = last_char()
                        if (
                            prev is not None
                            and nxt is not None
                            and not prev.isspace()
                            and not nxt.isspace()
                            and char_display_width(prev) < 2
                            and char_display_width(nxt) < 2
                        ):
                            add(" ")
                    i += 1
                    continue

                # ---- 普通文字（合并到下一个特殊字符前）----
                specials = "\\`$<!*_~\n[]"
                if "!" not in specials:
                    specials += "!"
                j = i + 1
                while j < n and s[j] not in specials:
                    j += 1
                chunk = s[i:j]
                # 解码 HTML 实体（不会回扫成新 Markdown，避免把 &lt; 变成标签）
                if "&" in chunk:
                    chunk = _html.unescape(chunk)
                add(chunk)
                i = j

        parse_sequence(raw)
        # 去掉首尾普通文本 span 两端的排版空白；不裁代码/字面量 span，也不
        # 吞掉 NBSP 等 Unicode 空白的原意（Markdown 外沿裁剪只针对 ASCII 空白）。
        trim_chars = " \t\r\n"
        while spans and not spans[0][1] and not spans[0][0].strip(trim_chars):
            spans.pop(0)
        if spans:
            if not spans[0][1]:
                spans[0][0] = spans[0][0].lstrip(trim_chars)
            if not spans[-1][1]:
                spans[-1][0] = spans[-1][0].rstrip(trim_chars)
        out = [(t, nm) for t, nm in spans if t]
        return out, flags

    def _parse_reference_link(
        self,
        s: str,
        start: int,
        *,
        bracket_matches: dict[int, int] | None = None,
        budget: list[int] | None = None,
    ) -> tuple[str, str, int] | None:
        """解析 ``[text][ref]`` / ``[text][]`` / 快捷 ``[ref]``（仅当定义存在）。"""
        if not self._link_refs:
            return None
        if bracket_matches is not None:
            close = bracket_matches.get(start - 1)
            if close is None:
                return None
            i = close
        else:
            depth = 1
            i = start
            while i < len(s):
                if s[i] == "\\":
                    i += 2
                    continue
                if s[i] == "`":
                    run_end = i
                    while run_end < len(s) and s[run_end] == "`":
                        run_end += 1
                    close = self._find_backtick_close(s, run_end, run_end - i)
                    i = (close + (run_end - i)) if close is not None else run_end
                    continue
                if s[i] == "[":
                    depth += 1
                elif s[i] == "]":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            if depth != 0:
                return None
        label_raw = s[start:i]
        if budget is not None:
            cost = len(label_raw) + 1
            if budget[0] < cost:
                return None
            budget[0] -= cost
        pos = i + 1
        if pos < len(s) and s[pos] == "[":
            close_ref = s.find("]", pos + 1)
            if close_ref != -1:
                ref_raw = s[pos + 1 : close_ref]
                key = ref_raw if ref_raw.strip() else label_raw
                if budget is not None and key is not label_raw:
                    cost = len(key) + 1
                    if budget[0] < cost:
                        return None
                    budget[0] -= cost
                norm = " ".join(key.strip().split()).casefold()
                url = self._link_refs.get(norm)
                if url is not None:
                    return label_raw, url, close_ref + 1
        norm = " ".join(label_raw.strip().split()).casefold()
        url = self._link_refs.get(norm)
        if url is not None:
            return label_raw, url, i + 1
        return None

    def _parse_bracket_target(
        self,
        s: str,
        start: int,
        *,
        bracket_matches: dict[int, int] | None = None,
        destination_ends: dict[int, int] | None = None,
        destination_quoted: bytearray | None = None,
        budget: list[int] | None = None,
    ) -> tuple[str, int] | None:
        """从 ``[`` 后（start）解析 label 与后续 ``(url)``；返回 (label, 结束后下标)。"""
        if bracket_matches is not None:
            close = bracket_matches.get(start - 1)
            if close is None:
                return None
            i = close
        else:
            depth = 1
            i = start
            while i < len(s):
                if s[i] == "\\":
                    i += 2
                    continue
                if s[i] == "`":
                    run_end = i
                    while run_end < len(s) and s[run_end] == "`":
                        run_end += 1
                    run = run_end - i
                    close = self._find_backtick_close(s, run_end, run)
                    if close is not None:
                        i = close + run
                        continue
                    i = run_end
                    continue
                if s[i] == "[":
                    depth += 1
                elif s[i] == "]":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            if depth != 0:
                return None
        if i + 1 >= len(s) or s[i + 1] != "(":
            return None
        label = s[start:i]
        target_open = i + 1
        if (
            destination_ends is not None
            and destination_quoted is not None
            and not destination_quoted[target_open]
        ):
            target_close = destination_ends.get(target_open)
            return None if target_close is None else (label, target_close + 1)
        # 候选目的地起点若落在全局引号区间内，逐个独立扫描；共享预算耗尽后
        # 放弃余下的候选链接，避免引号内大量 [ 仍退化为二次复杂度。
        j = target_open + 1
        pdepth = 1
        quote: str | None = None
        while j < len(s):
            if budget is not None:
                if budget[0] <= 0:
                    return None
                budget[0] -= 1
            if quote is not None:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == quote:
                    quote = None
                j += 1
                continue
            if s[j] == "\\":
                j += 2
                continue
            # 合法链接 title 的引号内可含括号；只在空白后遇到的引号才作为
            # title 起始，避免把 URL 中的撇号误当引用（如 /it's）。
            if s[j] in "\"'" and j > i + 2 and s[j - 1].isspace():
                quote = s[j]
                j += 1
                continue
            if s[j] == "(":
                pdepth += 1
            elif s[j] == ")":
                pdepth -= 1
                if pdepth == 0:
                    return label, j + 1
            j += 1
        return None


def _split_table_cells(row: str) -> list[str]:
    """按未转义、且不在行内代码里的 ``|`` 拆分表格行，去掉首尾可选竖线。"""
    text = row.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(text)
    code_run = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            if code_run != 0 and text[i + 1] == "|":
                # GFM：表格单元格行内代码里的 \| 表示字面管道，反斜杠是
                # 表格转义而非代码内容，去掉它（`a\\|b` 这类双反斜杠不受影响）。
                cur.append("|")
                i += 2
                continue
            cur.append(ch)
            cur.append(text[i + 1])
            i += 2
            continue
        if ch == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            run = j - i
            if code_run == 0:
                code_run = run
            elif run == code_run:
                code_run = 0
            cur.append(text[i:j])
            i = j
            continue
        if ch == "|" and code_run == 0:
            cells.append("".join(cur))
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    cells.append("".join(cur))
    return cells


def parse_markdown(source: str, font_size: float = 36.0) -> MarkdownImport:
    """把 Markdown 文本转换为 Python 段落 IR。"""
    try:
        size = float(font_size)
    except (TypeError, ValueError):
        size = 36.0
    if not (size == size and abs(size) != float("inf")) or size <= 0:
        size = 36.0
    try:
        return _MarkdownParser(max(size, 1.0)).parse(source)
    except RecursionError as exc:
        raise ValueError("Markdown 嵌套层级过深，无法解析；请减少嵌套引用或列表层级后重试") from exc


def load_markdown(path: str | Path, font_size: float = 36.0) -> MarkdownImport:
    """读取 UTF-8（允许 BOM）Markdown 文件并转换。"""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise ValueError(f"读取 Markdown {str(p)!r} 失败：{exc}") from exc
    try:
        source = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Markdown 文件不是 UTF-8 编码：{str(p)!r}") from exc
    return parse_markdown(source, font_size)


# Rust 命名兼容别名
load_paragraphs = load_markdown
