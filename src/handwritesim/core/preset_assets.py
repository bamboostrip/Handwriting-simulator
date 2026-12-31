"""预设资源引用校验与缺失回退（纯逻辑，不依赖 GUI）。

GUI 载入预设后，预设中记录的字体/背景/SDT 轨迹包路径可能在本机不存在。
本模块负责：

- :func:`validate_asset_references`：检查参数中所有非空的资源路径是否存在
  （字体/背景按文件校验，SDT 轨迹包可为 zip 文件或目录）。空路径不在此报错，
  交由 :meth:`HandwritingParams.validate` 的参数校验处理。
- :func:`resolve_asset_fallbacks`：返回深拷贝后的参数，把缺失的主字体/背景/
  SDT 轨迹包替换为调用方提供的当前资产；角色/区域字体缺失时优先沿用当前字体，
  否则清空为跟随主字体。原对象不被修改。每条回退与仍无法解决的问题都记录在
  :class:`AssetReport` 中。
- :func:`describe_issues`：把问题/回退记录转成面向用户、可操作的中文提示。

本模块不吞掉参数校验错误：参数类型不合法时直接抛出
:class:`HandwritingParams.ValidationError`。
"""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from .models import HandwritingParams, HandwritingRole, TextRegion

# AssetIssue.kind 的取值
KIND_MISSING = "missing"        # 路径指向的文件/目录不存在
KIND_WRONG_TYPE = "wrong_type"  # 路径存在但类型不符（例如字体路径是目录）
KIND_FALLBACK = "fallback"      # 已自动回退（仅用于 AssetFallback）

# SDT 轨迹包既可以是 zip 文件也可以是解压后的目录
_PATH_KIND_FILE = "file"
_PATH_KIND_PACK = "pack"


