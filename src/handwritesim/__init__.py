"""手写模拟器 - 基于 handright 的手写体生成工具。

提供可复用的核心引擎（core）、图形界面（gui）与命令行（cli）。
"""

__version__ = "0.6.3"

__all__ = ["HandwritingEngine", "HandwritingParams", "__version__"]


def __getattr__(name: str):
    """延迟导出重型核心对象：GUI 启动只需版本号，不因包导入提前加载引擎。"""
    if name == "HandwritingEngine":
        from .core.engine import HandwritingEngine

        globals()[name] = HandwritingEngine
        return HandwritingEngine
    if name == "HandwritingParams":
        from .core.models import HandwritingParams

        globals()[name] = HandwritingParams
        return HandwritingParams
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
