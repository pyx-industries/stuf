#!/usr/bin/env python3
"""
Zitadel provisioning script for STUF.
Reads instance fixture from FIXTURE_PATH (default: /fixtures/dev/instance.yaml)
and mirrors it into Zitadel via the Management API.

ZITADEL_DOMAIN is the URL the script calls Zitadel on. When Zitadel's external
domain differs from that URL's host (a Zitadel behind a reverse proxy, called
on the host's loopback), ZITADEL_EXTERNALDOMAIN names it, and every call sends
it as the Host header, since Zitadel answers only requests for that domain.

Writes /bootstrap/login-token (PAT for zitadel-login) and
/bootstrap/generated.env: the generated client IDs, and the OIDC_* settings
the api and spa services take from them (docker/with-generated-env.sh).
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


def resolve_passwords(fixture):
    """Replace each human user's ${NAME} password with the variable's value.

    Done before any call to Zitadel, so a missing variable stops the run
    before it has created anything. Other passwords are taken as written.
    """
    for user_def in fixture.get("human_users", []):
        if user_def.get("existing"):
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
    """The Host header to send, when Zitadel's external domain isn't the host called."""
    if ZITADEL_EXTERNALDOMAIN and ZITADEL_EXTERNALDOMAIN != urlsplit(ZITADEL_DOMAIN).hostname:
        return {"Host": ZITADEL_EXTERNALDOMAIN}
    return {}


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


def main(transport=None):
    """Provision the fixture. `transport` replaces the network, for tests."""
    print(f"Loading fixture from {FIXTURE_PATH} ...")
    fixture = load_fixture()
    apps = fixture.get("apps") or {}
    if "api" not in apps:
        raise RuntimeError("The fixture has no apps.api: the API app is the tokens' audience")
    for app_name, app_cfg in apps.items():
        if not isinstance(app_cfg, dict) or not app_cfg.get("name"):
            raise RuntimeError(f"The fixture's apps.{app_name} needs a name")

    print(f"Waiting for machine key at {MACHINE_KEY_PATH} ...")
    key_data = wait_for_machine_key(MACHINE_KEY_PATH)
    print(f"  Loaded key for user {key_data['userId']}")

    with zitadel_client(transport) as client:
        if "Host" in client.headers:
            print(f"Calling {ZITADEL_DOMAIN} as {client.headers['Host']}")

        print("Fetching OIDC issuer URL ...")
        issuer_url = get_issuer_url(client)
        print(f"  Issuer: {issuer_url}")

        print("Obtaining access token ...")
        token = get_access_token(client, key_data, issuer_url)
        print("  OK")

        client.headers["Authorization"] = f"Bearer {token}"
        client.headers["Content-Type"] = "application/json"

        # ── Project ───────────────────────────────────────────────────────────
        proj_cfg = fixture["project"]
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
        for role in proj_cfg["roles"]:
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
            print(f"Creating OIDC app '{spa_cfg['name']}' ...")
            spa_app = api(client, "post", f"/management/v1/projects/{project_id}/apps/oidc", json={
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
            spa_client_id = spa_app["clientId"]
            print(f"  client_id={spa_client_id}")

        # ── API application (audience target) ─────────────────────────────────
        api_cfg = apps["api"]
        print(f"Creating API app '{api_cfg['name']}' ...")
        api_app = api(client, "post", f"/management/v1/projects/{project_id}/apps/api", json={
            "name": api_cfg["name"],
            "authMethodType": "API_AUTH_METHOD_TYPE_PRIVATE_KEY_JWT",
        })
        api_app_client_id = api_app["clientId"]
        print(f"  client_id={api_app_client_id}")

        # ── OIDC application: cli (device authorization grant) ────────────────
        # For a client with no browser of its own, such as a CLI or an agent
        # skill: it shows the user a code to approve in any browser and polls
        # for the token (RFC 8628). No client secret, since one handed out with
        # the client would be no secret. A Native app without the Device Code
        # grant gets unauthorized_client.
        if "cli" in apps:
            cli_cfg = apps["cli"]
            print(f"Creating OIDC app '{cli_cfg['name']}' ...")
            cli_app = api(client, "post", f"/management/v1/projects/{project_id}/apps/oidc", json={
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
            cli_client_id = cli_app["clientId"]
            print(f"  client_id={cli_client_id}")

        # ── Action: inject collections, preferred_username, idtyp ─────────────
        print("Creating 'preAccessTokenCreation' action ...")
        action = api(client, "post", "/management/v1/actions", json={
            "name": "preAccessTokenCreation",
            "script": COLLECTIONS_ACTION_SCRIPT,
            "timeout": "10s",
            "allowedToFail": True,
        })
        action_id = action["id"]
        print(f"  action_id={action_id}")

        # Flow type 2 = CUSTOMISE_TOKEN, trigger type 5 = PRE_ACCESS_TOKEN_CREATION
        api(client, "post", "/management/v1/flows/2/trigger/5", json={"actionIds": [action_id]})
        print("  trigger set (CUSTOMISE_TOKEN / PRE_ACCESS_TOKEN_CREATION)")

        # ── Human users ───────────────────────────────────────────────────────
        print("Processing human users ...")
        for user_def in fixture["human_users"]:
            if user_def.get("existing"):
                # Created by ZITADEL_FIRSTINSTANCE_*; look up by email, then
                # apply roles and collections metadata only.
                email = user_def["email"]
                search = api(client, "post", "/management/v1/users/_search", json={
                    "query": {"limit": 5, "asc": True},
                    "queries": [{"emailQuery": {
                        "emailAddress": email,
                        "method": "TEXT_QUERY_METHOD_EQUALS",
                    }}],
                })
                results = search.get("result", [])
                if not results:
                    print(f"  WARNING: existing user {email!r} not found; skipping")
                    continue
                user_id = results[0]["id"]
                print(f"  (existing) {email} → {user_id}")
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
                user_id = u["userId"]
                print(f"  {user_def['username']} → {user_id}")

            if user_def.get("roles"):
                api(client, "post", f"/management/v1/users/{user_id}/grants", json={
                    "projectId": project_id,
                    "roleKeys": user_def["roles"],
                })

            if user_def.get("collections"):
                set_collections_metadata(client, user_id, user_def["collections"])

            if user_def.get("disabled"):
                api(client, "post", f"/management/v1/users/{user_id}/_deactivate", json={})
                print(f"    (deactivated)")

        # ── Machine users ─────────────────────────────────────────────────────
        print("Creating machine users ...")
        machine_client_id = None
        machine_client_secret = None
        for mu_def in fixture["machine_users"]:
            mu = api(client, "post", "/management/v1/users/machine", json={
                "userName": mu_def["username"],
                "name": mu_def["name"],
                "description": mu_def.get("description", ""),
                "accessTokenType": "ACCESS_TOKEN_TYPE_JWT",
            })
            mu_id = mu["userId"]
            print(f"  {mu_def['username']} → {mu_id}")

            if mu_def.get("roles"):
                api(client, "post", f"/management/v1/users/{mu_id}/grants", json={
                    "projectId": project_id,
                    "roleKeys": mu_def["roles"],
                })

            if mu_def.get("collections"):
                set_collections_metadata(client, mu_id, mu_def["collections"])

            secret_resp = api(client, "put", f"/management/v1/users/{mu_id}/secret", json={})
            machine_client_id = secret_resp.get("clientId", mu_def["username"])
            machine_client_secret = secret_resp.get("clientSecret", "")
            print(f"    client_id={machine_client_id}")

        # ── Login-client machine user (infrastructure, not in fixture) ────────
        print("Creating machine user 'login-client' for zitadel-login ...")
        login_user = api(client, "post", "/management/v1/users/machine", json={
            "userName": "login-client",
            "name": "Login Client",
            "description": "Service user for the Zitadel login UI",
            "accessTokenType": "ACCESS_TOKEN_TYPE_JWT",
        })
        login_user_id = login_user["userId"]
        print(f"  user_id={login_user_id}")

        api(client, "post", "/admin/v1/members", json={
            "userId": login_user_id,
            "roles": ["IAM_LOGIN_CLIENT"],
        })
        print("  Granted IAM_LOGIN_CLIENT")

        pat_resp = api(client, "post", f"/management/v1/users/{login_user_id}/pats", json={
            "expirationDate": "2099-01-01T00:00:00Z",
        })
        login_token = pat_resp["token"]
        print("  PAT generated")

        # ── Write bootstrap files ─────────────────────────────────────────────
        os.makedirs(BOOTSTRAP_DIR, exist_ok=True)

        token_file = os.path.join(BOOTSTRAP_DIR, "login-token")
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