@dataclass
class AssetIssue:
    """一条资源引用问题（缺失或类型不符），可序列化。

    field 为参数中的字段路径，例如 ``font_path``、``background_path``、
    ``sdt_pack_path``、``roles[0].font_path``、``regions[1].font_path``、
    ``background_pages[0]``（列表下标从 0 开始）。
    """

    field: str
    kind: str
    path: str = ""
    message: str = ""

    def to_dict(self) -> dict[str, str]:
        """转为可 JSON 序列化的字典。"""
        return {
            "field": self.field,
            "kind": self.kind,
            "path": self.path,
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AssetIssue":
        """从字典恢复（``to_dict`` 的逆操作）。"""
        if not isinstance(data, Mapping):
            raise ValueError("AssetIssue 数据必须是对象")
        return cls(
            field=str(data.get("field", "")),
            kind=str(data.get("kind", "")),
            path=str(data.get("path", "")),
            message=str(data.get("message", "")),
        )


@dataclass
class AssetFallback:
    """一条已执行的资源回退记录，可序列化。

    path 是原缺失路径；replacement 是回退后的路径。replacement 为空表示
    清空该字段（角色/区域字体清空后跟随主字体）。
    """

    field: str
    path: str = ""
    replacement: str = ""
    kind: str = KIND_FALLBACK
    message: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "field": self.field,
            "kind": self.kind,
            "path": self.path,
            "replacement": self.replacement,
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AssetFallback":
        if not isinstance(data, Mapping):
            raise ValueError("AssetFallback 数据必须是对象")
        return cls(
            field=str(data.get("field", "")),
            kind=str(data.get("kind", KIND_FALLBACK)),
            path=str(data.get("path", "")),
            replacement=str(data.get("replacement", "")),
            message=str(data.get("message", "")),
        )


@dataclass
class AssetReport:
    """资源校验/回退结果。

    issues：回退后仍无法解决的问题（无可用当前资产可沿用）。
    fallbacks：已自动回退的记录。
    ``ok`` 为 True 表示没有遗留问题（可能包含已回退项）。
    """

    issues: list[AssetIssue] = field(default_factory=list)
    fallbacks: list[AssetFallback] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """是否已没有未解决的资源问题。"""
        return not self.issues

    @property
    def has_fallbacks(self) -> bool:
        """是否发生了自动回退。"""
        return bool(self.fallbacks)

    def to_dict(self) -> dict[str, Any]:
        """转为可 JSON 序列化的字典。"""
        return {
            "ok": self.ok,
            "issues": [issue.to_dict() for issue in self.issues],
            "fallbacks": [fallback.to_dict() for fallback in self.fallbacks],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AssetReport":
        if not isinstance(data, Mapping):
            raise ValueError("AssetReport 数据必须是对象")
        raw_issues = data.get("issues") or []
        raw_fallbacks = data.get("fallbacks") or []
        return cls(
            issues=[AssetIssue.from_dict(item) for item in raw_issues],
            fallbacks=[AssetFallback.from_dict(item) for item in raw_fallbacks],
        )


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _require_text(value: Any, label: str, *, allow_none: bool = False) -> str:
    """检查路径字段类型；非法类型抛参数校验错误，不静默吞掉。"""
    if value is None and allow_none:
        return ""
    if not isinstance(value, str):
        raise HandwritingParams.ValidationError(f"{label} 必须是字符串")
    return value


def _role_label(role: HandwritingRole) -> str:
    name = (role.name or "").strip()
    if name:
        return f"角色「{name}」"
    return f"角色（id={role.id}）"


def _check_path(field_name: str, path: str, path_kind: str, label: str) -> AssetIssue | None:
    """检查单个非空路径；空路径不算缺失。"""
    if not path:
        return None
    candidate = path.strip() if path_kind == _PATH_KIND_PACK else path
    if not candidate:
        return None
    try:
        target = Path(candidate)
        exists = target.exists()
    except (OSError, ValueError):
        exists = False
    if not exists:
        return AssetIssue(
            field=field_name,
            kind=KIND_MISSING,
            path=path,
            message=f"{label}不存在：{path}",
        )
    if path_kind == _PATH_KIND_PACK:
        if not (target.is_file() or target.is_dir()):
            return AssetIssue(
                field=field_name,
                kind=KIND_WRONG_TYPE,
                path=path,
                message=f"{label}既不是文件也不是目录：{path}",
            )
        return None
    if not target.is_file():
        return AssetIssue(
            field=field_name,
            kind=KIND_WRONG_TYPE,
            path=path,
            message=f"{label}不是有效的文件（可能是目录）：{path}",
        )
    return None


def validate_asset_references(params: HandwritingParams) -> list[AssetIssue]:
    """检查参数中所有非空资源路径是否存在，返回问题列表。

    检查项：``font_path``（文件）、``background_path``（文件）、
    ``background_pages[]``（文件）、``sdt_enabled=True`` 时的
    ``sdt_pack_path``（zip 文件或目录）、``roles[].font_path``（文件）、
    ``regions[].font_path``（文件）。空路径一律跳过，不视为缺失。
    路径字段类型不合法时抛出 ``HandwritingParams.ValidationError``。
    """
    if not isinstance(params, HandwritingParams):
        raise HandwritingParams.ValidationError("params 必须是 HandwritingParams")

    issues: list[AssetIssue] = []

    def add(issue: AssetIssue | None) -> None:
        if issue is not None:
            issues.append(issue)

    font_path = _require_text(params.font_path, "font_path")
    add(_check_path("font_path", font_path, _PATH_KIND_FILE, "主字体文件"))

    background_path = _require_text(params.background_path, "background_path")
    add(_check_path("background_path", background_path, _PATH_KIND_FILE, "背景图片"))

    pages = params.background_pages
    if pages is not None:
        if not isinstance(pages, (list, tuple)):
            raise HandwritingParams.ValidationError("background_pages 必须是路径字符串列表或 None")
        for index, page_path in enumerate(pages):
            if not isinstance(page_path, str):
                raise HandwritingParams.ValidationError(f"第 {index + 1} 页背景路径必须是字符串")
            add(
                _check_path(
                    f"background_pages[{index}]",
                    page_path,
                    _PATH_KIND_FILE,
                    f"第 {index + 1} 页背景图片",
                )
            )

    if not isinstance(params.sdt_enabled, bool):
        raise HandwritingParams.ValidationError("sdt_enabled 必须是布尔值")
    sdt_pack_path = _require_text(params.sdt_pack_path, "sdt_pack_path")
    if params.sdt_enabled:
        add(_check_path("sdt_pack_path", sdt_pack_path, _PATH_KIND_PACK, "SDT 轨迹包"))

    if params.roles is not None:
        if not isinstance(params.roles, list):
            raise HandwritingParams.ValidationError("roles 必须是 HandwritingRole 列表或 None")
        for index, role in enumerate(params.roles):
            if not isinstance(role, HandwritingRole):
                raise HandwritingParams.ValidationError("roles 的元素必须是 HandwritingRole")
            role_font = _require_text(role.font_path, f"roles[{index}].font_path", allow_none=True)
            add(
                _check_path(
                    f"roles[{index}].font_path",
                    role_font,
                    _PATH_KIND_FILE,
                    f"{_role_label(role)}的字体文件",
                )
            )

    if params.regions is not None:
        if not isinstance(params.regions, list):
            raise HandwritingParams.ValidationError("regions 必须是 TextRegion 列表或 None")
        for index, region in enumerate(params.regions):
            if not isinstance(region, TextRegion):
                raise HandwritingParams.ValidationError("regions 的元素必须是 TextRegion")
            region_font = _require_text(region.font_path, f"regions[{index}].font_path", allow_none=True)
            add(
                _check_path(
                    f"regions[{index}].font_path",
                    region_font,
                    _PATH_KIND_FILE,
                    f"文字区域 {index + 1} 的字体文件",
                )
            )

    return issues


# ---------------------------------------------------------------------------
# 回退
# ---------------------------------------------------------------------------


def _current_arg_to_text(value: Any) -> str:
    """把 current_* 参数规范成字符串；空值返回空串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        converted = os.fspath(value)
    except TypeError:
        return ""
    return converted if isinstance(converted, str) else ""


def _is_existing_file(value: Any) -> bool:
    text = _current_arg_to_text(value)
    if not text:
        return False
    try:
        return Path(text).is_file()
    except (OSError, ValueError):
        return False


def _is_existing_pack(value: Any) -> bool:
    text = _current_arg_to_text(value).strip()
    if not text:
        return False
    try:
        target = Path(text)
        return target.is_file() or target.is_dir()
    except (OSError, ValueError):
        return False


def _parse_component_field(field_name: str) -> tuple[str, int] | None:
    """解析 roles[0].font_path / regions[1].font_path 形式的字段。"""
    for prefix in ("roles", "regions"):
        marker = f"{prefix}["
        if field_name.startswith(marker) and field_name.endswith("].font_path"):
            raw_index = field_name[len(marker):-len("].font_path")]
            if raw_index.isdigit():
                return prefix, int(raw_index)
    return None


def _resolve_component_font(
    resolved: HandwritingParams,
    issue: AssetIssue,
    font_fallback: str,
    report: AssetReport,
) -> None:
    """处理角色/区域字体缺失：优先沿用当前字体，否则清空为跟随主字体。"""
    parsed = _parse_component_field(issue.field)
    if parsed is None:
        report.issues.append(issue)
        return
    prefix, index = parsed
    if prefix == "roles":
        container = resolved.roles or []
        if index >= len(container):
            report.issues.append(issue)
            return
        item = container[index]
        label = _role_label(item)
    else:
        container = resolved.regions or []
        if index >= len(container):
            report.issues.append(issue)
            return
        item = container[index]
        label = f"文字区域 {index + 1}"

    if font_fallback:
        item.font_path = font_fallback
        report.fallbacks.append(
            AssetFallback(
                field=issue.field,
                path=issue.path,
                replacement=font_fallback,
                message=(
                    f"{label}的字体不可用（原路径：{issue.path}），"
                    f"已沿用当前字体：{font_fallback}"
                ),
            )
        )
        return

    # 没有当前字体可沿用：清空为跟随主字体（主字体若缺失会另行报告）
    item.font_path = ""
    if _is_existing_file(resolved.font_path):
        follow_note = f"已清空其字体路径，改为跟随主字体：{resolved.font_path}"
    else:
        follow_note = "已清空其字体路径以跟随主字体（注意：主字体当前也不可用，请一并修复）"
    report.fallbacks.append(
        AssetFallback(
            field=issue.field,
            path=issue.path,
            replacement="",
            message=f"{label}的字体不可用（原路径：{issue.path}），{follow_note}",
        )
    )


def resolve_asset_fallbacks(
    params: HandwritingParams,
    *,
    current_font_path: str = "",
    current_background_path: str = "",
    current_sdt_pack_path: str = "",
) -> tuple[HandwritingParams, AssetReport]:
    """缺失资源回退到当前资产，返回 (新参数, 报告)。

    - 不修改入参：内部深拷贝后再修改，嵌套的 roles/regions 也互不共享。
    - 主字体缺失/类型不符：若 ``current_font_path`` 非空且是文件则回退，
      否则保留原值并记入报告 issues。
    - 背景缺失/类型不符：若 ``current_background_path`` 非空且是文件则回退。
    - SDT 轨迹包缺失/类型不符（仅 ``sdt_enabled=True`` 时检查）：若
      ``current_sdt_pack_path`` 非空且是文件或目录则回退。
    - 角色/区域字体缺失/类型不符：优先沿用 ``current_font_path``（有效时），
      否则清空其字体路径改为跟随主字体（记录为回退）。
    - 多页背景 ``background_pages`` 缺失没有对应的当前资产，保留原值并记入 issues。
    - 空路径不在本模块报错，保持为空。
    - 类型不合法等参数校验错误直接抛出，不吞掉。
    """
    if not isinstance(params, HandwritingParams):
        raise HandwritingParams.ValidationError("params 必须是 HandwritingParams")

    initial_issues = validate_asset_references(params)
    resolved = copy.deepcopy(params)
    report = AssetReport()
    if not initial_issues:
        return resolved, report

    current_font = _current_arg_to_text(current_font_path)
    current_background = _current_arg_to_text(current_background_path)
    current_sdt = _current_arg_to_text(current_sdt_pack_path)

    font_fallback = current_font if _is_existing_file(current_font) else ""
    background_fallback = current_background if _is_existing_file(current_background) else ""
    sdt_fallback = current_sdt.strip() if _is_existing_pack(current_sdt) else ""

    for issue in initial_issues:
        field_name = issue.field
        if field_name == "font_path":
            if font_fallback:
                resolved.font_path = font_fallback
                report.fallbacks.append(
                    AssetFallback(
                        field=field_name,
                        path=issue.path,
                        replacement=font_fallback,
                        message=(
                            f"主字体不可用（原路径：{issue.path}），"
                            f"已沿用当前字体：{font_fallback}"
                        ),
                    )
                )
            else:
                report.issues.append(issue)
        elif field_name == "background_path":
            if background_fallback:
                resolved.background_path = background_fallback
                report.fallbacks.append(
                    AssetFallback(
                        field=field_name,
                        path=issue.path,
                        replacement=background_fallback,
                        message=(
                            f"背景图片不可用（原路径：{issue.path}），"
                            f"已沿用当前背景：{background_fallback}"
                        ),
                    )
                )
            else:
                report.issues.append(issue)
        elif field_name == "sdt_pack_path":
            if sdt_fallback:
                resolved.sdt_pack_path = sdt_fallback
                report.fallbacks.append(
                    AssetFallback(
                        field=field_name,
                        path=issue.path,
                        replacement=sdt_fallback,
                        message=(
                            f"SDT 轨迹包不可用（原路径：{issue.path}），"
                            f"已沿用当前轨迹包：{sdt_fallback}"
                        ),
                    )
                )
            else:
                report.issues.append(issue)
        elif _parse_component_field(field_name) is not None:
            _resolve_component_font(resolved, issue, font_fallback, report)
        else:
            # background_pages[..] 等没有对应回退资产的问题保持原样
            report.issues.append(issue)

    return resolved, report


# ---------------------------------------------------------------------------
# 用户提示
# ---------------------------------------------------------------------------

_FIELD_SUGGESTIONS: dict[str, str] = {
    "font_path": "请重新选择有效的字体文件，或确认该路径存在后重新载入预设。",
    "background_path": "请重新选择背景图片，或确认背景文件存在后重新载入预设。",
    "sdt_pack_path": "请重新选择 SDT 轨迹包（.zip 文件或目录），或关闭 SDT 轨迹渲染后重新载入预设。",
}
_COMPONENT_SUGGESTION = "请重新选择字体文件，或清空其字体路径以跟随主字体后重新载入预设。"
_PAGE_SUGGESTION = "请重新导入文档背景，或确认该页背景文件存在后重新载入预设。"


def _suggestion_for(field_name: str, kind: str) -> str:
    if kind == KIND_FALLBACK:
        if field_name.startswith("roles[") or field_name.startswith("regions["):
            replacement = str(getattr(item, "replacement", "") or "")
            if replacement:
                return (
                    "已自动沿用当前字体作为该角色/区域的独立字体，无需操作；"
                    "如需使用原字体，请确认文件存在后重新载入预设。"
                )
            return "已自动回退为跟随主字体，无需操作；如需独立字体，请重新选择字体文件后重新载入预设。"
        return "已自动沿用当前资产，无需操作；如需使用原资源，请确认文件存在后重新载入预设。"
    if field_name in _FIELD_SUGGESTIONS:
        return _FIELD_SUGGESTIONS[field_name]
    if field_name.startswith("background_pages["):
        return _PAGE_SUGGESTION
    if field_name.startswith("roles[") or field_name.startswith("regions["):
        return _COMPONENT_SUGGESTION
    return "请检查该资源路径是否存在，或重新选择有效的文件后重新载入预设。"


def _default_message(field_name: str, kind: str, path: str) -> str:
    if kind == KIND_FALLBACK:
        return "资源不可用，已自动回退"
    if kind == KIND_WRONG_TYPE:
        return f"资源类型不正确：{path}" if path else "资源类型不正确"
    return f"资源文件不存在：{path}" if path else "资源文件不存在"


def describe_issues(issues: Iterable[AssetIssue | AssetFallback]) -> str:
    """把问题/回退记录格式化为面向用户的中文提示。

    每条包含字段名（方括号内）、问题或回退说明、路径以及可操作建议。
    传入空列表时返回空字符串，方便 GUI 直接隐藏提示栏。
    可传入 ``validate_asset_references()`` 的结果、``report.issues`` 或
    ``[*report.issues, *report.fallbacks]``。
    """
    items = list(issues)
    if not items:
        return ""
    has_unresolved = any(getattr(item, "kind", "") != KIND_FALLBACK for item in items)
    heading = "检测到以下资源问题，请按建议处理：" if has_unresolved else "部分资源不可用，已自动回退："
    lines = [heading]
    for index, item in enumerate(items, start=1):
        field_name = str(getattr(item, "field", ""))
        kind = str(getattr(item, "kind", ""))
        path = str(getattr(item, "path", "") or "")
        message = str(getattr(item, "message", "") or "") or _default_message(field_name, kind, path)
        if path and path not in message:
            message = f"{message}（路径：{path}）"
        lines.append(f"{index}. [{field_name}] {message}")
        lines.append(f"   建议：{_suggestion_for(field_name, kind)}")
    return "\n".join(lines)
