"""provision.py against a faked Zitadel (conftest.FakeZitadel)."""

import httpx
import jwt
import provision
import pytest
from fake_zitadel import FakeZitadel


def public_fixture(**apps):
    """A fixture fit for a public instance: no SPA unless given, no committed password."""
    return {
        "project": {
            "name": "stuf",
            "roles": [{"key": "admin", "displayName": "Administrator"}],
        },
        "apps": {"api": {"name": "stuf-api"}, "cli": {"name": "stuf-cli"}, **apps},
        "human_users": [
            {
                "username": "owner",
                "firstName": "Olive",
                "lastName": "Owner",
                "email": "owner@example.com",
                "password": "${STUF_OWNER_PASSWORD}",
                "roles": ["admin"],
            }
        ],
        "machine_users": [],
    }


# ── The local stack, as before ────────────────────────────────────────────────


def test_dev_fixture_provisions_as_before(zitadel, run, dev_fixture):
    env = run(zitadel, dev_fixture)

    spa = zitadel.app_named("stuf-spa")
    api_app = zitadel.app_named("stuf-api")
    project_id = zitadel.projects[0]["id"]
    assert spa["devMode"] is True
    assert env["ZITADEL_SPA_CLIENT_ID"] == env["OIDC_CLIENT_ID"] == spa["clientId"]
    assert env["ZITADEL_CLI_CLIENT_ID"] == zitadel.app_named("stuf-cli")["clientId"]
    assert (
        env["OIDC_VALID_AUDIENCES"]
        == f"{spa['clientId']},{api_app['clientId']},{project_id}"
    )
    assert env["OIDC_ISSUER_URL"] == env["OIDC_AUTHORITY"] == "http://localhost:8080"
    assert env["OIDC_ISSUER_HOST"] == "localhost:8080"
    assert env["ZITADEL_BACKUP_SERVICE_CLIENT_SECRET"]
    # Literal passwords are sent as written.
    assert zitadel.human_named("testuser")["password"]["password"] == "Password1!"
    # No Host header of its own: the one the URL gives.
    assert {r.headers["host"] for r in zitadel.requests} == {"localhost:8080"}


# ── The external domain ───────────────────────────────────────────────────────


def test_external_domain_is_sent_as_host_on_every_call(run, dev_fixture):
    zitadel = FakeZitadel(
        external_domain="auth.example.com", issuer="https://auth.example.com"
    )

    env = run(zitadel, dev_fixture, ZITADEL_EXTERNALDOMAIN="auth.example.com")

    paths = [r.url.path for r in zitadel.requests]
    assert paths[:2] == ["/.well-known/openid-configuration", "/oauth/v2/token"]
    assert {r.headers["host"] for r in zitadel.requests} == {"auth.example.com"}
    assert {r.url.host for r in zitadel.requests} == {"localhost"}
    assert env["OIDC_ISSUER_URL"] == "https://auth.example.com"
    assert env["OIDC_ISSUER_HOST"] == "auth.example.com"


def test_without_external_domain_a_proxied_zitadel_refuses(run, dev_fixture):
    zitadel = FakeZitadel(external_domain="auth.example.com")

    with pytest.raises(RuntimeError, match="404.*ZITADEL_EXTERNALDOMAIN"):
        run(zitadel, dev_fixture)

    # Refused at once: a 404 for the wrong domain isn't retried.
    assert len(zitadel.requests) == 1
    assert zitadel.projects == []


@pytest.mark.parametrize(
    "domain, external, headers",
    [
        ("http://localhost:8080", "", {}),
        ("http://localhost:8080", "localhost", {}),
        ("http://zitadel-e2e:8080", "zitadel-e2e", {}),
        ("http://localhost:8080", "auth.example.com", {"Host": "auth.example.com"}),
    ],
)
def test_host_header_only_when_external_domain_differs(
    monkeypatch, domain, external, headers
):
    monkeypatch.setattr(provision, "ZITADEL_DOMAIN", domain)
    monkeypatch.setattr(provision, "ZITADEL_EXTERNALDOMAIN", external)

    assert provision.zitadel_headers() == headers


# ── Passwords from the environment ────────────────────────────────────────────


def test_password_reference_is_read_from_the_environment(zitadel, run, monkeypatch):
    monkeypatch.setenv("STUF_OWNER_PASSWORD", "from-the-environment")

    run(zitadel, public_fixture())

    assert (
        zitadel.human_named("owner")["password"]["password"] == "from-the-environment"
    )


@pytest.mark.parametrize("value", [None, ""])
def test_unset_password_variable_fails_before_any_call(
    zitadel, run, monkeypatch, value
):
    if value is None:
        monkeypatch.delenv("STUF_OWNER_PASSWORD", raising=False)
    else:
        monkeypatch.setenv("STUF_OWNER_PASSWORD", value)

    with pytest.raises(RuntimeError, match="STUF_OWNER_PASSWORD"):
        run(zitadel, public_fixture())

    assert zitadel.requests == []


