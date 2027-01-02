"""应用设置命名空间常量（轻量模块，供主题/界面在启动阶段导入而不加载更新器）。"""

from __future__ import annotations

_SETTINGS_ORGANIZATION = "HandwritingSimulator"
_SETTINGS_APPLICATION = "Updater"

__all__ = ["_SETTINGS_ORGANIZATION", "_SETTINGS_APPLICATION"]
