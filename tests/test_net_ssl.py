"""HTTPS 证书信任层（core/net.py）与更新检查的证书错误处理。

覆盖 PR #4 中「证书 / 代理环境更新失败」修复的安全子集：环境变量 CA、certifi
兜底与可操作错误文案；不含被拒绝的「macOS 钥匙串全部证书当 CA」方案。
"""

from __future__ import annotations

import json
import logging
import ssl
import urllib.error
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


def test_env_override_via_requests_bundle(monkeypatch, tmp_path: Path) -> None:
    """REQUESTS_CA_BUNDLE / CURL_CA_BUNDLE 同样被识别（urllib 本身不读这两个）。"""
    pem = tmp_path / "bundle.pem"
    pem.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(pem))
    assert net._env_ca_file() == str(pem)


def test_missing_env_file_is_ignored(monkeypatch, tmp_path: Path) -> None:
    """环境变量指向不存在的文件时退回默认信任链，不抛错。"""
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "nope.pem"))
    context = net.ssl_context()
    assert context.get_ca_certs()


def test_certifi_missing_degrades_to_default(monkeypatch) -> None:
    """未安装 certifi 时仍返回可用的默认上下文，不抛错。"""
    monkeypatch.setattr(net, "_certifi_cafile", lambda: None)
    context = net.ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_no_keychain_trust_escape() -> None:
    """安全约束：模块不通过导出钥匙串证书来扩充信任根。"""
    source = Path(net.__file__).read_text(encoding="utf-8")
    assert "security" not in source
    assert "find-certificate" not in source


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

    payload = {
        "tag_name": "v9.9.9",
        "name": "v9.9.9",
        "body": "note",
        "html_url": "https://github.com/bamboostrip/Handwriting-simulator/releases/tag/v9.9.9",
        "assets": [],
    }

    class MockResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(
        updater.urllib.request,
        "urlopen",
        lambda req, timeout=5.0, **kwargs: MockResponse(),
    )
    info = updater.check_for_updates("0.5.1", timeout=1.0)
    assert info is not None
    assert updater.last_error is None


def test_check_for_updates_reports_generic_error(monkeypatch) -> None:
    """非证书错误也保留原始原因，便于用户/维护者排查。"""

    def fail(*_args, **_kwargs):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(updater.urllib.request, "urlopen", fail)
    assert updater.check_for_updates("0.5.1", timeout=1.0) is None
    assert updater.last_error is not None
    assert "timed out" in updater.last_error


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


def test_download_file_records_failure_reason(monkeypatch, tmp_path) -> None:
    """下载阶段证书失败也要记录 last_error，而不是只留笼统提示。"""

    def fail(*_args, **_kwargs):
        raise ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED")

    monkeypatch.setattr(updater.urllib.request, "urlopen", fail)
    assert updater.download_file("https://example.invalid/x.zip", tmp_path / "x.zip") is False
    assert updater.last_error is not None
    assert "SSL_CERT_FILE" in updater.last_error


def test_download_file_logs_generic_failure_once(monkeypatch, tmp_path, caplog) -> None:
    """普通下载异常只记录一次「下载更新包失败」前缀，便于日志排查。"""

    def fail(*_args, **_kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(updater.urllib.request, "urlopen", fail)
    with caplog.at_level(logging.WARNING, logger=updater.logger.name):
        assert (
            updater.download_file("https://example.invalid/x.zip", tmp_path / "x.zip")
            is False
        )
    assert updater.last_error == "下载更新包失败：timed out"
    assert caplog.text.count("下载更新包失败") == 1
