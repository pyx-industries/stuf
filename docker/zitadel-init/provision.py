#!/usr/bin/env python3
"""
Zitadel provisioning script for STUF.
Reads instance fixture from FIXTURE_PATH (default: /fixtures/dev/instance.yaml)
and mirrors it into Zitadel via the Management API.

ZITADEL_DOMAIN is the URL the script calls Zitadel on. When Zitadel's external
domain differs from that URL's host (a Zitadel behind a reverse proxy, called
on the host's loopback), ZITADEL_EXTERNALDOMAIN names it, and every call sends
it as the Host header, since Zitadel answers only requests for that domain.
ZITADEL_EXTERNALSECURE says whether Zitadel's public address is https; its
default here is false, because the local stacks are http end to end. (Zitadel's
own default for its setting is true, so behind a TLS-terminating proxy set this
to true explicitly, even where Zitadel's own variable is left unset. A wrong
false fails closed: the API rejects every token, it accepts no bad one.)
Zitadel builds its issuer from the request it receives, so when it is true and ZITADEL_DOMAIN is an http:// URL (Zitadel's
plain-HTTP port, past the proxy that terminates TLS), every call also sends
X-Forwarded-Proto: https, and the issuer comes back as the public https one.
ZITADEL_DOMAIN should reach Zitadel directly: a proxy in between may rewrite
that header.

Writes /bootstrap/login-token (PAT for zitadel-login) and
/bootstrap/generated.env: the generated client IDs, and the OIDC_* settings
the api and spa services take from them (docker/with-generated-env.sh).

Safe to re-run against a Zitadel it has already provisioned: it looks each
thing up before creating it, and brings users' roles and collections into
line with the fixture. What Zitadel can't give back (a machine user's secret,
the login PAT) is kept from the bootstrap directory, or made anew when the
directory has lost it.
"""

import base64
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit

import httpx
import jwt
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.backends import default_backend

ZITADEL_DOMAIN = os.environ.get("ZITADEL_DOMAIN", "http://localhost:8080")
ZITADEL_EXTERNALDOMAIN = os.environ.get("ZITADEL_EXTERNALDOMAIN", "")


# Read, and parsed by external_secure(), when it is used, so a bad value is
# reported by main() as a FATAL line rather than as a traceback on import.
ZITADEL_EXTERNALSECURE = os.environ.get("ZITADEL_EXTERNALSECURE", "")


def parse_bool(name, value):
    """Read a boolean as Zitadel does its own settings: the twelve values of Go's
    strconv.ParseBool, exactly. An empty value is unset, and so false (Zitadel
    ignores an empty variable)."""
    if value == "":
        return False
    if value in ("1", "t", "T", "TRUE", "true", "True"):
        return True
    if value in ("0", "f", "F", "FALSE", "false", "False"):
        return False
    raise RuntimeError(f"{name} must be true or false, not {value!r}")


def external_secure():
    return parse_bool("ZITADEL_EXTERNALSECURE", ZITADEL_EXTERNALSECURE)


MACHINE_KEY_PATH = os.environ.get("MACHINE_KEY_PATH", "/bootstrap/zitadel-admin-sa.json")
BOOTSTRAP_DIR = os.environ.get("BOOTSTRAP_DIR", "/bootstrap")
FIXTURE_PATH = os.environ.get("FIXTURE_PATH", "/fixtures/dev/instance.yaml")

