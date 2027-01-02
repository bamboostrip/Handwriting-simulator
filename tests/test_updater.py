"""更新模块与关于对话框测试。"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.request
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from handwritesim.core.updater import (
    UpdateInfo,
    build_updater_bat_content,
    clean_version,
    compare_versions,
    download_file,
    get_skipped_version,
    is_auto_check_enabled,
    parse_version_tuple,
    set_auto_check_enabled,
    set_skipped_version,
    check_for_updates,
    html_release_body_to_text,
    trim_release_notes_markdown,
    verify_downloaded_asset,
)
import handwritesim.core.updater as updater
from handwritesim.gui.about_dialog import AboutDialog
import handwritesim.gui.update_dialog as update_dialog
from handwritesim.gui.update_dialog import UpdateDialog

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_clean_version() -> None:
    assert clean_version("v0.3.1") == "0.3.1"
    assert clean_version("V1.0.0 ") == "1.0.0"
    assert clean_version("0.3.0") == "0.3.0"


def test_parse_version_tuple() -> None:
    assert parse_version_tuple("0.3.1") == (0, 3, 1)
    assert parse_version_tuple("v1.2.3.4") == (1, 2, 3, 4)
    assert parse_version_tuple("invalid") == (0,)


def test_compare_versions() -> None:
    assert compare_versions("0.3.1", "0.3.2") == -1
    assert compare_versions("0.3.2", "0.3.1") == 1
    assert compare_versions("v0.3.1", "0.3.1") == 0
    assert compare_versions("1.0.0", "0.9.9") == 1
    assert compare_versions("0.3.1.1", "0.3.1") == 1
    assert compare_versions("0.3.1", "0.3.1.0") == 0


def test_settings_auto_check_and_skip(app) -> None:
    set_auto_check_enabled(False)
    assert is_auto_check_enabled() is False
    set_auto_check_enabled(True)
    assert is_auto_check_enabled() is True

    set_skipped_version("0.3.2")
    assert get_skipped_version() == "0.3.2"
    set_skipped_version("")
    assert get_skipped_version() == ""


def test_check_for_updates_mocked(monkeypatch) -> None:
    mock_payload = {
        "tag_name": "v0.3.2",
        "name": "v0.3.2 优化更新",
        "body": "## 更新日志\n- 修复了若干问题\n- 增加了便携版更新",
        "html_url": "https://github.com/bamboostrip/Handwriting-simulator/releases/tag/v0.3.2",
        "assets": [
            {
                "name": "HandWriteSim.exe",
                "browser_download_url": "https://github.com/example/HandWriteSim.exe",
                "size": 12345678,
            }
        ],
    }

    class MockResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(mock_payload).encode("utf-8")

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=5.0, **kwargs: MockResponse()
    )

    # 当前版本 0.3.1，查询到 0.3.2 应返回更新
    info = check_for_updates("0.3.1")
    assert info is not None
    assert info.version == "0.3.2"
    assert info.asset_name == "HandWriteSim.exe"
    assert info.asset_size == 12345678

    # 当前版本 0.3.2，没有新版本应返回 None
    info_same = check_for_updates("0.3.2")
    assert info_same is None

    # check_all=True 即使同版本也返回 info
    info_all = check_for_updates("0.3.2", check_all=True)
    assert info_all is not None


def test_check_for_updates_ignores_zip_only(monkeypatch) -> None:
    """只有 zip 便携包时不选资产：自动更新只走单文件 .exe。"""
    mock_payload = {
        "tag_name": "v0.3.2",
        "name": "v0.3.2",
        "body": "update",
        "html_url": "https://github.com/bamboostrip/Handwriting-simulator/releases/tag/v0.3.2",
        "assets": [
            {
                "name": "HandWriteSim-windows-x86_64.zip",
                "browser_download_url": "https://github.com/example/HandWriteSim-windows-x86_64.zip",
                "size": 999,
            }
        ],
    }

    class MockResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(mock_payload).encode("utf-8")

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=5.0, **kwargs: MockResponse()
    )

    info = check_for_updates("0.3.1")
    assert info is not None
    assert info.version == "0.3.2"
    assert info.asset_name == ""
    assert info.asset_url == ""


def test_check_for_updates_fallback_to_atom_on_api_403(monkeypatch) -> None:
    """当 GitHub REST API 报 403 频次超限时，自动降级至 Atom 订阅源 + expanded_assets。"""
    import urllib.error

    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>v0.3.3</title>
    <link rel="alternate" href="https://github.com/bamboostrip/Handwriting-simulator/releases/tag/v0.3.3"/>
    <content type="html">&lt;h2&gt;更新内容&lt;/h2&gt;&lt;p&gt;修复若干问题&lt;/p&gt;&lt;h2&gt;下载说明&lt;/h2&gt;&lt;p&gt;忽略内容&lt;/p&gt;</content>
  </entry>
</feed>
"""
    expanded_assets_html = """
    <div>
      <a href="/bamboostrip/Handwriting-simulator/releases/download/v0.3.3/HandWriteSim-windows-x86_64.exe">exe</a>
      <a href="/bamboostrip/Handwriting-simulator/releases/download/v0.3.3/HandWriteSim-fast-windows-x86_64.zip">fast</a>
      <a href="/bamboostrip/Handwriting-simulator/releases/download/v0.3.3/HandWriteSim-linux-x86_64.zip">zip</a>
    </div>
"""

    class MockAtomResponse:
        def __init__(self, data: str, url: str = "") -> None:
            self._data = data.encode("utf-8")
            self._url = url

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, *args):
            return self._data

        def geturl(self):
            return self._url

    def fake_urlopen(req, timeout=5.0, **kwargs):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "api.github.com" in url:
            # 模拟 403 Rate Limit Exceeded
            raise urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, None)
        elif "releases.atom" in url:
            return MockAtomResponse(atom_xml, url)
        elif "expanded_assets" in url:
            return MockAtomResponse(expanded_assets_html, url)
        raise urllib.error.URLError("Not found")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    info = check_for_updates("0.3.1")
    assert info is not None
    assert info.version == "0.3.3"
    assert info.tag_name == "v0.3.3"
    assert "## 更新内容" in info.body
    assert "修复若干问题" in info.body
    assert "下载说明" not in info.body
    assert info.asset_name == "HandWriteSim-windows-x86_64.exe"
    assert "HandWriteSim-windows-x86_64.exe" in info.asset_url


