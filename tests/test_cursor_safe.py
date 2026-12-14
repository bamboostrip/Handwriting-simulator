"""忙碌光标封装：macOS 规避 WaitCursor 崩溃（Qt 6.11 + AppKit）。"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from handwritesim.gui import cursor as cursor_module
from handwritesim.gui.cursor import busy_cursor, busy_shape


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_busy_shape_on_macos_avoids_wait_cursor(monkeypatch) -> None:
    """macOS 用 BusyCursor：WaitCursor 会在 setOverrideCursor 里 SIGSEGV。"""
    monkeypatch.setattr(cursor_module.sys, "platform", "darwin")
    assert busy_shape() == Qt.CursorShape.BusyCursor


def test_busy_shape_other_platforms_keep_wait_cursor(monkeypatch) -> None:
    """其它平台保持原来的等待光标（沙漏）。"""
    monkeypatch.setattr(cursor_module.sys, "platform", "linux")
    assert busy_shape() == Qt.CursorShape.WaitCursor


def test_busy_cursor_sets_and_restores(qapp) -> None:
    """进入时压栈、退出时恢复，不留残留光标。"""
    assert QApplication.overrideCursor() is None
    with busy_cursor():
        assert QApplication.overrideCursor() is not None
    assert QApplication.overrideCursor() is None


def test_busy_cursor_restores_on_exception(qapp) -> None:
    """异常路径也必须恢复光标，否则界面一直转圈。"""
    with pytest.raises(RuntimeError):
        with busy_cursor():
            raise RuntimeError("boom")
    assert QApplication.overrideCursor() is None
