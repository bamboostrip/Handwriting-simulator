"""pytest 全局夹具：隔离 GUI 测试的启动更新检查与残留顶层控件。

背景（PySide6 迁移复核）：
- `MainWindow` 默认 1.5s 后启动更新检查；测试若不隔离会发起真实网络请求，
  并留下运行中的后台上传/检查任务。
- 关闭的顶层窗口在 PySide6 下不会自动释放，同步 pytest 缺少持续事件循环，
  未释放的隐藏窗口会在后续全局换肤时被重复刷新，拖慢整个测试套件。
"""

from __future__ import annotations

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


@pytest.fixture(autouse=True)
def _dispose_qt_top_level_widgets():
    """用例结束后释放关闭/隐藏的顶层 Qt 控件，避免残留累积与二次刷新。"""
    yield
    qtw = sys.modules.get("PySide6.QtWidgets")
    if qtw is None:
        return
    app = qtw.QApplication.instance()
    if app is None:
        return
    from PySide6.QtCore import QCoreApplication, QEvent

    for widget in app.topLevelWidgets():
        try:
            widget.close()
        except Exception:  # noqa: BLE001
            pass
        widget.deleteLater()
    # 同步 pytest 没有持续事件循环，需显式派发 DeferredDelete 才真正析构
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
