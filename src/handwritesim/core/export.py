"""页面序列落盘的通用导出循环，供各引擎后端共用。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable

from PIL import Image


def save_pages(
    images: Iterable[Image.Image],
    out_dir: str | Path,
    cancel_check: Callable[[], bool] | None = None,
) -> list[Path]:
    """把页面序列依次存为 out_dir/0.png、1.png…，返回生成的文件路径列表。

    cancel_check: 可选的协作取消回调；返回 True 时在写下一张之前抛出
    InterruptedError（已经取出的当前页会被丢弃，不再落盘）。
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    for index, image in enumerate(images):
        if cancel_check is not None and cancel_check():
            raise InterruptedError("导出已取消")
        path = out_dir / f"{index}.png"
        image.save(path)
        files.append(path)
    if not files:
        raise RuntimeError("未生成任何图片")
    return files
