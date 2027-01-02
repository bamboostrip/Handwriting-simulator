# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（onefile 单文件模式，便于分发）。

打包产物为单个 HandWriteSim 可执行文件，运行时自解压到临时目录，
无需携带 _internal 等附加文件夹，单文件即可拷贝分发。
UI 资源（ui/3d.ico）一并打入，窗口图标直接嵌入可执行文件。

跨平台：通过 sys.platform 分支适配三平台差异——
- imageformats 插件文件名随平台不同（qjpeg.dll / libqjpeg.so / libqjpeg.dylib）
- 未使用 Qt DLL 的剔除清单仅 Windows 实测可安全移除，其余平台保留
- 图标仅 Windows 支持 .ico，Linux/macOS 不指定（用默认图标）

体积优化：
- excludes 排除 PyInstaller hook 全量收集的未使用模块（scipy 仅用 ndimage
  及其依赖链 special/linalg；PySide6 仅用 QtCore/QtGui/QtWidgets）
- Qt 平台插件按需收集，imageformats 只保留 jpeg/webp/ico/svg，iconengines 只保留 svg
- Windows 下剔除未使用的 Qt6Pdf/Qt6Network DLL 与 opengl32sw 软件渲染器；
  **Qt6Svg 必须保留**（QSS 里的折叠 / 翻页 / 下拉 / 关闭 SVG 图标依赖它）
  （QWidgets 光栅渲染不需要 OpenGL）
