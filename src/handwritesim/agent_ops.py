"""Agent / CLI 共用的无状态操作层。

MCP 服务与 CLI 子命令都只是薄包装：参数解析 → FilePolicy 权限检查 → 现有 core
引擎 → 结构化结果。这里不复制任何笔迹 / 排版 / 渲染逻辑。

设计约定：
- 无状态：每次调用自带完整参数与显式输出路径；
- 最小权限：读写路径规范化（解析符号链接 / ..）后必须落在 --allow-read /
  --allow-write 根目录内；根为 None 表示不限制（CLI 默认），MCP 默认当前目录；
- 默认不覆盖已有文件（需显式 overwrite / --overwrite）；批量输出目录非空时同样拒绝；
- 错误统一抛 AgentError（面向用户的中文消息）：CLI 打到 stderr，MCP 放进 isError。
"""

from __future__ import annotations

import copy
import dataclasses
import json
import platform
import random
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np
from PIL import Image

from . import __version__
from .core import presets
from .core.engine import HandwritingEngine
from .core.engine_fast import FastEngine, _layout_text
from .core.grid import detect_grid as _detect_grid_core
from .core.models import HandwritingParams, TextRegion
from .core.paths import assets_root
from .core.system_fonts import list_system_fonts


class AgentError(ValueError):
    """面向用户的 Agent 操作错误（CLI / MCP 共用）。"""


# ---------------------------------------------------------------------------
# 文件访问策略
# ---------------------------------------------------------------------------
def _within(path: Path, roots: tuple[Path, ...] | None) -> bool:
    """roots 为 None 表示不限制；否则 path 必须位于任一根目录之下（已解析）。"""
    if roots is None:
        return True
    for root in roots:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _normalize_roots(roots: Iterable[str | Path], *, write: bool) -> tuple[Path, ...]:
    resolved: list[Path] = []
    for raw in roots:
        text = str(raw).strip()
        if not text:
            raise AgentError("根目录为空")
        path = Path(text).expanduser()
        if write:
            if path.exists() and not path.is_dir():
                raise AgentError(f"写入根目录不是目录：{raw}")
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise AgentError(f"创建写入根目录失败 {raw}：{exc}") from exc
        if not path.exists():
            raise AgentError(f"读取根目录不可用 {raw}：目录不存在")
        if not path.is_dir():
            raise AgentError(f"读取根目录不是目录：{raw}")
        try:
            resolved.append(path.resolve(strict=True))
        except OSError as exc:
            raise AgentError(f"无法解析根目录 {raw}：{exc}") from exc
    # 去重保序
    return tuple(dict.fromkeys(resolved))


