"""Zitadel's API, faked as an httpx transport, for provision.py's tests."""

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
    """

    def __init__(self, external_domain="localhost", issuer=None):
        self.external_domain = external_domain
        self.issuer = issuer or f"http://{external_domain}:8080"
        self.transport = httpx.MockTransport(self.handle)
        self.requests = []
        self._ids = itertools.count(100000)
        self.projects = []
        self.roles = []
        self.apps = []  # each with its kind ("oidc" or "api") and the request body
        self.actions = []
        self.triggers = []
        # Zitadel's first instance creates its admin (ZITADEL_FIRSTINSTANCE_*).
        self.users = [
            {"id": self.new_id(), "kind": "human", "email": "admin@example.com"}
        ]
        self.grants = []
        self.metadata = []
        self.deactivated = []
        self.members = []
        self.routes = [
            ("GET", r"/\.well-known/openid-configuration", self.discovery),
            ("POST", r"/oauth/v2/token", self.token),
            ("POST", r"/management/v1/projects", self.create_project),
            ("POST", r"/management/v1/projects/(\w+)/roles", self.create_role),
            ("POST", r"/management/v1/projects/(\w+)/apps/(oidc|api)", self.create_app),
            ("POST", r"/management/v1/actions", self.create_action),
            ("POST", r"/management/v1/flows/(\d+)/trigger/(\d+)", self.set_trigger),
            ("POST", r"/management/v1/users/_search", self.search_users),
            ("POST", r"/v2/users/human", self.create_human),
            ("POST", r"/management/v1/users/machine", self.create_machine),
            ("POST", r"/management/v1/users/(\w+)/grants", self.add_grant),
            ("POST", r"/management/v1/users/(\w+)/metadata/(\w+)", self.set_metadata),
            ("POST", r"/management/v1/users/(\w+)/_deactivate", self.deactivate),
            ("PUT", r"/management/v1/users/(\w+)/secret", self.generate_secret),
            ("POST", r"/management/v1/users/(\w+)/pats", self.add_pat),
            ("POST", r"/admin/v1/members", self.add_member),
        ]

    def new_id(self):
        return str(next(self._ids))

    def handle(self, request):
        self.requests.append(request)
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        if host != self.external_domain:
            return httpx.Response(404, json={"message": "Instance not found"})
        for method, pattern, handler in self.routes:
            match = re.fullmatch(pattern, request.url.path)
            if method == request.method and match:
                if (
                    handler not in (self.discovery, self.token)
                    and request.headers.get("authorization") != f"Bearer {ACCESS_TOKEN}"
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
        return {"issuer": self.issuer}

    def token(self, body):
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
                audience=self.issuer,
            )
        except jwt.InvalidTokenError as e:
            return httpx.Response(
                400, json={"error": "invalid_grant", "error_description": str(e)}
            )
        return {"access_token": ACCESS_TOKEN, "token_type": "Bearer"}

    def create_project(self, body):
        project = {"id": self.new_id(), **body}
        self.projects.append(project)
        return {"id": project["id"]}

    def create_role(self, body, project_id):
        self.roles.append({"projectId": project_id, **body})
        return {}

    def create_app(self, body, project_id, kind):
        app = {
            "appId": self.new_id(),
            "clientId": self.new_id(),
            "projectId": project_id,
            "kind": kind,
            **body,
        }
        self.apps.append(app)
        return {"appId": app["appId"], "clientId": app["clientId"]}

    def create_action(self, body):
        action = {"id": self.new_id(), **body}
        self.actions.append(action)
        return {"id": action["id"]}

    def set_trigger(self, body, flow, trigger):
        self.triggers.append({"flow": flow, "trigger": trigger, **body})
        return {}

    def search_users(self, body):
        email = body["queries"][0]["emailQuery"]["emailAddress"]
        return {
            "result": [{"id": u["id"]} for u in self.users if u.get("email") == email]
        }

    def create_human(self, body):
        user = {
            "id": self.new_id(),
            **body,
            "kind": "human",
            "email": body["email"]["email"],
        }
        self.users.append(user)
        return {"userId": user["id"]}

    def create_machine(self, body):
        user = {"id": self.new_id(), "kind": "machine", **body}
        self.users.append(user)
        return {"userId": user["id"]}

    def add_grant(self, body, user_id):
        self.grants.append({"userId": user_id, **body})
        return {}

    def set_metadata(self, body, user_id, key):
        self.metadata.append({"userId": user_id, "key": key, **body})
        return {}

    def deactivate(self, body, user_id):
        self.deactivated.append(user_id)
        return {}

    def generate_secret(self, body, user_id):
        user = next(u for u in self.users if u["id"] == user_id)
        return {"clientId": user["userName"], "clientSecret": f"secret-{user_id}"}

    def add_pat(self, body, user_id):
        return {"tokenId": self.new_id(), "token": f"pat-{user_id}"}

    def add_member(self, body):
        self.members.append(body)
        return {}

    def app_named(self, name):
        return next((a for a in self.apps if a["name"] == name), None)

    def human_named(self, username):
        return next(u for u in self.users if u.get("username") == username)
