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
@pytest.mark.parametrize("secure", [False, True])
def test_host_header_only_when_external_domain_differs(
    monkeypatch, domain, external, headers, secure
):
    monkeypatch.setattr(provision, "ZITADEL_DOMAIN", domain)
    monkeypatch.setattr(provision, "ZITADEL_EXTERNALDOMAIN", external)
    monkeypatch.setattr(provision, "ZITADEL_EXTERNALSECURE", "true" if secure else "false")
    if secure and domain.startswith("http://"):
        # Sent whether or not the Host header is needed.
        headers = {**headers, "X-Forwarded-Proto": "https"}

    assert provision.zitadel_headers() == headers


def test_external_secure_sends_forwarded_proto_and_records_https_issuer(
    run, dev_fixture
):
    zitadel = FakeZitadel(external_domain="auth.example.com", behind_tls_proxy=True)

    env = run(
        zitadel,
        dev_fixture,
        ZITADEL_EXTERNALDOMAIN="auth.example.com",
        ZITADEL_EXTERNALSECURE="true",
    )

    assert {r.headers["x-forwarded-proto"] for r in zitadel.requests} == {"https"}
    assert {r.headers["host"] for r in zitadel.requests} == {"auth.example.com"}
    assert env["OIDC_ISSUER_URL"] == env["OIDC_AUTHORITY"] == "https://auth.example.com"
    assert env["OIDC_ISSUER_HOST"] == "auth.example.com"


def test_external_secure_unset_changes_nothing(run, dev_fixture):
    zitadel = FakeZitadel(external_domain="auth.example.com", behind_tls_proxy=True)

    env = run(zitadel, dev_fixture, ZITADEL_EXTERNALDOMAIN="auth.example.com")

    assert all("x-forwarded-proto" not in r.headers for r in zitadel.requests)
    assert env["OIDC_ISSUER_URL"] == "http://auth.example.com"


def test_rerun_with_external_secure_corrects_the_issuer(run, dev_fixture):
    zitadel = FakeZitadel(external_domain="auth.example.com", behind_tls_proxy=True)
    settings = {"ZITADEL_EXTERNALDOMAIN": "auth.example.com"}
    assert run(zitadel, dev_fixture, **settings)["OIDC_ISSUER_URL"].startswith("http://")

    env = run(zitadel, dev_fixture, ZITADEL_EXTERNALSECURE="true", **settings)

    assert env["OIDC_ISSUER_URL"] == env["OIDC_AUTHORITY"] == "https://auth.example.com"


def test_external_secure_refuses_an_http_issuer_after_sending_the_header(
    run, dev_fixture, tmp_path
):
    # A Zitadel answering http whatever it is sent: a proxy overrode the header.
    zitadel = FakeZitadel()

    with pytest.raises(RuntimeError, match="EXTERNALSECURE.*http://localhost.*overrode"):
        run(zitadel, dev_fixture, ZITADEL_EXTERNALSECURE="true")

    assert {r.headers["x-forwarded-proto"] for r in zitadel.requests} == {"https"}
    assert zitadel.projects == []
    assert not (tmp_path / "bootstrap" / "generated.env").exists()
    assert not (tmp_path / "bootstrap" / "login-token").exists()


def test_external_secure_refusal_without_the_header_hints_at_the_url(
    run, dev_fixture
):
    zitadel = FakeZitadel()

    with pytest.raises(RuntimeError, match="EXTERNALSECURE.*http://localhost.*http:// URL"):
        run(
            zitadel,
            dev_fixture,
            ZITADEL_DOMAIN="https://localhost:8080",
            ZITADEL_EXTERNALSECURE="true",
        )

    assert all("x-forwarded-proto" not in r.headers for r in zitadel.requests)


