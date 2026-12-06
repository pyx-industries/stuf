"""Zitadel's API, faked as an httpx transport, for provision.py's tests."""

import base64
import itertools
import json
import re
from urllib.parse import parse_qsl

import httpx
import jwt

ACCESS_TOKEN = "fake-access-token"


class FakeZitadel:
    """Zitadel's API as an httpx transport, holding what it is asked to create.

    Like Zitadel, it answers only requests whose Host header names its
    external domain, and reports an issuer on that domain. Requests are kept
    in `requests`, and what was created in the lists below.

    What a re-run touches behaves as Zitadel v4 was seen to: creating what
    exists answers 409, an update or trigger that changes nothing answers
    400, metadata is replaced per key, and searches filter as asked.

    With `behind_tls_proxy`, it builds its issuer from the request, as Zitadel
    does: `https://` when the request says `X-Forwarded-Proto: https` (as its
    public address, behind a proxy that terminates TLS, would), else `http://`.

    `unavailable` holds tests of a request (functions of it): the first
    request each matches is answered 503, as a proxy might, and
    `stale_action_state` a state for the Actions search to report in place
    of the real one, as Zitadel's lagging search projection might.
    """

    def __init__(self, external_domain="localhost", issuer=None, behind_tls_proxy=False):
        if issuer and behind_tls_proxy:
            raise ValueError("behind_tls_proxy builds the issuer; don't give one")
        self.external_domain = external_domain
        self.behind_tls_proxy = behind_tls_proxy
        self.reported_issuer = None
        self.issuer = issuer or f"http://{external_domain}:8080"
        if behind_tls_proxy:
            self.issuer = f"https://{external_domain}"
        self.transport = httpx.MockTransport(self.handle)
        self.requests = []
        self._ids = itertools.count(100000)
        self.projects = []
        self.roles = []
        self.apps = []  # each with its kind ("oidc" or "api") and the request body
        self.actions = []
        self.triggers = {}  # (flow, trigger) -> action IDs
        # Zitadel's first instance creates its admin (ZITADEL_FIRSTINSTANCE_*).
        self.users = [
            {
                "id": self.new_id(),
                "kind": "human",
                "userName": "admin",
                "email": "admin@example.com",
                "state": "USER_STATE_ACTIVE",
            }
        ]
        self.grants = []
        self.metadata = {}  # (user ID, key) -> value
        self.deactivated = []
        self.members = []
        self.secrets = []  # (user ID, secret), as generated
        self.pats = []  # (user ID, token), as minted
        self.unavailable = []
        self.stale_action_state = None
        self.routes = [
            ("GET", r"/\.well-known/openid-configuration", self.discovery),
            ("POST", r"/oauth/v2/token", self.token),
            ("POST", r"/management/v1/projects/_search", self.search_projects),
            ("POST", r"/management/v1/projects", self.create_project),
            ("POST", r"/management/v1/projects/(\w+)/roles/_search", self.search_roles),
            ("POST", r"/management/v1/projects/(\w+)/roles", self.create_role),
            ("POST", r"/management/v1/projects/(\w+)/apps/_search", self.search_apps),
            ("POST", r"/management/v1/projects/(\w+)/apps/(oidc|api)", self.create_app),
            ("POST", r"/management/v1/actions/_search", self.search_actions),
            ("POST", r"/management/v1/actions", self.create_action),
            ("PUT", r"/management/v1/actions/(\w+)", self.update_action),
            (
                "POST",
                r"/management/v1/actions/(\w+)/_reactivate",
                self.reactivate_action,
            ),
            ("GET", r"/auth/v1/users/me", self.users_me),
            ("GET", r"/management/v1/flows/(\d+)", self.get_flow),
            ("POST", r"/management/v1/flows/(\d+)/trigger/(\d+)", self.set_trigger),
            ("POST", r"/management/v1/users/_search", self.search_users),
            ("POST", r"/v2/users/human", self.create_human),
            ("POST", r"/management/v1/users/machine", self.create_machine),
            ("POST", r"/management/v1/users/grants/_search", self.search_grants),
            ("POST", r"/management/v1/users/(\w+)/grants", self.add_grant),
            ("PUT", r"/management/v1/users/(\w+)/grants/(\w+)", self.update_grant),
            ("POST", r"/management/v1/users/(\w+)/metadata/(\w+)", self.set_metadata),
            ("POST", r"/management/v1/users/(\w+)/_deactivate", self.deactivate),
            ("PUT", r"/management/v1/users/(\w+)/secret", self.generate_secret),
            ("POST", r"/management/v1/users/(\w+)/pats", self.add_pat),
            ("POST", r"/admin/v1/members/_search", self.search_members),
            ("POST", r"/admin/v1/members", self.add_member),
        ]

    def new_id(self):
        return str(next(self._ids))

    def handle(self, request):
        self.requests.append(request)
        self.request = request
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        if host != self.external_domain:
            return httpx.Response(404, json={"message": "Instance not found"})
        for matches in self.unavailable:
            if matches(request):
                self.unavailable.remove(matches)
                return httpx.Response(503, text="Service Unavailable")
        for method, pattern, handler in self.routes:
            match = re.fullmatch(pattern, request.url.path)
            if method == request.method and match:
                self.authorization = request.headers.get("authorization")
                if (
                    handler not in (self.discovery, self.token, self.users_me)
                    and self.authorization != f"Bearer {ACCESS_TOKEN}"
                ):
                    return httpx.Response(401, json={"message": "unauthenticated"})
                if request.headers.get("content-type", "").startswith(
                    "application/x-www-form-urlencoded"
                ):
                    body = dict(parse_qsl(request.content.decode()))
                else:
                    body = json.loads(request.content) if request.content else {}
                result = handler(body, *match.groups())
                if isinstance(result, httpx.Response):
                    return result
                return httpx.Response(200, json=result)
        return httpx.Response(
            404, json={"message": f"no route {request.method} {request.url.path}"}
        )

    def discovery(self, body):
        issuer = self.issuer
        if self.behind_tls_proxy:
            forwarded = self.request.headers.get("x-forwarded-proto")
            if forwarded != "https":
                issuer = f"http://{self.external_domain}"
        self.reported_issuer = issuer
        return {"issuer": issuer}

    def token(self, body):
        if body.get("grant_type") == "client_credentials":
            # Only a machine user's latest secret works.
            user = next(
                (u for u in self.users if u["userName"] == body.get("client_id")), None
            )
            if not user:
                return httpx.Response(
                    400,
                    json={
                        "error": "invalid_client",
                        "error_description": "client not found",
                    },
                )
            latest = [s for u, s in self.secrets if u == user["id"]][-1:]
            if latest != [body.get("client_secret")]:
                return httpx.Response(
                    400,
                    json={
                        "error": "invalid_request",
                        "error_description": "Errors.User.Machine.Secret.Invalid",
                    },
                )
            return {"access_token": "machine-token", "token_type": "Bearer"}
        # Zitadel takes a JWT assertion only with its own issuer as audience.
        try:
            jwt.decode(
                body.get("assertion", ""),
                # Without the signature check PyJWT skips the audience check
                # too, unless asked for it.
                options={
                    "verify_signature": False,
                    "verify_aud": True,
                    "require": ["aud"],
                },
                audience=self.reported_issuer or self.issuer,
            )
        except jwt.InvalidTokenError as e:
            return httpx.Response(
                400, json={"error": "invalid_grant", "error_description": str(e)}
            )
        return {"access_token": ACCESS_TOKEN, "token_type": "Bearer"}

    def create_project(self, body):
        if any(p["name"] == body["name"] for p in self.projects):
            return exists("Project")
        project = {"id": self.new_id(), **body}
        self.projects.append(project)
        return {"id": project["id"]}

    def search_projects(self, body):
        return result(self.projects, body, {"nameQuery": ("name", "name")})

    def create_role(self, body, project_id):
        if any(r["key"] == body["roleKey"] for r in self.project_roles(project_id)):
            return exists("Role")
        self.roles.append({"projectId": project_id, "key": body["roleKey"], **body})
        return {}

    def search_roles(self, body, project_id):
        return result(self.project_roles(project_id), body, {})

    def create_app(self, body, project_id, kind):
        if any(
            a["projectId"] == project_id and a["name"] == body["name"]
            for a in self.apps
        ):
            return exists("Application")
        app = {
            "appId": self.new_id(),
            "clientId": self.new_id(),
            "projectId": project_id,
            "kind": kind,
            **body,
        }
        self.apps.append(app)
        return {"appId": app["appId"], "clientId": app["clientId"]}

    def search_apps(self, body, project_id):
        apps = [
            {
                "id": a["appId"],
                "name": a["name"],
                # Zitadel leaves out false and empty values.
                f"{a['kind']}Config": {
                    "clientId": a["clientId"],
                    **{
                        k: a[k]
                        for k in (
                            "devMode",
                            "appType",
                            "redirectUris",
                            "postLogoutRedirectUris",
                            "grantTypes",
                        )
                        # and an enum's zero value
                        if a.get(k) and a[k] != "OIDC_APP_TYPE_WEB"
                    },
                },
            }
            for a in self.apps
            if a["projectId"] == project_id
        ]
        return result(apps, body, {"nameQuery": ("name", "name")})

    def create_action(self, body):
        if any(a["name"] == body["name"] for a in self.actions):
            return exists("Action")
        action = {"id": self.new_id(), "state": "ACTION_STATE_ACTIVE", **body}
        self.actions.append(action)
        return {"id": action["id"]}

    def search_actions(self, body):
        actions = [
            {**a, "state": self.stale_action_state or a["state"]} for a in self.actions
        ]
        return result(actions, body, {"actionNameQuery": ("name", "name")})

    def update_action(self, body, action_id):
        action = next(a for a in self.actions if a["id"] == action_id)
        if all(action.get(k) == v for k, v in body.items()):
            return no_changes()
        action.update(body)
        return {}

    def reactivate_action(self, body, action_id):
        action = next(a for a in self.actions if a["id"] == action_id)
        if action["state"] == "ACTION_STATE_ACTIVE":
            return no_changes("Action is not inactive (COMMAND-J53zh)")
        action["state"] = "ACTION_STATE_ACTIVE"
        return {}

    def users_me(self, body):
        # A PAT works until it expires (an older one is not revoked by a newer).
        if not any(self.authorization == f"Bearer {t}" for _, t in self.pats):
            return httpx.Response(401, json={"message": "unauthenticated"})
        return {"user": {}}

    def get_flow(self, body, flow):
        return {
            "flow": {
                "type": {"id": flow},
                "triggerActions": [
                    {"triggerType": {"id": t}, "actions": [{"id": i} for i in ids]}
                    for (f, t), ids in self.triggers.items()
                    if f == flow
                ],
            }
        }

    def set_trigger(self, body, flow, trigger):
        # Setting a trigger replaces its actions.
        if self.triggers.get((flow, trigger)) == body["actionIds"]:
            return no_changes()
        self.triggers[(flow, trigger)] = body["actionIds"]
        return {}

    def search_users(self, body):
        users = [
            {
                "id": u["id"],
                "userName": u["userName"],
                "state": u["state"],
                u["kind"]: {"email": {"email": u["email"]}} if u.get("email") else {},
            }
            for u in self.users
        ]
        return result(
            users,
            body,
            {
                "userNameQuery": ("userName", "userName"),
                "emailQuery": (
                    "emailAddress",
                    lambda u: u.get("human", {}).get("email", {}).get("email"),
                ),
            },
        )

    def create_user(self, user):
        if any(u["userName"] == user["userName"] for u in self.users):
            return exists("User")
        user = {"id": self.new_id(), "state": "USER_STATE_ACTIVE", **user}
        self.users.append(user)
        return {"userId": user["id"]}

    def create_human(self, body):
        return self.create_user(
            {
                **body,
                "userName": body["username"],
                "kind": "human",
                "email": body["email"]["email"],
            }
        )

    def create_machine(self, body):
        return self.create_user({"kind": "machine", **body})

    def add_grant(self, body, user_id):
        if any(
            g["userId"] == user_id and g["projectId"] == body["projectId"]
            for g in self.grants
        ):
            return exists("User grant")
        self.grants.append({"id": self.new_id(), "userId": user_id, **body})
        return {}

    def search_grants(self, body):
        return result(
            self.grants,
            body,
            {
                "userIdQuery": ("userId", "userId"),
                "projectIdQuery": ("projectId", "projectId"),
            },
        )

    def update_grant(self, body, user_id, grant_id):
        grant = next(g for g in self.grants if g["id"] == grant_id)
        if grant["roleKeys"] == body["roleKeys"]:
            return no_changes()
        grant["roleKeys"] = body["roleKeys"]
        return {}

    def set_metadata(self, body, user_id, key):
        # Zitadel keeps one value per key, and takes the same one again.
        self.metadata[(user_id, key)] = body["value"]
        return {}

    def deactivate(self, body, user_id):
        user = next(u for u in self.users if u["id"] == user_id)
        if user["state"] == "USER_STATE_INACTIVE":
            return no_changes("User already inactive")
        user["state"] = "USER_STATE_INACTIVE"
        self.deactivated.append(user_id)
        return {}

    def generate_secret(self, body, user_id):
        # A new secret each time, as Zitadel's.
        user = next(u for u in self.users if u["id"] == user_id)
        secret = f"secret-{self.new_id()}"
        self.secrets.append((user_id, secret))
        return {"clientId": user["userName"], "clientSecret": secret}

    def add_pat(self, body, user_id):
        token = f"pat-{self.new_id()}"
        self.pats.append((user_id, token))
        return {"tokenId": self.new_id(), "token": token}

    def add_member(self, body):
        if any(m["userId"] == body["userId"] for m in self.members):
            return exists("Member")
        self.members.append(body)
        return {}

    def search_members(self, body):
        return result(self.members, body, {"userIdQuery": ("userId", "userId")})

    def project_roles(self, project_id):
        return [r for r in self.roles if r["projectId"] == project_id]

    def app_named(self, name):
        return next((a for a in self.apps if a["name"] == name), None)

    def user_named(self, user_name):
        return next(u for u in self.users if u["userName"] == user_name)

    human_named = user_named

    def collections(self, user_name):
        """A user's collections metadata, decoded."""
        value = self.metadata.get((self.user_named(user_name)["id"], "collections"))
        return json.loads(base64.b64decode(value)) if value else None

    def roles_of(self, user_name):
        user_id = self.user_named(user_name)["id"]
        return [g["roleKeys"] for g in self.grants if g["userId"] == user_id]


def result(items, body, filters):
    """A search's answer: the items every query matches (Zitadel ANDs them).

    `filters` maps each query type the route takes to its field in the query
    and the item's field (or a function of the item). A query of any other
    type, or a text query by any method but equals, fails the test, so a
    search the fake doesn't do can't pass unseen.
    """
    for query in body.get("queries", []):
        ((kind, value),) = query.items()
        if kind not in filters:
            raise AssertionError(f"the fake doesn't search by {kind}")
        if (
            value.get("method", "TEXT_QUERY_METHOD_EQUALS")
            != "TEXT_QUERY_METHOD_EQUALS"
        ):
            raise AssertionError(
                f"the fake searches only by equals, not {value['method']}"
            )
        field, item_field = filters[kind]
        wanted = value[field]
        get = item_field if callable(item_field) else lambda i, f=item_field: i.get(f)
        items = [i for i in items if get(i) == wanted]
    return {"result": items}


def exists(what):
    """Zitadel's answer to creating what's already there."""
    return httpx.Response(409, json={"code": 6, "message": f"{what} already exists"})


def no_changes(message="No changes"):
    """Zitadel's answer to an update that changes nothing."""
    return httpx.Response(400, json={"code": 9, "message": message})