def test_check_for_updates_fallback_to_redirect_when_atom_fails(monkeypatch) -> None:
    """当 API 和 Atom 均失败时，自动降级至网页 302 重定向探测最新 Tag。"""
    import urllib.error

    class MockRedirectResponse:
        def __init__(self, url: str) -> None:
            self._url = url

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, *args):
            return b""

        def geturl(self):
            return self._url

    def fake_urlopen(req, timeout=5.0, **kwargs):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "api.github.com" in url:
            raise urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, None)
        elif "releases.atom" in url:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        elif "releases/latest" in url:
            return MockRedirectResponse("https://github.com/bamboostrip/Handwriting-simulator/releases/tag/v0.3.4")
        elif "expanded_assets" in url:
            return MockRedirectResponse("https://github.com/bamboostrip/Handwriting-simulator/releases/expanded_assets/v0.3.4")
        raise urllib.error.URLError("Not found")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    info = check_for_updates("0.3.1")
    assert info is not None
    assert info.version == "0.3.4"
    assert info.tag_name == "v0.3.4"


def test_html_release_body_to_text() -> None:
    html_src = "<h2>更新内容</h2><p>第一项</p><ul><li>条目一</li><li>条目二</li></ul><h2>下载说明</h2><p>冗余</p>"
    res = html_release_body_to_text(html_src)
    assert "## 更新内容" in res
    assert "第一项" in res
    assert "- 条目一" in res
    assert "- 条目二" in res
    assert "下载说明" not in res


def test_trim_release_notes_markdown() -> None:
    md = "## 更新内容\n- 新功能 A\n\n## 产物下载\n链接\n\n## 说明\n样板"
    trimmed = trim_release_notes_markdown(md)
    assert "## 更新内容" in trimmed
    assert "新功能 A" in trimmed
    assert "产物下载" not in trimmed
    assert trim_release_notes_markdown("暂无更新说明。") == "暂无更新说明。"


def test_about_dialog_render(app) -> None:
    dlg = AboutDialog()
    dlg.show()
    pix = dlg.grab()
    assert not pix.isNull()
    assert pix.width() > 0
    dlg.close()


