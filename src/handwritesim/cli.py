"""命令行入口：批量手写生成 + Agent 子命令。

示例：
    handwrite-cli "你好世界" --font C:/Windows/Fonts/msyh.ttc --out output
    handwrite-cli "多页文本" --font f.ttf --background bg.png --font-size 40
    handwrite-cli "多页文本" --font f.ttf --background bg.png --pdf output.pdf
    handwrite-cli --preset preset.json "文本" --out output --overwrite

Agent 子命令（独立于默认生成用法；默认生成仍以文本位置参数开头）：
    handwrite-cli capabilities
    handwrite-cli validate --preset preset.json
    handwrite-cli measure --params '{"font_path": "...", "background_path": "...", "regions": [...]}'
    handwrite-cli list-fonts --json
    handwrite-cli detect-grid --background paper.webp --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

from . import agent_ops
from .agent_ops import AgentError, FilePolicy, check_params_files
from .core.engine import HandwritingEngine
from .core.models import HandwritingParams
from .core import presets
from .core.docx_io import load_paragraphs
from .core.markdown_io import load_markdown
from .param_spec import PARAM_FIELDS, add_cli_arguments, apply_cli_args


# 仅属于默认生成模式的选项：首参数是子命令名但出现这些选项时，仍按默认生成处理，
# 保证 `handwrite-cli capabilities --font f --out o` 之类调用继续生成文本。
_GENERATION_ONLY_FLAGS = frozenset(
    {
        "--docx",
        "--markdown",
        "--font",
        "--background",
        "--width",
        "--height",
        "--out",
        "--save-preset",
        "--preview-only",
        "--pdf",
    }
    | {spec.flag for spec in PARAM_FIELDS}
)
_AGENT_SUBCOMMANDS = ("capabilities", "validate", "measure", "list-fonts")


def _add_policy_arguments(parser: argparse.ArgumentParser) -> None:
    """新子命令通用文件策略 / JSON 选项。"""
    parser.add_argument(
        "--allow-read",
        action="append",
        default=None,
        metavar="DIR",
        help="允许读取的根目录（可重复；缺省不限制）",
    )
    parser.add_argument(
        "--allow-write",
        action="append",
        default=None,
        metavar="DIR",
        help="允许写入的根目录（可重复；缺省不限制；校验/测量不写入文件）",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="允许覆盖已有文件/非空输出目录（默认拒绝）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 输出（新子命令默认即 JSON，保留此开关便于统一调用）",
    )


def _resolve_subcommand(argv: list[str]) -> str | None:
    """判断首参数是否应作为独立子命令执行；默认生成用法返回 None。"""
    if not argv:
        return None
    name = argv[0]
    if name == "detect-grid":
        return name
    if name not in _AGENT_SUBCOMMANDS:
        return None
    for token in argv[1:]:
        if token == "--":
            break
        flag = token.split("=", 1)[0]
        if flag in _GENERATION_ONLY_FLAGS:
            return None
        # capabilities / list-fonts 本身不接受 --preset：旧版“正文恰好是子命令名 +
        # 预设提供字体/背景”的调用仍按默认生成处理；validate/measure 的 --preset 才是子命令参数。
        if flag == "--preset" and name in ("capabilities", "list-fonts"):
            return None
    return name


def _detect_grid_cli(argv: list[str]) -> int:
    """``handwrite-cli detect-grid --background <纸张> [--json]``。"""
    parser = argparse.ArgumentParser(
        prog="handwrite-cli detect-grid",
        description="从稿纸背景识别等距格子并输出 GridLayout 参数",
    )
    parser.add_argument("--background", required=True, help="纸张背景图片路径")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出（含识别线数与置信度）")
    parser.add_argument(
        "--allow-read", action="append", default=None, metavar="DIR",
        help="允许读取的根目录（可重复；缺省不限制）",
    )
    parser.add_argument(
        "--allow-write", action="append", default=None, metavar="DIR",
        help="兼容通用参数（detect-grid 不写入文件）",
    )
    parser.add_argument("--overwrite", action="store_true", help="兼容通用参数（detect-grid 不写入文件）")
    args = parser.parse_args(argv)
    path = Path(args.background)
    if not path.is_file():
        print(f"错误：背景图片不存在：{path}", file=sys.stderr)
        return 2
    try:
        # detect-grid 只读：忽略 --allow-write，不创建写根目录。
        policy = FilePolicy(args.allow_read, None, overwrite=args.overwrite)
    except AgentError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    try:
        detection = agent_ops.detect_grid(policy, str(path))
    except AgentError as exc:
        message = str(exc)
        if "拒绝读取" in message:
            print(f"错误：{message}", file=sys.stderr)
            return 2
        print(message, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"识别格子失败：{exc}；请更换可读的背景图片或手动填写格子参数。", file=sys.stderr)
        return 1
    if detection is None:
        print("未识别到等距稿纸格子（可能是纯白纸、横线信纸或横线不等距）；请手动填写格子参数。", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(detection, ensure_ascii=False))
    else:
        image_size = detection["image_size"]
        print(f"图像尺寸：{image_size[0]}×{image_size[1]} px")
        print(
            f"格子：起点=({detection['x0']:.2f}, {detection['y0']:.2f}) "
            f"格宽={detection['cell_w']:.2f} "
            f"格高={detection['cell_h']:.2f} 行步进={detection['row_step']:.2f}"
        )
        print(
            f"行列：{detection['cols']} 列 × {detection['rows']} 行；"
            f"识别线数：竖 {detection['vertical_lines']} / 横 {detection['horizontal_lines']}；"
            f"置信度 {detection['confidence']:.2f}"
        )
    return 0


def _capabilities_cli(argv: list[str]) -> int:
    """``handwrite-cli capabilities``：输出接口能力 JSON。"""
    parser = argparse.ArgumentParser(
        prog="handwrite-cli capabilities",
        description="输出接口能力 JSON（name/version/protocols/operations/notes）",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出（默认即 JSON）")
    parser.add_argument("--allow-read", action="append", default=None, metavar="DIR", help="兼容通用参数（本命令不读取文件）")
    parser.add_argument("--allow-write", action="append", default=None, metavar="DIR", help="兼容通用参数（本命令不写入文件）")
    parser.add_argument("--overwrite", action="store_true", help="兼容通用参数（本命令不写入文件）")
    parser.parse_args(argv)
    print(json.dumps(agent_ops.capabilities(), ensure_ascii=False, indent=2))
    return 0


def _list_fonts_cli(argv: list[str]) -> int:
    """``handwrite-cli list-fonts [--json]``：列出系统字体与资产字体。"""
    parser = argparse.ArgumentParser(
        prog="handwrite-cli list-fonts",
        description="列出可用字体（系统字体 + assets/fonts 资产字体）",
    )
    _add_policy_arguments(parser)
    args = parser.parse_args(argv)
    try:
        policy = FilePolicy(args.allow_read, None, overwrite=args.overwrite)
        result = agent_ops.list_fonts(policy)
    except AgentError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"列出字体失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        fonts = result["fonts"]
        for item in fonts:
            print(f"[{item['source']}] {item['name']}\t{item['path']}")
        system_count = sum(1 for item in fonts if item["source"] == "system")
        asset_count = sum(1 for item in fonts if item["source"] == "assets")
        print(f"共 {len(fonts)} 个字体（系统 {system_count}，资产 {asset_count}）")
    return 0


def _validate_cli(argv: list[str]) -> int:
    """``handwrite-cli validate --preset P | --params JSON``：结构化 JSON，退出码 0/2。"""
    parser = argparse.ArgumentParser(
        prog="handwrite-cli validate",
        description="校验预设或 snake_case 参数 JSON，输出 {ok, errors, warnings}；校验失败退出码 2",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--preset", help="预设文件路径（.json / 旧版 .txt）")
    group.add_argument("--params", help="参数 JSON（内联字符串或 .json 文件路径，与 HandwritingParams/预设同构）")
    _add_policy_arguments(parser)
    args = parser.parse_args(argv)

    def finish(result: dict) -> int:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["ok"]:
            for err in result["errors"]:
                print(f"错误：{err}", file=sys.stderr)
            return 2
        return 0

    try:
        # 校验只读文件：忽略 --allow-write，避免在只读命令里创建写根目录。
        policy = FilePolicy(args.allow_read, None, overwrite=args.overwrite)
        if args.preset:
            params, warnings = agent_ops.load_preset_file(policy, args.preset)
        else:
            params, warnings = agent_ops.load_params_arg(policy, args.params)
    except AgentError as exc:
        return finish({"ok": False, "errors": [str(exc)], "warnings": []})
    except Exception as exc:  # noqa: BLE001
        return finish({"ok": False, "errors": [f"校验失败：{exc}"], "warnings": []})
    result = agent_ops.validate_params(params, policy=policy, warnings=warnings, require_text=False)
    return finish(result)


def _measure_cli(argv: list[str]) -> int:
    """``handwrite-cli measure --preset P | --params JSON``：输出测量 JSON。"""
    parser = argparse.ArgumentParser(
        prog="handwrite-cli measure",
        description="复用引擎排版测量 regions 所需高度与主文本/文档所需页高（px，JSON 输出）",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--preset", help="预设文件路径（.json / 旧版 .txt；JSON 可含 regions/text）")
    group.add_argument("--params", help="参数 JSON（内联字符串或 .json 文件路径，可含 regions）")
    parser.add_argument("--seed", type=int, default=0, help="随机种子（默认 0）")
    _add_policy_arguments(parser)
    args = parser.parse_args(argv)
    try:
        # 测量只读文件：忽略 --allow-write，避免在只读命令里创建写根目录。
        policy = FilePolicy(args.allow_read, None, overwrite=args.overwrite)
        if args.preset:
            params, warnings = agent_ops.load_preset_file(policy, args.preset)
        else:
            params, warnings = agent_ops.load_params_arg(policy, args.params)
        result = agent_ops.measure_params(policy, params, seed=args.seed, warnings=warnings)
    except AgentError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"测量失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="handwrite-cli",
        description="基于 handright 的手写体生成命令行工具",
        epilog=(
            "默认不覆盖已有文件 / 非空输出目录：重复导出请加 --overwrite；"
            "可用 --allow-read / --allow-write 限制可访问目录。"
        ),
    )
    parser.add_argument("text", nargs="?", default="", help="要处理的手写文本")
    parser.add_argument("--docx", default="", help="导入 docx 文件（解析对齐与首行缩进）")
    parser.add_argument("--markdown", default="", help="导入 Markdown 文件（公式保留源码并提示）")
    parser.add_argument("--font", default=None, help="字体文件路径 (.ttf/.ttc)")
    parser.add_argument("--background", default=None, help="背景图片路径（未指定且无预设时使用纯白背景）")
    parser.add_argument("--width", type=int, default=800, help="背景为纯白时宽度")
    parser.add_argument("--height", type=int, default=1200, help="背景为纯白时高度")
    parser.add_argument("--out", default="output", help="输出目录")
    parser.add_argument("--preset", default="", help="载入预设文件 (.json/.txt)")
    parser.add_argument("--save-preset", default="", help="生成后保存当前参数为预设 (.json)")
    parser.add_argument("--preview-only", action="store_true", help="仅预览第一张并保存")
    parser.add_argument("--pdf", default="", help="导出 PDF 到指定文件（替代图片导出）")
    # Agent 安全参数：默认生成入口仍兼容这些选项，但用 SUPPRESS 隐藏，保证
    # `handwrite-cli --help` 的顶层参数集合 / 顺序与旧版完全一致
    # （tests/test_param_spec.py::LEGACY_FLAG_ORDER 守护）；新子命令各自公开帮助。
    parser.add_argument(
        "--allow-read", action="append", default=None, metavar="DIR",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--allow-write", action="append", default=None, metavar="DIR",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--overwrite", action="store_true",
        help=argparse.SUPPRESS,
    )

    # 排版 / 扰动 / 颜色 / 抗锯齿开关 / 写错字：参数定义与 GUI 共用同一份 spec
    # （param_spec.PARAM_FIELDS），注册顺序即 --help 中的显示顺序。
    add_cli_arguments(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    subcommand = _resolve_subcommand(argv)
    if subcommand == "detect-grid":
        return _detect_grid_cli(list(argv[1:]))
    if subcommand == "capabilities":
        return _capabilities_cli(list(argv[1:]))
    if subcommand == "validate":
        return _validate_cli(list(argv[1:]))
    if subcommand == "measure":
        return _measure_cli(list(argv[1:]))
    if subcommand == "list-fonts":
        return _list_fonts_cli(list(argv[1:]))
    args = _build_parser().parse_args(argv)
    try:
        policy = FilePolicy(args.allow_read, args.allow_write, overwrite=args.overwrite)
    except AgentError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    # 载入预设作为基础参数
    if args.preset:
        if policy.read_roots is not None:
            try:
                policy.read_path(args.preset)
            except AgentError as exc:
                print(f"读取预设失败：{exc}", file=sys.stderr)
                return 2
        try:
            params = presets.load(args.preset)
        except Exception as exc:  # noqa: BLE001
            print(f"读取预设失败：{exc}", file=sys.stderr)
            return 2
    else:
        params = HandwritingParams()

    # 命令行显式覆盖（仅当非 None 时覆盖）：排版 / 扰动 / 颜色 / 错字 / 抗锯齿开关走
    # param_spec（与 GUI 共用同一份字段表；--no-antialias 仅在给出时置 False）。
    if args.font is not None:
        params.font_path = args.font
    apply_cli_args(params, args)

    if args.text:
        params.text = args.text

    # 段落化：优先 docx，其次 Markdown，最后纯文本
    if args.docx:
        if policy.read_roots is not None:
            try:
                policy.read_path(args.docx)
            except AgentError as exc:
                print(f"docx 导入失败：{exc}", file=sys.stderr)
                return 2
        try:
            params.paragraphs = load_paragraphs(args.docx, params.font_size)
        except Exception as exc:  # noqa: BLE001
            print(f"docx 导入失败：{exc}", file=sys.stderr)
            return 2
        if not params.paragraphs:
            print("docx 导入失败：文档没有可导入的正文内容", file=sys.stderr)
            return 2
    elif args.markdown:
        if policy.read_roots is not None:
            try:
                policy.read_path(args.markdown)
            except AgentError as exc:
                print(f"Markdown 导入失败：{exc}", file=sys.stderr)
                return 2
        try:
            imported = load_markdown(args.markdown, params.font_size)
        except Exception as exc:  # noqa: BLE001
            print(f"Markdown 导入失败：{exc}", file=sys.stderr)
            return 2
        params.paragraphs = imported.paragraphs
        for warning in imported.warnings:
            print(f"Markdown 提示：{warning}", file=sys.stderr)
        if not imported.paragraphs:
            # Markdown 已显式指定：空内容不能回落去渲染被忽略的位置参数文本。
            print("Markdown 导入失败：文件没有可导入的正文内容", file=sys.stderr)
            return 2
    elif args.text:
        params.paragraphs = None

    if not args.docx and not args.markdown and not args.text:
        print("错误：未提供文本、docx 或 Markdown（可用位置参数、--docx 或 --markdown）", file=sys.stderr)
        return 2

    if not params.font_path:
        print("错误：未指定字体文件（请使用 --font 或在预设中包含 font_path）", file=sys.stderr)
        return 2
    if not Path(params.font_path).is_file():
        print(f"错误：字体文件不存在：{params.font_path}", file=sys.stderr)
        return 2
    if args.width <= 0 or args.height <= 0:
        print("错误：背景宽度和高度必须为正整数", file=sys.stderr)
        return 2

    # 背景：显式指定 > 预设已有背景 > 生成纯白背景
    if args.background:
        # 格距属于原预设纸张。显式换成另一张背景时与 GUI 一样作废旧格距，
        # 避免把旧格位套到新纸上；同一路径的显式覆盖仍可保留预设格子。
        if params.grid is not None and params.background_path:
            try:
                same_background = (
                    Path(args.background).resolve() == Path(params.background_path).resolve()
                )
            except OSError:
                same_background = args.background == params.background_path
            if not same_background:
                params.grid = None
        params.background_path = args.background

    # 显式 --allow-read 时：参数引用的字体/背景/角色字体/区域字体/run 字体都要在
    # 允许读根内（缺省不限制，保持旧版 CLI 行为）。
    if policy.read_roots is not None:
        file_errors = check_params_files(policy, params)
        if file_errors:
            print("参数错误：" + "\n".join(file_errors), file=sys.stderr)
            return 2

    # 输出目标预检：写入根限制 / 默认不覆盖已有文件 / 批量输出保护。
    out_dir = Path(args.out)
    resolved_out: Path | None = None
    preview_target: Path | None = None
    pdf_target: Path | None = None
    save_preset_target: Path | None = None
    try:
        if args.save_preset:
            save_preset_target = policy.write_file(args.save_preset)
        if args.preview_only:
            preview_target = policy.write_file(str(out_dir / "preview.png"))
            out_dir = preview_target.parent
        elif args.pdf:
            pdf_target = policy.write_file(args.pdf)
            # 自动生成的白纸与 PDF 放在同一目录：只给 --pdf 目录写权限时也能工作
            out_dir = pdf_target.parent
        else:
            resolved_out = policy.write_dir(str(out_dir))
            policy.ensure_dir_usable(resolved_out)
            policy.ensure_batch_dir_safe(resolved_out)
            out_dir = resolved_out
    except AgentError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    generated_bg_path: Path | None = None
    if not params.background_path:
        try:
            bg_target = policy.write_file(str(out_dir / "__background__.png"))
        except AgentError as exc:
            print(f"创建背景失败：{exc}", file=sys.stderr)
            return 2
        try:
            bg = Image.new("RGB", (args.width, args.height), "white")
            bg.save(bg_target)
            generated_bg_path = bg_target
            if params.grid is not None:
                # 自动生成的全新白纸同样不可能继承预设里另一张纸的格距。
                params.grid = None
            params.background_path = str(bg_target)
        except Exception as exc:  # noqa: BLE001
            print(f"创建背景失败：{exc}", file=sys.stderr)
            return 2

    engine = HandwritingEngine()

    def _cleanup_generated_bg() -> None:
        if generated_bg_path is not None:
            try:
                generated_bg_path.unlink(missing_ok=True)
            except OSError:
                pass

    try:
        if args.preview_only:
            assert preview_target is not None
            image = engine.render_preview(params)
            preview_target.parent.mkdir(parents=True, exist_ok=True)
            image.convert("RGB").save(preview_target)
            print(f"预览已保存：{preview_target}")
        elif pdf_target is not None:
            out = engine.save_pdf(params, pdf_target)
            print(f"已导出 PDF：{Path(out).resolve()}")
        else:
            assert resolved_out is not None
            files = engine.save_all(params, resolved_out)
            print(f"已导出 {len(files)} 张图片到：{Path(resolved_out).resolve()}")
            for f in files:
                print(f"  {f}")
    except HandwritingParams.ValidationError as exc:
        _cleanup_generated_bg()
        print(f"参数错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        _cleanup_generated_bg()
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1
    # 自动生成的纯白背景只是本次渲染的临时底图：成功且不保存预设时清理，
    # 避免残留 __background__.png（保存预设时保留，预设里的背景路径仍然有效）
    if generated_bg_path is not None and not args.save_preset:
        _cleanup_generated_bg()
    if save_preset_target is not None:
        try:
            presets.save(save_preset_target, params)
        except Exception as exc:  # noqa: BLE001
            print(f"保存预设失败：{exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