@pytest.mark.parametrize(
    "value, expected",
    [(v, True) for v in ("1", "t", "T", "TRUE", "true", "True")]
    + [(v, False) for v in ("0", "f", "F", "FALSE", "false", "False", "")],
)
def test_external_secure_reads_booleans_as_zitadel_does(value, expected):
    assert provision.parse_bool("ZITADEL_EXTERNALSECURE", value) is expected


@pytest.mark.parametrize("value", ["yes", "on", "tru", "tRuE", " true ", "FaLsE"])
def test_external_secure_refuses_what_is_not_a_boolean(value):
    with pytest.raises(RuntimeError, match="ZITADEL_EXTERNALSECURE must be true or false"):
        provision.parse_bool("ZITADEL_EXTERNALSECURE", value)


def test_bad_external_secure_is_a_fatal_line_not_an_import_error(
    run, dev_fixture, monkeypatch
):
    zitadel = FakeZitadel()
    monkeypatch.setattr(provision, "ZITADEL_EXTERNALSECURE", "yes")

    with pytest.raises(RuntimeError, match="ZITADEL_EXTERNALSECURE must be true or false"):
        run(zitadel, dev_fixture)


def test_empty_external_secure_is_unset(run, dev_fixture):
    zitadel = FakeZitadel()

    run(zitadel, dev_fixture, ZITADEL_EXTERNALSECURE="")

    assert all("x-forwarded-proto" not in r.headers for r in zitadel.requests)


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


# ── Re-running against a provisioned Zitadel ──────────────────────────────────


def created(zitadel):
    """How many of each thing the faked Zitadel holds."""
    return {
        name: len(getattr(zitadel, name))
        for name in ("projects", "roles", "apps", "actions", "triggers", "users")
        + ("grants", "metadata", "members", "deactivated")
    }


def test_second_run_creates_nothing_and_writes_the_same(
    zitadel, run, dev_fixture, tmp_path
):
    first = run(zitadel, dev_fixture)
    token = (tmp_path / "bootstrap" / "login-token").read_text()
    before = created(zitadel)
    secrets, pats = list(zitadel.secrets), list(zitadel.pats)

    second = run(zitadel, dev_fixture)

    assert second == first
    assert (tmp_path / "bootstrap" / "login-token").read_text() == token
    assert created(zitadel) == before
    assert (zitadel.secrets, zitadel.pats) == (secrets, pats)


def test_run_after_losing_the_bootstrap_dir_recovers_it(
    zitadel, run, dev_fixture, tmp_path, capsys
):
    bootstrap = tmp_path / "bootstrap"
    first = run(zitadel, dev_fixture)
    token = (bootstrap / "login-token").read_text()
    before = created(zitadel)
    for f in bootstrap.iterdir():
        f.unlink()
    bootstrap.rmdir()

    second = run(zitadel, dev_fixture)

    secret = "ZITADEL_BACKUP_SERVICE_CLIENT_SECRET"
    assert second[secret] != first[secret]
    assert second[secret] == zitadel.secrets[-1][1]
    assert {**second, secret: None} == {**first, secret: None}
    assert (bootstrap / "login-token").read_text() == zitadel.pats[-1][1] != token
    assert created(zitadel) == before
    out = capsys.readouterr().out
    assert "no working secret in generated.env: generating a new one" in out
    assert "no working PAT in login-token: minting a new one" in out


def test_rerun_brings_roles_and_collections_in_line_with_the_fixture(
    zitadel, run, dev_fixture
):
    run(zitadel, dev_fixture)
    testuser = next(
        u for u in dev_fixture["human_users"] if u.get("username") == "testuser"
    )
    testuser["roles"] = ["admin", "trust-architect"]
    testuser["collections"] = {"shared": ["read"]}

    run(zitadel, dev_fixture)

    assert zitadel.roles_of("testuser") == [["admin", "trust-architect"]]
    assert zitadel.collections("testuser") == {"shared": ["read"]}


