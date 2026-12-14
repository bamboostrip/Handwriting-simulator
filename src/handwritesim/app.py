"""GUI 应用入口。"""

from __future__ import annotations

import os
import sys


def _silence_macos_panel_log() -> None:
    """屏蔽 macOS 26 原生文件面板向 stderr 打的无害警告。

    现象：每次弹出「浏览…」选择文件，终端会多出一行::

        The class 'NSOpenPanel' overrides the method identifier.
        This method is implemented by class 'NSWindow'.

    这是 AppKit 内部的类声明冲突（NSOpenPanel 覆盖了 NSWindow 的 ``identifier``），
    与业务代码无关，也没有 API 可以关掉；只要应用创建原生 NSOpenPanel 就会打印。
    该日志由 os_log/NSLog 输出，``OS_ACTIVITY_MODE=disable`` 可让其不再写到 stderr
    （崩溃报告、Python 自身日志、Qt 的 qWarning 都不受影响）。

    需要保留系统日志排查问题时，设置环境变量 ``HANDWRITESIM_KEEP_OS_LOG=1``
    或自行指定 ``OS_ACTIVITY_MODE``（两者都会跳过这里的默认值）。
    """

    if sys.platform != "darwin":
        return
    if os.environ.get("OS_ACTIVITY_MODE"):
        return  # 用户已显式配置，尊重其选择
    if os.environ.get("HANDWRITESIM_KEEP_OS_LOG") == "1":
        return
    os.environ["OS_ACTIVITY_MODE"] = "disable"


# 必须在 QApplication 初始化（AppKit 加载）之前设置，故置于导入 Qt 之前
_silence_macos_panel_log()

from PyQt6.QtWidgets import QApplication  # noqa: E402 - 见上方说明

from .gui import MainWindow  # noqa: E402


def main() -> int:
    """启动图形界面。"""
    app = QApplication(sys.argv)
    from .gui.ui import apply_theme

    apply_theme(app)
    # 动态监听系统深色/浅色模式切换
    try:
        app.styleHints().colorSchemeChanged.connect(lambda _: apply_theme(app))
    except Exception:
        pass
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
