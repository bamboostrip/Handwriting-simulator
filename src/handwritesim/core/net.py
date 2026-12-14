"""HTTPS 证书信任：让 urllib 用「和系统一样」的可信根。

为什么需要这层：Python 的 SSL 只用 OpenSSL 的 CA 文件，而 macOS 上
「钥匙串访问」里信任的根证书（尤其是公司网关 / 代理软件的 HTTPS 解密证书）
不会自动进入 OpenSSL 的查找路径，于是任何 https 请求都会报
``CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate``。
本模块把三类根证书合到一起：

1. 环境变量 ``SSL_CERT_FILE`` / ``REQUESTS_CA_BUNDLE`` / ``CURL_CA_BUNDLE``
   （用户显式指定时优先，且不再叠加其它来源）；
2. ``certifi`` 内置的公共根证书（不依赖 Homebrew / 系统是否装了 CA 包）；
3. macOS：导出「系统 + 登录钥匙串」里的全部证书（等价于系统信任，含私有 CA）。

Windows 的 ``ssl.create_default_context()`` 本身就会读取系统证书存储，
Linux 会读取 ``/etc/ssl/certs``，因此这两端只需再叠加 certifi。

失败一律静默降级（返回默认上下文），绝不因为证书问题让软件起不来；
真正失败时由 :func:`describe_ssl_error` 给出可操作的提示。
"""

from __future__ import annotations

import logging
import os
import ssl
import subprocess
import sys
from functools import lru_cache

logger = logging.getLogger(__name__)

# 用户显式指定 CA 时优先采用（顺序即优先级）
_ENV_CA_KEYS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")

# macOS 证书库位置：系统级 + 当前用户
_MACOS_KEYCHAINS = (
    "/Library/Keychains/System.keychain",
    "~/Library/Keychains/login.keychain-db",
)

CERT_HELP = (
    "TLS 证书校验失败：当前网络环境（代理 / 公司网关的 HTTPS 解密）使用的根证书"
    "不在 Python 的可信列表里。\n\n"
    "可以这样解决：\n"
    "1. 关闭系统代理 / 代理软件的「HTTPS 解密（MITM）」后重试；\n"
    "2. 或把代理的根证书导入「钥匙串访问 → 系统」，并设为始终信任；\n"
    "3. 或设置环境变量 SSL_CERT_FILE 指向该证书的 .pem 文件，重启软件。"
)


def _env_ca_file() -> str | None:
    """读取用户指定的 CA 文件（不存在则忽略）。"""
    for key in _ENV_CA_KEYS:
        value = os.environ.get(key, "").strip()
        if value and os.path.isfile(value):
            return value
    return None


def _certifi_cafile() -> str | None:
    """certifi 内置根证书路径（未安装时返回 None）。"""
    try:
        import certifi  # noqa: PLC0415 - 可选依赖，缺失时降级

        path = certifi.where()
        return path if os.path.isfile(path) else None
    except Exception:  # noqa: BLE001 - 任何异常都只影响信任来源
        return None


def _macos_keychain_pem() -> str:
    """导出 macOS 钥匙串里的证书（PEM 文本，可能为空）。"""
    parts: list[str] = []
    for chain in _MACOS_KEYCHAINS:
        chain_path = os.path.expanduser(chain)
        try:
            result = subprocess.run(  # noqa: S603 - 固定命令与参数
                ["security", "find-certificate", "-a", "-p", chain_path],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0 and "BEGIN CERTIFICATE" in result.stdout:
            parts.append(result.stdout)
    return "\n".join(parts)


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    """构造用于 https 请求的 SSL 上下文（进程内缓存）。"""
    override = _env_ca_file()
    if override:
        logger.debug("使用环境变量指定的 CA：%s", override)
        try:
            return ssl.create_default_context(cafile=override)
        except (OSError, ssl.SSLError):
            logger.warning("环境变量指定的 CA 无法加载，回退默认信任链：%s", override)

    context = ssl.create_default_context()
    cafile = _certifi_cafile()
    if cafile:
        try:
            context.load_verify_locations(cafile=cafile)
        except (OSError, ssl.SSLError):
            logger.debug("加载 certifi 根证书失败：%s", cafile)

    if sys.platform == "darwin":
        pem = _macos_keychain_pem()
        if pem:
            try:
                context.load_verify_locations(cadata=pem)
            except ssl.SSLError as exc:  # 个别证书格式异常不影响其余证书
                logger.debug("加载钥匙串证书失败：%s", exc)
    return context


def describe_ssl_error(exc: BaseException | None) -> str | None:
    """从异常链里识别证书错误，返回可直接展示给用户的建议文案。"""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return CERT_HELP
        text = str(current)
        if "CERTIFICATE_VERIFY_FAILED" in text or "certificate verify failed" in text:
            return CERT_HELP
        # 依次看原因链与 urllib 的 reason 字段
        candidate = (
            current.__cause__
            or current.__context__
            or getattr(current, "reason", None)
        )
        current = candidate if isinstance(candidate, BaseException) else None
    return None
