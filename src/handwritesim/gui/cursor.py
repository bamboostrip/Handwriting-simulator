"""忙碌光标：跨平台安全的 ``setOverrideCursor`` 封装。

背景：macOS + Qt 6.11 上 ``QCursor(Qt.CursorShape.WaitCursor)`` 会在
``QGuiApplication::setOverrideCursor`` 内部崩溃——栈顶是
``CoreGraphics CGColorSpaceGetModel`` → ``NSBitmapImageRep initWithCGImage``，
SIGSEGV，Python 层拿不到任何异常，表现就是「点一下直接闪退、没有报错」。
同一台机器上 ``BusyCursor`` 走同一条代码路径却稳定可用（各 3/3 复现/通过），
因此 macOS 统一用 ``BusyCursor`` 代替 ``WaitCursor``，其它平台保持原样。

所有需要「转圈 / 等待」的地方都应通过 :func:`busy_cursor` 设置，避免再踩这个坑。
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication


def busy_shape() -> Qt.CursorShape:
    """当前平台安全的忙碌光标形状（macOS 规避 WaitCursor 崩溃）。"""
    if sys.platform == "darwin":
        return Qt.CursorShape.BusyCursor
    return Qt.CursorShape.WaitCursor


@contextmanager
def busy_cursor() -> Iterator[None]:
    """在 ``with`` 块内显示忙碌光标，退出时必定恢复。"""
    QApplication.setOverrideCursor(QCursor(busy_shape()))
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()