# Fired on the PRE_ACCESS_TOKEN_CREATION trigger (flow 2, trigger type 5).
# Fires for every JWT access token Zitadel issues: authorization-code (the
# SPA), device-code (stuf-cli) and refresh-token grants for humans, and
# client_credentials for machine users.
# - preferred_username: not in Zitadel JWT access tokens by default; injected
#   here so the STUF API middleware can use it for the username claim, from
#   getUser() (ctx.v1.user has only getMetadata() and grants).
# - collections: user metadata stored as a JSON object; getMetadata() returns
#   a wrapper {metadata: [...]} where each entry's value is already decoded
#   from base64+JSON (no atob/JSON.parse needed).
# - idtyp: "app" for a machine user, "user" for a human, so the API can tell
#   them apart (Microsoft Entra's claim). getUser() returns an object with a
#   `machine` field for a machine user and a `human` field for a human.
COLLECTIONS_ACTION_SCRIPT = """\
function preAccessTokenCreation(ctx, api) {
  var user = ctx.v1.getUser();
  if (user) {
    api.v1.claims.setClaim("preferred_username", user.preferredLoginName);
    api.v1.claims.setClaim("idtyp", user.machine ? "app" : "user");
  }
  var result = ctx.v1.user.getMetadata();
  if (!result || !result.metadata) { return; }
  var md = result.metadata;
  for (var i = 0; i < md.length; i++) {
    if (md[i].key === "collections") {
      api.v1.claims.setClaim("collections", md[i].value);
      break;
    }
  }
}
"""


# A fixture password written as ${NAME} is read from the environment.
ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def load_fixture():
    with open(FIXTURE_PATH) as f:
        fixture = yaml.safe_load(f)
    resolve_passwords(fixture)
    return fixture


def require(item, keys, where):
    for key in keys:
        if not isinstance(item, dict) or item.get(key) in (None, ""):
            raise RuntimeError(f"The fixture's {where} needs {key}")


def check_fixture(fixture):
    """Stop on a fixture that would fail part-way, before any call to Zitadel.

    The lists may be left out (or empty); what they hold must be complete.
    """
    apps = fixture.get("apps") or {}
    if "api" not in apps:
        raise RuntimeError("The fixture has no apps.api: the API app is the tokens' audience")
    for app_name, app_cfg in apps.items():
        if not isinstance(app_cfg, dict) or not app_cfg.get("name"):
            raise RuntimeError(f"The fixture's apps.{app_name} needs a name")
    if "spa" in apps:
        require(apps["spa"], ["redirectUris", "postLogoutRedirectUris"], "apps.spa")
    require(fixture.get("project"), ["name"], "project")
    project = fixture["project"]
    project["roles"] = project.get("roles") or []
    for i, role in enumerate(project["roles"]):
        require(role, ["key", "displayName"], f"project.roles[{i}]")
    for part in ("human_users", "machine_users"):
        fixture[part] = fixture.get(part) or []
    for i, user in enumerate(fixture["human_users"]):
        keys = ["email"] if isinstance(user, dict) and user.get("existing") else [
            "username", "firstName", "lastName", "email", "password"]
        require(user, keys, f"human_users[{i}]")
    for i, user in enumerate(fixture["machine_users"]):
        require(user, ["username", "name"], f"machine_users[{i}]")
    # Zitadel refuses a grant of a role the project lacks, after the users
    # before it are made.
    keys = {role["key"] for role in project["roles"]}
    for part in ("human_users", "machine_users"):
        for i, user in enumerate(fixture[part]):
            unknown = [r for r in user.get("roles") or [] if r not in keys]
            if unknown:
                raise RuntimeError(
                    f"The fixture's {part}[{i}] has roles {unknown} not in project.roles"
                )
    return apps


def resolve_passwords(fixture):
    """Replace each human user's ${NAME} password with the variable's value.

    Done before any call to Zitadel, so a missing variable stops the run
    before it has created anything. Other passwords are taken as written.
    """
    for user_def in fixture.get("human_users") or []:
        if not isinstance(user_def, dict) or user_def.get("existing"):
            continue  # its password is Zitadel's own, never sent
        password = user_def.get("password")
        if not isinstance(password, str):
            continue
        ref = ENV_REFERENCE.fullmatch(password)
        if not ref:
            continue
        name = ref.group(1)
        value = os.environ.get(name)
        if not value:
            raise RuntimeError(
                f"Password for user {user_def.get('username')!r} is ${{{name}}}, "
                f"but {name} is not set or is empty"
            )
        user_def["password"] = value


