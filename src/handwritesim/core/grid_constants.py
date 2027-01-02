"""格子相关的轻量常量（不依赖 numpy / Pillow，供 GUI 启动路径安全导入）。"""

from __future__ import annotations

# 批量生成文字区域时默认最多生成的数量（防止误点生成海量区域）
GRID_REGION_LIMIT = 600

__all__ = ["GRID_REGION_LIMIT"]
