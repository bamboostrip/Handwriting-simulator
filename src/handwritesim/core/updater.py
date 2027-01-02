"""软件版本检查与便携版自动更新模块。

提供 GitHub Releases 最新版本查询、语义化版本比对、
分块下载、便携版进程安全替换重启以及更新配置管理（QSettings）。
"""

from __future__ import annotations

import html
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSettings

from .app_settings import _SETTINGS_APPLICATION, _SETTINGS_ORGANIZATION
from .net import describe_ssl_error, ssl_context

logger = logging.getLogger(__name__)

# 最近一次检查失败的原因（含证书问题的可操作建议），供界面提示使用
last_error: str | None = None

GITHUB_OWNER = "bamboostrip"
GITHUB_REPO = "Handwriting-simulator"
GITHUB_API_LATEST_RELEASE = (
    f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
)
GITHUB_REPO_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
RUST_REPO_URL = "https://github.com/bamboostrip/Handwriting-sim-rs"
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_KEY_AUTO_CHECK = "auto_check_update"
_KEY_SKIPPED_VERSION = "skipped_version"


@dataclass
class UpdateInfo:
    """版本更新信息。"""

    version: str
    tag_name: str
    title: str
    body: str
    html_url: str
    asset_name: str = ""
    asset_url: str = ""
    asset_size: int = 0
    asset_sha256: str = ""
    asset_kind: str = ""


def _digest_sha256(digest: object) -> str:
    """解析 GitHub Release API 的 ``sha256:<hex>`` 摘要，非法值返回空串。"""
    if isinstance(digest, str) and digest.lower().startswith("sha256:"):
        value = digest.split(":", 1)[1].strip().lower()
        if re.fullmatch(r"[0-9a-f]{64}", value):
            return value
    return ""


def _asset_kind(name: str) -> str:
    lower = name.lower()
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".exe"):
        return "exe"
    return ""


def _pick_update_asset(
    assets: list[tuple[str, str, int, str]],
) -> tuple[str, str, int, str]:
    """只挑选单文件 .exe 更新资产（项目只发布单文件版）。

    旧版客户端更新器只认这个资产，必须继续发布；找不到时留空，由界面回退
    浏览器下载。
    """
    exes = [
        entry
        for entry in assets
        if entry[0].lower().endswith(".exe")
        and "handwritesim" in entry[0].lower()
    ]
    for entry in exes:
        if "windows" in entry[0].lower():
            return entry
    return exes[0] if exes else ("", "", 0, "")


def clean_version(v: str) -> str:
    """清理版本号字符串，去除前导 'v'、'V' 及首尾空白。"""
    v = v.strip()
    if v.startswith(("v", "V")):
        v = v[1:]
    return v


def parse_version_tuple(v: str) -> tuple[int, ...]:
    """将版本号解析为整数元组以便比较（如 '0.3.1' -> (0, 3, 1)）。"""
    cleaned = clean_version(v)
    parts = re.split(r"[^\d]+", cleaned)
    numbers = []
    for p in parts:
        if p.isdigit():
            numbers.append(int(p))
    return tuple(numbers) if numbers else (0,)


def compare_versions(v1: str, v2: str) -> int:
    """比较两个版本号。

    返回：
        -1: v1 < v2
         0: v1 == v2
         1: v1 > v2
    """
    t1 = parse_version_tuple(v1)
    t2 = parse_version_tuple(v2)

    # 补齐长度
    max_len = max(len(t1), len(t2))
    t1_padded = t1 + (0,) * (max_len - len(t1))
    t2_padded = t2 + (0,) * (max_len - len(t2))

    if t1_padded < t2_padded:
        return -1
    elif t1_padded > t2_padded:
        return 1
    return 0


def trim_release_notes_markdown(md: str) -> str:
    """从 Release 说明中只保留 `## 更新内容` 一节。

    对齐 Rust 版同名逻辑：软件内弹窗只展示更新介绍，截掉其后的
    下载说明 / 字体说明等每版重复的固定样板。无 `## ` 标题时原样返回。
    """
    lines = md.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip() == "## 更新内容"), None)
    if start is None:
        return md
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    return "\n".join(lines[start:end]).strip() or md


def is_auto_check_enabled() -> bool:
    """检查是否启用了启动时自动检查更新（默认 True）。"""
    settings = QSettings(_SETTINGS_ORGANIZATION, _SETTINGS_APPLICATION)
    val = settings.value(_KEY_AUTO_CHECK, True)
    if isinstance(val, str):
        return val.lower() in ("true", "1")
    return bool(val)