class FilePolicy:
    """文件访问策略：读 / 写根目录（None = 不限制）与 overwrite 开关。"""

    def __init__(
        self,
        read_roots: Iterable[str | Path] | None = None,
        write_roots: Iterable[str | Path] | None = None,
        *,
        overwrite: bool = False,
        default_cwd: bool = False,
    ) -> None:
        if default_cwd:
            if read_roots is None:
                read_roots = [Path.cwd()]
            if write_roots is None:
                write_roots = [Path.cwd()]
        self.read_roots: tuple[Path, ...] | None = (
            None if read_roots is None else _normalize_roots(read_roots, write=False)
        )
        self.write_roots: tuple[Path, ...] | None = (
            None if write_roots is None else _normalize_roots(write_roots, write=True)
        )
        self.overwrite = bool(overwrite)

    def with_overwrite(self, overwrite: bool) -> "FilePolicy":
        """返回仅 overwrite 不同的副本（per-call overwrite=true 用）。"""
        clone = copy.copy(self)
        clone.overwrite = bool(overwrite)
        return clone

    # ---- 读取 ----
    def read_path(self, raw: str | Path) -> Path:
        """校验可读路径：必须存在，且规范化后落在读根内。返回解析后的绝对路径。"""
        if raw is None or not str(raw).strip():
            raise AgentError("路径为空")
        text = str(raw).strip()
        path = Path(text).expanduser()
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise AgentError(f"无法访问 {text}：{exc}") from exc
        if not _within(resolved, self.read_roots):
            raise AgentError(f"拒绝读取：{resolved} 不在允许读取的目录内")
        return resolved

    # ---- 写入 ----
    def _ensure_write_dir(self, path: Path, raw: str) -> Path:
        """确保可写目录存在且位于写根内（必要时在写根内创建）。返回解析路径。"""
        if path.exists():
            try:
                resolved = path.resolve(strict=True)
            except OSError as exc:
                raise AgentError(f"输出目录不可用 {raw}：{exc}") from exc
            if not _within(resolved, self.write_roots):
                raise AgentError(f"拒绝写入：{resolved} 不在允许写入的目录内")
            if not resolved.is_dir():
                raise AgentError(f"不是目录：{raw}")
            return resolved
        # 不存在的目录：检查最近的已存在祖先是否在写根内，再创建。
        ancestor = path
        while not ancestor.exists():
            parent = ancestor.parent
            if parent == ancestor:
                raise AgentError(f"无法解析输出目录：{raw}")
            ancestor = parent
        try:
            ancestor_resolved = ancestor.resolve(strict=True)
        except OSError as exc:
            raise AgentError(f"输出目录不可用 {raw}：{exc}") from exc
        if not _within(ancestor_resolved, self.write_roots):
            raise AgentError(f"拒绝写入：{raw} 不在允许写入的目录内")
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise AgentError(f"创建输出目录失败 {raw}：{exc}") from exc
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise AgentError(f"输出目录不可用 {raw}：{exc}") from exc
        if not _within(resolved, self.write_roots):
            raise AgentError(f"拒绝写入：{resolved} 不在允许写入的目录内")
        if not resolved.is_dir():
            raise AgentError(f"不是目录：{raw}")
        return resolved

    def write_dir(self, raw: str | Path) -> Path:
        """校验可写目录：必要时在写根内创建。返回解析后的绝对路径。"""
        if raw is None or not str(raw).strip():
            raise AgentError("输出目录为空")
        text = str(raw).strip()
        return self._ensure_write_dir(Path(text).expanduser(), text)

    def write_file(self, raw: str | Path) -> Path:
        """校验可写文件路径：父目录在写根内；已存在文件需 overwrite；拒绝目录/逃逸。"""
        if raw is None or not str(raw).strip():
            raise AgentError("输出路径为空")
        text = str(raw).strip()
        path = Path(text).expanduser()
        name = path.name
        if not name or name in (".", ".."):
            raise AgentError(f"不是文件路径：{text}")
        parent_raw = path.parent
        parent = self._ensure_write_dir(
            parent_raw if str(parent_raw) else Path("."), str(parent_raw) or "."
        )
        target = parent / name
        if target.exists() or target.is_symlink():
            try:
                real = target.resolve(strict=True)
            except OSError as exc:
                raise AgentError(f"无法访问 {text}：{exc}") from exc
            if not _within(real, self.write_roots):
                raise AgentError(f"拒绝写入：{text} 指向允许写入的目录之外")
            if real.is_dir():
                raise AgentError(f"目标是目录：{text}")
            if not self.overwrite:
                raise AgentError(
                    f"文件已存在（加 --overwrite 或 overwrite=true 才覆盖）：{real}"
                )
            return real
        resolved_target = target.resolve(strict=False)
        if not _within(resolved_target, self.write_roots):
            raise AgentError(f"拒绝写入：{resolved_target} 不在允许写入的目录内")
        return resolved_target

    def ensure_dir_usable(self, directory: str | Path) -> None:
        """批量产物目录保护：不允许覆盖时要求目录为空（引擎会直接覆盖同名文件）。"""
        if self.overwrite:
            return
        directory = Path(directory)
        try:
            non_empty = next(directory.iterdir(), None) is not None
        except OSError as exc:
            raise AgentError(f"读取输出目录失败 {directory}：{exc}") from exc
        if non_empty:
            raise AgentError(
                f"输出目录非空（加 --overwrite 或 overwrite=true 才允许覆盖）：{directory}"
            )

    def ensure_batch_dir_safe(self, directory: str | Path) -> None:
        """批量导出（0.png、1.png…）前检查目录内已有条目：拒绝指向写根之外的符号链接。

        ensure_dir_usable 在 overwrite=True 时会放行非空目录，而引擎 save_all 只拼
        路径就写文件，会跟随目录内已有的符号链接写到 --allow-write 之外。
        """
        if self.write_roots is None:
            return
        directory = Path(directory)
        try:
            entries = list(directory.iterdir())
        except OSError as exc:
            raise AgentError(f"读取输出目录失败 {directory}：{exc}") from exc
        for entry in entries:
            if not entry.is_symlink():
                continue
            try:
                real = entry.resolve(strict=True)
            except OSError as exc:
                raise AgentError(f"拒绝写入：输出目录内 {entry.name} 是无效的符号链接：{exc}") from exc
            if not _within(real, self.write_roots):
                raise AgentError(
                    f"拒绝写入：输出目录内 {entry.name} 指向允许写入的目录之外"
                )