def test_rerun_updates_the_actions_script_and_keeps_its_trigger(
    zitadel, run, dev_fixture
):
    run(zitadel, dev_fixture)
    action = zitadel.actions[0]
    action["script"] = "an older image's script"

    run(zitadel, dev_fixture)

    assert len(zitadel.actions) == 1
    assert action["script"] == provision.COLLECTIONS_ACTION_SCRIPT
    assert zitadel.triggers == {("2", "5"): [action["id"]]}


def test_run_after_an_interrupted_first_run_keeps_no_other_instances_credentials(
    zitadel, run, dev_fixture, tmp_path, capsys
):
    # The bootstrap directory still holds an earlier instance's files, and a
    # first run against this one created the users, then stopped.
    run(FakeZitadel(), dev_fixture)
    for name in ("backup-service", "login-client"):
        zitadel.create_machine({"userName": name, "name": name})

    env = run(zitadel, dev_fixture)

    assert env["ZITADEL_BACKUP_SERVICE_CLIENT_SECRET"] == zitadel.secrets[-1][1]
    assert (tmp_path / "bootstrap" / "login-token").read_text() == zitadel.pats[-1][1]
    out = capsys.readouterr().out
    assert "no working secret in generated.env" in out
    assert "no working PAT in login-token" in out


def test_rerun_reactivates_a_deactivated_action(zitadel, run, dev_fixture):
    run(zitadel, dev_fixture)
    zitadel.actions[0]["state"] = "ACTION_STATE_INACTIVE"

    run(zitadel, dev_fixture)

    assert zitadel.actions[0]["state"] == "ACTION_STATE_ACTIVE"


def test_rerun_soon_after_a_reactivation_takes_it_as_done(
    zitadel, run, dev_fixture, capsys
):
    run(zitadel, dev_fixture)
    zitadel.actions[0]["state"] = "ACTION_STATE_INACTIVE"
    zitadel.stale_action_state = "ACTION_STATE_INACTIVE"  # the search lags
    run(zitadel, dev_fixture)

    run(zitadel, dev_fixture)

    assert zitadel.actions[0]["state"] == "ACTION_STATE_ACTIVE"
    assert "active already" in capsys.readouterr().out


def test_rerun_leaves_a_user_deactivated_by_hand(zitadel, run, dev_fixture, capsys):
    run(zitadel, dev_fixture)
    zitadel.user_named("testuser")["state"] = "USER_STATE_INACTIVE"

    run(zitadel, dev_fixture)

    assert zitadel.user_named("testuser")["state"] == "USER_STATE_INACTIVE"
    assert "left so" in capsys.readouterr().out


def test_an_app_of_the_other_kind_fails_clearly(zitadel, run, dev_fixture):
    run(zitadel, dev_fixture)
    zitadel.app_named("stuf-cli")["kind"] = "api"

    with pytest.raises(RuntimeError, match="'stuf-cli' isn't an oidc app"):
        run(zitadel, dev_fixture)


def test_an_apps_changed_settings_are_warned_of_not_changed(
    zitadel, run, dev_fixture, capsys
):
    run(zitadel, dev_fixture)
    dev_fixture["apps"]["spa"]["redirectUris"] = ["https://stuf.example.com"]
    dev_fixture["apps"]["spa"]["devMode"] = False

    run(zitadel, dev_fixture)

    out = capsys.readouterr().out
    assert "WARNING: its devMode isn't the fixture's" in out
    assert "WARNING: its redirectUris isn't the fixture's" in out
    assert "postLogoutRedirectUris isn't" not in out
    assert zitadel.app_named("stuf-spa")["devMode"] is True


