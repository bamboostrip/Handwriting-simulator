"""命令行入口：批量手写生成。

示例：
    handwrite-cli "你好世界" --font C:/Windows/Fonts/msyh.ttc --out output
    handwrite-cli "多页文本" --font f.ttf --background bg.png --font-size 40
    handwrite-cli "多页文本" --font f.ttf --background bg.png --pdf output.pdf
    handwrite-cli --preset preset.json "文本" --out output
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image

from .core.engine import HandwritingEngine
from .core.models import HandwritingParams
from .core import presets
from .core.docx_io import load_paragraphs
from .param_spec import add_cli_arguments, apply_cli_args


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="handwrite-cli",
        description="基于 handright 的手写体生成命令行工具",
    )
    parser.add_argument("text", nargs="?", default="", help="要处理的手写文本")
    parser.add_argument("--docx", default="", help="导入 docx 文件（解析对齐与首行缩进）")
    parser.add_argument("--font", default=None, help="字体文件路径 (.ttf/.ttc)")
    parser.add_argument("--background", default=None, help="背景图片路径（未指定且无预设时使用纯白背景）")
    parser.add_argument("--width", type=int, default=800, help="背景为纯白时宽度")
    parser.add_argument("--height", type=int, default=1200, help="背景为纯白时高度")
    parser.add_argument("--out", default="output", help="输出目录")
    parser.add_argument("--preset", default="", help="载入预设文件 (.json/.txt)")
    parser.add_argument("--save-preset", default="", help="生成后保存当前参数为预设 (.json)")
    parser.add_argument("--preview-only", action="store_true", help="仅预览第一张并保存")
    parser.add_argument("--pdf", default="", help="导出 PDF 到指定文件（替代图片导出）")

    # 排版 / 扰动 / 边距：参数定义与 GUI 共用同一份 spec（gui/params.py）
    add_cli_arguments(parser)
    # 颜色
    parser.add_argument("--red", type=int, default=None)
    parser.add_argument("--green", type=int, default=None)
    parser.add_argument("--blue", type=int, default=None)
    # 写错字
    parser.add_argument("--miswrite-rate", type=float, default=None, help="错字率 0~1（默认 0 关闭）")
    parser.add_argument("--miswrite-mode", default=None, choices=["above", "rewrite"],
                        help="重写方式：above=右上方小字重写，rewrite=后文正常位置重写")
    parser.add_argument("--miswrite-style", default=None, choices=["line", "double_line", "slash", "cross"],
                        help="涂改方式：line/double_line/slash/cross")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    # 载入预设作为基础参数
    if args.preset:
        params = presets.load(args.preset)
    else:
        params = HandwritingParams()

    # 排版 / 扰动 / 边距覆盖（spec 驱动，与 GUI 同一份定义）
    apply_cli_args(params, args)

    # 其余显式覆盖（仅当非 None 时覆盖）
    explicit = {
        "font_path": args.font,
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

    if args.text:
        params.text = args.text

    # 段落化：优先 docx，其次纯文本
    if args.docx:
        params.paragraphs = load_paragraphs(args.docx, params.font_size)
    elif args.text:
        params.paragraphs = None

    # 背景：显式指定 > 预设已有背景 > 生成纯白背景
    if args.background:
        params.background_path = args.background
    elif not params.background_path:
        bg = Image.new("RGB", (args.width, args.height), "white")
        bg_path = Path(args.out) / "__background__.png"
        bg_path.parent.mkdir(parents=True, exist_ok=True)
        bg.save(bg_path)
        params.background_path = str(bg_path)

    if args.save_preset:
        presets.save(args.save_preset, params)

    if not args.docx and not args.text:
        print("错误：未提供文本或 docx（可用位置参数或 --docx）", file=sys.stderr)
        return 2

    if not params.font_path:
        print("错误：未指定字体文件（请使用 --font 或在预设中包含 font_path）", file=sys.stderr)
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
        print(f"参数错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())