# ---------------------------------------------------------------------------
# 参数解析 / 校验
# ---------------------------------------------------------------------------
_PARAM_KEYS = {
    f.name for f in dataclasses.fields(HandwritingParams) if not f.name.startswith("_")
} | {"color"}


def parse_params_data(data: Any) -> tuple[HandwritingParams, list[str]]:
    """从 snake_case JSON 对象构造 HandwritingParams；返回 (params, warnings)。"""
    if not isinstance(data, dict):
        raise AgentError("params 必须是 JSON 对象（与 HandwritingParams 同构）")
    unknown = sorted(str(key) for key in data if key not in _PARAM_KEYS)
    warnings = [f"params 包含未知字段（已忽略）：{', '.join(unknown)}"] if unknown else []
    try:
        params = HandwritingParams.from_dict(data)
    except HandwritingParams.ValidationError as exc:
        raise AgentError(f"参数错误：{exc}") from exc
    except (TypeError, ValueError, KeyError) as exc:
        raise AgentError(f"params 解析失败：{exc}") from exc
    return params, warnings


def normalized_params(params: HandwritingParams) -> dict[str, Any]:
    """规范化后的完整参数（含默认值，snake_case，额外带 color 十六进制）。"""
    data = params.to_dict()
    # to_dict()/asdict() 会把类常量（_FIELD_ORDER_18 等）也带出来；它们不是参数。
    data = {key: value for key, value in data.items() if not key.startswith("_")}
    data["color"] = params.color
    return data


def _has_main_text(params: HandwritingParams) -> bool:
    if params.text.strip():
        return True
    for para in params.paragraphs or []:
        if para.plain_text().strip() or para.text.strip():
            return True
    return False


def _has_region_text(region: TextRegion) -> bool:
    if region.text.strip():
        return True
    return bool(
        region.paragraphs
        and any(p.plain_text().strip() or p.text.strip() for p in region.paragraphs),
    )


def _has_any_content(params: HandwritingParams) -> bool:
    return _has_main_text(params) or any(
        _has_region_text(region) for region in (params.regions or [])
    )


def iter_params_files(params: HandwritingParams) -> list[tuple[str, str]]:
    """列出参数里所有会被引擎打开的文件路径（标签, 路径）。"""
    items: list[tuple[str, str]] = []

    def add(label: str, value: Any) -> None:
        if isinstance(value, str) and value.strip():
            items.append((label, value))

    add("font_path", params.font_path)
    add("background_path", params.background_path)
    for i, page in enumerate(params.background_pages or []):
        add(f"background_pages[{i}]", page)
    if params.sdt_enabled:
        add("sdt_pack_path", params.sdt_pack_path)
    for role in params.roles or []:
        add(f"role {role.id} font_path", role.font_path)
    for i, region in enumerate(params.regions or []):
        add(f"region {i} font_path", region.font_path)
        for pi, para in enumerate(region.paragraphs or []):
            for ri, run in enumerate(para.runs or []):
                add(f"region {i} paragraph {pi} run {ri} font_file", run.font_file)
    for pi, para in enumerate(params.paragraphs or []):
        for ri, run in enumerate(para.runs or []):
            add(f"paragraph {pi} run {ri} font_file", run.font_file)
    return items


def check_params_files(policy: FilePolicy, params: HandwritingParams) -> list[str]:
    """校验参数引用的字体 / 背景 / 角色字体 / 区域字体 / run 字体都在允许读根内。"""
    errors: list[str] = []
    for label, raw in iter_params_files(params):
        try:
            policy.read_path(raw)
        except AgentError as exc:
            errors.append(f"{label}：{exc}")
    return errors