def test_update_dialog_render(app) -> None:
    info = UpdateInfo(
        version="0.3.2",
        tag_name="v0.3.2",
        title="v0.3.2 更新说明",
        body="### 更新内容\n- 完善深色模式\n- 增加自动更新",
        html_url="https://github.com/bamboostrip/Handwriting-simulator/releases/tag/v0.3.2",
        asset_name="HandWriteSim.exe",
        asset_url="https://example.com/HandWriteSim.exe",
        asset_size=1024000,
    )
    dlg = UpdateDialog(info, "0.3.1")
    dlg.show()
    pix = dlg.grab()
    assert not pix.isNull()
    assert pix.width() > 0
    dlg.close()


def test_updater_bat_uses_windowless_sleep(tmp_path) -> None:
    """更新批处理必须全程无窗口：严禁用 ping/timeout 做延时。

    Win11 默认终端会为每个控制台子进程弹新窗口，且 CREATE_NO_WINDOW
    不会继承给孙进程；延时只能走 windows 子系统的 wscript + .vbs。
    """
    content = build_updater_bat_content(
        tmp_path / "HandWriteSim-new.exe",
        tmp_path / "HandWriteSim.exe",
        tmp_path / "update-tmp.exe",
        tmp_path / "sleep.vbs",
    )
    assert "ping " not in content, f"批处理不得用 ping 延时（会弹终端窗口）：\n{content}"
    assert "wscript //B //Nologo" in content, f"批处理延时必须走 wscript 无窗口脚本：\n{content}"
    assert ":copyloop" in content, "批处理必须包含重试循环以等待旧进程完全退出"
    assert "goto copyfailed" in content, "批处理必须有失败退出逻辑"


def _update_info(**overrides) -> UpdateInfo:
    data = {
        "version": "0.7.0",
        "tag_name": "v0.7.0",
        "title": "v0.7.0",
        "body": "## 更新内容\n- 测试",
        "html_url": "https://example.com/releases/v0.7.0",
    }
    data.update(overrides)
    return UpdateInfo(**data)


def _mock_release_api(monkeypatch, assets: list[dict]) -> None:
    payload = {
        "tag_name": "v0.7.0",
        "name": "v0.7.0",
        "body": "## 更新内容\n- 测试",
        "html_url": "https://example.com/releases/v0.7.0",
        "assets": assets,
    }

    class MockResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, *args):
            return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=5.0, **kwargs: MockResponse()
    )


def test_download_file_rejects_truncated_response(tmp_path, monkeypatch) -> None:
    class TruncatedResponse:
        headers = {"Content-Length": "10"}

        def __init__(self) -> None:
            self._sent = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _chunk=-1):
            if self._sent:
                return b""
            self._sent = True
            return b"abc"

    monkeypatch.setattr(updater, "_urlopen", lambda req, timeout: TruncatedResponse())
    target = tmp_path / "partial.zip"
    assert download_file("https://example.com/partial.zip", target) is False
    assert not target.exists()
    assert "下载未完成" in (updater.last_error or "")


def test_single_file_update_launcher_uses_unicode_vbs(tmp_path, monkeypatch) -> None:
    """单文件更新的 VBS 启动脚本必须是 UTF-16（中文 TEMP 路径不能乱码）。"""
    temp_root = tmp_path / "临时 目录"
    temp_root.mkdir()
    monkeypatch.setenv("TEMP", str(temp_root))
    launched: list[list[str]] = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **kwargs: launched.append(args))
    new_file = tmp_path / "new.exe"
    new_file.write_bytes(b"MZNEW")
    target = tmp_path / "HandWriteSim.exe"
    target.write_bytes(b"MZOLD")
    updater.apply_portable_update_and_restart(new_file, target)
    assert launched, "应通过 wscript 启动更新脚本"
    launcher = Path(launched[0][-1])
    raw = launcher.read_bytes()
    assert raw[:2] == b"\xff\xfe", "VBS 必须是 UTF-16 LE + BOM，否则中文路径会被 WSH 按 ANSI 误读"
    text = raw.decode("utf-16")
    assert str(temp_root) in text
    bat = temp_root / f"handwritesim_updater_{os.getpid()}.bat"
    assert bat.is_file()
    assert str(bat) in text


