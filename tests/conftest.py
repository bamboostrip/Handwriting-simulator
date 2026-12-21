"""pytest 全局夹具：隔离 GUI 测试的启动更新检查与残留顶层控件。

背景（PySide6 迁移复核）：
- `MainWindow` 默认 1.5s 后启动更新检查；测试若不隔离会发起真实网络请求，
  并留下运行中的后台上传/检查任务。
- 关闭的顶层窗口在 PySide6 下不会自动释放，同步 pytest 缺少持续事件循环，
  未释放的隐藏窗口会在后续全局换肤时被重复刷新，拖慢整个测试套件。
- 库代码曾调用 `os._exit` 把整个测试会话静默截断（退出码 0、CI 假绿），
  这里把它换成显式失败。
"""

from __future__ import annotations

import os
import sys

import pytest


@pytest.fixture(autouse=True)
def _isolate_startup_update_check(monkeypatch):
    """禁止任何 MainWindow 在测试中启动真实的启动时更新检查。"""
    try:
        from handwritesim.core import updater
    except Exception:  # pragma: no cover - 依赖缺失时交由用例自身跳过
        yield
        return

    # 先补丁核心函数（供本夹具之后才首次导入 main_window 的用例绑定），
    # 再补丁已导入模块内的直接引用。
    monkeypatch.setattr(updater, "is_auto_check_enabled", lambda: False)
    mw = sys.modules.get("handwritesim.gui.main_window")
    if mw is not None:
        monkeypatch.setattr(mw, "is_auto_check_enabled", lambda: False)
    yield


@pytest.fixture(autouse=True, scope="session")
def _forbid_os_exit_in_test_process():
    """测试进程内禁用 os._exit：改为抛出 AssertionError。

    库代码若在测试进程里调用 os._exit（曾发生在 MainWindow.closeEvent），整个
    pytest 会话会被静默截断——后续用例不跑、无汇总、退出码为 0，CI 假绿。这里
    把它变成一条响亮的失败。子进程级用例不受影响：它们在独立解释器里运行。
    """
    real_os_exit = os._exit
    pytest_pid = os.getpid()

    def refuse(code=0):
        if os.getpid() != pytest_pid:
            # fork 出的子进程（Linux 上 multiprocessing 的默认方式）继承了这份替换，
            # 而它们正是靠 os._exit 结束自己的：按原语义放行
            real_os_exit(code)
        raise AssertionError(
            f"测试进程内调用了 os._exit({code})：库代码不得终止宿主进程（见 app.main 的职责边界）"
        )

    refuse._hws_tripwire = True  # 供用例确认绊线已生效后再调用
    os._exit = refuse
    yield
    os._exit = real_os_exit


def _top_level_widgets() -> list | None:
    """当前全部顶层控件；QtWidgets 未导入或尚无 QApplication 时返回 None。"""
    qtw = sys.modules.get("PySide6.QtWidgets")
    if qtw is None:
        return None
    app = qtw.QApplication.instance()
    if app is None:
        return None
    return app.topLevelWidgets()


@pytest.fixture(autouse=True)
def _dispose_qt_top_level_widgets():
    """用例结束后释放“用例期间新建”的顶层 Qt 控件，避免残留累积与二次刷新。

    只清理用例开始之后才出现的控件：模块级 / 会话级夹具共享的窗口在用例
    开始前就已存在，不归本夹具管，否则会被逐用例误清理。用例开始前的列表
    同时保住这些控件的 Python 包装对象，结束后按对象身份比对。
    """
    # 用例开始前还没有 QApplication 时列表为空：之后出现的顶层控件必然是用例期间新建的
    before = _top_level_widgets() or []
    yield
    if _top_level_widgets() is None:
        return  # 全程没有 QApplication
    from PySide6.QtCore import QCoreApplication, QEvent

    app = sys.modules["PySide6.QtWidgets"].QApplication.instance()
    for widget in app.topLevelWidgets():
        if any(widget is existing for existing in before):
            continue
        try:
            widget.close()
        except RuntimeError:  # 底层 C++ 对象已销毁
            pass
        widget.deleteLater()
    # 同步 pytest 没有持续事件循环，需显式派发 DeferredDelete 才真正析构
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
