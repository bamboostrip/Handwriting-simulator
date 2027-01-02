"""GUI 入口：macOS 原生文件面板系统日志的抑制开关。"""

from __future__ import annotations

import os
import sys
import types

from handwritesim import app as app_module


def _clear(monkeypatch) -> None:
    monkeypatch.delenv("OS_ACTIVITY_MODE", raising=False)
    monkeypatch.delenv("HANDWRITESIM_KEEP_OS_LOG", raising=False)


def test_silences_panel_log_on_macos(monkeypatch) -> None:
    """默认在 macOS 上关掉 os_log 到 stderr 的输出（NSOpenPanel 的覆盖警告）。"""
    _clear(monkeypatch)
    monkeypatch.setattr(app_module.sys, "platform", "darwin")
    app_module._silence_macos_panel_log()
    assert os.environ["OS_ACTIVITY_MODE"] == "disable"


def test_respects_explicit_os_activity_mode(monkeypatch) -> None:
    """用户显式配置 OS_ACTIVITY_MODE（如需调试系统日志）时不覆盖。"""
    _clear(monkeypatch)
    monkeypatch.setattr(app_module.sys, "platform", "darwin")
    monkeypatch.setenv("OS_ACTIVITY_MODE", "info")
    app_module._silence_macos_panel_log()
    assert os.environ["OS_ACTIVITY_MODE"] == "info"


def test_keep_os_log_switch(monkeypatch) -> None:
    """HANDWRITESIM_KEEP_OS_LOG=1 时保留系统日志。"""
    _clear(monkeypatch)
    monkeypatch.setattr(app_module.sys, "platform", "darwin")
    monkeypatch.setenv("HANDWRITESIM_KEEP_OS_LOG", "1")
    app_module._silence_macos_panel_log()
    assert "OS_ACTIVITY_MODE" not in os.environ


def test_noop_on_other_platforms(monkeypatch) -> None:
    """非 macOS 不做任何修改。"""
    _clear(monkeypatch)
    monkeypatch.setattr(app_module.sys, "platform", "linux")
    app_module._silence_macos_panel_log()
    assert "OS_ACTIVITY_MODE" not in os.environ


def test_close_splash_calls_pyi_splash(monkeypatch) -> None:
    """打包单文件启动后关闭 PyInstaller splash，避免启动画面残留。"""
    calls: list[bool] = []
    fake = types.SimpleNamespace(close=lambda: calls.append(True))
    monkeypatch.setitem(sys.modules, "pyi_splash", fake)
    app_module._close_splash()
    assert calls == [True]


def test_close_splash_is_noop_without_module(monkeypatch) -> None:
    monkeypatch.delitem(sys.modules, "pyi_splash", raising=False)
    app_module._close_splash()  # 源码 / 非打包运行不得因缺少 pyi_splash 报错