def set_auto_check_enabled(enabled: bool) -> None:
    """设置是否启用启动时自动检查更新。"""
    settings = QSettings(_SETTINGS_ORGANIZATION, _SETTINGS_APPLICATION)
    settings.setValue(_KEY_AUTO_CHECK, enabled)


def get_skipped_version() -> str:
    """获取用户选择跳过的版本号。"""
    settings = QSettings(_SETTINGS_ORGANIZATION, _SETTINGS_APPLICATION)
    return str(settings.value(_KEY_SKIPPED_VERSION, "") or "")


def set_skipped_version(version: str) -> None:
    """设置用户跳过的版本号。"""
    settings = QSettings(_SETTINGS_ORGANIZATION, _SETTINGS_APPLICATION)
    settings.setValue(_KEY_SKIPPED_VERSION, version)


class _HTMLToMarkdown(HTMLParser):
    """简易 HTML -> Markdown/纯文本转换器，只保留首个小节并规范化。"""

    def __init__(self) -> None:
        super().__init__()
        self.result: list[str] = []
        self.h2_count = 0
        self.stop = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.stop:
            return
        if tag == "h2":
            self.h2_count += 1
            if self.h2_count > 1:
                self.stop = True
                return
            self.result.append("\n\n## ")
        elif tag == "h3":
            self.result.append("\n\n### ")
        elif tag == "h4":
            self.result.append("\n\n#### ")
        elif tag == "li":
            self.result.append("\n- ")
        elif tag == "code":
            self.result.append("`")
        elif tag == "br":
            self.result.append("\n")
        elif tag in ("p", "div", "ul", "ol", "table", "tr", "blockquote", "pre", "section"):
            self.result.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.stop:
            return
        if tag == "code":
            self.result.append("`")
        elif tag in ("p", "div", "h2", "h3", "h4", "li"):
            self.result.append("\n")

    def handle_data(self, data: str) -> None:
        if self.stop:
            return
        self.result.append(data)


def html_release_body_to_text(raw_html: str) -> str:
    """将 Atom 订阅源中的 Release 正文 HTML 转为 Markdown/纯文本，并截去后续样板。"""
    parser = _HTMLToMarkdown()
    parser.feed(html.unescape(raw_html))
    text = "".join(parser.result)
    lines = [l.rstrip() for l in text.splitlines()]
    merged: list[str] = []
    pending_bullet = False
    for line in lines:
        stripped = line.strip()
        if stripped == "-":
            pending_bullet = True
            continue
        if not stripped:
            if not pending_bullet and (not merged or merged[-1] != ""):
                merged.append("")
            continue
        if pending_bullet:
            merged.append(f"- {stripped}")
            pending_bullet = False
        else:
            merged.append(stripped)
    return "\n".join(merged).strip()


def _urlopen(req: urllib.request.Request, timeout: float):
    """统一走 :func:`ssl_context` 的 urlopen（CA 信任与系统一致）。"""
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())


def _note_failure(prefix: str, exc: BaseException) -> str:
    """记录失败原因：证书问题给出可操作建议，其余保留原始信息。"""
    global last_error
    last_error = describe_ssl_error(exc) or f"{prefix}：{exc}"
    return last_error


def _attach_expanded_assets(
    repo_url: str,
    tag_name: str,
    timeout: float = 6.0,
) -> tuple[str, str, int, str]:
    """从 Releases expanded_assets 页面提取单文件 exe 资产直链。"""
    try:
        url = f"{repo_url}/releases/expanded_assets/{tag_name}"
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        with _urlopen(req, timeout) as resp:
            html_text = resp.read().decode("utf-8", errors="replace")

        matches = re.findall(
            r'href=["\'](/[^"\']+/releases/download/[^"\']+)["\']',
            html_text,
        )
        assets: list[tuple[str, str, int, str]] = []
        for path in matches:
            filename = os.path.basename(path)
            if filename.lower().endswith((".exe", ".zip")):
                download_url = f"https://github.com{path}" if path.startswith("/") else path
                assets.append((filename, download_url, 0, ""))
        return _pick_update_asset(assets)
    except Exception as exc:
        logger.debug("attach_expanded_assets 获取直链失败: %s", exc)
    return "", "", 0, ""


