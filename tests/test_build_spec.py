"""打包配置回归测试：防止再次剔除 Python https 所需的 OpenSSL DLL。

根因（v0.4.0/v0.4.1）：HandWriteSim.spec 在 Windows 下把
libssl-3-x64.dll / libcrypto-3-x64.dll 当成“Qt 不用的网络库”一起剔除，
导致打包版 _ssl.pyd 缺依赖、urllib 访问 https://api.github.com 必然失败，
“检查更新”永远弹“无法连接至 GitHub Releases API”。
"""

from __future__ import annotations

from pathlib import Path


def _read_spec() -> str:
    spec_path = Path(__file__).resolve().parent.parent / "HandWriteSim.spec"
    return spec_path.read_text(encoding="utf-8")


def test_spec_must_not_exclude_python_ssl_dlls() -> None:
    """spec 不得剔除 libssl / libcrypto（Python _ssl.pyd 的依赖）。"""
    content = _read_spec()
    # 只检查代码行（去掉 # 注释）：注释里提 libssl 做警告是允许的
    code_lines = []
    for line in content.splitlines():
        stripped = line.split("#", 1)[0]
        code_lines.append(stripped)
    code = "\n".join(code_lines).lower()
    assert "libssl" not in code, (
        "HandWriteSim.spec 不得包含 libssl 剔除规则："
        "Python 标库 urllib 做 https 检查更新依赖它"
    )
    assert "libcrypto" not in code, (
        "HandWriteSim.spec 不得包含 libcrypto 剔除规则："
        "Python 标库 urllib 做 https 检查更新依赖它"
    )


def test_stdlib_ssl_can_do_https() -> None:
    """打包环境自身的 ssl 上下文必须可用（https 前置条件）。"""
    import ssl

    ctx = ssl.create_default_context()
    assert ctx is not None
    # OpenSSL 版本可打印即加载成功（缺 DLL 时 import/_ssl 即失败）
    assert "openssl" in ssl.OPENSSL_VERSION.lower() or "libressl" in ssl.OPENSSL_VERSION.lower()


def test_spec_builds_agent_executables() -> None:
    """spec 必须产出 handwrite-cli / handwrite-mcp（便携包里的 Agent 入口）。"""
    content = _read_spec()
    assert '_build_agent_exe("cli_entry.py", "handwrite-cli")' in content
    assert '_build_agent_exe("mcp_entry.py", "handwrite-mcp")' in content