"""
import os
import sys

import PySide6.QtCore
from PyInstaller.building.datastruct import TOC
from PyInstaller.utils.hooks import collect_submodules

_IS_WIN = sys.platform.startswith("win")
_IS_MAC = sys.platform == "darwin"
# 默认 onefile；设置 HANDWRITESIM_ONEDIR=1 时产出文件夹版（免每次启动解包）。
_ONEDIR = os.environ.get("HANDWRITESIM_ONEDIR") == "1"

# PySide6 轮子布局：Windows 下 Qt 库/插件直接在 PySide6/ 下；
# Linux/macOS 在 PySide6/Qt/ 下（与 PyInstaller 的 qt_rel_dir 一致）。
# PySide6 是普通包（带 __init__.py，__file__ 可用）；这里通过 QtCore 模块定位
# 包目录，写法不依赖包的 __init__ 布局。
_pyside_root = os.path.dirname(PySide6.QtCore.__file__)
_qt_rel_dir = "PySide6" if _IS_WIN else os.path.join("PySide6", "Qt")
_qt_root = _pyside_root if _IS_WIN else os.path.join(_pyside_root, "Qt")

# UI 资源 + Qt 运行时插件（排除未用 Qt 模块后 hook 不再自动收集插件，
# 必须显式加入，否则 GUI 无法启动）
# 只打包窗口图标 3d.ico；png 图标源文件仅留存仓库，不进 exe（避免多余体积）
datas = [
    ("ui/3d.ico", "ui"),
    ("ui/arrow_down.svg", "ui"),
    ("ui/arrow_down_dark.svg", "ui"),
    ("ui/arrow_left.svg", "ui"),
    ("ui/arrow_left_dark.svg", "ui"),
    ("ui/arrow_right.svg", "ui"),
    ("ui/arrow_right_dark.svg", "ui"),
    ("ui/close.svg", "ui"),
    ("ui/close_dark.svg", "ui"),
    ("ui/lock.svg", "ui"),
    # 主题 QSS 模板（外部资源，运行时经 importlib.resources 读取）
    ("src/handwritesim/gui/theme/base.qss.tmpl", "handwritesim/gui/theme"),
]
for _sub in (
    "plugins/platforms",   # 窗口平台插件（qwindows/libqxcb/libqcocoa）
    "plugins/styles",      # 界面样式
    "plugins/generic",     # 触摸支持
    "plugins/tls",         # 网络 TLS 后端
):
    _src = os.path.join(_qt_root, _sub)
    if os.path.isdir(_src):
        datas.append((_src, os.path.join(_qt_rel_dir, _sub)))

# imageformats 按需收集，文件名随平台不同：
# Windows: qjpeg.dll / qico.dll；Linux: libqjpeg.so；macOS: libqjpeg.dylib。
# PNG 为 Qt 内置格式无需插件；qico 仅 Windows 需要（ico 窗口图标）；
# qwebp 用于 webp 背景（内置背景素材已统一为 webp 格式）；
# qsvg 用于主题 QSS 的 SVG 图标（折叠 / 翻页 / 下拉 / 关闭箭头）。
_keep_images = {"qjpeg", "qwebp", "qsvg"}
if _IS_WIN:
    _keep_images.add("qico")


def _img_stem(name: str) -> str:
    """qjpeg.dll / libqjpeg.so / libqjpeg.dylib -> qjpeg。"""
    base = name.split(".")[0]
    return base[3:] if base.startswith("lib") else base


_img_dir = os.path.join(_qt_root, "plugins", "imageformats")
if os.path.isdir(_img_dir):
    for _name in os.listdir(_img_dir):
        if _img_stem(_name) in _keep_images:
            datas.append(
                (
                    os.path.join(_img_dir, _name),
                    os.path.join(_qt_rel_dir, "plugins", "imageformats"),
                )
            )

# 未使用模块排除清单：
# - scipy 仅使用 ndimage，排除其余子模块
#   （注意：scipy.special 是 ndimage._interpolation 的依赖，scipy.linalg
#   又是 special._ellip_harm_2 的依赖，二者必须保留）
# - PySide6 仅使用 QtCore/QtGui/QtWidgets，排除其余 Qt 模块
#   （其 DLL 多为 CFG 保护无法 UPX 压缩，排除收益最大）
# 注意：QtNetwork/QtSvg/QtPdf 是 QtGui 依赖链的一部分，不能排除
_excludes = [
    "scipy.optimize", "scipy.stats",
    "scipy.spatial", "scipy.fft", "scipy.integrate", "scipy.interpolate",
    "scipy.signal", "scipy.sparse", "scipy.cluster", "scipy.constants",
    "scipy.io", "scipy.misc", "scipy.odr", "scipy.datasets",
    "PIL._avif",  # AVIF 格式支持，项目不需要
    "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "PySide6.QtPrintSupport",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtSql",
    "PySide6.QtTest", "PySide6.QtXml", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtQuickWidgets", "PySide6.QtQuick3D", "PySide6.QtQuickControls2",
    "PySide6.QtQuickDialogs2", "PySide6.QtShaderTools", "PySide6.QtDesigner",
    "PySide6.QtCharts", "PySide6.QtDBus", "PySide6.QtHelp",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtSensors",
    "PySide6.QtSerialPort", "PySide6.QtStateMachine", "PySide6.QtTextToSpeech",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning",
    "PySide6.QtLocation", "PySide6.QtRemoteObjects", "PySide6.QtConcurrent",
    "PySide6.QtCore5Compat",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=collect_submodules("handwritesim"),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=_excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    noarchive=False,
)

# 从收集结果中剔除未使用的 Qt DLL（Qt6Gui/Qt6Widgets 不依赖它们）：
# - Qt6Pdf（PDF 模块）
# - opengl32sw（Qt 软件 OpenGL 渲染器，QWidgets 光栅渲染不需要）
# - Qt6Network（Qt 网络模块；本应用网络走 Python 标库 urllib，不走 QtNetwork）
# **不能剔除 Qt6Svg.dll**：主题 QSS 用 qproperty-icon / image: url(*.svg) 绘制折叠
# 箭头、下拉箭头、翻页箭头与关闭图标，qsvg 插件 / qsvgicon 图标引擎都依赖它；
# v0.7.0 打包版曾误删 Qt6Svg.dll，导致打包版所有 SVG 图标全部消失（折叠分组只剩
# 空白，用户看不出可以展开），见 tests/test_build_spec.py。
# 注意：仅 Windows 实测可安全移除（文件名固定为 *.dll）；Linux/macOS 的
# 动态链接关系未经实测，保留原文件避免启动失败。
# 警告：绝不能剔除 libssl-3-x64.dll / libcrypto-3-x64.dll——它们是 CPython
# _ssl.pyd 的依赖，检查更新/下载走 https（urllib）必须有它们。v0.4.0/v0.4.1
# 曾误删导致打包版“无法连接至 GitHub Releases API”，见 tests/test_build_spec.py。
if _IS_WIN:
    a.binaries = TOC(
        (name, path, typecode)
        for name, path, typecode in a.binaries
        if os.path.basename(name)
        not in ("Qt6Pdf.dll", "opengl32sw.dll", "Qt6Network.dll")
    )

# hook 默认全量收集 Qt 插件（imageformats 十余个、iconengines 等），
# 按需过滤：iconengines 只保留 qsvgicon（QSS 的 qproperty-icon 走 SVG 图标引擎），
# imageformats 只留 jpeg/webp/ico/svg（PNG 为 Qt 内置格式无需插件）。
# Qt 插件在 PyInstaller 6 里进入 a.binaries 而非 a.datas，两处都要过滤，
# 否则清单形同虚设、插件全量进包（v0.7.0 的 dist 里 qgif/qti 等就全都还在）。
def _keep_qt_plugins(name: str) -> bool:
    """按需保留 Qt 插件，返回 False 表示剔除。"""
    if "plugins" not in name:
        return True
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    if "iconengines" in name:
        return _img_stem(base) == "qsvgicon"
    if "imageformats" in name:
        return _img_stem(base) in _keep_images
    return True


a.binaries = TOC(
    (name, path, typecode)
    for name, path, typecode in a.binaries
    if _keep_qt_plugins(name)
)
a.datas = TOC(
    (name, path, typecode)
    for name, path, typecode in a.datas
    if _keep_qt_plugins(name)
)

pyz = PYZ(a.pure)

# Windows 单文件版启动画面：onefile 自解压期间立即显示品牌窗口 + Tcl 转圈动画，
# 解压完成进入主界面后由 app.py 调用 pyi_splash.close() 关闭。
# 文件夹版（onedir）启动已经很快，不显示 splash；macOS 不支持 PyInstaller splash。
_SPLASH_SPINNER_TCL = r"""
set _spinner_angle 0
.root.canvas create arc 40 227 62 249 -start 0 -extent 100 -style arc -outline "#2ee6a6" -width 2 -tags spinner
proc _hw_spin {} {
    global _spinner_angle
    set _spinner_angle [expr {($_spinner_angle + 30) % 360}]
    .root.canvas itemconfigure spinner -start $_spinner_angle
    after 80 _hw_spin
}
after 80 _hw_spin
"""

_splash = None
if _IS_WIN and not _ONEDIR:
    try:
        from PyInstaller.building.splash import Splash

        class _SplashWithSpinner(Splash):
            """在 PyInstaller splash 的 Tcl 脚本末尾追加转圈动画。"""

            def generate_script(self):
                script = super().generate_script() + _SPLASH_SPINNER_TCL
                try:
                    with open(self.script_name, "w", encoding="utf-8") as _f:
                        _f.write(script)
                except OSError:
                    pass
                return script

        _splash = _SplashWithSpinner(
            os.path.join(SPECPATH, "ui", "splash.png"),
            binaries=a.binaries,
            datas=a.datas,
            text_pos=None,
            always_on_top=True,
            center="primary",
            max_img_size=(560, 300),
        )
    except SystemExit as exc:
        # 构建机缺少 Tk 时优雅降级为无启动画面，不让整个打包失败
        print(f"[spec] splash disabled: {exc}")
        _splash = None

_exe_kwargs = dict(
    name="HandWriteSim",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX 压缩会破坏 macOS 签名，非 macOS 平台可用（未安装 upx 时自动跳过）
    upx=not _IS_MAC,
    # UPX 5.x 压不了新工具链的 CFG 保护 DLL（如 CPython 3.14 的 python3.dll，
    # 报 NotCompressibleException），显式排除以免构建日志刷 traceback；
    # 被排除的文件仅以原样打入，体积影响约数 MB
    upx_exclude=["python3*.dll", "api-ms-win-*.dll"],
    console=False,
    disable_windowed_traceback=False,
    # 图标仅 Windows 支持 .ico；Linux/macOS 不指定（PyInstaller 默认图标）
    icon="ui/3d.ico" if _IS_WIN else None,
)

if _ONEDIR:
    # 文件夹版：EXE 不内嵌依赖，依赖放在同目录 _internal/，启动无需解包。
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        **_exe_kwargs,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=not _IS_MAC,
        upx_exclude=["python3*.dll", "api-ms-win-*.dll"],
        name="HandWriteSim",
    )
else:
    _splash_args = [_splash, _splash.binaries] if _splash is not None else []
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        *_splash_args,
        [],
        **_exe_kwargs,
    )

# ---------------------------------------------------------------------------
# Agent 可执行文件（CLI / MCP）：无 Qt 的独立 console exe，随便携包分发。
# 只在 onefile 主构建中产出（第二次 onedir 构建复用这批 exe，避免重复打包）：
#   handwrite-cli.exe  <- packaging/cli_entry.py  (handwrite-cli 的 PyInstaller 入口)
#   handwrite-mcp.exe  <- packaging/mcp_entry.py  (handwrite-mcp 的 PyInstaller 入口)
# 独立 Analysis 不收集 PySide6/GUI 模块，不改变 GUI 单文件 / 文件夹产物。
# ---------------------------------------------------------------------------
def _build_agent_exe(script_name, exe_name):
    """构建一个无 Qt 的 console 单文件 exe（CLI / MCP）。"""
    agent_analysis = Analysis(
        [os.path.join(SPECPATH, "packaging", script_name)],
        pathex=[os.path.join(SPECPATH, "src")],
        binaries=[],
        datas=[],
        hiddenimports=[],
        hookspath=[],
        hooksconfig={},
        runtime_hooks=[],
        # 排除 GUI 依赖：CLI/MCP 只走 handwritesim.core + agent_ops。
        excludes=_excludes + ["PySide6", "PyQt5", "PyQt6", "tkinter"],
        win_no_prefer_redirects=False,
        win_private_assemblies=False,
        noarchive=False,
    )
    agent_pyz = PYZ(agent_analysis.pure)
    return EXE(
        agent_pyz,
        agent_analysis.scripts,
        agent_analysis.binaries,
        agent_analysis.zipfiles,
        agent_analysis.datas,
        [],
        name=exe_name,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=not _IS_MAC,
        upx_exclude=["python3*.dll", "api-ms-win-*.dll"],
        console=True,
        disable_windowed_traceback=False,
        icon="ui/3d.ico" if _IS_WIN else None,
    )


if not _ONEDIR:
    agent_cli_exe = _build_agent_exe("cli_entry.py", "handwrite-cli")
    agent_mcp_exe = _build_agent_exe("mcp_entry.py", "handwrite-mcp")