def _fetch_from_api(
    api_url: str,
    current_version: str,
    timeout: float,
) -> UpdateInfo | None:
    """第 1 级：查询 GitHub REST API。"""
    try:
        req = urllib.request.Request(
            api_url,
            headers={
                "User-Agent": f"HandwritingSimulator/{current_version} (Windows; Python)",
                "Accept": "application/vnd.github.v3+json",
            },
        )
        with _urlopen(req, timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        tag_name = data.get("tag_name", "")
        latest_version = clean_version(tag_name)
        title = data.get("name", "") or tag_name
        body = trim_release_notes_markdown(data.get("body", "") or "暂无更新说明。")
        html_url = data.get("html_url", GITHUB_REPO_URL)

        assets: list[tuple[str, str, int, str]] = []
        for a in data.get("assets", []):
            name = a.get("name", "")
            assets.append(
                (
                    name,
                    a.get("browser_download_url", ""),
                    int(a.get("size", 0) or 0),
                    _digest_sha256(a.get("digest")),
                )
            )
        asset_name, asset_url, asset_size, asset_sha256 = _pick_update_asset(assets)

        return UpdateInfo(
            version=latest_version,
            tag_name=tag_name,
            title=title,
            body=body,
            html_url=html_url,
            asset_name=asset_name,
            asset_url=asset_url,
            asset_size=asset_size,
            asset_sha256=asset_sha256,
            asset_kind=_asset_kind(asset_name),
        )
    except Exception as exc:
        logger.warning(
            "GitHub REST API 检查更新失败 (%s)，将尝试备用源",
            _note_failure("GitHub API 请求失败", exc),
        )
        return None


def _fetch_from_atom_feed(
    repo_url: str,
    current_version: str,
    timeout: float = 8.0,
) -> UpdateInfo | None:
    """第 2 级：查询 Releases Atom 订阅源（免 API 60次/小时限制）。"""
    try:
        atom_url = f"{repo_url}/releases.atom"
        req = urllib.request.Request(atom_url, headers={"User-Agent": BROWSER_UA})
        with _urlopen(req, timeout) as resp:
            xml_text = resp.read().decode("utf-8", errors="replace")

        root = ET.fromstring(xml_text)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        if entry is None:
            return None

        link_el = entry.find("atom:link[@rel='alternate']", ns)
        if link_el is None:
            link_el = entry.find("atom:link", ns)
        link = link_el.get("href", "") if link_el is not None else ""

        title_el = entry.find("atom:title", ns)
        title_text = title_el.text.strip() if title_el is not None and title_el.text else ""

        if "/releases/tag/" in link:
            tag_name = link.rsplit("/", 1)[-1]
        else:
            tag_name = title_text

        version = clean_version(tag_name)
        content_el = entry.find("atom:content", ns)
        raw_content = content_el.text if content_el is not None and content_el.text else ""
        body = html_release_body_to_text(raw_content) or "暂无更新说明。"
        html_url = link or f"{repo_url}/releases/tag/{tag_name}"

        info = UpdateInfo(
            version=version,
            tag_name=tag_name,
            title=title_text or f"手写模拟器 {tag_name}",
            body=body,
            html_url=html_url,
        )

        asset_name, asset_url, asset_size, asset_sha256 = _attach_expanded_assets(
            repo_url, tag_name, timeout=timeout
        )
        info.asset_name = asset_name
        info.asset_url = asset_url
        info.asset_size = asset_size
        info.asset_sha256 = asset_sha256
        info.asset_kind = _asset_kind(asset_name)

        return info
    except Exception as exc:
        logger.warning(
            "Releases Atom 订阅源查询失败 (%s)，将尝试网页重定向探测",
            _note_failure("Atom 订阅源请求失败", exc),
        )
        return None


def _fetch_from_web_redirect(
    repo_url: str,
    current_version: str,
    timeout: float = 6.0,
) -> UpdateInfo | None:
    """第 3 级：网页 302 重定向探测最新 Tag（兜底方案，无 API 限制）。"""
    try:
        url = f"{repo_url}/releases/latest"
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        with _urlopen(req, timeout) as resp:
            final_url = resp.geturl()

        if "/releases/tag/" in final_url:
            tag_part = final_url.split("/releases/tag/", 1)[-1]
            tag_name = re.split(r"[/?#]", tag_part)[0]
            version = clean_version(tag_name)
            info = UpdateInfo(
                version=version,
                tag_name=tag_name,
                title=f"手写模拟器 {tag_name}",
                body=f"发现新版本发布！请前往 GitHub Release 页面查看：\n\n{final_url}",
                html_url=final_url,
            )
            asset_name, asset_url, asset_size, asset_sha256 = _attach_expanded_assets(
                repo_url, tag_name, timeout=timeout
            )
            info.asset_name = asset_name
            info.asset_url = asset_url
            info.asset_size = asset_size
            info.asset_sha256 = asset_sha256
            info.asset_kind = _asset_kind(asset_name)
            return info
    except Exception as exc:
        logger.warning("网页重定向探测失败: %s", _note_failure("网页重定向探测失败", exc))
    return None


def check_for_updates(
    current_version: str,
    timeout: float = 5.0,
    check_all: bool = False,
    api_url: str = GITHUB_API_LATEST_RELEASE,
    repo_url: str = GITHUB_REPO_URL,
    cancel_event: threading.Event | None = None,
) -> UpdateInfo | None:
    """多级容灾检查 GitHub 发布版本。

    优先级：
    1. GitHub REST API（结构化信息最全）
    2. Releases Atom 订阅源 + expanded_assets 资产页（github.com 域，免 API 频次限制）
    3. 网页 302 重定向探测（无 API 限制，兜底获取最新 Tag）

    Args:
        current_version: 当前软件版本号（如 "0.3.1"）
        timeout: 网络请求超时时间（秒）
        check_all: 是否忽略版本比较强制返回最新 Release 信息（用于关于界面查询）
        api_url: API 请求地址
        repo_url: GitHub 仓库页面主地址
        cancel_event: 可选的取消事件；置位后在各级备用源之间停止继续请求

    Returns:
        若有更新（或 check_all=True）且查询成功返回 UpdateInfo，否则返回 None。
    """
    def _cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    global last_error
    last_error = None
    if _cancelled():
        return None
    info = _fetch_from_api(api_url, current_version, timeout)
    if info is None and repo_url and not _cancelled():
        info = _fetch_from_atom_feed(repo_url, current_version, timeout)
    if info is None and repo_url and not _cancelled():
        info = _fetch_from_web_redirect(repo_url, current_version, timeout)

    if info is None:
        return None

    if check_all or compare_versions(info.version, current_version) > 0:
        return info
    return None


def download_file(
    url: str,
    dest_path: Path,
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
    chunk_size: int = 65536,
    timeout: float = 30.0,
) -> bool:
    """从指定 URL 分块下载文件到本地，并报告进度。

    Args:
        url: 下载地址
        dest_path: 本地保存路径
        progress_callback: 进度回调 (received_bytes, total_bytes)
        cancel_event: 取消事件
        chunk_size: 分块大小
        timeout: 超时时间

    Returns:
        下载是否成功完成
    """
    global last_error
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        temp_dest = dest_path.with_suffix(dest_path.suffix + ".download")

        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "HandwritingSimulator-Updater (Windows)",
            },
        )

        with _urlopen(req, timeout) as response:
            total_size = int(response.headers.get("Content-Length", 0))
            received = 0

            with open(temp_dest, "wb") as f:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        temp_dest.unlink(missing_ok=True)
                        return False

                    chunk = response.read(chunk_size)
                    if not chunk:
                        break

                    f.write(chunk)
                    received += len(chunk)
                    if progress_callback:
                        progress_callback(received, total_size)

        if total_size > 0 and received != total_size:
            temp_dest.unlink(missing_ok=True)
            last_error = f"下载未完成：预期 {total_size} 字节，实际收到 {received} 字节"
            logger.warning("%s", last_error)
            return False

        if temp_dest.exists():
            if dest_path.exists():
                dest_path.unlink()
            temp_dest.rename(dest_path)
            return True
        return False

    except Exception as exc:  # noqa: BLE001 - 下载失败不抛给界面，记录原因即可
        if "temp_dest" in locals() and temp_dest.exists():
            try:
                temp_dest.unlink(missing_ok=True)
            except OSError:
                pass
        logger.warning("%s", _note_failure("下载更新包失败", exc))
        return False



