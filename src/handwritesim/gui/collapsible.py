"""兼容层：``CollapsibleSection`` 已迁移到 ``gui.widgets.collapsible``。

保留本模块是为了让既有导入路径（``handwritesim.gui.collapsible``）
与测试继续可用；新代码请直接从 ``gui.widgets`` 导入。
"""

from __future__ import annotations

from .widgets.collapsible import CollapsibleSection

__all__ = ["CollapsibleSection"]
