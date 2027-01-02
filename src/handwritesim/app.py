"""GUI 应用入口。"""

from __future__ import annotations

import os
import sys


def _silence_macos_panel_log() -> None:
    """屏蔽 macOS 原生文件面板向 stderr 打的无害警告。

    现象：每次弹出「浏览…」选择文件，终端会多出一行::

        The class 'NSOpenPanel' overrides the method identifier.
        This method is implemented by class 'NSWindow'.

    这是 AppKit 内部的类声明冲突，与业务代码无关，也没有 API 可以关掉。
    该日志由 os_log/NSLog 输出，``OS_ACTIVITY_MODE=disable`` 可让其不再写到
    stderr（崩溃报告、Python 自身日志、Qt 的 qWarning 都不受影响）。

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

from PySide6.QtCore import QSettings  # noqa: E402 - 见上方说明
from PySide6.QtWidgets import QApplication  # noqa: E402

from .core.updater import _SETTINGS_APPLICATION, _SETTINGS_ORGANIZATION  # noqa: E402
from .gui.main_window import MainWindow  # noqa: E402

# 后台线程拒不结束、进程被迫终止时的退出码。与正常退出（0）、一般错误（1）
# 区分开：启动脚本 / CI 据此识别"非正常结束"，而不是误判为成功。
EXIT_FORCED_SHUTDOWN = 3


def _warn(message: str) -> None:
    """向 stderr 输出一行告警。

    标准流缺失（windowed 打包模式）时静默。标准 stderr 自带 backslashreplace，
    但被替换成不做转义的流（errors="strict"，部分 IDE 控制台如此）时，编码不了
    的字符在这里退化为 \\uXXXX 转义——告警不能因为编码问题被吞掉。
    """
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.write(message + "\n")
        stream.flush()
    except UnicodeEncodeError:
        stream.write(message.encode("ascii", "backslashreplace").decode("ascii") + "\n")
        stream.flush()


def _flush_and_hard_exit(code: int, reason: str) -> None:
    """兜底硬退出：全程序唯一的进程终止收尾，只在入口层调用。

    仅当仍有不可中断线程未结束时使用——Qt 不允许析构运行中的 QThread，此时
    正常收尾已不可能。先输出告警并刷新标准流、同步 QSettings，再跳过析构
    直接退出进程。库代码（gui/、core/）不得调用本函数：嵌入 pytest 等宿主
    进程时会把宿主连同后续工作一起结束掉。
    """
    try:
        _warn(f"handwritesim: {reason}，被迫终止进程（exit code {code}）")
    except Exception:  # noqa: BLE001
        pass
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    try:
        QSettings(_SETTINGS_ORGANIZATION, _SETTINGS_APPLICATION).sync()
    except Exception:  # noqa: BLE001
        pass
    os._exit(code)


def _close_splash() -> None:
    """关闭 PyInstaller 单文件版的启动画面；源码 / 非打包运行没有该模块时静默跳过。"""
    try:
        import pyi_splash  # type: ignore[import-not-found]

        pyi_splash.close()
    except Exception:  # noqa: BLE001 - splash 关闭失败不影响主界面
        pass


def main() -> int:
    """启动图形界面。"""
    app = QApplication(sys.argv)
    from .gui.ui import apply_theme
    apply_theme(app)
    # 动态监听系统深色/浅色模式切换：主题统一在 QApplication 层，主窗口不持有
    # 组件级 QSS 副本，因此 app 级更新会同步刷新已打开的主窗口与弹窗。
    try:
        app.styleHints().colorSchemeChanged.connect(lambda _: apply_theme(app))
    except Exception:
        pass
    window = MainWindow()
    window.show()
    # 单文件版由 PyInstaller bootloader 展示启动画面（splash）：
    # 先处理一轮绘制事件让主窗口出现，再关闭 splash，避免出现空白间隙。
    app.processEvents()
    _close_splash()
    rc = app.exec()
    # 常规关窗已在 closeEvent 中等到后台 worker 结束；这里兜住其余两种结束
    # 事件循环的方式：程序化 quit（不经 closeEvent），以及关窗被暂缓后再次
    # 请求关闭（放弃等待）。仍有线程未结束就只能带可区分的退出码硬退出。
    # 暂缓关闭的那次 closeEvent 已经等过一轮宽限期，入口层不再重复整段等待：
    # 再次关闭/程序化退出时仍在运行的线程直接按失败走硬退出。
    timeout_ms = 0 if window.close_deferred else None
    from .gui.background_dialog import shutdown_active_workers

    doc_timeout_ms = 0 if window.close_deferred else 2000
    if not window.shutdown_workers(timeout_ms) or not shutdown_active_workers(
        doc_timeout_ms
    ):
        _flush_and_hard_exit(EXIT_FORCED_SHUTDOWN, "后台线程未在限定时间内结束")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