def zitadel_headers():
    """The Host header to send, when Zitadel's external domain isn't the host called,
    and X-Forwarded-Proto when Zitadel's public address is https but it is called
    over http (Zitadel takes the issuer's scheme from that header)."""
    headers = {}
    split = urlsplit(ZITADEL_DOMAIN)
    if ZITADEL_EXTERNALDOMAIN and ZITADEL_EXTERNALDOMAIN != split.hostname:
        headers["Host"] = ZITADEL_EXTERNALDOMAIN
    if external_secure() and split.scheme == "http":
        headers["X-Forwarded-Proto"] = "https"
    return headers


def zitadel_client(transport=None):
    """A client for every call to Zitadel, discovery and token included."""
    return httpx.Client(
        base_url=ZITADEL_DOMAIN, headers=zitadel_headers(), timeout=30.0, transport=transport,
    )


def wait_for_machine_key(path, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(path):
            try:
                with open(path) as f:
                    data = json.load(f)
                if data.get("key") and data.get("userId"):
                    return data
            except (json.JSONDecodeError, KeyError):
                pass
        time.sleep(2)
    raise RuntimeError(f"Machine key not found at {path} after {timeout}s")


def get_issuer_url(client):
    for _ in range(30):
        try:
            resp = client.get("/.well-known/openid-configuration", timeout=5)
            resp.raise_for_status()
            return resp.json()["issuer"]
        except httpx.HTTPStatusError as e:
            if e.response.is_client_error:  # Zitadel answered; retrying won't help
                raise RuntimeError(
                    f"OIDC discovery answered {e.response.status_code}: {e.response.text[:200]} "
                    "(is ZITADEL_EXTERNALDOMAIN Zitadel's external domain?)"
                ) from e
            time.sleep(2)
        except Exception:
            time.sleep(2)
    raise RuntimeError("Could not reach Zitadel OIDC discovery endpoint")


def create_jwt_assertion(key_data, issuer_url):
    user_id = key_data["userId"]
    key_id = key_data["keyId"]
    private_key = serialization.load_pem_private_key(
        key_data["key"].encode(), password=None, backend=default_backend()
    )
    now = datetime.now(timezone.utc)
    payload = {
        "iss": user_id,
        "sub": user_id,
        "aud": [issuer_url],
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": key_id})


def get_access_token(client, key_data, issuer_url):
    assertion = create_jwt_assertion(key_data, issuer_url)
    resp = client.post(
        "/oauth/v2/token",
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
            "scope": "openid urn:zitadel:iam:org:project:id:zitadel:aud",
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def api(client, method, path, **kwargs):
    resp = getattr(client, method)(path, **kwargs)
    if not resp.is_success:
        print(f"  ERROR: {method.upper()} {path} → {resp.status_code}")
        print(f"  {resp.text[:500]}")
        resp.raise_for_status()
    return resp.json() if resp.content else {}


def set_collections_metadata(client, user_id, collections):
    """Serialize collections dict to JSON, base64-encode, and store as metadata."""
    encoded = base64.b64encode(json.dumps(collections).encode()).decode()
    api(client, "post", f"/management/v1/users/{user_id}/metadata/collections",
        json={"value": encoded})


# ── Lookups, so that a re-run creates nothing that's already there ────────────

def text_equals(field, value):
    return {field: value, "method": "TEXT_QUERY_METHOD_EQUALS"}


def find(client, path, *queries):
    """The first result of a Zitadel search, or None."""
    results = api(client, "post", path, json={"queries": list(queries)}).get("result", [])
    return results[0] if results else None


def find_user(client, user_name):
    return find(client, "/management/v1/users/_search",
                {"userNameQuery": text_equals("userName", user_name)})


def ensure_app(client, project_id, kind, body):
    """The client ID of the project's app named body["name"], creating it if missing."""
    found = find(client, f"/management/v1/projects/{project_id}/apps/_search",
                 {"nameQuery": text_equals("name", body["name"])})
    if found:
        config = found.get(f"{kind}Config")
        if config is None:
            raise RuntimeError(
                f"The project's app '{body['name']}' isn't an {kind} app, as the fixture's is"
            )
        print(f"Found {kind} app '{body['name']}'")
        # An app found keeps its settings. Zitadel leaves out false and empty
        # values, and an enum's first (zero) value.
        defaults = {"appType": "OIDC_APP_TYPE_WEB"}
        for key in ("devMode", "appType", "redirectUris", "postLogoutRedirectUris",
                    "grantTypes"):
            if key not in body:
                continue
            have = config.get(key, defaults.get(key, type(body[key])()))
            if isinstance(have, list):  # in any order
                have, want = sorted(have), sorted(body[key])
            else:
                want = body[key]
            if have != want:
                print(f"  WARNING: its {key} isn't the fixture's, and a re-run doesn't change it")
        return config["clientId"]
    print(f"Creating {kind} app '{body['name']}' ...")
    return api(client, "post", f"/management/v1/projects/{project_id}/apps/{kind}",
               json=body)["clientId"]


def grant_roles(client, user_id, project_id, roles):
    """Give the user exactly these roles on the project."""
    grant = find(client, "/management/v1/users/grants/_search",
                 {"userIdQuery": {"userId": user_id}},
                 {"projectIdQuery": {"projectId": project_id}})
    if not grant:
        api(client, "post", f"/management/v1/users/{user_id}/grants", json={
            "projectId": project_id,
            "roleKeys": roles,
        })
    elif sorted(grant.get("roleKeys", [])) != sorted(roles):
        # Zitadel refuses an update that changes nothing, hence the check.
        api(client, "put", f"/management/v1/users/{user_id}/grants/{grant['id']}",
            json={"roleKeys": roles})
        print(f"    roles now {roles}")


def refused(resp, statuses):
    """Whether Zitadel refused a credential, as against failing to answer.

    Anything else, a 5xx from Zitadel or its proxy say, stops the run before
    a working credential is replaced.
    """
    if resp.is_success:
        return False
    if resp.status_code in statuses:
        return True
    raise RuntimeError(
        f"{resp.request.method} {resp.request.url.path} answered {resp.status_code} "
        f"while checking a kept credential: {resp.text[:200]}"
    )


def oauth_error(resp):
    try:
        body = resp.json()
    except ValueError:
        return None
    return body.get("error") if isinstance(body, dict) else None


def secret_works(client, client_id, secret):
    """Whether Zitadel takes this client secret: one from another instance it won't.

    Zitadel v4 refuses a wrong secret with 400 invalid_request
    (Errors.User.Machine.Secret.Invalid), and an unknown client with 400
    invalid_client; an OAuth error at 401 is taken as refusal too.
    """
    request = client.build_request("POST", "/oauth/v2/token", data={
        "grant_type": "client_credentials",
        "scope": "openid",
        "client_id": client_id,
        "client_secret": secret,
    }, headers={"Content-Type": "application/x-www-form-urlencoded"})
    del request.headers["Authorization"]  # the secret is the only credential
    resp = client.send(request)
    # Without an OAuth error, the 400 or 401 isn't the token endpoint's own.
    return not refused(resp, (400, 401) if oauth_error(resp) else ())


def token_works(client, token):
    """Whether Zitadel takes this PAT: it refuses one it doesn't with 401."""
    return not refused(client.get("/auth/v1/users/me",
                                  headers={"Authorization": f"Bearer {token}"}), (401,))


def read_generated_env():
    """What an earlier run wrote to generated.env, if it's still there."""
    try:
        with open(os.path.join(BOOTSTRAP_DIR, "generated.env")) as f:
            return dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)
    except FileNotFoundError:
        return {}


def main(transport=None):
    """Provision the fixture. `transport` replaces the network, for tests."""
    print(f"Loading fixture from {FIXTURE_PATH} ...")
    fixture = load_fixture()
    apps = check_fixture(fixture)

    print(f"Waiting for machine key at {MACHINE_KEY_PATH} ...")
    key_data = wait_for_machine_key(MACHINE_KEY_PATH)
    print(f"  Loaded key for user {key_data['userId']}")

    with zitadel_client(transport) as client:
        if "Host" in client.headers:
            print(f"Calling {ZITADEL_DOMAIN} as {client.headers['Host']}")

        print("Fetching OIDC issuer URL ...")
        issuer_url = get_issuer_url(client)
        print(f"  Issuer: {issuer_url}")
        if external_secure() and urlsplit(issuer_url).scheme != "https":
            if "X-Forwarded-Proto" in client.headers:
                hint = (
                    "X-Forwarded-Proto: https was sent, so something between this script "
                    "and Zitadel probably overrode it (a proxy setting X-Forwarded-Proto "
                    "or Forwarded): ZITADEL_DOMAIN should reach Zitadel directly"
                )
            else:
                hint = (
                    "ZITADEL_DOMAIN should be the http:// URL of Zitadel's plain-HTTP "
                    "port, so that X-Forwarded-Proto is sent"
                )
            raise RuntimeError(
                f"ZITADEL_EXTERNALSECURE is true but Zitadel's issuer is {issuer_url}; "
                f"writing it would make the API reject every token ({hint})"
            )

        print("Obtaining access token ...")
        token = get_access_token(client, key_data, issuer_url)
        print("  OK")

        client.headers["Authorization"] = f"Bearer {token}"
        client.headers["Content-Type"] = "application/json"

        # ── Project ───────────────────────────────────────────────────────────
        proj_cfg = fixture["project"]
        project = find(client, "/management/v1/projects/_search",
                       {"nameQuery": text_equals("name", proj_cfg["name"])})
        if project:
            print(f"Found project '{proj_cfg['name']}'")
        else:
            print(f"Creating project '{proj_cfg['name']}' ...")
            project = api(client, "post", "/management/v1/projects", json={
                "name": proj_cfg["name"],
                "projectRoleAssertion": True,
                "projectRoleCheck": False,
                "hasProjectCheck": False,
                "privateLabelingSetting": "PRIVATE_LABELING_SETTING_UNSPECIFIED",
            })
        project_id = project["id"]
        print(f"  project_id={project_id}")

        # ── Project roles ─────────────────────────────────────────────────────
        print("Creating project roles ...")
        existing_roles = {
            r["key"] for r in api(
                client, "post", f"/management/v1/projects/{project_id}/roles/_search", json={}
            ).get("result", [])
        }
        for role in proj_cfg["roles"]:
            if role["key"] in existing_roles:
                continue
            api(client, "post", f"/management/v1/projects/{project_id}/roles", json={
                "roleKey": role["key"],
                "displayName": role["displayName"],
                "group": "",
            })
            print(f"  {role['key']}")

        # ── OIDC application: spa ─────────────────────────────────────────────
        # Each app is created only if the fixture names it; api is required.
        spa_client_id = cli_client_id = None
        if "spa" in apps:
            spa_cfg = apps["spa"]
            spa_client_id = ensure_app(client, project_id, "oidc", {
                "name": spa_cfg["name"],
                "redirectUris": spa_cfg["redirectUris"],
                "responseTypes": ["OIDC_RESPONSE_TYPE_CODE"],
                "grantTypes": [
                    "OIDC_GRANT_TYPE_AUTHORIZATION_CODE",
                    "OIDC_GRANT_TYPE_REFRESH_TOKEN",
                ],
                "appType": "OIDC_APP_TYPE_USER_AGENT",
                "authMethodType": "OIDC_AUTH_METHOD_TYPE_NONE",
                "postLogoutRedirectUris": spa_cfg["postLogoutRedirectUris"],
                "version": "OIDC_VERSION_1_0",
                # Dev mode allows http:// redirect URIs; a public instance
                # turns it off in its fixture.
                "devMode": spa_cfg.get("devMode", True),
                "accessTokenType": "OIDC_TOKEN_TYPE_JWT",
                "accessTokenRoleAssertion": True,
                "idTokenRoleAssertion": True,
                "idTokenUserinfoAssertion": True,
                "clockSkew": "0s",
                "additionalOrigins": [],
                "skipNativeAppSuccessPage": False,
            })
            print(f"  client_id={spa_client_id}")

        # ── API application (audience target) ─────────────────────────────────
        api_cfg = apps["api"]
        api_app_client_id = ensure_app(client, project_id, "api", {
            "name": api_cfg["name"],
            "authMethodType": "API_AUTH_METHOD_TYPE_PRIVATE_KEY_JWT",
        })
        print(f"  client_id={api_app_client_id}")

        # ── OIDC application: cli (device authorization grant) ────────────────
        # For a client with no browser of its own, such as a CLI or an agent
        # skill: it shows the user a code to approve in any browser and polls
        # for the token (RFC 8628). No client secret, since one handed out with
        # the client would be no secret. A Native app without the Device Code
        # grant gets unauthorized_client.
        if "cli" in apps:
            cli_cfg = apps["cli"]
            cli_client_id = ensure_app(client, project_id, "oidc", {
                "name": cli_cfg["name"],
                "redirectUris": [],
                "grantTypes": [
                    "OIDC_GRANT_TYPE_DEVICE_CODE",
                    "OIDC_GRANT_TYPE_REFRESH_TOKEN",
                ],
                "appType": "OIDC_APP_TYPE_NATIVE",
                "authMethodType": "OIDC_AUTH_METHOD_TYPE_NONE",
                "version": "OIDC_VERSION_1_0",
                "accessTokenType": "OIDC_TOKEN_TYPE_JWT",
                "accessTokenRoleAssertion": True,
                "idTokenRoleAssertion": True,
                "idTokenUserinfoAssertion": True,
                "clockSkew": "0s",
            })
            print(f"  client_id={cli_client_id}")

        # ── Action: inject collections, preferred_username, idtyp ─────────────
        action_body = {
            "name": "preAccessTokenCreation",
            "script": COLLECTIONS_ACTION_SCRIPT,
            "timeout": "10s",
            "allowedToFail": True,
        }
        action = find(client, "/management/v1/actions/_search",
                      {"actionNameQuery": text_equals("name", action_body["name"])})
        if not action:
            print("Creating 'preAccessTokenCreation' action ...")
            action = api(client, "post", "/management/v1/actions", json=action_body)
        elif action.get("script") != COLLECTIONS_ACTION_SCRIPT:
            # The script is this file's, so a newer image brings a newer one.
            print("Updating 'preAccessTokenCreation' action's script ...")
            api(client, "put", f"/management/v1/actions/{action['id']}", json=action_body)
        else:
            print("Found 'preAccessTokenCreation' action")
        if action.get("state") == "ACTION_STATE_INACTIVE":
            # Without it, tokens lose collections, preferred_username and idtyp.
            print("  it was deactivated: reactivating it")
            resp = client.post(f"/management/v1/actions/{action['id']}/_reactivate", json={})
            # Zitadel refuses an active one (Errors.Action.NotInactive, 400),
            # which the search, lagging behind, can show as still inactive.
            if resp.status_code == 400 and (
                "COMMAND-J53zh" in resp.text or "not inactive" in resp.text.lower()
            ):
                print("  it's active already (the search hadn't caught up)")
            elif not resp.is_success:
                print(f"  ERROR: POST {resp.request.url.path} → {resp.status_code}")
                print(f"  {resp.text[:500]}")
                resp.raise_for_status()
        action_id = action["id"]
        print(f"  action_id={action_id}")

        # Flow type 2 = CUSTOMISE_TOKEN, trigger type 5 = PRE_ACCESS_TOKEN_CREATION.
        # Setting a trigger replaces its actions, and Zitadel refuses a setting
        # that changes nothing, so add ours only if it isn't there.
        flow = api(client, "get", "/management/v1/flows/2").get("flow", {})
        triggered = [
            a["id"]
            for t in flow.get("triggerActions", []) if t["triggerType"]["id"] == "5"
            for a in t.get("actions", [])
        ]
        if action_id not in triggered:
            api(client, "post", "/management/v1/flows/2/trigger/5",
                json={"actionIds": triggered + [action_id]})
        print("  trigger set (CUSTOMISE_TOKEN / PRE_ACCESS_TOKEN_CREATION)")

        # ── Human users ───────────────────────────────────────────────────────
        # A user found is left as it is but for its roles, collections and
        # deactivation: its password may since have been changed by its owner.
        print("Processing human users ...")
        for user_def in fixture["human_users"]:
            if user_def.get("existing"):
                # Created by ZITADEL_FIRSTINSTANCE_*; look up by email, then
                # apply roles and collections metadata only.
                email = user_def["email"]
                user = find(client, "/management/v1/users/_search",
                            {"emailQuery": text_equals("emailAddress", email)})
                if not user:
                    print(f"  WARNING: existing user {email!r} not found; skipping")
                    continue
                print(f"  (existing) {email} → {user['id']}")
            elif user := find_user(client, user_def["username"]):
                print(f"  (found) {user_def['username']} → {user['id']}")
            else:
                # The v2 API creates users in USER_STATE_ACTIVE. The Management
                # v1 API always creates users in USER_STATE_INITIAL, which
                # blocks login via Zitadel Login v2 ("Initial User not
                # supported"). email.isVerified marks the address verified, so
                # no login asks the user to confirm it by mail (dev has none).
                u = api(client, "post", "/v2/users/human", json={
                    "username": user_def["username"],
                    "profile": {
                        "givenName": user_def["firstName"],
                        "familyName": user_def["lastName"],
                        "displayName": f"{user_def['firstName']} {user_def['lastName']}",
                        "preferredLanguage": "en",
                    },
                    "email": {
                        "email": user_def["email"],
                        "isVerified": True,
                    },
                    "password": {
                        "password": user_def["password"],
                        "changeRequired": False,
                    },
                })
                user = {"id": u["userId"], "state": "USER_STATE_ACTIVE"}
                print(f"  {user_def['username']} → {user['id']}")
            user_id = user["id"]

            if user_def.get("roles"):
                grant_roles(client, user_id, project_id, user_def["roles"])

            if user_def.get("collections"):
                # Zitadel replaces a key's value, so this is safe to repeat.
                set_collections_metadata(client, user_id, user_def["collections"])

            inactive = user.get("state") == "USER_STATE_INACTIVE"
            if user_def.get("disabled") and not inactive:
                api(client, "post", f"/management/v1/users/{user_id}/_deactivate", json={})
                print(f"    (deactivated)")
            elif inactive and not user_def.get("disabled"):
                # Never reactivated here: it may have been deactivated by hand.
                print("    (inactive, though the fixture doesn't say disabled: left so)")

        # ── Machine users ─────────────────────────────────────────────────────
        # generated.env carries the last one's secret. Zitadel can't give a
        # secret back, so for a user that already exists it's kept from
        # generated.env, or made anew if generated.env has lost it.
        print("Creating machine users ...")
        previous = read_generated_env()
        machine_client_id = None
        machine_client_secret = None
        for mu_def in fixture["machine_users"]:
            written = mu_def is fixture["machine_users"][-1]
            mu = find_user(client, mu_def["username"])
            created = not mu
            if created:
                mu = api(client, "post", "/management/v1/users/machine", json={
                    "userName": mu_def["username"],
                    "name": mu_def["name"],
                    "description": mu_def.get("description", ""),
                    "accessTokenType": "ACCESS_TOKEN_TYPE_JWT",
                })
                mu_id = mu["userId"]
                print(f"  {mu_def['username']} → {mu_id}")
            else:
                mu_id = mu["id"]
                print(f"  (found) {mu_def['username']} → {mu_id}")

            if mu_def.get("roles"):
                grant_roles(client, mu_id, project_id, mu_def["roles"])

            if mu_def.get("collections"):
                set_collections_metadata(client, mu_id, mu_def["collections"])

            # The secret is checked, not only found: a run that created the
            # user and stopped before writing leaves another instance's there.
            previous_secret = previous.get("ZITADEL_BACKUP_SERVICE_CLIENT_SECRET")
            if (
                written and not created
                and previous.get("ZITADEL_BACKUP_SERVICE_CLIENT_ID") == mu_def["username"]
                and previous_secret
                and secret_works(client, mu_def["username"], previous_secret)
            ):
                machine_client_id = mu_def["username"]
                machine_client_secret = previous_secret
                print(f"    client_id={machine_client_id}, secret kept from generated.env")
            elif created or written:
                if not created:
                    print("    no working secret in generated.env: generating a new one")
                secret_resp = api(client, "put", f"/management/v1/users/{mu_id}/secret", json={})
                # A machine user's client ID is its username.
                machine_client_id = mu_def["username"]
                machine_client_secret = secret_resp.get("clientSecret", "")
                print(f"    client_id={machine_client_id}")

        # ── Login-client machine user (infrastructure, not in fixture) ────────
        login_user = find_user(client, "login-client")
        login_created = not login_user
        if login_created:
            print("Creating machine user 'login-client' for zitadel-login ...")
            login_user_id = api(client, "post", "/management/v1/users/machine", json={
                "userName": "login-client",
                "name": "Login Client",
                "description": "Service user for the Zitadel login UI",
                "accessTokenType": "ACCESS_TOKEN_TYPE_JWT",
            })["userId"]
        else:
            print("Found machine user 'login-client' for zitadel-login")
            login_user_id = login_user["id"]
        print(f"  user_id={login_user_id}")

        if not find(client, "/admin/v1/members/_search",
                    {"userIdQuery": {"userId": login_user_id}}):
            api(client, "post", "/admin/v1/members", json={
                "userId": login_user_id,
                "roles": ["IAM_LOGIN_CLIENT"],
            })
        print("  Granted IAM_LOGIN_CLIENT")

        # Zitadel can't give a PAT back either: keep the one written before
        # if Zitadel takes it, else mint a new one.
        token_file = os.path.join(BOOTSTRAP_DIR, "login-token")
        login_token = None
        if not login_created and os.path.exists(token_file):
            with open(token_file) as f:
                login_token = f.read().strip() or None
            if login_token and not token_works(client, login_token):
                login_token = None
        if login_token:
            print("  PAT kept from login-token")
        else:
            if not login_created:
                print("  no working PAT in login-token: minting a new one")
            pat_resp = api(client, "post", f"/management/v1/users/{login_user_id}/pats", json={
                "expirationDate": "2099-01-01T00:00:00Z",
            })
            login_token = pat_resp["token"]
            print("  PAT generated")

        # ── Write bootstrap files ─────────────────────────────────────────────
        os.makedirs(BOOTSTRAP_DIR, exist_ok=True)

        with open(token_file, "w") as f:
            f.write(login_token)
        os.chmod(token_file, 0o644)

        generated = {
            "ZITADEL_STUF_PROJECT_ID": project_id,
            "ZITADEL_SPA_CLIENT_ID": spa_client_id,
            "ZITADEL_API_APP_CLIENT_ID": api_app_client_id,
            "ZITADEL_CLI_CLIENT_ID": cli_client_id,
            "ZITADEL_BACKUP_SERVICE_CLIENT_ID": machine_client_id or "",
            "ZITADEL_BACKUP_SERVICE_CLIENT_SECRET": machine_client_secret or "",
            # The api's and spa's settings for this Zitadel, read by their
            # containers at start, so nothing need be exported in the shell.
            "OIDC_VALID_AUDIENCES": ",".join(
                c for c in (spa_client_id, api_app_client_id, project_id) if c
            ),
            "OIDC_CLIENT_ID": spa_client_id,
            "OIDC_ISSUER_URL": issuer_url,
            "OIDC_AUTHORITY": issuer_url if spa_client_id else None,
            # Zitadel answers only requests whose Host header is its external
            # domain, the issuer's host.
            "OIDC_ISSUER_HOST": urlsplit(issuer_url).netloc,
        }
        env_file = os.path.join(BOOTSTRAP_DIR, "generated.env")
        with open(env_file, "w") as f:
            for k, v in generated.items():
                if v is not None:  # an app the fixture doesn't name
                    f.write(f"{k}={v}\n")
        os.chmod(env_file, 0o644)

        print("\n=== Provisioning complete ===")
        print(f"  project_id:           {project_id}")
        print(f"  spa_client_id:        {spa_client_id}")
        print(f"  api_app_client_id:    {api_app_client_id}")
        print(f"  cli_client_id:        {cli_client_id}")
        print(f"  backup client_id:     {machine_client_id}")
        print(f"  login-token written:  {token_file}")
        print(f"  generated.env:        {env_file}")
        print("=============================")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"\nFATAL: {e}", file=sys.stderr)
        sys.exit(1)
