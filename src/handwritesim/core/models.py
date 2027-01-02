"""手写参数模型。

将原 GUI 中散落的拼音缩写参数（zspjj、ztdx 等）规范化为
带类型标注、默认值与校验的 dataclass，供 GUI 与 CLI 共用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict, fields
from pathlib import Path
from typing import Any, Iterable

from .paths import resolve_sdt_pack_path


def parse_color(value: str) -> tuple[int, int, int]:
    """解析 #RRGGBB 或 RRGGBB 颜色值为 RGB 三元组，失败抛 ValueError。"""
    text = str(value).strip().lstrip("#")
    if len(text) != 6:
        raise ValueError(f"颜色值应为 #RRGGBB 格式：{value!r}")
    try:
        return tuple(int(text[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    except ValueError as exc:
        raise ValueError(f"颜色值应为 #RRGGBB 格式：{value!r}") from exc


# ---------------------------------------------------------------------------
# 多角色 / Run 片段（对齐 Rust 版 TextRun / HandwritingRole）
# ---------------------------------------------------------------------------

@dataclass
class HandwritingRole:
    """笔迹角色槽位。

    id 0 = 默认手写（跟随主字体/颜色/扰动）
    id 1 = 打印体（零扰动、规整排版）
    id >=2 = 手写角色 1..N（动态映射：文档中首次出现的背景高亮→角色2，次出现→角色3 …）
    用户不限制必须用黄/绿，任意颜色均按出现顺序分配。
    """

    id: int = 0
    name: str = ""
    highlight: str | None = None   # 绑定的高亮颜色名（如 "yellow"；文档导入时自动关联角色用）
    font_path: str = ""          # 空 = 跟随主字体
    font_size: int = 0           # 0 = 跟随主字号
    color: str | None = None     # None = 跟随主颜色；#RRGGBB
    printed: bool = False        # True = 打印体，强制零扰动、零错字
    word_spacing: int | None = None   # 字水平间距（None = 跟随全局）
    line_spacing: int | None = None   # 行间距（None = 跟随全局）
    # 可选扰动覆盖（None = 跟随全局）
    font_size_sigma: int | None = None
    word_spacing_sigma: int | None = None
    line_spacing_sigma: int | None = None
    perturb_x_sigma: int | None = None
    perturb_y_sigma: int | None = None
    perturb_theta_sigma: float | None = None


@dataclass
class TextRun:
    """段落内一串连续样式相同的文字片段。"""

    text: str = ""
    role_id: int = 0             # 指向 HandwritingParams.roles 的 id
    color: str | None = None     # 可选：直接 #RRGGBB 覆盖（来自 w:color），None=跟随角色/全局
    font_family: str | None = None  # 来自 docx w:rFonts（如 宋体/微软雅黑），打印体时有效
    font_size: float | None = None  # 字号覆盖（与全局字号同坐标系：docx 比例/打印体、Markdown 标题/代码）；None=跟随角色/全局
    font_file: str | None = None    # 若能解析到系统字体文件，存绝对路径；否则保留 family 供后续让用户自选
    bold: bool = False              # 来自 w:b / w:bCs，打印体加粗（手写体忽略）
    no_math: bool = False           # Markdown 代码块/行内代码等不参与公式扫描（后续接公式时生效）


@dataclass
class Paragraph:
    """单个段落的排版信息。支持纯文本（text）或多 Run 流式混排（runs）。"""

    text: str = ""
    align: str = "left"          # "left" | "center" | "right"
    first_line_indent: int = 0   # 首行缩进（像素）
    runs: list[TextRun] | None = None  # 非空时启用段内多 Run 混排

    def effective_runs(self) -> list[TextRun]:
        """返回可用于排版的有效 Run 列表（兼容旧 text）。"""
        if self.runs is not None:
            return self.runs
        if self.text:
            return [TextRun(text=self.text, role_id=0)]
        return []

    def is_mixed(self) -> bool:
        """是否包含多种角色的混排。"""
        if self.runs is None or len(self.runs) <= 1:
            return False
        first = self.runs[0].role_id
        return any(r.role_id != first for r in self.runs)

    def plain_text(self) -> str:
        """拼接全部 Run/文本为纯文本（用于校验/导出）。"""
        # 与引擎/格子排版一致：runs 非空且有实际文本才以 runs 为准；
        # 空列表或全空 Run 回退 Paragraph.text（GUI/旧数据可能保留 text）。
        if self.runs is not None and any(r.text for r in self.runs):
            return "".join(r.text for r in self.runs)
        return self.text


@dataclass
class TextRegion:
    """页面上一个框选文字区域（实验特性：手写/打印混排）。

    坐标为背景图原始像素坐标（与预览降采样无关，GUI 负责换算）。
    文字在矩形内自行换行，仅在指定所在页渲染，超出框选范围的内容自然截断。
    page 为区域所在页（1 基）：1 = 第一页。
    """

    x: int = 0                   # 区域左上角横坐标
    y: int = 0                   # 区域左上角纵坐标
    w: int = 0                   # 区域宽
    h: int = 0                   # 区域高
    text: str = ""               # 区域内文字
    role_id: int = 0             # 绑定的角色 ID（0 默认手写 / 1 打印体 / >=2 手写角色）
    highlight: str | None = None  # 来源高亮颜色名（PDF/DOCX 底图自动识别时记录，如 "yellow"）
    font_path: str = ""          # 区域独立字体；空 = 使用主字体
    printed: bool = False        # True = 打印体（零扰动、规整排版）
    font_size: int = 0           # 区域字号；0 = 跟随主设置
    page: int = 1                # 所在页（1 基）；1 = 第一页
    align: str = "left"          # 对齐方式："left" | "center" | "right"
    indent_em: float = 0.0       # 首行缩进（字符数 em；0 = 无）
    paragraphs: list[Paragraph] | None = None  # 区域内各段落排版信息（各段独立对齐与缩进）

    # ---- 逐区域排版/扰动覆盖项（None = 跟随主设置）----
    word_spacing: int | None = None
    line_spacing: int | None = None
    font_size_sigma: int | None = None
    word_spacing_sigma: int | None = None
    line_spacing_sigma: int | None = None
    perturb_x_sigma: int | None = None
    perturb_y_sigma: int | None = None
    perturb_theta_sigma: float | None = None
    miswrite_rate: float | None = None
    miswrite_strikeout_style: str | None = None  # "line" | "double_line" | "slash" | "cross"
    color: str | None = None                     # 文字颜色覆盖（#RRGGBB 十六进制）

    # ---- 区域内边距（像素；None 或 0 = 紧贴框边界，默认 0）----
    margin_top: int | None = None
    margin_bottom: int | None = None
    margin_left: int | None = None
    margin_right: int | None = None

    # ---- 所属表格（docx 表格识别导入用；对齐 Rust models.rs::TextRegion）----
    # 追加在字段末尾并带默认值：旧预设/旧项目 JSON 无该字段时反序列化为 None
    # （HandwritingParams.from_dict 用 TextRegion(**r_dict)，缺字段走默认值即可）
    table_index: int | None = None

    # ---- vertical alignment（手动基线框用；"top" 保持既有行为）----
    # "top" = 从框顶起笔；"bottom" = 墨迹底边贴住框底（框底即手写基线）
    valign: str = "top"

    def has_overrides(self) -> bool:
        """是否设置了任意一项逐区域覆盖（排版、扰动、错字、颜色、内边距）。"""
        return (
            self.word_spacing is not None
            or self.line_spacing is not None
            or self.font_size_sigma is not None
            or self.word_spacing_sigma is not None
            or self.line_spacing_sigma is not None
            or self.perturb_x_sigma is not None
            or self.perturb_y_sigma is not None
            or self.perturb_theta_sigma is not None
            or self.miswrite_rate is not None
            or self.miswrite_strikeout_style is not None
            or self.color is not None
            or (self.margin_top is not None and self.margin_top > 0)
            or (self.margin_bottom is not None and self.margin_bottom > 0)
            or (self.margin_left is not None and self.margin_left > 0)
            or (self.margin_right is not None and self.margin_right > 0)
        )

    def label(self, index: int) -> str:
        """区域列表里的一行摘要。

        表格单元格区域前缀 ``表N·`` 标注归属（对齐 Rust ``TextRegion::label``
        与前端 store.ts 的 regionLabel），普通区域无前缀。
        """
        style = "打印" if self.printed else "手写"
        page = f" 第{self.page}页" if self.page > 1 else ""
        table = f"表{self.table_index}·" if self.table_index is not None else ""
        return f"{table}{index}. {style}{page} {len(self.text)}字 ({self.x},{self.y} {self.w}×{self.h})"


def default_roles() -> list[HandwritingRole]:
    """返回内置默认角色（仅 默认手写 + 打印体）。

    手写角色1/2 等不再预置，按 docx 实际出现的高亮/标签动态生成，
    避免空文档也显示多余角色。
    """
    return [
        HandwritingRole(id=0, name="默认手写", printed=False, color=None),
        HandwritingRole(id=1, name="打印体", printed=True, color="#333333"),
    ]


@dataclass
class InkParams:
    """墨迹级后处理参数（实验，默认关闭；范围与默认值对齐 Rust ``InkEffects``）。

    只有 ``enabled=True`` 且至少一项效果非零时才进入 alpha 后处理路径。
    旧预设没有 ``ink`` 字段时按 ``None`` 处理，输出与旧版一致。
    """

    enabled: bool = False
    elasticity: float = 1.0
    density_jitter: float = 0.30
    dry_brush_probability: float = 0.60
    dry_brush_min_opacity: float = 0.55

    def is_active(self) -> bool:
        """是否真的会改变墨迹（关闭或全为 0/无干笔差异时走旧路径）。"""
        return bool(self.enabled) and (
            self.elasticity > 0.0
            or self.density_jitter > 0.0
            or (self.dry_brush_probability > 0.0 and self.dry_brush_min_opacity < 1.0)
        )

    def validate(self) -> None:
        """检查 0~1 范围与布尔开关；非法抛 ValueError。"""
        if not isinstance(self.enabled, bool):
            raise ValueError("ink.enabled 必须是布尔值")
        for name in (
            "elasticity",
            "density_jitter",
            "dry_brush_probability",
            "dry_brush_min_opacity",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"ink.{name} 必须是 0~1 的数值")
            value = float(value)
            if not (value == value and abs(value) != float("inf")) or not 0.0 <= value <= 1.0:
                raise ValueError(f"ink.{name} 必须在 0~1 之间：{value}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "elasticity": float(self.elasticity),
            "density_jitter": float(self.density_jitter),
            "dry_brush_probability": float(self.dry_brush_probability),
            "dry_brush_min_opacity": float(self.dry_brush_min_opacity),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "InkParams":
        if isinstance(data, cls):
            return data
        if not isinstance(data, dict):
            raise ValueError("ink 必须是对象或 null")
        allowed = set(cls.__dataclass_fields__)
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise ValueError(f"ink 包含未知字段：{', '.join(unknown)}")
        return cls(**data)


@dataclass
class HandwritingParams:
    """一次手写模拟的完整参数。"""

    # ---- 输入 ----
    font_path: str = ""
    background_path: str = ""
    # 多页文档背景（如导入的 PDF/DOCX 打印预览，每页一张）；
    # 为空时所有页使用 background_path 单张背景
    background_pages: list[str] | None = None
    background_dpi: float = 300.0  # 背景对应的 DPI；PDF 导出按此换算物理页面尺寸
    text: str = ""
    paragraphs: list[Paragraph] | None = None  # 非空时启用段落渲染
    regions: list[TextRegion] | None = None    # 非空时在框选矩形内渲染（可与主文字并存）
    roles: list[HandwritingRole] | None = None  # 多角色槽位；None=使用 default_roles()

    # ---- 字体颜色 (RGB) ----
    red: int = 0
    green: int = 0
    blue: int = 0

    # ---- 排版 ----
    font_size: int = 36          # 字体大小
    word_spacing: int = 5        # 字间距
    line_spacing: int = 48       # 行间距（不含字高）
    left_margin: int = 30
    right_margin: int = 30
    top_margin: int = 30
    bottom_margin: int = 30

    # ---- 随机扰动 ----
    word_spacing_sigma: int = 2      # 字间距随机扰动
    line_spacing_sigma: int = 2      # 行间距随机扰动
    font_size_sigma: int = 2         # 字体大小随机扰动
    perturb_x_sigma: int = 2         # 笔画横向偏移扰动
    perturb_y_sigma: int = 2         # 笔画纵向偏移扰动
    perturb_theta_sigma: float = 0.05  # 笔画旋转偏移扰动

    # ---- 排版细节 ----
    end_chars: str = "，。"
    start_chars: str = ""

    # ---- 写错字模拟 ----
    miswrite_rate: float = 0.0        # 每字符被判定为错字的概率（0~1，UI 中为 0~30%）
    miswrite_rewrite_mode: str = "above"   # "above"（右上方小字重写）| "rewrite"（后文正常位置重写）
    miswrite_strikeout_style: str = "line"  # "line" | "double_line" | "slash" | "cross"

    # ---- 格子对齐（可选；坐标单位：背景原图像素）----
    grid: GridLayout | None = None

    # ---- 逐页上边距覆盖（可选；多页模板首页带页眉时格线起点不同）----
    # 索引 = 页序号（0 基）；None / 越界时用 top_margin（格子模式用 grid.y0）。
    # 由「校准排版」按页写入；与 background_pages 一样属于模板状态，不进预设。
    page_top_margins: list[float] | None = None

    # ---- 渲染质量 ----
    # 笔画抗锯齿：字形按 8 位覆盖率栅格化并与底色 alpha 混合，放大 / 打印时
    # 边缘不再有硬阶梯；PDF 模板叠加导出据此产出半透明墨迹边缘。
    # 关闭时回到 1-bit 二值掩码（与 Rust 参考输出逐像素一致），用于像素比对。
    # 属于渲染选项而非排版参数，不进预设。
    antialias: bool = True

    # ---- SDT 轨迹渲染（实验，默认关闭）----
    sdt_enabled: bool = False
    sdt_pack_path: str = ""  # 自定义 zip/目录；空值自动使用便携包随附的 assets/sdt_trajectories.zip

    # ---- 墨迹级后处理（实验，默认关闭）----
    ink: InkParams | None = None

    # ------------------------------------------------------------------
    # 便捷属性
    # ------------------------------------------------------------------
    @property
    def fill(self) -> tuple[int, int, int]:
        """字体颜色三元组。"""
        return (self.red, self.green, self.blue)

    @property
    def color(self) -> str:
        """字体颜色十六进制表示（#RRGGBB）。"""
        return f"#{self.red:02x}{self.green:02x}{self.blue:02x}"

    @color.setter
    def color(self, value: str) -> None:
        """按 #RRGGBB 十六进制设置字体颜色。"""
        self.red, self.green, self.blue = parse_color(value)

    @property
    def total_line_spacing(self) -> int:
        """handright 的 line_spacing 需包含字高。"""
        return int(self.line_spacing) + int(self.font_size)

    def effective_roles(self) -> list[HandwritingRole]:
        """返回生效的角色列表（None 时返回默认 2 角色）。"""
        if self.roles is None:
            return default_roles()
        return self.roles

    def role_by_id(self, rid: int) -> HandwritingRole | None:
        for r in self.effective_roles():
            if r.id == rid:
                return r
        return None

    # ------------------------------------------------------------------
    # 校验
    # ------------------------------------------------------------------
    class ValidationError(ValueError):
        """参数校验失败。"""

    def validate(self, *, require_text: bool = True) -> None:
        """校验参数是否完整、合法，失败抛出 ValidationError。

        require_text=False 时允许"纯背景预览"：没有文字/区域时不要求
        字体（一个字都不画），但仍要求背景文件有效。
        """
        # 容器/元素类型先校验，避免畸形预设/调用在后续属性访问处抛裸 AttributeError。
        if self.paragraphs is not None:
            if not isinstance(self.paragraphs, list):
                raise self.ValidationError("paragraphs 必须是 Paragraph 列表或 None")
            for p in self.paragraphs:
                if not isinstance(p, Paragraph):
                    raise self.ValidationError("paragraphs 的元素必须是 Paragraph")
                if p.runs is not None:
                    if not isinstance(p.runs, list):
                        raise self.ValidationError("paragraph.runs 必须是 TextRun 列表或 None")
                    if any(not isinstance(r, TextRun) for r in p.runs):
                        raise self.ValidationError("paragraph.runs 的元素必须是 TextRun")
        if self.regions is not None:
            if not isinstance(self.regions, list):
                raise self.ValidationError("regions 必须是 TextRegion 列表或 None")
            for region in self.regions:
                if not isinstance(region, TextRegion):
                    raise self.ValidationError("regions 的元素必须是 TextRegion")
                if region.paragraphs is not None:
                    if not isinstance(region.paragraphs, list):
                        raise self.ValidationError("region.paragraphs 必须是 Paragraph 列表或 None")
                    for p in region.paragraphs:
                        if not isinstance(p, Paragraph):
                            raise self.ValidationError("region.paragraphs 的元素必须是 Paragraph")
                        if p.runs is not None:
                            if not isinstance(p.runs, list):
                                raise self.ValidationError("region paragraph.runs 必须是 TextRun 列表或 None")
                            if any(not isinstance(r, TextRun) for r in p.runs):
                                raise self.ValidationError("region paragraph.runs 的元素必须是 TextRun")
        if self.roles is not None:
            if not isinstance(self.roles, list):
                raise self.ValidationError("roles 必须是 HandwritingRole 列表或 None")
            if any(not isinstance(role, HandwritingRole) for role in self.roles):
                raise self.ValidationError("roles 的元素必须是 HandwritingRole")

        for attr_label, attr_value in (
            ("text", self.text),
            ("font_path", self.font_path),
            ("background_path", self.background_path),
        ):
            if not isinstance(attr_value, str):
                raise self.ValidationError(f"{attr_label} 必须是字符串")
        if self.background_pages is not None:
            if not isinstance(self.background_pages, (list, tuple)):
                raise self.ValidationError("background_pages 必须是路径字符串列表或 None")
            for bg_i, bg_item in enumerate(self.background_pages, start=1):
                if not isinstance(bg_item, str):
                    raise self.ValidationError(f"第 {bg_i} 页背景路径必须是字符串")
        all_paragraphs: list[Paragraph] = list(self.paragraphs or [])
        for region_for_types in self.regions or []:
            if not isinstance(region_for_types.text, str):
                raise self.ValidationError("region.text 必须是字符串")
            all_paragraphs.extend(region_for_types.paragraphs or [])
        for para_for_types in all_paragraphs:
            if not isinstance(para_for_types.text, str):
                raise self.ValidationError("paragraph.text 必须是字符串")
            for run_for_types in para_for_types.runs or []:
                if not isinstance(run_for_types.text, str):
                    raise self.ValidationError("run.text 必须是字符串")
                for str_field in ("font_family", "font_file", "color"):
                    field_val = getattr(run_for_types, str_field)
                    if field_val is not None and not isinstance(field_val, str):
                        raise self.ValidationError(f"run.{str_field} 必须是字符串或 None")
                for bool_field in ("bold", "no_math"):
                    if not isinstance(getattr(run_for_types, bool_field), bool):
                        raise self.ValidationError(f"run.{bool_field} 必须是布尔值")

        def _check_number(value: Any, label: str, *, allow_none: bool = False) -> None:
            if value is None and allow_none:
                return
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise self.ValidationError(f"{label} 必须是数值")
            if not math.isfinite(float(value)):
                raise self.ValidationError(f"{label} 必须是有限数值")

        has_content = (
            bool(self.text.strip())
            or bool(self.paragraphs and any(p.plain_text().strip() or p.text.strip() for p in self.paragraphs))
            or any(r.text.strip() for r in self.regions or [])
            or bool(self.paragraphs and any(p.runs and any(rr.text.strip() for rr in p.runs) for p in self.paragraphs))
            or any(
                any(
                    (p.plain_text().strip() or p.text.strip())
                    for p in (region.paragraphs or [])
                )
                for region in (self.regions or [])
            )
        )
        # 额外：paragraphs 含 runs 时也算有内容
        if self.paragraphs:
            for p in self.paragraphs:
                if p.runs and any(rr.text.strip() for rr in p.runs):
                    has_content = True
                    break
                if p.text.strip():
                    has_content = True
                    break
        if require_text and not has_content:
            raise self.ValidationError("未输入要处理的文字")
        if has_content and not self.font_path:
            raise self.ValidationError("未指定字体文件")
        if has_content and not Path(self.font_path).is_file():
            raise self.ValidationError(f"字体文件不存在：{self.font_path}")
        if not self.background_path and not (self.background_pages or []):
            raise self.ValidationError("未指定背景图片")
        if self.background_path and not Path(self.background_path).is_file():
            raise self.ValidationError(f"背景图片不存在：{self.background_path}")
        if (
            isinstance(self.font_size, (int, float))
            and not isinstance(self.font_size, bool)
            and math.isfinite(float(self.font_size))
            and self.font_size < 1
        ):
            raise self.ValidationError("font_size 必须至少为 1")
        for i, page_bg in enumerate(self.background_pages or [], start=1):
            if not Path(page_bg).is_file():
                raise self.ValidationError(f"第 {i} 页背景文件不存在：{page_bg}")
        for name in (
            "font_size", "word_spacing", "line_spacing",
            "left_margin", "right_margin", "top_margin", "bottom_margin",
            "word_spacing_sigma", "line_spacing_sigma", "font_size_sigma",
            "perturb_x_sigma", "perturb_y_sigma",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise self.ValidationError(f"{name} 必须是数值")
            if not math.isfinite(float(value)):
                raise self.ValidationError(f"{name} 必须是有限数值")
            if value < 0:
                raise self.ValidationError(f"{name} 不能为负")
        if isinstance(self.perturb_theta_sigma, bool) or not isinstance(self.perturb_theta_sigma, (int, float)):
            raise self.ValidationError("perturb_theta_sigma 必须是数值")
        if not math.isfinite(float(self.perturb_theta_sigma)):
            raise self.ValidationError("perturb_theta_sigma 必须是有限数值")
        if self.perturb_theta_sigma < 0:
            raise self.ValidationError("perturb_theta_sigma 不能为负")
        if (
            isinstance(self.miswrite_rate, bool)
            or not isinstance(self.miswrite_rate, (int, float))
            or not math.isfinite(float(self.miswrite_rate))
            or not 0.0 <= self.miswrite_rate <= 1.0
        ):
            raise self.ValidationError("miswrite_rate 必须在 0~1 之间")
        # 校验 roles
        if self.roles is not None:
            seen_ids: set[int] = set()
            for role in self.roles:
                if isinstance(role.id, bool) or not isinstance(role.id, int):
                    raise self.ValidationError("角色 id 必须是整数")
                _check_number(role.font_size, f"角色 {role.id} 的 font_size")
                if role.font_path is not None and not isinstance(role.font_path, str):
                    raise self.ValidationError(f"角色 {role.id} 的字体路径必须是字符串")
                if role.id < 0:
                    raise self.ValidationError(f"角色 id 不能为负：{role.id}")
                if role.id in seen_ids:
                    raise self.ValidationError(f"角色 id 重复：{role.id}")
                seen_ids.add(role.id)
                if role.font_size < 0 or 0 < role.font_size < 1:
                    raise self.ValidationError(f"角色 {role.id} 的字号必须为 0（继承）或至少 1")
                if role.font_path and not Path(role.font_path).is_file():
                    raise self.ValidationError(f"角色 {role.id} 的字体文件不存在：{role.font_path}")
                _check_number(role.word_spacing, f"角色 {role.id} 的 word_spacing", allow_none=True)
                _check_number(role.line_spacing, f"角色 {role.id} 的 line_spacing", allow_none=True)
                if role.word_spacing is not None and role.word_spacing < 0:
                    raise self.ValidationError(f"角色 {role.id} 的 word_spacing 不能为负")
                if role.line_spacing is not None and role.line_spacing < 0:
                    raise self.ValidationError(f"角色 {role.id} 的 line_spacing 不能为负")
                if role.color is not None:
                    if not isinstance(role.color, str):
                        raise self.ValidationError(f"角色 {role.id} 的颜色必须是字符串")
                    try:
                        parse_color(role.color)
                    except ValueError as exc:
                        raise self.ValidationError(f"角色 {role.id} 的颜色格式无效：{exc}") from exc
                for s_name in ("font_size_sigma", "word_spacing_sigma", "line_spacing_sigma", "perturb_x_sigma", "perturb_y_sigma"):
                    s_val = getattr(role, s_name)
                    _check_number(s_val, f"角色 {role.id} 的 {s_name}", allow_none=True)
                    if s_val is not None and s_val < 0:
                        raise self.ValidationError(f"角色 {role.id} 的 {s_name} 不能为负")
                _check_number(role.perturb_theta_sigma, f"角色 {role.id} 的 perturb_theta_sigma", allow_none=True)
                if role.perturb_theta_sigma is not None and role.perturb_theta_sigma < 0:
                    raise self.ValidationError(f"角色 {role.id} 的 perturb_theta_sigma 不能为负")
        # 校验 paragraphs（含 runs）
        def _validate_paragraph(para: Paragraph, label: str) -> None:
            if para.align not in ("left", "center", "right"):
                raise self.ValidationError(f"{label} 的未知对齐方式：{para.align!r}")
            _check_number(para.first_line_indent, f"{label} 的 first_line_indent")
            if para.first_line_indent < 0:
                raise self.ValidationError(f"{label} 的首行缩进不能为负")
            if para.runs is not None:
                for ri, run in enumerate(para.runs, start=1):
                    if isinstance(run.role_id, bool) or not isinstance(run.role_id, int):
                        raise self.ValidationError(f"{label} 的第 {ri} 个 Run 的 role_id 必须是整数")
                    if run.font_size is not None:
                        _check_number(run.font_size, f"{label} 的第 {ri} 个 Run 的 font_size")
                        if run.font_size < 0:
                            raise self.ValidationError(f"{label} 的第 {ri} 个 Run 的 font_size 不能为负")
                    if run.color is not None and not isinstance(run.color, str):
                        raise self.ValidationError(f"{label} 的第 {ri} 个 Run 的颜色必须是字符串")
                    if run.role_id < 0:
                        raise self.ValidationError(f"{label} 的第 {ri} 个 Run 的 role_id 不能为负")
                    # role 存在性不强制，渲染时回落 0

        for idx, para in enumerate(self.paragraphs or [], start=1):
            _validate_paragraph(para, f"段落 {idx}")
        for i, region in enumerate(self.regions or [], start=1):
            for n_name in ("x", "y", "w", "h", "page", "font_size", "indent_em"):
                _check_number(getattr(region, n_name), f"文字区域 {i} 的 {n_name}")
            if region.font_path is not None and not isinstance(region.font_path, str):
                raise self.ValidationError(f"文字区域 {i} 的字体路径必须是字符串")
            if region.w <= 0 or region.h <= 0:
                raise self.ValidationError(f"文字区域 {i} 的宽高必须为正")
            if region.x < 0 or region.y < 0:
                raise self.ValidationError(f"文字区域 {i} 的坐标不能为负")
            if region.page < 1:
                raise self.ValidationError(f"文字区域 {i} 的页码必须从 1 开始")
            if region.page > 2000:
                raise self.ValidationError(f"文字区域 {i} 的页码不能超过 2000（渲染页数上限）")
            if region.font_path and not Path(region.font_path).is_file():
                raise self.ValidationError(f"文字区域 {i} 的字体文件不存在：{region.font_path}")
            if region.font_size < 0 or 0 < region.font_size < 1:
                raise self.ValidationError(f"文字区域 {i} 的字号必须为 0（继承）或至少 1")
            if region.align not in ("left", "center", "right"):
                raise self.ValidationError(
                    f"文字区域 {i} 的未知对齐方式：{region.align!r}，可选 left/center/right"
                )
            if region.valign not in ("top", "bottom"):
                raise self.ValidationError(
                    f"文字区域 {i} 的未知纵向对齐方式：{region.valign!r}，可选 top/bottom"
                )
            if region.indent_em < 0:
                raise self.ValidationError(f"文字区域 {i} 的首行缩进不能为负")
            for m_name in ("margin_top", "margin_bottom", "margin_left", "margin_right"):
                m_val = getattr(region, m_name)
                _check_number(m_val, f"文字区域 {i} 的 {m_name}", allow_none=True)
                if m_val is not None and m_val < 0:
                    raise self.ValidationError(f"文字区域 {i} 的 {m_name} 不能为负")
            for s_name in (
                "word_spacing", "line_spacing", "word_spacing_sigma",
                "line_spacing_sigma", "font_size_sigma", "perturb_x_sigma",
                "perturb_y_sigma",
            ):
                s_val = getattr(region, s_name)
                _check_number(s_val, f"文字区域 {i} 的 {s_name}", allow_none=True)
                if s_val is not None and s_val < 0:
                    raise self.ValidationError(f"文字区域 {i} 的 {s_name} 不能为负")
            _check_number(region.perturb_theta_sigma, f"文字区域 {i} 的 perturb_theta_sigma", allow_none=True)
            if region.perturb_theta_sigma is not None and region.perturb_theta_sigma < 0:
                raise self.ValidationError(f"文字区域 {i} 的 perturb_theta_sigma 不能为负")
            _check_number(region.miswrite_rate, f"文字区域 {i} 的 miswrite_rate", allow_none=True)
            if region.miswrite_rate is not None and not 0.0 <= region.miswrite_rate <= 1.0:
                raise self.ValidationError(f"文字区域 {i} 的 miswrite_rate 必须在 0~1 之间")
            if region.miswrite_strikeout_style is not None and region.miswrite_strikeout_style not in (
                "line", "double_line", "slash", "cross"
            ):
                raise self.ValidationError(
                    f"文字区域 {i} 的未知涂改方式：{region.miswrite_strikeout_style!r}，可选 line/double_line/slash/cross"
                )
            if region.color is not None:
                if not isinstance(region.color, str):
                    raise self.ValidationError(f"文字区域 {i} 的颜色必须是字符串")
                try:
                    parse_color(region.color)
                except ValueError as exc:
                    raise self.ValidationError(f"文字区域 {i} 的颜色格式无效：{exc}") from exc
            for pidx, para in enumerate(region.paragraphs or [], start=1):
                _validate_paragraph(para, f"文字区域 {i} 的段落 {pidx}")
        if self.miswrite_rewrite_mode not in ("above", "rewrite"):
            raise self.ValidationError(
                f"未知重写方式：{self.miswrite_rewrite_mode!r}，可选 above/rewrite"
            )
        if self.miswrite_strikeout_style not in ("line", "double_line", "slash", "cross"):
            raise self.ValidationError(
                f"未知涂改方式：{self.miswrite_strikeout_style!r}，可选 line/double_line/slash/cross"
            )
        for name in ("red", "green", "blue"):
            value = getattr(self, name)
            if not isinstance(value, int) or not 0 <= value <= 255:
                raise self.ValidationError(f"{name} 必须在 0-255 之间")
        if self.grid is not None:
            from .grid import GridLayout

            if not isinstance(self.grid, GridLayout):
                raise self.ValidationError("grid 必须是 GridLayout 或 None")
            error = self.grid.validation_error()
            if error:
                raise self.ValidationError(f"格子对齐参数无效：{error}")
        if self.page_top_margins is not None:
            if not isinstance(self.page_top_margins, list):
                raise self.ValidationError("page_top_margins 必须是列表或 None")
            if len(self.page_top_margins) > 2000:
                raise self.ValidationError("page_top_margins 页数不能超过 2000")
            for i, value in enumerate(self.page_top_margins, start=1):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise self.ValidationError(f"page_top_margins 第 {i} 页必须是数值")
                if not math.isfinite(float(value)):
                    raise self.ValidationError(f"page_top_margins 第 {i} 页必须是有限数值")
                if value < 0:
                    raise self.ValidationError(f"page_top_margins 第 {i} 页不能为负")
        if self.ink is not None:
            if not isinstance(self.ink, InkParams):
                raise self.ValidationError("ink 必须是 InkParams 或 None")
            try:
                self.ink.validate()
            except ValueError as exc:
                raise self.ValidationError(str(exc)) from exc
        _check_number(self.background_dpi, "background_dpi")
        if not 30.0 <= float(self.background_dpi) <= 1200.0:
            raise self.ValidationError("background_dpi 必须在 30~1200 之间")
        if not isinstance(self.antialias, bool):
            raise self.ValidationError("antialias 必须是布尔值")
        if not isinstance(self.sdt_enabled, bool):
            raise self.ValidationError("sdt_enabled 必须是布尔值")
        if not isinstance(self.sdt_pack_path, str):
            raise self.ValidationError("sdt_pack_path 必须是字符串")
        if self.sdt_enabled:
            pack = resolve_sdt_pack_path(self.sdt_pack_path)
            if not pack:
                # 单文件 exe 未携带 assets/ 时没有内置包，明确报错而非静默回退字体。
                raise self.ValidationError(
                    "未找到内置 SDT 轨迹包（便携包应在 assets/sdt_trajectories.zip）；"
                    "请选择自定义轨迹包并填写 sdt_pack_path"
                )
            if not Path(pack).exists():
                raise self.ValidationError(f"SDT 轨迹包不存在：{pack}")

    # ------------------------------------------------------------------
    # 序列化（保留旧版 18 行文本格式，兼容 GUI 的保存/载入预设）
    # ------------------------------------------------------------------
    _FIELD_ORDER_18: tuple[str, ...] = (
        "red", "green", "blue", "font_path", "background_path",
        "word_spacing", "word_spacing_sigma", "line_spacing",
        "line_spacing_sigma", "font_size", "font_size_sigma",
        "perturb_x_sigma", "perturb_y_sigma", "perturb_theta_sigma",
        "top_margin", "left_margin", "right_margin", "bottom_margin",
    )
    # 旧 18 行格式只为这些字段定义了整数语法；perturb_theta_sigma 从一开始就是小数。
    _LEGACY_INT_FIELDS: frozenset[str] = frozenset(_FIELD_ORDER_18) - {
        "font_path", "background_path", "perturb_theta_sigma",
    }

    def to_lines(self) -> list[str]:
        """导出为 18 行纯文本（兼容旧预设文件格式）。

        旧格式的整数列不能无损承载小数。整数值的 float（例如 GUI 读回的
        ``2.0``）按整数写出；非整数 sigma 等值必须改存 JSON，抛校验错误而
        不是写出一份随后读不回的文件。
        """
        lines: list[str] = []
        for name in self._FIELD_ORDER_18:
            value = getattr(self, name)
            if name in self._LEGACY_INT_FIELDS:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise self.ValidationError(
                        f"旧版文本预设只支持整数 {name}={value!r}；请改用 JSON 预设（*.json）"
                    )
                if isinstance(value, int):
                    lines.append(str(value))
                    continue
                if not math.isfinite(value) or not value.is_integer():
                    raise self.ValidationError(
                        f"旧版文本预设只支持整数 {name}={value!r}；请改用 JSON 预设（*.json）"
                    )
                lines.append(str(int(value)))
            else:
                lines.append(str(value))
        return lines

    @classmethod
    def from_lines(cls, lines: Iterable[str]) -> "HandwritingParams":
        """从 18 行纯文本载入参数（兼容旧预设文件格式）。"""
        # 保留空字段（如未填写的路径），仅去除行尾换行符
        values = [ln.rstrip("\n").rstrip("\r") for ln in lines]
        values = values[: len(cls._FIELD_ORDER_18)]
        if len(values) < len(cls._FIELD_ORDER_18):
            raise cls.ValidationError("预设文件字段不足，可能已损坏")
        params = cls()
        for name, raw in zip(cls._FIELD_ORDER_18, values):
            current = getattr(params, name)
            setattr(params, name, _coerce(raw, current))
        return params

    # 预设仅保存排版参数，不含文本内容（text/paragraphs/regions 不属于预设范围）
    _PRESET_FIELDS: tuple[str, ...] = (
        "font_path", "background_path", "background_dpi",
        "font_size", "word_spacing", "line_spacing",
        "left_margin", "right_margin", "top_margin", "bottom_margin",
        "word_spacing_sigma", "line_spacing_sigma", "font_size_sigma",
        "perturb_x_sigma", "perturb_y_sigma", "perturb_theta_sigma",
        "end_chars", "start_chars",
        "miswrite_rate", "miswrite_rewrite_mode", "miswrite_strikeout_style",
        "grid", "sdt_enabled", "sdt_pack_path", "ink",
    )

    def to_dict(self) -> dict[str, Any]:
        """完整序列化（含文本内容），供测试/内存往返使用。"""
        return asdict(self)

    def to_preset_dict(self) -> dict[str, Any]:
        """导出预设字段：不含 text/paragraphs，颜色以 #RRGGBB 十六进制保存；包含 roles。"""
        data = {name: getattr(self, name) for name in self._PRESET_FIELDS}
        data["color"] = self.color
        data["grid"] = self.grid.to_dict() if self.grid is not None else None
        data["ink"] = self.ink.to_dict() if self.ink is not None else None
        if self.roles is not None:
            data["roles"] = [asdict(r) for r in self.roles]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HandwritingParams":
        data = dict(data)
        # 兼容新版 #RRGGBB 颜色值与旧版 red/green/blue 三个数字
        if "color" in data:
            try:
                data["red"], data["green"], data["blue"] = parse_color(data["color"])
            except ValueError as exc:
                raise cls.ValidationError(str(exc)) from exc
        data.pop("color", None)
        known = {f.name for f in fields(cls)}
        clean: dict[str, Any] = {k: v for k, v in data.items() if k in known}
        # grid / ink：旧预设缺字段按 None；对象先转 dict、严格校验未知字段。
        if clean.get("grid") is not None:
            from .grid import GridLayout

            try:
                clean["grid"] = GridLayout.from_dict(clean["grid"])
            except (TypeError, ValueError) as exc:
                raise cls.ValidationError(f"预设中的 grid 无效：{exc}") from exc
        else:
            clean["grid"] = None
        if clean.get("ink") is not None:
            try:
                clean["ink"] = InkParams.from_dict(clean["ink"])
            except (TypeError, ValueError) as exc:
                raise cls.ValidationError(f"预设中的 ink 无效：{exc}") from exc
        else:
            clean["ink"] = None
        # roles / paragraphs / regions：非对象或含未知字段统一转 ValidationError。
        try:
            if isinstance(clean.get("roles"), list):
                clean["roles"] = [
                    r if isinstance(r, HandwritingRole) else HandwritingRole(**r)
                    for r in clean["roles"]
                ]
            if isinstance(clean.get("paragraphs"), list):
                paras = []
                for p in clean["paragraphs"]:
                    if isinstance(p, Paragraph):
                        paras.append(p)
                    elif isinstance(p, dict):
                        p_dict = dict(p)
                        if isinstance(p_dict.get("runs"), list):
                            p_dict["runs"] = [
                                r if isinstance(r, TextRun) else TextRun(**r)
                                for r in p_dict["runs"]
                            ]
                        paras.append(Paragraph(**p_dict))
                    else:
                        raise cls.ValidationError("预设 paragraphs 的元素必须是对象")
                clean["paragraphs"] = paras
            if isinstance(clean.get("regions"), list):
                clean_regions = []
                for r in clean["regions"]:
                    if isinstance(r, TextRegion):
                        clean_regions.append(r)
                    elif isinstance(r, dict):
                        r_dict = dict(r)
                        if isinstance(r_dict.get("paragraphs"), list):
                            fixed = []
                            for pp in r_dict["paragraphs"]:
                                if isinstance(pp, dict):
                                    p_dict = dict(pp)
                                    if isinstance(p_dict.get("runs"), list):
                                        p_dict["runs"] = [
                                            rr if isinstance(rr, TextRun) else TextRun(**rr)
                                            for rr in p_dict["runs"]
                                        ]
                                    fixed.append(Paragraph(**p_dict))
                                else:
                                    fixed.append(pp)
                            r_dict["paragraphs"] = fixed
                        clean_regions.append(TextRegion(**r_dict))
                    else:
                        raise cls.ValidationError("预设 regions 的元素必须是对象")
                clean["regions"] = clean_regions
        except cls.ValidationError:
            raise
        except (TypeError, ValueError) as exc:
            raise cls.ValidationError(f"预设嵌套字段无效：{exc}") from exc
        return cls(**clean)

    def __str__(self) -> str:  # 便于日志
        return ", ".join(f"{f.name}={getattr(self, f.name)}" for f in fields(self))


def _coerce(raw: str, current: Any) -> Any:
    """按目标字段当前类型转换字符串；失败时抛校验错误。"""
    try:
        if isinstance(current, bool):
            return raw.lower() in ("1", "true", "yes")
        if isinstance(current, int):
            try:
                return int(raw)
            except ValueError:
                # 兼容新 GUI 写出的整数值浮点写法（如 "2.0"）；"2.5"/NaN/Inf 仍拒绝。
                value = float(raw)
                if not math.isfinite(value) or not value.is_integer():
                    raise ValueError
                return int(value)
        if isinstance(current, float):
            return float(raw)
        return raw
    except ValueError as exc:
        raise HandwritingParams.ValidationError(
            f"字段值无法解析为 {type(current).__name__}：{raw!r}"
        ) from exc
