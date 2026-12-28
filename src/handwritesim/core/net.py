"""HTTPS 证书信任：为 urllib 提供与系统一致的可信根（安全子集）。

背景：Python 的 ssl 默认走 OpenSSL 的 CA 查找路径——Windows 会读取系统证书
存储，Linux 读取 ``/etc/ssl/certs``；macOS 上 OpenSSL 不会读取钥匙串，部分
Python 发行版也没有配置 CA 包，于是 https 请求会报
``CERTIFICATE_VERIFY_FAILED``。

本模块只做三件安全的事：

1. 环境变量 ``SSL_CERT_FILE`` / ``REQUESTS_CA_BUNDLE`` / ``CURL_CA_BUNDLE``
   显式指定 CA 文件时优先采用（不再叠加其它来源）；
2. 在系统默认信任链之外叠加 ``certifi`` 内置的公共根证书（不依赖系统是否装了
   CA 包）；
3. :func:`describe_ssl_error` 把证书错误转成可直接展示给用户的中文提示。

刻意**不**读取 macOS 钥匙串里的全部证书作为信任根：那会把未受信任的证书也
纳入信任判断，绕过系统信任策略。需要信任私有 CA（如公司代理的 HTTPS 解密
根证书）时，由用户显式设置 ``SSL_CERT_FILE`` 指向该 CA 文件，或将其导入系统
信任存储。任何加载失败都静默降级为默认信任链，绝不因为证书问题让软件起不来。
"""

from __future__ import annotations

import logging
import os
import ssl
from functools import lru_cache

logger = logging.getLogger(__name__)

# 用户显式指定 CA 时优先采用（顺序即优先级）
_ENV_CA_KEYS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")

CERT_HELP = (
    "TLS 证书校验失败：当前网络环境（代理 / 公司网关的 HTTPS 解密）使用的根证书"
    "不在 Python 的可信列表里。\n\n"
    "可以这样解决：\n"
    "1. 关闭系统代理 / 代理软件的「HTTPS 解密（MITM）」后重试；\n"
    "2. 或把代理的根证书导入系统信任存储（macOS 为「钥匙串访问 → 系统」并设为始终信任）；\n"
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