def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_downloaded_asset(info: UpdateInfo, path: Path) -> str | None:
    """下载完成后校验大小、SHA-256（若提供）与 PE 文件头；通过返回 None。

    自动更新只接受单文件 .exe 更新包，zip 便携包不参与自动替换。
    """
    try:
        if not path.is_file():
            return "下载文件不存在"
        actual_size = path.stat().st_size
        if actual_size <= 0:
            return "下载文件为空"
        if info.asset_size > 0 and actual_size != info.asset_size:
            return (
                f"更新包大小不匹配（预期 {info.asset_size} 字节，"
                f"实际 {actual_size} 字节），请重试"
            )
        if info.asset_sha256 and _sha256_file(path).lower() != info.asset_sha256.lower():
            return "更新包 SHA-256 校验失败，文件可能不完整或已被替换"
        name = (info.asset_name or path.name).lower()
        if not name.endswith(".exe"):
            return "更新包不是有效的 Windows 可执行文件"
        with open(path, "rb") as f:
            if f.read(2) != b"MZ":
                return "更新包不是有效的 Windows 可执行文件"
    except OSError as exc:
        return f"读取更新包失败：{exc}"
    return None


def _write_vbs(path: Path, content: str) -> None:
    """写入可由 WSH 正确解析的 VBScript。

    wscript 对无 BOM 的 UTF-8 会按系统 ANSI 代码页读取；路径含中文用户名时
    启动脚本会找不到目标文件，因此统一写 UTF-16 LE + BOM。
    """
    path.write_text(content, encoding="utf-16")