def test_an_apps_reordered_redirect_uris_are_not_warned_of(
    zitadel, run, dev_fixture, capsys
):
    dev_fixture["apps"]["spa"]["redirectUris"] = ["http://a.test", "http://b.test"]
    run(zitadel, dev_fixture)
    dev_fixture["apps"]["spa"]["redirectUris"].reverse()

    run(zitadel, dev_fixture)

    assert "WARNING" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "app, key, value",
    [
        ("stuf-cli", "appType", "OIDC_APP_TYPE_WEB"),  # left out by Zitadel
        ("stuf-cli", "grantTypes", ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"]),
        ("stuf-spa", "appType", "OIDC_APP_TYPE_NATIVE"),
    ],
)
def test_an_apps_changed_type_or_grants_are_warned_of_not_changed(
    zitadel, run, dev_fixture, capsys, app, key, value
):
    run(zitadel, dev_fixture)
    capsys.readouterr()
    zitadel.app_named(app)[key] = value

    run(zitadel, dev_fixture)

    out = capsys.readouterr().out
    assert f"WARNING: its {key} isn't the fixture's" in out
    assert out.count("WARNING") == 1
    assert zitadel.app_named(app)[key] == value


def secret_check(request):
    return b"client_credentials" in request.content


def pat_check(request):
    return request.url.path == "/auth/v1/users/me"


@pytest.mark.parametrize("check", [secret_check, pat_check])
def test_a_failed_check_of_a_kept_credential_stops_and_replaces_nothing(
    zitadel, run, dev_fixture, tmp_path, check
):
    first = run(zitadel, dev_fixture)
    token = (tmp_path / "bootstrap" / "login-token").read_text()
    secrets, pats = list(zitadel.secrets), list(zitadel.pats)
    zitadel.unavailable.append(check)

    with pytest.raises(RuntimeError, match="answered 503"):
        run(zitadel, dev_fixture)

    assert (zitadel.secrets, zitadel.pats) == (secrets, pats)
    assert run(zitadel, dev_fixture) == first
    assert (tmp_path / "bootstrap" / "login-token").read_text() == token
    assert (zitadel.secrets, zitadel.pats) == (secrets, pats)


# ── The fixture's checks ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path, key",
    [
        (["project"], "name"),
        (["project", "roles", 0], "displayName"),
        (["apps", "spa"], "redirectUris"),
        (["human_users", 1], "firstName"),
        (["human_users", 0], "email"),
        (["machine_users", 0], "name"),
    ],
)
def test_incomplete_fixture_fails_before_any_call(zitadel, run, dev_fixture, path, key):
    item = dev_fixture
    for step in path:
        item = item[step]
    del item[key]

    with pytest.raises(RuntimeError, match=f"needs {key}"):
        run(zitadel, dev_fixture)

    assert zitadel.requests == []


@pytest.mark.parametrize("part", ["human_users", "machine_users"])
def test_a_users_role_the_project_lacks_fails_before_any_call(
    zitadel, run, dev_fixture, part
):
    dev_fixture[part][0]["roles"] = ["admin", "admn"]

    with pytest.raises(RuntimeError, match=r"\['admn'\] not in project.roles"):
        run(zitadel, dev_fixture)

    assert zitadel.requests == []


def test_fixture_without_users_or_roles_provisions(zitadel, run, dev_fixture):
    del dev_fixture["human_users"], dev_fixture["machine_users"]
    dev_fixture["project"]["roles"] = None

    env = run(zitadel, dev_fixture)

    assert env["ZITADEL_BACKUP_SERVICE_CLIENT_ID"] == ""
    assert zitadel.roles == []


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

    assert [u["id"] for u in found["result"]] == [user_id]


def test_fake_refuses_what_exists_and_keeps_one_value_per_key(zitadel):
    assert zitadel.create_project({"name": "stuf"})["id"]
    assert zitadel.create_project({"name": "stuf"}).status_code == 409
    assert zitadel.create_machine({"userName": "admin"}).status_code == 409

    user_id = zitadel.users[0]["id"]
    zitadel.set_metadata({"value": "b25l"}, user_id, "collections")
    zitadel.set_metadata({"value": "dHdv"}, user_id, "collections")

    assert zitadel.metadata == {(user_id, "collections"): "dHdv"}
