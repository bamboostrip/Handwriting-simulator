"""更新模块与关于对话框测试。"""

from __future__ import annotations

import io
import hashlib
import json
import os
import sys
import time
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication

from handwritesim.core.updater import (
    UpdateInfo,
    apply_onedir_update_and_restart,
    build_updater_bat_content,
    clean_version,
    compare_versions,
    detect_install_mode,
    download_file,
    extract_onedir_update_archive,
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

    # 快速启动版在 Atom + expanded_assets 降级路径下也只选 fast zip
    info_fast = check_for_updates("0.3.1", install_mode="onedir")
    assert info_fast is not None
    assert info_fast.asset_name == "HandWriteSim-fast-windows-x86_64.zip"
    assert "HandWriteSim-fast-windows-x86_64.zip" in info_fast.asset_url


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


def _make_update_zip(
    path: Path,
    *,
    files: dict[str, bytes | str] | None = None,
    extra: dict[str, bytes | str] | None = None,
) -> Path:
    entries: dict[str, bytes | str] = {
        "HandWriteSim.exe": b"NEW-EXE",
        "_internal/runtime.txt": b"NEW-RUNTIME",
    }
    if files:
        entries.update(files)
    if extra:
        entries.update(extra)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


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


def test_check_for_updates_selects_asset_by_install_mode(monkeypatch) -> None:
    fast_sha = "a" * 64
    _mock_release_api(
        monkeypatch,
        [
            {
                "name": "HandWriteSim-fast-windows-x86_64.zip",
                "browser_download_url": "https://example.com/HandWriteSim-fast-windows-x86_64.zip",
                "size": 111,
                "digest": "sha256:" + fast_sha,
            },
            {
                "name": "HandWriteSim-windows-x86_64.exe",
                "browser_download_url": "https://example.com/HandWriteSim-windows-x86_64.exe",
                "size": 222,
            },
        ],
    )

    fast = check_for_updates("0.6.3", install_mode="onedir")
    assert fast is not None
    assert fast.asset_name == "HandWriteSim-fast-windows-x86_64.zip"
    assert fast.asset_url.endswith("HandWriteSim-fast-windows-x86_64.zip")
    assert fast.asset_size == 111
    assert fast.asset_sha256 == fast_sha
    assert fast.asset_kind == "zip"
    assert fast.install_mode == "onedir"

    single = check_for_updates("0.6.3", install_mode="onefile")
    assert single is not None
    assert single.asset_name == "HandWriteSim-windows-x86_64.exe"
    assert single.asset_kind == "exe"
    assert single.install_mode == "onefile"


def test_onedir_update_never_falls_back_to_single_file_exe(monkeypatch) -> None:
    _mock_release_api(
        monkeypatch,
        [
            {
                "name": "HandWriteSim-windows-x86_64.exe",
                "browser_download_url": "https://example.com/HandWriteSim-windows-x86_64.exe",
                "size": 222,
            },
            {
                "name": "HandWriteSim-windows-x86_64.zip",
                "browser_download_url": "https://example.com/HandWriteSim-windows-x86_64.zip",
                "size": 333,
            },
        ],
    )

    info = check_for_updates("0.6.3", install_mode="onedir")
    assert info is not None
    assert info.asset_name == ""
    assert info.asset_url == ""
    assert info.asset_kind == ""

    single = check_for_updates("0.6.3", install_mode="onefile")
    assert single is not None and single.asset_name == "HandWriteSim-windows-x86_64.exe"


def test_verify_downloaded_asset_checks_size_sha_and_layout(tmp_path) -> None:
    archive = _make_update_zip(tmp_path / "fast.zip")
    data = archive.read_bytes()
    good = _update_info(
        asset_name="HandWriteSim-fast-windows-x86_64.zip",
        asset_size=len(data),
        asset_sha256=hashlib.sha256(data).hexdigest(),
        asset_kind="zip",
    )
    assert verify_downloaded_asset(good, archive) is None

    wrong_size = _update_info(
        asset_name="HandWriteSim-fast-windows-x86_64.zip",
        asset_size=len(data) + 1,
        asset_kind="zip",
    )
    assert "大小不匹配" in (verify_downloaded_asset(wrong_size, archive) or "")

    wrong_sha = _update_info(
        asset_name="HandWriteSim-fast-windows-x86_64.zip",
        asset_sha256="0" * 64,
        asset_kind="zip",
    )
    assert "SHA-256" in (verify_downloaded_asset(wrong_sha, archive) or "")

    no_internal = tmp_path / "no_internal.zip"
    with zipfile.ZipFile(no_internal, "w") as zf:
        zf.writestr("HandWriteSim.exe", b"MZ")
    layout_info = _update_info(
        asset_name="HandWriteSim-fast-windows-x86_64.zip", asset_kind="zip"
    )
    assert "_internal" in (verify_downloaded_asset(layout_info, no_internal) or "")

    corrupt = tmp_path / "corrupt.zip"
    corrupt.write_bytes(b"this is not a zip")
    assert "不是有效的 ZIP" in (verify_downloaded_asset(layout_info, corrupt) or "")


def test_extract_onedir_update_archive(tmp_path) -> None:
    archive = _make_update_zip(
        tmp_path / "fast.zip",
        files={"fonts/README.txt": "new readme", "assets/sdt.zip": b"sdt"},
    )
    dest = tmp_path / "staging"
    extract_onedir_update_archive(archive, dest)
    assert (dest / "HandWriteSim.exe").read_bytes() == b"NEW-EXE"
    assert (dest / "_internal" / "runtime.txt").read_bytes() == b"NEW-RUNTIME"
    assert (dest / "fonts" / "README.txt").read_text(encoding="utf-8") == "new readme"
    assert (dest / "assets" / "sdt.zip").read_bytes() == b"sdt"


def test_extract_onedir_update_rejects_path_traversal(tmp_path) -> None:
    archive = _make_update_zip(tmp_path / "evil.zip", extra={"../escape.txt": "evil"})
    dest = tmp_path / "staging"
    with pytest.raises(ValueError, match="越界|非法"):
        extract_onedir_update_archive(archive, dest)
    assert not (tmp_path / "escape.txt").exists()
    assert not dest.exists()


def test_detect_install_mode(tmp_path, monkeypatch) -> None:
    assert detect_install_mode() == "onefile"
    exe = tmp_path / "HandWriteSim.exe"
    exe.write_bytes(b"MZ")
    (tmp_path / "_internal").mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert detect_install_mode() == "onedir"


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


def test_update_dialog_refuses_wrong_architecture(app, tmp_path, monkeypatch) -> None:
    info = _update_info(
        asset_name="HandWriteSim-windows-x86_64.exe",
        asset_url="https://example.com/HandWriteSim-windows-x86_64.exe",
        asset_kind="exe",
        install_mode="onedir",
    )
    dlg = UpdateDialog(info, "0.6.3")
    warned: list[object] = []
    applied: list[object] = []
    monkeypatch.setattr(
        update_dialog.QtWidgets.QMessageBox,
        "warning",
        lambda *a, **k: warned.append(a),
    )
    monkeypatch.setattr(update_dialog, "detect_install_mode", lambda: "onedir")
    monkeypatch.setattr(
        update_dialog, "apply_portable_update_and_restart", lambda p: applied.append(p)
    )
    monkeypatch.setattr(
        update_dialog, "apply_onedir_update_and_restart", lambda p: applied.append(p)
    )
    dlg._on_download_finished(True, str(tmp_path / "update.exe"))
    assert applied == []
    assert warned
    dlg.close()




def test_update_dialog_refuses_fast_zip_on_single_file_install(app, tmp_path, monkeypatch) -> None:
    info = _update_info(
        asset_name="HandWriteSim-fast-windows-x86_64.zip",
        asset_url="https://example.com/HandWriteSim-fast-windows-x86_64.zip",
        asset_kind="zip",
        install_mode="onefile",
    )
    dlg = UpdateDialog(info, "0.6.3")
    warned: list[object] = []
    applied: list[object] = []
    monkeypatch.setattr(
        update_dialog.QtWidgets.QMessageBox,
        "warning",
        lambda *a, **k: warned.append(a),
    )
    monkeypatch.setattr(update_dialog, "detect_install_mode", lambda: "onefile")
    monkeypatch.setattr(
        update_dialog, "apply_portable_update_and_restart", lambda p: applied.append(p)
    )
    monkeypatch.setattr(
        update_dialog, "apply_onedir_update_and_restart", lambda p: applied.append(p)
    )
    dlg._on_download_finished(True, str(tmp_path / "fast.zip"))
    assert applied == []
    assert warned
    dlg.close()

def test_update_dialog_routes_fast_zip_to_folder_updater(app, tmp_path, monkeypatch) -> None:
    info = _update_info(
        asset_name="HandWriteSim-fast-windows-x86_64.zip",
        asset_url="https://example.com/HandWriteSim-fast-windows-x86_64.zip",
        asset_kind="zip",
        install_mode="onedir",
    )
    dlg = UpdateDialog(info, "0.6.3")
    called: list[Path] = []
    monkeypatch.setattr(update_dialog, "detect_install_mode", lambda: "onedir")
    monkeypatch.setattr(
        update_dialog, "apply_onedir_update_and_restart", lambda p: called.append(p)
    )
    monkeypatch.setattr(
        update_dialog,
        "apply_portable_update_and_restart",
        lambda p: (_ for _ in ()).throw(AssertionError("快速启动版不得走单文件替换")),
    )
    monkeypatch.setattr(update_dialog.QtWidgets.QApplication, "quit", lambda: None)
    monkeypatch.setattr(update_dialog.os, "_exit", lambda code: None)
    dlg._on_download_finished(True, str(tmp_path / "fast.zip"))
    assert called == [tmp_path / "fast.zip"]
    dlg.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows 更新脚本仅 Windows 可执行")
def test_apply_onedir_update_swaps_code_and_preserves_user_data(tmp_path, monkeypatch) -> None:
    # 中文 + 空格的 TEMP 路径：覆盖 wscript 读取 UTF-16 VBS 启动脚本的真实场景
    temp_root = tmp_path / "临时 目录"
    temp_root.mkdir()
    monkeypatch.setenv("TEMP", str(temp_root))
    install = tmp_path / "中文 安装" / "HandWriteSim-fast"
    (install / "_internal").mkdir(parents=True)
    (install / "HandWriteSim.exe").write_bytes(b"OLD-EXE")
    (install / "_internal" / "old.txt").write_text("OLD", encoding="utf-8")
    (install / "handwrite-cli.exe").write_bytes(b"OLD-CLI")
    (install / "handwrite-mcp.exe").write_bytes(b"OLD-MCP")
    for name in ("fonts", "presets", "backgrounds", "output"):
        (install / name).mkdir()
    (install / "fonts" / "user.ttf").write_bytes(b"USER-FONT")
    (install / "presets" / "user.json").write_text("USER-PRESET", encoding="utf-8")
    (install / "backgrounds" / "custom.png").write_bytes(b"USER-BG")
    (install / "output" / "result.pdf").write_bytes(b"USER-OUT")

    archive = _make_update_zip(
        tmp_path / "HandWriteSim-fast-windows-x86_64.zip",
        files={
            "handwrite-cli.exe": b"NEW-CLI",
            "handwrite-mcp.exe": b"NEW-MCP",
            "fonts/README.txt": b"NEW-README",
            "presets/new.json": b"NEW-PRESET",
            "backgrounds/default.webp": b"NEW-BG",
            "assets/sdt_trajectories.zip": b"NEW-SDT",
        },
    )
    monkeypatch.setenv("HANDWRITESIM_NO_RESTART", "1")
    apply_onedir_update_and_restart(archive, install_dir=install, pid=987654)

    deadline = time.time() + 30
    while time.time() < deadline:
        if (
            (install / "HandWriteSim.exe").read_bytes() == b"NEW-EXE"
            and (install / "_internal" / "runtime.txt").is_file()
            and not list(install.glob("_update_backup_*"))
            and not (install / ".update_staging_987654").exists()
        ):
            break
        time.sleep(0.2)

    assert (install / "HandWriteSim.exe").read_bytes() == b"NEW-EXE", "主程序未替换"
    assert (install / "_internal" / "runtime.txt").read_bytes() == b"NEW-RUNTIME"
    assert not (install / "_internal" / "old.txt").exists(), "旧运行库应被整体替换"
    assert (install / "handwrite-cli.exe").read_bytes() == b"NEW-CLI"
    assert (install / "handwrite-mcp.exe").read_bytes() == b"NEW-MCP"
    assert (install / "fonts" / "README.txt").read_bytes() == b"NEW-README"
    assert (install / "presets" / "new.json").read_bytes() == b"NEW-PRESET"
    assert (install / "backgrounds" / "default.webp").read_bytes() == b"NEW-BG"
    assert (install / "assets" / "sdt_trajectories.zip").read_bytes() == b"NEW-SDT"
    assert (install / "fonts" / "user.ttf").read_bytes() == b"USER-FONT"
    assert (install / "presets" / "user.json").read_text(encoding="utf-8") == "USER-PRESET"
    assert (install / "backgrounds" / "custom.png").read_bytes() == b"USER-BG"
    assert (install / "output" / "result.pdf").read_bytes() == b"USER-OUT"
    assert not list(install.glob("_update_backup_*"))
    assert not (install / ".update_staging_987654").exists()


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