def test_only_a_whole_reference_is_read(zitadel, run, monkeypatch):
    fixture = public_fixture()
    fixture["human_users"][0]["password"] = "pa${ss}word"

    run(zitadel, fixture)

    assert zitadel.human_named("owner")["password"]["password"] == "pa${ss}word"


# ── Optional apps ─────────────────────────────────────────────────────────────


def test_fixture_without_spa_provisions_no_spa(zitadel, run, monkeypatch):
    monkeypatch.setenv("STUF_OWNER_PASSWORD", "from-the-environment")

    env = run(zitadel, public_fixture())

    assert sorted(a["name"] for a in zitadel.apps) == ["stuf-api", "stuf-cli"]
    for key in ("ZITADEL_SPA_CLIENT_ID", "OIDC_CLIENT_ID", "OIDC_AUTHORITY"):
        assert key not in env
    api_app = zitadel.app_named("stuf-api")
    assert (
        env["OIDC_VALID_AUDIENCES"]
        == f"{api_app['clientId']},{zitadel.projects[0]['id']}"
    )
    assert env["ZITADEL_CLI_CLIENT_ID"] == zitadel.app_named("stuf-cli")["clientId"]


def test_fixture_without_cli_provisions_no_cli(zitadel, run, monkeypatch):
    monkeypatch.setenv("STUF_OWNER_PASSWORD", "from-the-environment")
    fixture = public_fixture()
    del fixture["apps"]["cli"]

    env = run(zitadel, fixture)

    assert [a["name"] for a in zitadel.apps] == ["stuf-api"]
    assert "ZITADEL_CLI_CLIENT_ID" not in env


def test_spa_dev_mode_is_taken_from_the_fixture(zitadel, run, monkeypatch):
    monkeypatch.setenv("STUF_OWNER_PASSWORD", "from-the-environment")
    spa = {
        "name": "stuf-spa",
        "devMode": False,
        "redirectUris": ["https://stuf.example.com"],
        "postLogoutRedirectUris": ["https://stuf.example.com"],
    }

    env = run(zitadel, public_fixture(spa=spa))

    assert zitadel.app_named("stuf-spa")["devMode"] is False
    assert env["OIDC_CLIENT_ID"] == zitadel.app_named("stuf-spa")["clientId"]


def test_fixture_without_api_fails_before_any_call(zitadel, run, monkeypatch):
    monkeypatch.setenv("STUF_OWNER_PASSWORD", "from-the-environment")
    fixture = public_fixture()
    del fixture["apps"]["api"]

    with pytest.raises(RuntimeError, match="apps.api"):
        run(zitadel, fixture)

    assert zitadel.requests == []


@pytest.mark.parametrize(
    "apps",
    [
        {"api": None},
        {"api": {}},
        {"api": {"name": "stuf-api"}, "spa": None},
        {"api": {"name": "stuf-api"}, "cli": {}},
    ],
)
def test_app_without_a_name_fails_before_any_call(zitadel, run, monkeypatch, apps):
    monkeypatch.setenv("STUF_OWNER_PASSWORD", "from-the-environment")
    fixture = public_fixture()
    fixture["apps"] = apps

    with pytest.raises(RuntimeError, match="needs a name"):
        run(zitadel, fixture)

    assert zitadel.requests == []


def test_existing_users_password_is_not_read(zitadel, run, monkeypatch):
    monkeypatch.setenv("STUF_OWNER_PASSWORD", "from-the-environment")
    monkeypatch.delenv("UNUSED_ADMIN_PASSWORD", raising=False)
    fixture = public_fixture()
    fixture["human_users"].append(
        {
            "existing": True,
            "email": "admin@example.com",
            "password": "${UNUSED_ADMIN_PASSWORD}",
        }
    )

    run(zitadel, fixture)


# ── The fake itself ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "claims, status",
    [
        ({"aud": ["http://localhost:8080"]}, 200),
        ({"aud": ["http://elsewhere:8080"]}, 400),
        ({}, 400),
    ],
)
def test_fake_takes_an_assertion_only_for_its_issuer(zitadel, claims, status):
    assertion = jwt.encode(
        {"iss": "sa", "sub": "sa", **claims},
        "not-checked-by-the-fake-" * 2,
        algorithm="HS256",
    )
    with httpx.Client(
        transport=zitadel.transport, base_url="http://localhost:8080"
    ) as client:
        resp = client.post("/oauth/v2/token", data={"assertion": assertion})

    assert resp.status_code == status


def test_fake_finds_a_created_human_by_email(zitadel):
    user_id = zitadel.create_human(
        {"username": "u", "email": {"email": "u@example.com"}}
    )["userId"]

    found = zitadel.search_users(
        {"queries": [{"emailQuery": {"emailAddress": "u@example.com"}}]}
    )

    assert found == {"result": [{"id": user_id}]}