def test_release_workflow_bundles_agent_executables() -> None:
    """GitHub Release 只发布单文件版，Windows 便携 zip 与单文件 exe 都携带 CLI/MCP。"""
    root = Path(__file__).resolve().parent.parent
    workflow = (root / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    assert "HANDWRITESIM_ONEDIR" not in workflow
    assert "HandWriteSim-fast" not in workflow
    assert "dist-onedir" not in workflow
    assert 'Copy-Item "dist/handwrite-cli.exe" "staging/"' in workflow
    assert 'Copy-Item "dist/handwrite-mcp.exe" "staging/"' in workflow
    assert "staging-fast" not in workflow
    # 单文件便携 zip 与单文件升级 exe 的上传步骤缺一不可
    assert "Upload single-file exe (Windows)" in workflow
    assert "path: ${{ matrix.artifact }}.exe" in workflow
    assert "Upload fast-start" not in workflow
    assert 'cp "dist/handwrite-cli" staging/' in workflow
    assert 'cp "dist/handwrite-mcp" staging/' in workflow
    build_ps1 = (root / "build.ps1").read_text(encoding="utf-8-sig")
    assert "Copy-AgentExes" in build_ps1
    assert "handwrite-cli.exe" in build_ps1 and "handwrite-mcp.exe" in build_ps1
    assert "Copy-AgentExes $staging" in build_ps1
    assert "Copy-AgentExes $fast" not in build_ps1
    assert "HANDWRITESIM_ONEDIR" not in build_ps1
    assert "HandWriteSim-fast" not in build_ps1
    assert "dist-onedir" not in build_ps1


def test_only_single_file_build_is_configured() -> None:
    """已移除快速启动文件夹版：spec / build.ps1 / workflow / Release 说明只剩单文件版。"""
    root = Path(__file__).resolve().parent.parent
    spec = _read_spec()
    assert "HANDWRITESIM_ONEDIR" not in spec
    assert "COLLECT(" not in spec
    assert "exclude_binaries=True" not in spec
    assert "_ONEDIR" not in spec
    build_ps1 = (root / "build.ps1").read_text(encoding="utf-8-sig")
    assert "HandWriteSim-fast" not in build_ps1
    assert "dist-onedir" not in build_ps1
    assert "build-onedir" not in build_ps1
    workflow = (root / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    assert "onedir" not in workflow
    assert "fast-start" not in workflow
    release_body = (root / "packaging" / "release-body.md").read_text(encoding="utf-8")
    assert "HandWriteSim-fast" not in release_body
    assert "快速启动" not in release_body
    assert "HandWriteSim-windows-x86_64.exe" in release_body


def test_build_ps1_keeps_utf8_bom_for_windows_powershell() -> None:
    """build.ps1 含中文字符串：必须带 UTF-8 BOM，Windows PowerShell 5.1 才能正确读取。"""
    root = Path(__file__).resolve().parent.parent
    raw = (root / "build.ps1").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "build.ps1 缺少 UTF-8 BOM（PowerShell 5.1 会按 ANSI 误读中文）"
    text = raw.decode("utf-8-sig")
    assert "HandWriteSim.exe" in text and "HandWriteSim-fast" not in text


def test_spec_keeps_qt_svg_and_filters_plugin_binaries() -> None:
    """打包版必须保留 Qt6Svg.dll 与 qsvg/qsvgicon 插件，否则主题里的 SVG 箭头全部消失。

    根因（v0.7.0）：spec 的二进制剔除清单误删 Qt6Svg.dll，同时 Qt 插件在
    PyInstaller 6 里进入 a.binaries 而不是 a.datas，只过滤 a.datas 的
    ``_keep_qt_plugins`` 形同虚设——qsvg.dll / qsvgicon.dll 留在包里却缺少
    Qt6Svg.dll 依赖，折叠箭头、下拉箭头、翻页箭头与关闭图标全部不显示。
    """
    import re

    root = Path(__file__).resolve().parent.parent
    content = _read_spec()
    code = "\n".join(line.split("#", 1)[0] for line in content.splitlines())
    # Qt6Svg.dll 不得出现在剔除规则中（注释里说明原因可以）
    assert re.search(r'not\s+in\s*\([^)]*"Qt6Svg\.dll"', code) is None
    assert "Qt6Svg.dll" not in code
    # imageformats 保留 qsvg；iconengines 保留 qsvgicon
    assert '"qsvg"' in content
    assert '"qsvgicon"' in content
    # 插件过滤必须同时作用于 binaries（PyInstaller 6 的 Qt 插件所在位置）
    binary_blocks = re.findall(r"a\.binaries\s*=\s*TOC\((.*?)\n\s*\)", content, re.S)
    assert any("_keep_qt_plugins(name)" in block for block in binary_blocks), (
        "a.binaries 未经过 _keep_qt_plugins 过滤：Qt 插件会全量进包"
    )
    # 当前 PySide6 自带 Qt6Svg.dll 与 qsvg/qsvgicon 插件，确保打包源文件存在
    import PySide6

    qt_root = Path(PySide6.__file__).resolve().parent
    if (qt_root / "Qt6Svg.dll").exists():
        assert (qt_root / "Qt6Svg.dll").is_file()
        assert (qt_root / "plugins" / "imageformats" / "qsvg.dll").is_file()
        assert (qt_root / "plugins" / "iconengines" / "qsvgicon.dll").is_file()
