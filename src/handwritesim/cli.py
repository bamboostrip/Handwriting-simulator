"""命令行入口：批量手写生成。

示例：
    handwrite-cli "你好世界" --font C:/Windows/Fonts/msyh.ttc --out output
    handwrite-cli "多页文本" --font f.ttf --background bg.png --font-size 40
    handwrite-cli "多页文本" --font f.ttf --background bg.png --pdf output.pdf
    handwrite-cli --preset preset.json "文本" --out output
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

from .core.engine import HandwritingEngine
from .core.models import HandwritingParams
from .core import presets
from .core.docx_io import load_paragraphs
from .core.grid import detect_grid
from .core.markdown_io import load_markdown


def _detect_grid_cli(argv: list[str]) -> int:
    """``handwrite-cli detect-grid --background <纸张> [--json]``。"""
    parser = argparse.ArgumentParser(
        prog="handwrite-cli detect-grid",
        description="从稿纸背景识别等距格子并输出 GridLayout 参数",
    )
    parser.add_argument("--background", required=True, help="纸张背景图片路径")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出（含识别线数与置信度）")
    args = parser.parse_args(argv)
    path = Path(args.background)
    if not path.is_file():
        print(f"错误：背景图片不存在：{path}", file=sys.stderr)
        return 2
    try:
        detection = detect_grid(path)
    except Exception as exc:  # noqa: BLE001
        print(f"识别格子失败：{exc}；请更换可读的背景图片或手动填写格子参数。", file=sys.stderr)
        return 1
    if detection is None:
        print("未识别到等距稿纸格子（可能是纯白纸、横线信纸或横线不等距）；请手动填写格子参数。", file=sys.stderr)
        return 1
    grid = detection.grid
    if args.json:
        print(
            json.dumps(
                {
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
                },
                ensure_ascii=False,
            )
        )
    else:
        print(f"图像尺寸：{detection.image_size[0]}×{detection.image_size[1]} px")
        print(
            f"格子：起点=({grid.x0:.2f}, {grid.y0:.2f}) 格宽={grid.cell_w:.2f} "
            f"格高={grid.cell_h:.2f} 行步进={grid.row_step:.2f}"
        )
        print(
            f"行列：{grid.cols} 列 × {grid.rows} 行；"
            f"识别线数：竖 {detection.vertical_lines} / 横 {detection.horizontal_lines}；"
            f"置信度 {detection.confidence:.2f}"
        )
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="handwrite-cli",
        description="基于 handright 的手写体生成命令行工具",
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

    # 排版
    parser.add_argument("--font-size", type=int, default=None)
    parser.add_argument("--word-spacing", type=int, default=None)
    parser.add_argument("--line-spacing", type=int, default=None)
    parser.add_argument("--left-margin", type=int, default=None)
    parser.add_argument("--right-margin", type=int, default=None)
    parser.add_argument("--top-margin", type=int, default=None)
    parser.add_argument("--bottom-margin", type=int, default=None)
    # 扰动
    parser.add_argument("--word-spacing-sigma", type=int, default=None)
    parser.add_argument("--line-spacing-sigma", type=int, default=None)
    parser.add_argument("--font-size-sigma", type=int, default=None)
    parser.add_argument("--perturb-x-sigma", type=int, default=None)
    parser.add_argument("--perturb-y-sigma", type=int, default=None)
    parser.add_argument("--perturb-theta-sigma", type=float, default=None)
    # 颜色
    parser.add_argument("--red", type=int, default=None)
    parser.add_argument("--green", type=int, default=None)
    parser.add_argument("--blue", type=int, default=None)
    # 渲染质量
    parser.add_argument("--no-antialias", action="store_true",
                        help="关闭笔画抗锯齿，回到 1-bit 二值掩码（用于与参考输出做像素比对）")
    # 写错字
    parser.add_argument("--miswrite-rate", type=float, default=None, help="错字率 0~1（默认 0 关闭）")
    parser.add_argument("--miswrite-mode", default=None, choices=["above", "rewrite"],
                        help="重写方式：above=右上方小字重写，rewrite=后文正常位置重写")
    parser.add_argument("--miswrite-style", default=None, choices=["line", "double_line", "slash", "cross"],
                        help="涂改方式：line/double_line/slash/cross")
    return parser


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "detect-grid":
        return _detect_grid_cli(list(argv[1:]))
    args = _build_parser().parse_args(argv)

    # 载入预设作为基础参数
    if args.preset:
        try:
            params = presets.load(args.preset)
        except Exception as exc:  # noqa: BLE001
            print(f"读取预设失败：{exc}", file=sys.stderr)
            return 2
    else:
        params = HandwritingParams()

    # 命令行显式覆盖（仅当非 None 时覆盖）
    explicit = {
        "font_path": args.font,
        "font_size": args.font_size,
        "word_spacing": args.word_spacing,
        "line_spacing": args.line_spacing,
        "left_margin": args.left_margin,
        "right_margin": args.right_margin,
        "top_margin": args.top_margin,
        "bottom_margin": args.bottom_margin,
        "word_spacing_sigma": args.word_spacing_sigma,
        "line_spacing_sigma": args.line_spacing_sigma,
        "font_size_sigma": args.font_size_sigma,
        "perturb_x_sigma": args.perturb_x_sigma,
        "perturb_y_sigma": args.perturb_y_sigma,
        "perturb_theta_sigma": args.perturb_theta_sigma,
        "red": args.red,
        "green": args.green,
        "blue": args.blue,
        "miswrite_rate": args.miswrite_rate,
        "miswrite_rewrite_mode": args.miswrite_mode,
        "miswrite_strikeout_style": args.miswrite_style,
    }
    for key, value in explicit.items():
        if value is not None:
            setattr(params, key, value)

    if args.no_antialias:
        params.antialias = False

    if args.text:
        params.text = args.text

    # 段落化：优先 docx，其次 Markdown，最后纯文本
    if args.docx:
        try:
            params.paragraphs = load_paragraphs(args.docx, params.font_size)
        except Exception as exc:  # noqa: BLE001
            print(f"docx 导入失败：{exc}", file=sys.stderr)
            return 2
        if not params.paragraphs:
            print("docx 导入失败：文档没有可导入的正文内容", file=sys.stderr)
            return 2
    elif args.markdown:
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
    generated_bg_path: Path | None = None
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
    elif not params.background_path:
        try:
            bg = Image.new("RGB", (args.width, args.height), "white")
            bg_path = Path(args.out) / "__background__.png"
            bg_path.parent.mkdir(parents=True, exist_ok=True)
            bg.save(bg_path)
            generated_bg_path = bg_path
            if params.grid is not None:
                # 自动生成的全新白纸同样不可能继承预设里另一张纸的格距。
                params.grid = None
            params.background_path = str(bg_path)
        except Exception as exc:  # noqa: BLE001
            print(f"创建背景失败：{exc}", file=sys.stderr)
            return 2

    engine = HandwritingEngine()
    try:
        if args.preview_only:
            image = engine.render_preview(params)
            out = Path(args.out) / "preview.png"
            out.parent.mkdir(parents=True, exist_ok=True)
            image.convert("RGB").save(out)
            print(f"预览已保存：{out}")
        elif args.pdf:
            out = engine.save_pdf(params, args.pdf)
            print(f"已导出 PDF：{out.resolve()}")
        else:
            files = engine.save_all(params, args.out)
            print(f"已导出 {len(files)} 张图片到：{Path(args.out).resolve()}")
            for f in files:
                print(f"  {f}")
    except HandwritingParams.ValidationError as exc:
        if generated_bg_path is not None:
            try:
                generated_bg_path.unlink(missing_ok=True)
            except OSError:
                pass
        print(f"参数错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        if generated_bg_path is not None:
            try:
                generated_bg_path.unlink(missing_ok=True)
            except OSError:
                pass
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1
    if args.save_preset:
        try:
            presets.save(args.save_preset, params)
        except Exception as exc:  # noqa: BLE001
            print(f"保存预设失败：{exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
