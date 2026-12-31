"""核心引擎子包：与 GUI/CLI 无关的纯业务逻辑。"""

__all__ = ["HandwritingEngine", "FastEngine", "HandwritingParams"]


def __getattr__(name: str):
    """延迟导入引擎，避免 GUI 启动时仅因导入子包就加载 scipy/pikepdf。"""
    if name == "HandwritingEngine":
        from .engine import HandwritingEngine

        globals()[name] = HandwritingEngine
        return HandwritingEngine
    if name == "FastEngine":
        from .engine_fast import FastEngine

        globals()[name] = FastEngine
        return FastEngine
    if name == "HandwritingParams":
        from .models import HandwritingParams

        globals()[name] = HandwritingParams
        return HandwritingParams
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