def build_updater_bat_content(
    new_file_path: Path,
    target_exe_path: Path,
    downloaded_file_path: Path,
    sleep_vbs_path: Path,
    launcher_vbs_path: Path | None = None,
) -> str:
    """生成 Windows 更新批处理脚本内容。

    流程：
    1. 循环尝试覆盖复制（最多 20 次，每次间隔 500ms），等待旧主进程完全退出释放文件锁；
    2. 覆盖成功后删除临时下载包与延时/启动脚本；
    3. 重新拉起新版 exe 并自删 bat。

    全程无窗口约束：延时与启动全部走 Windows GUI 子系统的 wscript，
    严禁任何控制台命令弹窗。
    """
    launcher_clean = (
        f'if exist "{launcher_vbs_path}" del /f /q "{launcher_vbs_path}" >nul\n'
        if launcher_vbs_path
        else ""
    )
    return f"""@echo off
chcp 65001 >nul
set /a tries=0
:copyloop
wscript //B //Nologo "{sleep_vbs_path}" >nul 2>&1
copy /y "{new_file_path}" "{target_exe_path}" >nul 2>&1 && goto copied
set /a tries+=1
if %tries% geq 20 goto copyfailed
goto copyloop

:copyfailed
if exist "{downloaded_file_path}" del /f /q "{downloaded_file_path}" >nul
if exist "{sleep_vbs_path}" del /f /q "{sleep_vbs_path}" >nul
{launcher_clean}(goto) 2>nul & del "%~f0"
exit /b 1

:copied
if exist "{downloaded_file_path}" del /f /q "{downloaded_file_path}" >nul
if exist "{sleep_vbs_path}" del /f /q "{sleep_vbs_path}" >nul
{launcher_clean}if not defined HANDWRITESIM_NO_RESTART start "" "{target_exe_path}"
(goto) 2>nul & del "%~f0"
"""


def apply_portable_update_and_restart(new_file_path: Path, target_exe_path: Path | None = None) -> None:
    """生成并启动便携版无锁替换脚本，退出当前进程并重新拉起新版。"""
    if target_exe_path is None:
        target_exe_path = Path(sys.executable).resolve()

    temp_dir = Path(os.environ.get("TEMP", os.getcwd()))
    pid = os.getpid()
    bat_file = temp_dir / f"handwritesim_updater_{pid}.bat"
    # 500ms 无窗口延时脚本（wscript 为 windows GUI 子系统，不分配任何终端控制台）
    sleep_vbs = temp_dir / f"handwritesim_sleep_{pid}.vbs"
    _write_vbs(sleep_vbs, "WScript.Sleep 500\r\n")
    launcher_vbs = temp_dir / f"handwritesim_launcher_{pid}.vbs"

    bat_content = build_updater_bat_content(
        Path(new_file_path), target_exe_path, Path(new_file_path), sleep_vbs, launcher_vbs
    )
    bat_file.write_text(bat_content, encoding="utf-8")

    # 通过 WScript.Shell.Run 以后台隐藏模式 (0 = vbHide) 启动批处理，
    # 彻底杜绝终端控制台黑框弹出，且完全独立于当前主进程。
    launcher_code = (
        f'Set WshShell = CreateObject("WScript.Shell")\r\n'
        f'WshShell.Run "cmd.exe /c " & Chr(34) & "{bat_file}" & Chr(34), 0, False\r\n'
    )
    _write_vbs(launcher_vbs, launcher_code)

    subprocess.Popen(
        ["wscript.exe", "//B", "//Nologo", str(launcher_vbs)],
        close_fds=True,
    )
