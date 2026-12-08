from __future__ import annotations

import ssl

import httpx
import pytest

from svc_bot_teams.glpi import GlpiClient, GlpiConfig, GlpiError, load_glpi_config
from svc_bot_teams.glpi.client import build_tls_verify

BASE = {"GLPI_URL": "https://glpi.test", "GLPI_APP_TOKEN": "a", "GLPI_USER_TOKEN": "u"}


def config(**overrides) -> GlpiConfig:
    return GlpiConfig("https://glpi.test", "a", "u", **overrides)


def test_default_verifies_with_python_bundle():
    assert build_tls_verify(config()) is True


def test_verification_can_be_disabled_for_tests(caplog):
    with caplog.at_level("WARNING"):
        assert build_tls_verify(config(verify_tls=False)) is False
    assert "DESLIGADA" in caplog.text


def test_system_certs_use_truststore_context():
    context = build_tls_verify(config(use_system_certs=True))
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_missing_ca_bundle_file_fails_early(tmp_path):
    with pytest.raises(OSError):
        build_tls_verify(config(ca_bundle=str(tmp_path / "nao-existe.pem")))


def test_env_flags_are_parsed():
    loaded = load_glpi_config(
        {**BASE, "GLPI_USE_SYSTEM_CERTS": "True", "GLPI_VERIFY_TLS": "false", "GLPI_CA_BUNDLE": " "}
    )
    assert loaded.use_system_certs is True
    assert loaded.verify_tls is False
    assert loaded.ca_bundle is None


def test_env_defaults_keep_strict_tls():
    loaded = load_glpi_config(BASE)
    assert (loaded.use_system_certs, loaded.verify_tls, loaded.ca_bundle) == (False, True, None)


async def test_windows_untrusted_root_message_also_gets_the_certificate_hint():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            "Uma cadeia de certificação foi processada, mas terminou em um certificado "
            "raiz que não é confiável para o provedor de confiabilidade."
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(GlpiError) as info:
        await GlpiClient(config(), http=http).get_full_session()

    assert "GLPI_CA_BUNDLE" in str(info.value)


async def test_plain_connection_error_keeps_the_network_hint():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(GlpiError) as info:
        await GlpiClient(config(), http=http).get_full_session()

    assert "VPN" in str(info.value)
    assert "GLPI_CA_BUNDLE" not in str(info.value)


async def test_certificate_error_message_explains_how_to_fix():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
            "unable to get local issuer certificate"
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(GlpiError) as info:
        await GlpiClient(config(), http=http).get_full_session()

    assert "GLPI_USE_SYSTEM_CERTS=true" in str(info.value)
    assert "GLPI_CA_BUNDLE" in str(info.value)
