# Deploying the Zitadel Provisioning

`zitadel-init` sets up a Zitadel instance for STUF: the project and its roles,
the OIDC applications, the Action that puts STUF's claims in tokens, and the
users the fixture names. It then writes the IDs STUF's `api` and `spa` need.
The local stack runs it on every start. This page is for a deployment that
runs STUF with a Zitadel of its own, such as one behind a TLS reverse proxy at
`https://auth.example.com`.

It is a one-shot container: run it once Zitadel is ready (`zitadel ready`
succeeds), and again whenever the fixture changes. Re-running it is safe (see
[What a re-run does](#what-a-re-run-does)).

## The image

`ghcr.io/pyx-industries/stuf-zitadel-init`, tagged `latest` from `master` and
with the short commit, as `stuf-api` and `stuf-spa` are. It carries the script
(`docker/zitadel-init/provision.py`), not a fixture: mount your own at
`FIXTURE_PATH`.

A sketch of the service, for a Zitadel on the same host:

```yaml
zitadel-init:
  image: ghcr.io/pyx-industries/stuf-zitadel-init:<commit>
  network_mode: host
  environment:
    ZITADEL_DOMAIN: http://localhost:8080
    ZITADEL_EXTERNALDOMAIN: auth.example.com
    ZITADEL_EXTERNALSECURE: "true"  # when Zitadel's public address is https
    MACHINE_KEY_PATH: /keys/zitadel-admin-sa.json
    FIXTURE_PATH: /fixture/instance.yaml
    STUF_OWNER_PASSWORD: ${STUF_OWNER_PASSWORD}
  volumes:
    - ./zitadel-keys:/keys:ro
    - ./stuf-fixture:/fixture:ro
    - ./zitadel-bootstrap:/bootstrap
  depends_on:
    zitadel:
      condition: service_healthy
```

## Environment variables

| Variable | Default | What it is |
|---|---|---|
| `ZITADEL_DOMAIN` | `http://localhost:8080` | The URL the script calls Zitadel on. |
| `ZITADEL_EXTERNALDOMAIN` | (unset) | Zitadel's external domain, when it isn't `ZITADEL_DOMAIN`'s host. Zitadel answers only requests for its external domain, so the script then sends this as the Host header on every call. Set it to the same value as Zitadel's own `ZITADEL_EXTERNALDOMAIN`. |
| `ZITADEL_EXTERNALSECURE` | `false` | Whether Zitadel's public address is `https`. The default here is `false` because the local stacks are http end to end; Zitadel's own default for its `ZITADEL_EXTERNALSECURE` is `true`. Behind a reverse proxy that terminates TLS, set this to `true` explicitly, even where Zitadel's own variable is left unset (and so `true`): a composition must pass it to zitadel-init itself, not only to Zitadel. Zitadel builds its issuer from the request it receives, and the script calls it over plain HTTP, so without this the issuer is recorded as `http://<external domain>` while tokens carry `https://`. A wrong `false` fails closed: the API rejects every token, it doesn't accept bad ones. Read as Zitadel reads its own, Go's `ParseBool` values exactly (`1`, `t`, `T`, `TRUE`, `true`, `True` and `0`, `f`, `F`, `FALSE`, `false`, `False`; any other case, such as `tRuE`, is an error); empty is treated as unset, so `false`. When `true` and `ZITADEL_DOMAIN` is an `http://` URL, the script sends `X-Forwarded-Proto: https` on every call, and stops, writing nothing, if the issuer still isn't `https`. Point `ZITADEL_DOMAIN` at Zitadel's plain-HTTP port directly, not through the TLS proxy: a proxy may rewrite that header (nginx's usual `X-Forwarded-Proto $scheme` would set it back to `http`). To fix a deployment that recorded the wrong issuer, set it and re-run the script: it rewrites `generated.env`, and the `api` and `spa` containers then need restarting to read it. |
| `MACHINE_KEY_PATH` | `/bootstrap/zitadel-admin-sa.json` | The JSON key of the machine user the script signs in as. |
| `BOOTSTRAP_DIR` | `/bootstrap` | Where it writes `generated.env` and `login-token`, and reads them back on a re-run. |
| `FIXTURE_PATH` | `/fixtures/dev/instance.yaml` | The fixture. |
| Any `NAME` a fixture password names as `${NAME}` | | That user's password. |

### The API's own calls

The API fetches Zitadel's discovery document and keys on `OIDC_BASE_URL` when
that differs from `OIDC_ISSUER_URL`. When the issuer is `https` and
`OIDC_BASE_URL` is `http`, it sends `X-Forwarded-Proto: https` for the same
reason as the script. `OIDC_BASE_URL` must reach Zitadel directly (its plain-HTTP
port), not through a proxy that rewrites `X-Forwarded-Proto` or `Forwarded`.

### The machine key

The script signs in as a machine user allowed to manage the instance: the one
Zitadel creates with its first instance (`ZITADEL_FIRSTINSTANCE_ORG_MACHINE_*`),
whose key Zitadel writes to `ZITADEL_FIRSTINSTANCE_MACHINEKEYPATH`. Zitadel
writes that key only when it creates the instance, so keep it somewhere that
outlives the bootstrap directory, as the sketch above does. Without it, the
only way back is a new key for that user, made in Zitadel's console.

## The fixture

YAML, in four parts. The local stack's is `docker/zitadel-init/dev/instance.yaml`.

```yaml
project:
  name: stuf                      # looked up by name
  roles:
    - key: admin
      displayName: Administrator
    - key: service
      displayName: Service Account

apps:                             # each looked up by name in the project
  api:                            # required: the tokens' audience
    name: stuf-api
  spa:                            # optional: the browser app
    name: stuf-spa
    redirectUris: [https://stuf.example.com]
    postLogoutRedirectUris: [https://stuf.example.com]
    devMode: false                # default true, which allows http:// URIs
  cli:                            # optional: the device-flow client
    name: stuf-cli

human_users:
  - username: owner               # looked up by username
    firstName: Olive
    lastName: Owner
    email: owner@example.com
    password: ${STUF_OWNER_PASSWORD}   # or a literal password
    roles: [admin]                # on the project
    collections:                  # the collections claim
      shared: [read, write]
  - username: leaver              # a user no longer to sign in
    firstName: Lee
    lastName: Leaver
    email: leaver@example.com
    password: ${STUF_LEAVER_PASSWORD}
    disabled: true                # optional: deactivates the user; no re-run reactivates it
  - existing: true                # made by Zitadel's first instance
    email: admin@example.com      # looked up by email
    roles: [admin]
    collections:
      shared: [read, write, delete]

machine_users:
  - username: backup-service      # looked up by username
    name: Backup Service
    description: Service account for backup operations
    roles: [service]
    collections:
      shared: [read]
```

The fixture is checked before anything is sent to Zitadel, and the run stops,
naming what's missing, if any of these is: `project.name`; each role's `key`
and `displayName`; `apps.api`, and a `name` for each app named (an empty entry
is refused rather than taken as absent); the SPA's `redirectUris` and
`postLogoutRedirectUris`; a human user's `username`, `firstName`, `lastName`,
`email` and `password` (only `email` with `existing: true`); and a machine
user's `username` and `name`. It stops too on a user's role that isn't among
`project.roles`. `project.roles`, `human_users` and
`machine_users` may be left out. A password written as `${NAME}` is read from the variable `NAME`
before anything is sent to Zitadel, and the run stops, naming the variable, if
it's unset or empty. A user with `existing: true` never has a password sent.

## What it writes

Both files go in `BOOTSTRAP_DIR`, and both hold secrets.

`login-token` is a personal access token for the `login-client` machine user,
which the script makes for Zitadel's login UI (`zitadel-login`), with the
`IAM_LOGIN_CLIENT` role.

`generated.env` is read by the `api` and `spa` containers when they start,
through `/stuf/with-generated-env.sh`. It holds only the keys of the apps the
fixture names:

| Key | Value |
|---|---|
| `ZITADEL_STUF_PROJECT_ID` | The project's ID. |
| `ZITADEL_API_APP_CLIENT_ID` | The `api` app's client ID. |
| `ZITADEL_SPA_CLIENT_ID`, `OIDC_CLIENT_ID` | The `spa` app's client ID (with `spa` only). |
| `ZITADEL_CLI_CLIENT_ID` | The `cli` app's client ID (with `cli` only). |
| `ZITADEL_BACKUP_SERVICE_CLIENT_ID`, `ZITADEL_BACKUP_SERVICE_CLIENT_SECRET` | The last machine user's client credentials. |
| `OIDC_VALID_AUDIENCES` | The SPA's client ID (if any), the API app's and the project's. |
| `OIDC_ISSUER_URL` | Zitadel's issuer, from its discovery document. |
| `OIDC_AUTHORITY` | The same, for the SPA (with `spa` only). |
| `OIDC_ISSUER_HOST` | The issuer's host, which the API sends as the Host header when it fetches the discovery document and keys. |

## What a re-run does

The script looks each thing up before creating it, so a second run against
the same Zitadel creates nothing and writes a `generated.env` with the same
IDs. What it finds, it treats like this:

| Found | On a re-run |
|---|---|
| The project, its roles, the apps | Used as they are. A role or app the fixture adds is created. An app's settings aren't changed: the log warns if its `devMode`, redirect URIs (in any order), app type or grant types differ from the fixture's. An app of the other kind (API for OIDC, or the reverse) with the fixture's name stops the run. |
| The Action | Its script is updated if it differs from the image's, it's reactivated if it was deactivated, and its trigger is set if it isn't. |
| A human user | Its roles and `collections` are set to the fixture's, and it's deactivated if the fixture says `disabled`. A user that's inactive stays so, even if the fixture doesn't say `disabled` (it may have been deactivated by hand): reactivate it in Zitadel's console. Its profile, email and password are left as they are. |
| A machine user | Its roles and `collections` are set to the fixture's. |
| The last machine user's secret | Kept from `generated.env` if Zitadel takes it. Zitadel can't give a secret back, so if `generated.env` doesn't have it, or has one Zitadel refuses (another instance's, say), a new one is generated and the log says so. If Zitadel doesn't answer the check (a 503 from its proxy, say) the run stops, replacing nothing. |
| `login-client` and its token | The token is kept from `login-token` if Zitadel takes it, or else a new one is made. As with the secret, a check Zitadel doesn't answer stops the run. |

So when the bootstrap directory is lost, a re-run with the same machine key
recovers it: the same IDs, a new machine-user secret and a new login token.
Anything that held the old secret needs the new one, from `generated.env`.

A user's roles and `collections` are changed only when the fixture gives
them: removing `roles` or `collections` from a user leaves what Zitadel has.
Removing a user, role or app from the fixture removes nothing from Zitadel.
