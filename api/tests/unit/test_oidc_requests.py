"""The headers of the API's own calls to the OIDC provider."""

from unittest.mock import patch

import pytest

from api.auth import middleware

pytestmark = pytest.mark.unit


class FakeProvider:
    """Answers discovery with a jwks_uri on the scheme the request implies, as
    Zitadel does, and records the headers of every request."""

    def __init__(self):
        self.calls = []

    def get(self, url, timeout, headers):
        self.calls.append((url, headers))
        scheme = "https" if headers.get("X-Forwarded-Proto") == "https" else "http"
        payload = (
            {"jwks_uri": f"{scheme}://auth.example.com/oauth/v2/keys"}
            if url.endswith("/.well-known/openid-configuration")
            else {"keys": []}
        )
        return type(
            "Response",
            (),
            {"raise_for_status": lambda self: None, "json": lambda self: payload},
        )()


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(middleware, "_issuer_host", "auth.example.com")
    monkeypatch.setattr(middleware, "_discovery_doc", None)
    monkeypatch.setattr(middleware, "_jwks_cache", {"keys": [], "fetched_at": 0.0})
    monkeypatch.setattr(middleware, "_OIDC_BASE_URL", "http://zitadel:8080")
    fake = FakeProvider()
    with patch.object(middleware.requests, "get", fake.get):
        yield fake


def test_https_issuer_reached_on_another_base_url_sends_forwarded_proto(
    provider, monkeypatch
):
    monkeypatch.setattr(middleware, "OIDC_ISSUER_URL", "https://auth.example.com")

    middleware._get_jwks(force_refresh=True)

    assert [url for url, _ in provider.calls] == [
        "http://zitadel:8080/.well-known/openid-configuration",
        "http://zitadel:8080/oauth/v2/keys",  # the https jwks_uri, rebased
    ]
    for _, headers in provider.calls:
        assert headers == {"Host": "auth.example.com", "X-Forwarded-Proto": "https"}


def test_http_issuer_sends_no_forwarded_proto(provider, monkeypatch):
    monkeypatch.setattr(middleware, "OIDC_ISSUER_URL", "http://auth.example.com")

    middleware._oidc_get("http://auth.example.com/.well-known/openid-configuration")

    assert provider.calls[0][1] == {"Host": "auth.example.com"}


def test_https_issuer_called_directly_sends_no_forwarded_proto(provider, monkeypatch):
    monkeypatch.setattr(middleware, "OIDC_ISSUER_URL", "https://auth.example.com")
    monkeypatch.setattr(middleware, "_OIDC_BASE_URL", "https://auth.example.com")

    middleware._oidc_get("https://auth.example.com/oauth/v2/keys")

    assert "X-Forwarded-Proto" not in provider.calls[0][1]


def test_https_base_url_different_from_issuer_sends_no_forwarded_proto(
    provider, monkeypatch
):
    monkeypatch.setattr(middleware, "OIDC_ISSUER_URL", "https://auth.example.com")
    monkeypatch.setattr(middleware, "_OIDC_BASE_URL", "https://zitadel.internal")

    middleware._oidc_get("https://auth.example.com/oauth/v2/keys")

    assert "X-Forwarded-Proto" not in provider.calls[0][1]
