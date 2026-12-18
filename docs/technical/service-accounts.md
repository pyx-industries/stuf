# Service Account Authentication

This document describes how to use service accounts for programmatic API access in STUF.

## Overview

Service accounts provide a way for automated systems, scripts, and applications to authenticate with the STUF API without requiring interactive user login. Unlike regular user accounts, service accounts:

- Use client credentials flow instead of authorization code flow
- Are identified by `client_id` rather than username
- Can have different permission scopes
- Are designed for machine-to-machine authentication

## Authentication Flow

### User Authentication vs Service Account Authentication

| Aspect | User Authentication | Service Account Authentication |
|--------|-------------------|------------------------------|
| Flow Type | Authorization Code | Client Credentials |
| Identifier | `preferred_username` | `client_id` or `azp` |
| Token Claims | `email`, `name`, etc. | `scopes`, `description`, etc. |
| Interactive | Yes (browser login) | No (API-only) |

### How STUF tells them apart: the `idtyp` claim

The IdP should put an `idtyp` claim in every access token it issues for STUF,
saying what the subject is (the claim and its values are Microsoft Entra's):

| `idtyp` | Subject | Identified by |
|---------|---------|---------------|
| `user` | A person, whichever client the token was issued to | `preferred_username` |
| `app` | A service account | `azp` or `client_id` |

In the dev and e2e environments, the `preAccessTokenCreation` Action that
`docker/zitadel-init/provision.py` installs in Zitadel sets it. A deployment
that installs its own Zitadel Action instead needs to set it there too.
Microsoft Entra can be configured to emit it as an optional claim.

When a token has no `idtyp`, or a value other than these two, STUF falls back
to guessing: a token carrying
`email`, `given_name`, `family_name` or `sid` is a person's, and any other is a
service account's. A person's token without those claims, such as one issued to
a command-line client rather than the SPA, is then taken for a service
account's, and the client's ID recorded as the uploader, so set `idtyp`.

A tool that acts for a person, such as a CLI or an agent skill, should sign in
as that person with the device flow instead of using a service account: see
[device-flow.md](device-flow.md).

## Setting Up Service Accounts

### 1. Create Service Account in the IDP

**Keycloak** (default dev profile):
1. Access Admin Console: `http://localhost:8080/admin`
2. Navigate to your realm (e.g., "stuf") → **Clients** → **Create Client**
3. Configure the client:
   - **Client Type**: OpenID Connect
   - **Client ID**: `your-service-name` (e.g., `backup-service`)
   - **Client Authentication**: On
   - **Authentication Flow**: Service accounts roles

**Zitadel** (zitadel dev profile):
1. Add a machine user entry under `machine_users:` in `docker/zitadel-init/dev/instance.yaml`
2. Restart the stack (`make spa-dev`, or stop and start the `zitadel` profile); Zitadel
   starts empty, and `zitadel-init` provisions the fixture, including the machine user, and
   writes its credentials to `/bootstrap/generated.env`.

### 2. Configure Service Account Permissions

Add collections permissions to the service account. In the dev environment these are
set via the `collections:` key in the IDP fixture file.  For the `collections` claim
to appear in access tokens, the STUF `injectCollections` Action (Zitadel) or the
`stuf:access` client scope mapper (Keycloak) must be configured.

Example collections value:
   ```json
   {
     "docs": ["read", "write", "delete"],
     "logs": ["read"],
     "backups": ["read", "write", "delete"]
   }
   ```

### 3. Assign Roles

Add appropriate roles to the service account:
- **Service-specific roles**: `backup`, `monitoring`, etc.
- **Collection roles**: `collection-docs`, `collection-logs`
- **Admin role** (if needed): `admin`

## API Usage

### Getting an Access Token

```bash
# Discover the token endpoint from OIDC discovery
TOKEN_ENDPOINT=$(curl -s http://localhost:8080/.well-known/openid-configuration | jq -r .token_endpoint)

# Request token using client credentials
curl -X POST "$TOKEN_ENDPOINT" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials" \
  -d "client_id=backup-service" \
  -d "client_secret=your-client-secret"
```

Response:
```json
{
  "access_token": "eyJhbGciOiJSUzI1NiIsInR5cCIgOiAiSldUIiwia2lkIiA6...",
  "expires_in": 300,
  "refresh_expires_in": 0,
  "token_type": "Bearer",
  "not-before-policy": 0,
  "scope": "read write delete"
}
```

### Using the Token

Include the token in API requests:

```bash
# Upload a file
curl -X POST "http://localhost:8000/api/files/docs" \
  -H "Authorization: Bearer YOUR_ACCESS_TOKEN" \
  -F "file=@document.pdf" \
  -F "metadata={\"description\":\"Automated backup\"}"

# Upload with the content's SHA-256: it becomes part of the object name, and
# stuf refuses (and deletes) the upload if the content does not match it
curl -X POST "http://localhost:8000/api/files/docs" \
  -H "Authorization: Bearer YOUR_ACCESS_TOKEN" \
  -F "file=@document.pdf" \
  -F "sha256=$(sha256sum document.pdf | cut -d' ' -f1)"

# List files
curl "http://localhost:8000/api/files/docs" \
  -H "Authorization: Bearer YOUR_ACCESS_TOKEN"

# List only the files with given content (an empty list means there are none)
curl "http://localhost:8000/api/files/docs?sha256=SHA256_HEX" \
  -H "Authorization: Bearer YOUR_ACCESS_TOKEN"

# Read back one file's stored metadata, system fields (such as uploader)
# and content type, without downloading it
curl "http://localhost:8000/api/files/docs/OBJECT_NAME/metadata" \
  -H "Authorization: Bearer YOUR_ACCESS_TOKEN"

# Get service account info
curl "http://localhost:8000/api/me" \
  -H "Authorization: Bearer YOUR_ACCESS_TOKEN"
```

## Service Account Response Format

When calling `/api/me` with a service account token:

```json
{
  "type": "service_account",
  "client_id": "backup-service",
  "name": "Backup Service Account",
  "description": "Service account for automated backups",
  "roles": ["service", "backup-admin"],
  "collections": {
    "docs": ["read", "write", "delete"],
    "logs": ["read", "write", "delete"],
    "backups": ["read", "write", "delete"]
  },
  "scopes": ["read", "write", "delete", "admin"],
  "active": true
}
```

## Permissions Model

Service accounts follow the same collection-based permissions as users:

### Collection Permissions

| Permission | Allows |
|------------|--------|
| `read` | List and download files |
| `write` | Upload files |
| `delete` | Delete files |

### Admin Role

Service accounts with the `admin` role have global access across all collections.

### Scope-based Permissions

Service accounts can have OAuth2 scopes that further restrict their capabilities:

- `read`: Read access to files
- `write`: Write access for uploads
- `delete`: Delete access for file removal
- `admin`: Administrative operations

## Example Service Account Configurations

### Backup Service

```json
{
  "client_id": "backup-service",
  "roles": ["service", "backup"],
  "collections": {
    "docs": ["read", "write"],
    "logs": ["read"],
    "backups": ["read", "write", "delete"]
  },
  "scopes": ["read", "write", "delete"]
}
```

### Monitoring Service

```json
{
  "client_id": "monitoring-service", 
  "roles": ["service", "monitoring"],
  "collections": {
    "logs": ["read"],
    "metrics": ["read", "write"]
  },
  "scopes": ["read"]
}
```

### Admin Service

```json
{
  "client_id": "admin-service",
  "roles": ["service", "admin"],
  "collections": {},
  "scopes": ["read", "write", "delete", "admin"]
}
```

## Security Best Practices

### Token Management

1. **Store secrets securely**: Use environment variables or secret management systems
2. **Rotate credentials regularly**: Update client secrets periodically
3. **Use short-lived tokens**: Configure appropriate token expiration times
4. **Log service account activities**: Monitor API usage for security

### Permission Design

1. **Principle of least privilege**: Grant only necessary permissions
2. **Collection isolation**: Use collection-based permissions to separate data
3. **Scope restrictions**: Limit OAuth2 scopes to required operations
4. **Regular audits**: Review service account permissions periodically

### Example Environment Configuration

```bash
# Service account credentials
export BACKUP_SERVICE_CLIENT_ID="backup-service"
export BACKUP_SERVICE_CLIENT_SECRET="your-secret-here"
export OIDC_ISSUER_URL="http://localhost:8080"   # no realm path for Zitadel
export STUF_API_URL="http://localhost:8000/api"
```

## Troubleshooting

### Common Issues

1. **Token validation fails**
   - Check client_id and client_secret
   - Verify IDP configuration and OIDC discovery endpoint
   - Ensure service account has proper roles

2. **Permission denied errors**
   - Verify collection permissions in JWT claims
   - Check if admin role is needed
   - Validate OAuth2 scopes

3. **Token type detection fails**
   - Check the token's `idtyp` claim: `app` for a service account, `user` for a person
   - Ensure service account tokens have `azp` or `client_id` claims
   - Without `idtyp`, verify service account tokens carry no user claims
     (`email`, `given_name`, `family_name`, `sid`)

### Debug Endpoints

Check service account status:
```bash
curl "http://localhost:8000/api/me" \
  -H "Authorization: Bearer YOUR_TOKEN" | jq
```

Inspect JWT token claims:
```bash
# Decode JWT payload (without verification)
echo "YOUR_TOKEN" | cut -d. -f2 | base64 -d | jq
```

## Migration from User Authentication

If migrating scripts from user authentication to service accounts:

1. **Replace user tokens** with service account tokens
2. **Update permission checks** for collection-based access
3. **Modify error handling** for service account-specific responses
4. **Update logging** to track service account activities

The API endpoints remain the same - only the authentication mechanism changes.