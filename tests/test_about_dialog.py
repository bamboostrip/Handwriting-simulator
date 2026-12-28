"""关于对话框：检查更新失败原因展示与高分屏图标。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6 import QtWidgets

from handwritesim.core import updater
from handwritesim.gui.about_dialog import AboutDialog


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def dialog(qapp):
    dlg = AboutDialog()
    yield dlg
    dlg.close()


def test_failure_message_includes_last_error(monkeypatch, dialog) -> None:
    """检查更新失败时把 updater.last_error 作为「原因」展示，而不是只给笼统提示。"""
    captured: dict[str, str] = {}

    def fake_warning(_parent, title, message):
        captured["title"] = title
        captured["message"] = message

    monkeypatch.setattr(updater, "last_error", "TLS 证书校验失败：请设置 SSL_CERT_FILE")
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", fake_warning)
    dialog._on_check_finished(None)
    assert captured["title"] == "检查更新失败"
    assert "原因：TLS 证书校验失败：请设置 SSL_CERT_FILE" in captured["message"]
    assert "请检查网络连接" in captured["message"]


def test_failure_message_without_detail(monkeypatch, dialog) -> None:
    """没有记录具体原因时不附加空的「原因：」段落。"""
    captured: dict[str, str] = {}

    def fake_warning(_parent, _title, message):
        captured["message"] = message

    monkeypatch.setattr(updater, "last_error", None)
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", fake_warning)
    dialog._on_check_finished(None)
    assert "原因：" not in captured["message"]


def test_about_icon_is_sized_for_dpr(dialog) -> None:
    """图标标签按逻辑尺寸 54×54 固定，位图带设备像素比（高分屏不糊）。"""
    icon_labels = [
        label
        for label in dialog.findChildren(QtWidgets.QLabel)
        if not label.pixmap().isNull() and label.width() == 54 and label.height() == 54
    ]
    assert icon_labels, "未找到 54×54 图标标签"
    pixmap = icon_labels[0].pixmap()
    assert pixmap.devicePixelRatio() > 0
    assert pixmap.width() >= 54
