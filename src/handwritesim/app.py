"""GUI 应用入口。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from .gui.main_window import MainWindow, _flush_and_hard_exit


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
    rc = app.exec()
    # 非关窗路径结束事件循环（如程序化 quit）时同样收尾后台 worker；
    # 常规关窗已在 closeEvent 中处理，这里是二次保险。
    if not window.shutdown_workers():
        _flush_and_hard_exit(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())