def validate_params(
    params: HandwritingParams,
    *,
    policy: FilePolicy | None = None,
    warnings: Iterable[str] | None = None,
    require_text: bool = False,
) -> dict[str, Any]:
    """校验参数并返回结构化结果 {"ok", "errors", "warnings"}。"""
    all_warnings = list(warnings or [])
    errors: list[str] = []
    try:
        params.validate(require_text=require_text)
    except HandwritingParams.ValidationError as exc:
        errors.append(str(exc))
    except Exception as exc:  # noqa: BLE001 - 畸形参数也转为结构化错误
        errors.append(f"参数错误：{exc}")
    if not _has_any_content(params):
        all_warnings.append(
            "没有可渲染的文本/段落/区域内容（仅校验排版参数；纯背景预览可用）"
        )
    if params.regions:
        empty = [str(i) for i, region in enumerate(params.regions) if not _has_region_text(region)]
        if empty:
            all_warnings.append(f"区域 {', '.join(empty)} 没有文字内容，不会参与渲染")
    if policy is not None:
        for err in check_params_files(policy, params):
            # 越界一律报告；文件缺失类错误只在尚无错误时补充，避免与 validate 重复。
            if "拒绝读取" in err or not errors:
                if err not in errors:
                    errors.append(err)
    return {"ok": not errors, "errors": errors, "warnings": all_warnings}


def _prepare_params(
    policy: FilePolicy, params_data: Any
) -> tuple[HandwritingParams, list[str]]:
    params, warnings = parse_params_data(params_data)
    result = validate_params(params, policy=policy, warnings=warnings, require_text=False)
    if not result["ok"]:
        raise AgentError("参数错误：\n" + "\n".join(result["errors"]))
    return params, result["warnings"]


def _check_seed(seed: Any) -> int:
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise AgentError("seed 需要非负整数")
    return seed


# ---------------------------------------------------------------------------
# 能力说明
# ---------------------------------------------------------------------------
OPERATION_NAMES: tuple[str, ...] = (
    "capabilities",
    "validate_params",
    "render_preview",
    "export_png",
    "export_pdf",
    "measure_regions",
    "list_fonts",
    "detect_grid",
)


def capabilities() -> dict[str, Any]:
    """接口能力说明（MCP capabilities 工具 / CLI capabilities 子命令共用）。"""
    system = platform.system().lower()
    platform_name = "macos" if system == "darwin" else system
    arch = platform.machine().lower()
    if arch in ("amd64", "x86_64"):
        arch = "x86_64"
    elif arch in ("aarch64", "arm64"):
        arch = "aarch64"
    return {
        "name": "handwrite-sim-agent",
        "version": __version__,
        "protocols": ["mcp-stdio", "cli"],
        "platform": platform_name or "unknown",
        "arch": arch or "unknown",
        "operations": list(OPERATION_NAMES),
        "notes": [
            "参数引用的文件读写都受 --allow-read / --allow-write 根目录限制（MCP 默认当前工作目录；CLI 默认不限制，可用显式参数收窄）；"
            "list_fonts 只读列出随应用分发的内置资产字体，系统字体仅在读根内时列出",
            "默认不覆盖已有文件（需显式 --overwrite 或 overwrite=true）；批量导出还要求输出目录为空",
            "参数 JSON 使用 snake_case，与 HandwritingParams 同构",
            "渲染、导出与测量复用现有 FastEngine，不复制笔迹/排版/渲染逻辑",
            "measure_regions 通过引擎实际排版测量区域所需高度与主文本/文档所需页高（px）",
        ],
    }


# ---------------------------------------------------------------------------
# 渲染 / 导出
# ---------------------------------------------------------------------------
def _is_cancelled(cancel_check: Callable[[], bool] | None) -> bool:
    return bool(cancel_check is not None and cancel_check())