def test_check_for_updates_always_selects_single_file_exe(monkeypatch) -> None:
    """只保留单文件版：同时存在 fast zip 与单文件 exe 时始终选择 exe。"""
    _mock_release_api(
        monkeypatch,
        [
            {
                "name": "HandWriteSim-fast-windows-x86_64.zip",
                "browser_download_url": "https://example.com/HandWriteSim-fast-windows-x86_64.zip",
                "size": 111,
                "digest": "sha256:" + "a" * 64,
            },
            {
                "name": "HandWriteSim-windows-x86_64.exe",
                "browser_download_url": "https://example.com/HandWriteSim-windows-x86_64.exe",
                "size": 222,
            },
        ],
    )

    info = check_for_updates("0.6.3")
    assert info is not None
    assert info.asset_name == "HandWriteSim-windows-x86_64.exe"
    assert info.asset_url.endswith("HandWriteSim-windows-x86_64.exe")
    assert info.asset_size == 222
    assert info.asset_kind == "exe"


def test_verify_downloaded_asset_checks_size_sha_and_exe_header(tmp_path) -> None:
    exe = tmp_path / "HandWriteSim-windows-x86_64.exe"
    exe.write_bytes(b"MZ" + b"payload")
    data = exe.read_bytes()
    good = _update_info(
        asset_name="HandWriteSim-windows-x86_64.exe",
        asset_size=len(data),
        asset_sha256=hashlib.sha256(data).hexdigest(),
        asset_kind="exe",
    )
    assert verify_downloaded_asset(good, exe) is None

    wrong_size = _update_info(
        asset_name="HandWriteSim-windows-x86_64.exe",
        asset_size=len(data) + 1,
        asset_kind="exe",
    )
    assert "大小不匹配" in (verify_downloaded_asset(wrong_size, exe) or "")

    wrong_sha = _update_info(
        asset_name="HandWriteSim-windows-x86_64.exe",
        asset_sha256="0" * 64,
        asset_kind="exe",
    )
    assert "SHA-256" in (verify_downloaded_asset(wrong_sha, exe) or "")

    zip_asset = tmp_path / "HandWriteSim-windows-x86_64.zip"
    zip_asset.write_bytes(b"PK\x03\x04zip")
    zip_info = _update_info(
        asset_name="HandWriteSim-windows-x86_64.zip", asset_kind="zip"
    )
    assert "不是有效的 Windows 可执行文件" in (verify_downloaded_asset(zip_info, zip_asset) or "")

    bad_exe = tmp_path / "HandWriteSim.exe"
    bad_exe.write_bytes(b"not-pe")
    bad_info = _update_info(asset_name="HandWriteSim.exe", asset_kind="exe")
    assert "不是有效的 Windows 可执行文件" in (verify_downloaded_asset(bad_info, bad_exe) or "")


def test_update_dialog_applies_single_file_exe(app, tmp_path, monkeypatch) -> None:
    """单文件 exe 更新：校验通过后交给便携替换脚本并退出。"""
    info = _update_info(
        asset_name="HandWriteSim-windows-x86_64.exe",
        asset_url="https://example.com/HandWriteSim-windows-x86_64.exe",
        asset_kind="exe",
    )
    dlg = UpdateDialog(info, "0.6.3")
    applied: list[object] = []
    monkeypatch.setattr(
        update_dialog.QtWidgets.QMessageBox, "information", lambda *a, **k: None
    )
    monkeypatch.setattr(
        update_dialog, "apply_portable_update_and_restart", lambda p: applied.append(p)
    )
    monkeypatch.setattr(update_dialog.QtWidgets.QApplication, "quit", lambda: None)
    monkeypatch.setattr(update_dialog.os, "_exit", lambda code: None)
    exe = tmp_path / "HandWriteSim-windows-x86_64.exe"
    dlg._on_download_finished(True, str(exe))
    assert applied == [exe]
    dlg.close()


def test_update_dialog_refuses_non_exe_update(app, tmp_path, monkeypatch) -> None:
    """自动更新只接受单文件 exe：zip 等其它资产拒绝自动替换。"""
    info = _update_info(
        asset_name="HandWriteSim-windows-x86_64.zip",
        asset_url="https://example.com/HandWriteSim-windows-x86_64.zip",
        asset_kind="zip",
    )
    dlg = UpdateDialog(info, "0.6.3")
    warned: list[object] = []
    applied: list[object] = []
    monkeypatch.setattr(
        update_dialog.QtWidgets.QMessageBox,
        "warning",
        lambda *a, **k: warned.append(a),
    )
    monkeypatch.setattr(
        update_dialog, "apply_portable_update_and_restart", lambda p: applied.append(p)
    )
    dlg._on_download_finished(True, str(tmp_path / "HandWriteSim-windows-x86_64.zip"))
    assert applied == []
    assert warned
    dlg.close()
