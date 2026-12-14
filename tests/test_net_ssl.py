"""HTTPS 证书信任层（core/net.py）与更新检查的证书错误处理。"""

from __future__ import annotations

import ssl
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from handwritesim.core import net, updater


@pytest.fixture(autouse=True)
def _clear_context_cache():
    """每个用例前后清掉上下文缓存，避免互相污染。"""
    net.ssl_context.cache_clear()
    yield
    net.ssl_context.cache_clear()


def test_context_verifies_and_has_roots() -> None:
    """默认上下文强制校验证书，且至少带一批可信根（certifi）。"""
    context = net.ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert context.get_ca_certs(), "可信根为空：certifi 未生效"


def test_env_override_takes_priority(monkeypatch, tmp_path: Path) -> None:
    """环境变量指定的 CA 优先，且不再叠加其他来源。"""
    pem = tmp_path / "proxy-ca.pem"
    pem.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    monkeypatch.setenv("SSL_CERT_FILE", str(pem))

    sentinel = object()
    called: dict[str, object] = {}

    def fake_context(**kwargs):
        called.update(kwargs)
        return sentinel

    monkeypatch.setattr(net.ssl, "create_default_context", fake_context)
    assert net.ssl_context() is sentinel
    assert called.get("cafile") == str(pem)


def test_missing_env_file_is_ignored(monkeypatch, tmp_path: Path) -> None:
    """环境变量指向不存在的文件时退回默认信任链，不抛错。"""
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "nope.pem"))
    context = net.ssl_context()
    assert context.get_ca_certs()


def test_macos_keychain_failure_is_tolerated(monkeypatch) -> None:
    """`security` 命令不可用（无钥匙串权限 / 非 macOS）时静默降级。"""
    monkeypatch.setattr(net.sys, "platform", "darwin")

    def boom(*_args, **_kwargs):
        raise OSError("security: not found")

    monkeypatch.setattr(net.subprocess, "run", boom)
    context = net.ssl_context()
    assert context.get_ca_certs(), "certifi 根证书应仍然可用"


def test_macos_keychain_pem_included(monkeypatch) -> None:
    """钥匙串证书文本会被并入信任链（用假 security 输出验证）。"""
    monkeypatch.setattr(net.sys, "platform", "darwin")
    # 取一张真实的根证书当"钥匙串导出结果"，确保 PEM 可被 OpenSSL 解析
    import certifi

    sample = Path(certifi.where()).read_text(encoding="utf-8")
    first = sample[sample.index("-----BEGIN CERTIFICATE-----"):]
    first = first[: first.index("-----END CERTIFICATE-----") + len("-----END CERTIFICATE-----")]

    class _Result:
        returncode = 0
        stdout = first + "\n"

    monkeypatch.setattr(net.subprocess, "run", lambda *a, **k: _Result())
    context = net.ssl_context()
    assert context.get_ca_certs()


def test_describe_ssl_error_variants() -> None:
    """证书错误能识别（含被 URLError 包一层的情况），其他错误返回 None。"""
    cert_error = ssl.SSLCertVerificationError("unable to get local issuer certificate")
    assert net.describe_ssl_error(cert_error) == net.CERT_HELP
    wrapped = urllib.error.URLError(cert_error)
    assert net.describe_ssl_error(wrapped) == net.CERT_HELP
    assert net.describe_ssl_error(ValueError("boom")) is None
    assert net.describe_ssl_error(None) is None


def test_check_for_updates_reports_certificate_hint(monkeypatch) -> None:
    """三级源全部证书失败时：返回 None，但记录可操作的提示。"""
    cert_error = ssl.SSLCertVerificationError(
        "certificate verify failed: unable to get local issuer certificate"
    )

    def fail(*_args, **_kwargs):
        raise urllib.error.URLError(cert_error)

    monkeypatch.setattr(updater.urllib.request, "urlopen", fail)
    assert updater.check_for_updates("0.5.1", timeout=1.0) is None
    assert updater.last_error == net.CERT_HELP
    assert "SSL_CERT_FILE" in updater.last_error


def test_check_for_updates_clears_previous_error(monkeypatch) -> None:
    """成功一次后不应残留上次的失败原因。"""
    updater.last_error = "旧错误"
    import json

    payload = {
        "tag_name": "v9.9.9",
        "name": "v9.9.9",
        "body": "note",
        "html_url": "https://example.invalid",
        "assets": [],
    }

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps(payload).encode()

    monkeypatch.setattr(
        updater.urllib.request,
        "urlopen",
        lambda req, timeout=0, **kwargs: _Response(),
    )
    info = updater.check_for_updates("0.5.1", timeout=1.0, check_all=True)
    assert info is not None
    assert updater.last_error is None


def test_urlopen_passes_context(monkeypatch) -> None:
    """更新检查的请求必须带上自定义证书上下文（否则系统私有 CA 不生效）。"""
    seen: dict[str, object] = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def fake_urlopen(req, timeout=0, context=None):
        seen["context"] = context
        return _Response()

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    request = urllib.request.Request("https://api.github.com/")
    updater._urlopen(request, 3.0)
    assert isinstance(seen["context"], ssl.SSLContext)