def render_preview(
    policy: FilePolicy,
    params_data: Any,
    out_dir: str,
    *,
    seed: int = 0,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """渲染第一页预览 PNG 到 out_dir/preview-{seed}-0.png。"""
    _check_seed(seed)
    params, warnings = _prepare_params(policy, params_data)
    if _is_cancelled(cancel_check):
        raise AgentError("操作已取消")
    out = policy.write_dir(out_dir)
    target = policy.write_file(str(out / f"preview-{seed}-0.png"))
    try:
        image = HandwritingEngine(seed=seed).render_preview(params)
        if _is_cancelled(cancel_check):
            raise AgentError("操作已取消")
        image.convert("RGB").save(target)
    except HandwritingParams.ValidationError as exc:
        raise AgentError(f"参数错误：{exc}") from exc
    except AgentError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AgentError(f"渲染预览失败：{exc}") from exc
    return {
        "pages": [
            {"path": str(target), "width": int(image.width), "height": int(image.height)}
        ],
        "warnings": warnings,
    }


def export_png(
    policy: FilePolicy,
    params_data: Any,
    out_dir: str,
    *,
    seed: int = 0,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """全分辨率导出 PNG（0.png、1.png…）到 out_dir（默认要求目录为空）。"""
    _check_seed(seed)
    params, warnings = _prepare_params(policy, params_data)
    if _is_cancelled(cancel_check):
        raise AgentError("操作已取消")
    out = policy.write_dir(out_dir)
    policy.ensure_dir_usable(out)
    policy.ensure_batch_dir_safe(out)
    try:
        files = HandwritingEngine(seed=seed).save_all(
            params, out, cancel_check=cancel_check
        )
    except InterruptedError as exc:
        raise AgentError("操作已取消") from exc
    except HandwritingParams.ValidationError as exc:
        raise AgentError(f"参数错误：{exc}") from exc
    except AgentError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AgentError(f"导出 PNG 失败：{exc}") from exc
    return {"files": [str(Path(f).resolve()) for f in files], "warnings": warnings}


def export_pdf(
    policy: FilePolicy,
    params_data: Any,
    out_path: str,
    *,
    seed: int = 0,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """导出位图层 PDF 到 out_path（默认不覆盖已有文件）。"""
    _check_seed(seed)
    params, warnings = _prepare_params(policy, params_data)
    if _is_cancelled(cancel_check):
        raise AgentError("操作已取消")
    target = policy.write_file(out_path)
    try:
        written = HandwritingEngine(seed=seed).save_pdf(
            params, target, cancel_check=cancel_check
        )
    except InterruptedError as exc:
        raise AgentError("操作已取消") from exc
    except HandwritingParams.ValidationError as exc:
        raise AgentError(f"参数错误：{exc}") from exc
    except AgentError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AgentError(f"导出 PDF 失败：{exc}") from exc
    return {"path": str(Path(written).resolve()), "warnings": warnings}


# ---------------------------------------------------------------------------
# 网格识别
# ---------------------------------------------------------------------------
def detect_grid(policy: FilePolicy, background_path: str) -> dict[str, Any] | None:
    """识别背景稿纸格子；没有方格时返回 None（不是错误）。"""
    path = policy.read_path(background_path)
    try:
        detection = _detect_grid_core(path)
    except Exception as exc:  # noqa: BLE001
        raise AgentError(
            f"识别格子失败：{exc}；请更换可读的背景图片或手动填写格子参数。"
        ) from exc
    if detection is None:
        return None
    grid = detection.grid
    return {
        "x0": grid.x0,
        "y0": grid.y0,
        "cell_w": grid.cell_w,
        "row_step": grid.row_step,
        "cell_h": grid.cell_h,
        "cols": grid.cols,
        "rows": grid.rows,
        "center": grid.center,
        "vertical_lines": detection.vertical_lines,
        "horizontal_lines": detection.horizontal_lines,
        "confidence": detection.confidence,
        "image_size": list(detection.image_size),
    }


# ---------------------------------------------------------------------------
# 字体列表
# ---------------------------------------------------------------------------
_FONT_EXTS = {".ttf", ".ttc", ".otf"}


def list_fonts(policy: FilePolicy | None = None) -> dict[str, Any]:
    """列出系统字体与资产目录（assets/、fonts/）内的字体；受读根策略过滤。"""
    fonts: list[dict[str, str]] = []
    seen: set[str] = set()
    for name, path in list_system_fonts():
        if not path or not str(path).strip():
            continue
        try:
            resolved = Path(path).resolve()
        except OSError:
            resolved = Path(path)
        if policy is not None and not _within(resolved, policy.read_roots):
            continue
        key = str(resolved).lower()
        if key in seen:
            continue
        seen.add(key)
        fonts.append({"name": str(name), "path": str(resolved), "source": "system"})
    root = Path(assets_root())
    for base in (root / "assets", root / "fonts"):
        if not base.is_dir():
            continue
        try:
            candidates = sorted(
                p
                for p in base.rglob("*")
                if p.is_file() and p.suffix.lower() in _FONT_EXTS
            )
        except OSError:
            continue
        for p in candidates:
            try:
                resolved = p.resolve()
            except OSError:
                resolved = p
            key = str(resolved).lower()
            if key in seen:
                continue
            seen.add(key)
            fonts.append({"name": p.stem, "path": str(resolved), "source": "assets"})
    return {"fonts": fonts, "count": len(fonts)}


# ---------------------------------------------------------------------------
# 预设 / 参数文件加载（CLI 子命令共用）
# ---------------------------------------------------------------------------
def load_preset_file(policy: FilePolicy, path: str) -> tuple[HandwritingParams, list[str]]:
    """按现有预设格式（JSON / 旧版文本）加载参数，并校验预设文件可读。"""
    resolved = policy.read_path(path)
    try:
        params = presets.load(resolved)
    except Exception as exc:  # noqa: BLE001
        raise AgentError(f"读取预设失败：{exc}") from exc
    return params, []


def load_params_arg(policy: FilePolicy, value: str) -> tuple[HandwritingParams, list[str]]:
    """解析 --params：内联 JSON 字符串，或 JSON 文件路径（支持预设包装 {"params": ...}）。"""
    if value is None or not str(value).strip():
        raise AgentError("--params 不能为空")
    text = str(value).strip()
    if text.startswith("{") or text.startswith("["):
        raw_text = text
    else:
        resolved = policy.read_path(text)
        try:
            raw_text = resolved.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise AgentError(f"读取参数文件失败 {text}：{exc}") from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise AgentError(f"参数不是合法 JSON：{exc}") from exc
    if (
        isinstance(data, dict)
        and isinstance(data.get("params"), dict)
        and set(data) <= {"params", "version"}
    ):
        data = data["params"]
    return parse_params_data(data)


# ---------------------------------------------------------------------------
# 测量：复用引擎真实排版计算区域所需高度 / 主文本所需页高
# ---------------------------------------------------------------------------
def _first_background_size(params: HandwritingParams) -> tuple[int, int]:
    path = params.background_pages[0] if params.background_pages else params.background_path
    try:
        with Image.open(path) as image:
            return int(image.size[0]), int(image.size[1])
    except Exception as exc:  # noqa: BLE001
        raise AgentError(f"无法读取背景图片 {path}：{exc}") from exc


def _last_ink_row(mask: np.ndarray) -> int:
    if mask.size == 0:
        return -1
    rows = np.nonzero(mask.any(axis=1))[0]
    return int(rows[-1]) if rows.size else -1


def _layout_region_at(
    engine: FastEngine,
    rp: HandwritingParams,
    region: TextRegion,
    rw: int,
    height: int,
    rand_seed: str,
) -> tuple[np.ndarray, bool]:
    """在 rw×height 画布上按区域渲染路径排版，返回 (首页掩码, 内容是否完整落在单页)。"""
    rand = random.Random(rand_seed)
    if rp.paragraphs:
        if engine._is_mixed(rp):
            pages = list(
                engine._paragraph_page_masks_mixed(rp, rw, height, rand=rand, sdt=None)
            )
            complete = len(pages) <= 1
            first = pages[0] if pages else {}
            union = None
            for layer in first.values():
                union = layer.copy() if union is None else np.maximum(union, layer)
            if union is None:
                union = np.zeros((height, rw), dtype=np.uint8)
            return union, complete
        pages = list(engine._paragraph_page_masks(rp, rw, height, rand=rand, sdt=None))
        complete = len(pages) <= 1
        first = pages[0] if pages else np.zeros((height, rw), dtype=np.uint8)
        return first, complete
    mask, consumed = _layout_text(
        rp, rand, region.text, 0, rw, height, force_first_line=True, sdt=None
    )
    return mask, consumed >= len(region.text)


def _measure_region_needed(
    engine: FastEngine,
    rp: HandwritingParams,
    region: TextRegion,
    rw: int,
    rh: int,
    seed: int,
    index: int,
) -> tuple[int, bool]:
    """测量区域完整内容所需的最小区域高度（px，区域自身坐标系）。"""
    rand_seed = f"{seed}|region{index}"
    height = max(int(rh) * 4, int(rp.font_size) * 4, 64)
    cap = 200_000
    max_pixels = 80_000_000
    truncated = False
    while True:
        if rw * height > max_pixels and height > 64:
            height = max(64, max_pixels // max(rw, 1))
            truncated = True
        mask, complete = _layout_region_at(engine, rp, region, rw, height, rand_seed)
        if complete:
            break
        if height >= cap or truncated:
            truncated = True
            break
        height = min(cap, height * 2)
    last = _last_ink_row(mask)
    needed = last + 1 if last >= 0 else 0
    if not complete:
        needed = max(needed, height)
    return needed, not truncated and complete


def _main_text_mode(params: HandwritingParams) -> str:
    if not _has_main_text(params):
        return "none"
    if params.grid is not None:
        return "grid"
    if params.paragraphs:
        return "paragraphs"
    return "text"


def _doc_layout_at(
    engine: FastEngine,
    params: HandwritingParams,
    page_w: int,
    height: int,
    seed: int,
    mode: str,
) -> tuple[np.ndarray, bool]:
    rand = random.Random(seed)
    if mode == "text":
        mask, consumed = _layout_text(
            params, rand, params.text, 0, page_w, height, force_first_line=False, sdt=None
        )
        return mask, consumed >= len(params.text)
    if engine._is_mixed(params):
        pages = list(
            engine._paragraph_page_masks_mixed(params, page_w, height, rand=rand, sdt=None)
        )
        complete = len(pages) <= 1
        first = pages[0] if pages else {}
        union = None
        for layer in first.values():
            union = layer.copy() if union is None else np.maximum(union, layer)
        if union is None:
            union = np.zeros((height, page_w), dtype=np.uint8)
        return union, complete
    pages = list(engine._paragraph_page_masks(params, page_w, height, rand=rand, sdt=None))
    complete = len(pages) <= 1
    first = pages[0] if pages else np.zeros((height, page_w), dtype=np.uint8)
    return first, complete


def _count_document_pages(
    engine: FastEngine, params: HandwritingParams, page_w: int, page_h: int, seed: int, mode: str
) -> int:
    if mode == "text":
        rand = random.Random(seed)
        start = 0
        pages = 0
        while True:
            _, start = _layout_text(
                params,
                rand,
                params.text,
                start,
                page_w,
                page_h,
                force_first_line=False,
                sdt=None,
                page_index=pages,
            )
            pages += 1
            if start >= len(params.text) or pages >= 5000:
                break
        return pages
    rand = random.Random(seed)
    if engine._is_mixed(params):
        return sum(
            1
            for _ in engine._paragraph_page_masks_mixed(
                params, page_w, page_h, rand=rand, sdt=None
            )
        )
    return sum(
        1 for _ in engine._paragraph_page_masks(params, page_w, page_h, rand=rand, sdt=None)
    )


def _measure_document(
    engine: FastEngine, params: HandwritingParams, page_w: int, page_h: int, seed: int
) -> dict[str, Any]:
    """测量主文本 / 段落文档在当前页宽下完整排在一页所需的最小页高（px）。"""
    mode = _main_text_mode(params)
    base: dict[str, Any] = {"mode": mode, "page_width": page_w, "page_height": page_h}
    if mode == "none":
        return {**base, "needed_height": 0, "fits": True, "pages": 0, "truncated": False}
    if mode == "grid":
        # 引擎在逐页格子容量校验失败时抛 ValidationError；不能吞掉后谎报
        # 单页可容纳（调用方会把它转成 isError / 非零退出码）。
        pages = sum(1 for _ in engine._grid_main_page_masks(params, page_w, page_h))
        pages = max(1, pages)
        return {
            **base,
            "needed_height": page_h * pages,
            "fits": pages <= 1,
            "pages": pages,
            "truncated": False,
        }
    cap = 200_000
    max_pixels = 80_000_000
    height = max(64, int(page_h))
    tall_mask, complete = _doc_layout_at(engine, params, page_w, height, seed, mode)
    last_ink = _last_ink_row(tall_mask)
    while (not complete or height <= last_ink) and height < cap and page_w * height < max_pixels:
        height = min(cap, height * 2)
        tall_mask, complete = _doc_layout_at(engine, params, page_w, height, seed, mode)
        last_ink = _last_ink_row(tall_mask)
    truncated = not complete or height <= last_ink
    if truncated:
        pages = _count_document_pages(engine, params, page_w, page_h, seed, mode)
        return {
            **base,
            "needed_height": max(height, last_ink + 1),
            "fits": False,
            "pages": pages,
            "truncated": True,
        }

    def fits(h: int) -> bool:
        if h <= last_ink:
            return False
        _, ok = _doc_layout_at(engine, params, page_w, h, seed, mode)
        return ok

    hi = page_h if fits(page_h) else max(page_h * 2, last_ink + 2, 64)
    while not fits(hi) and hi < cap and page_w * hi < max_pixels:
        hi = min(cap, hi * 2)
    if not fits(hi):
        pages = _count_document_pages(engine, params, page_w, page_h, seed, mode)
        return {**base, "needed_height": hi, "fits": False, "pages": pages, "truncated": True}
    lo = 1
    while lo < hi:
        mid = (lo + hi) // 2
        if fits(mid):
            hi = mid
        else:
            lo = mid + 1
    needed = lo
    pages = _count_document_pages(engine, params, page_w, page_h, seed, mode)
    return {
        **base,
        "needed_height": int(needed),
        "fits": needed <= page_h,
        "pages": int(pages),
        "truncated": False,
    }


def measure_params(
    policy: FilePolicy,
    params: HandwritingParams,
    *,
    seed: int = 0,
    warnings: Iterable[str] | None = None,
) -> dict[str, Any]:
    """测量 regions 所需高度与主文本/文档排版高度，输出 JSON 可序列化结果。"""
    _check_seed(seed)
    result = validate_params(params, policy=policy, warnings=warnings, require_text=False)
    if not result["ok"]:
        raise AgentError("参数错误：\n" + "\n".join(result["errors"]))
    page_w, page_h = _first_background_size(params)
    engine = FastEngine(seed=seed)
    regions_out: list[dict[str, Any]] = []
    for index, region in enumerate(params.regions or []):
        ox = max(0, min(int(region.x), page_w - 1))
        oy = max(0, min(int(region.y), page_h - 1))
        rw = max(1, min(int(region.w), page_w - ox))
        rh = max(1, min(int(region.h), page_h - oy))
        has_text = _has_region_text(region)
        if has_text:
            rp = engine._region_params(params, region)
            needed, complete = _measure_region_needed(engine, rp, region, rw, rh, seed, index)
        else:
            needed, complete = 0, True
        regions_out.append(
            {
                "index": index,
                "x": int(region.x),
                "y": int(region.y),
                "w": int(region.w),
                "h": int(region.h),
                "effective_w": rw,
                "effective_h": rh,
                "has_text": has_text,
                "needed_h": int(needed),
                "fits": needed <= rh,
                "truncated": not complete,
            }
        )
    try:
        document = _measure_document(engine, params, page_w, page_h, seed)
    except HandwritingParams.ValidationError as exc:
        raise AgentError(f"参数错误：{exc}") from exc
    return {
        "ok": True,
        "seed": seed,
        "page_width": page_w,
        "page_height": page_h,
        "regions": regions_out,
        "document": document,
        "warnings": result["warnings"],
    }


def measure(
    policy: FilePolicy, params_data: Any, *, seed: int = 0
) -> dict[str, Any]:
    """解析 snake_case 参数 JSON 并测量（MCP measure_regions 入口）。"""
    _check_seed(seed)
    params, warnings = parse_params_data(params_data)
    return measure_params(policy, params, seed=seed, warnings=warnings)


__all__ = [
    "AgentError",
    "FilePolicy",
    "OPERATION_NAMES",
    "capabilities",
    "check_params_files",
    "detect_grid",
    "export_pdf",
    "export_png",
    "iter_params_files",
    "list_fonts",
    "load_params_arg",
    "load_preset_file",
    "measure",
    "measure_params",
    "normalized_params",
    "parse_params_data",
    "render_preview",
    "validate_params",
]
