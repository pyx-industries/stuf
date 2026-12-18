# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

STUF (Secure Trusted Upload Facility) is a secure file upload system consisting of:
- **FastAPI backend** (`api/`) for authentication and file management
- **React SPA** (`spa/`) for user interface
- **Docker Compose** setup with Zitadel OIDC authentication and S3-compatible object storage (RustFS in development)
- **Comprehensive documentation** using MkDocs

## Development Commands

### Testing
```bash
# Run unit and integration tests (default, excludes E2E)
make test

# Run specific test types
make test-unit          # Fast unit tests only
make test-integration   # Integration tests with mocked services
make test-e2e          # End-to-end tests (requires Docker services)
make test-all          # All tests including E2E
make test-cov          # Tests with coverage report
```

### Docker Environment
```bash
# Start full development environment with hot reloading
make spa-dev

# Start the whole stack (Zitadel, RustFS, API, SPA) without hot reloading;
# add -f docker-compose.yml -f docker-compose.dev.yml for the dev targets
docker compose --profile zitadel up -d

# Stop and clean up
docker compose down
docker compose down -v  # Remove volumes/data
```

### Documentation
```bash
make docs     # Generate diagrams and build MkDocs site
make serve    # Start local docs server
make clean    # Remove generated files
```

### Frontend Development (spa/)
```bash
npm start     # Start React dev server
npm test      # Run React tests
npm run build # Production build
```

## Architecture

### API Layer (`api/`)
- **FastAPI application** with modular router organization
- **Zitadel OIDC authentication** via OIDC discovery and JWT signature verification
- **Dual authentication support** for both user accounts and service accounts
- **Attribute-based authorization** with collection-level permissions stored in JWT collections claim
- **S3 integration** (boto3) for any S3-compatible object store
- **Dependency injection pattern** for authentication (`get_current_user`, `get_current_service_account`, `get_current_principal`, `require_role`) and storage (`get_storage_repository`)

### Key Files
- `api/main.py`: FastAPI app setup, CORS, and main endpoints
- `api/auth/middleware.py`: Authentication and authorization logic for users and service accounts
- `api/routers/files.py`: File management endpoints with collection-based access control
- `api/storage/s3.py`: S3-compatible storage client (settings: `S3_*`, see README)
- `api/domain/models.py`: User and ServiceAccount models with AuthenticatedPrincipal protocol
- `spa/src/App.js`: React app with OIDC authentication flow

### Environment Configuration
All services configured via environment variables with development defaults:
- OIDC configuration: `OIDC_ISSUER_URL`, `OIDC_BASE_URL`, `OIDC_VALID_AUDIENCES` (`OIDC_BASE_URL`, when set, must reach Zitadel directly, not through a proxy that rewrites `X-Forwarded-Proto` or `Forwarded`)
- SPA OIDC: `OIDC_AUTHORITY`, `OIDC_CLIENT_ID`
- With the `zitadel` profile, `OIDC_ISSUER_URL`, `OIDC_ISSUER_HOST`, `OIDC_VALID_AUDIENCES`, `OIDC_AUTHORITY` and `OIDC_CLIENT_ID` come from `.zitadel-bootstrap/generated.env`, which `zitadel-init` writes and `docker/with-generated-env.sh` reads when the `api` and `spa` containers start (compose's `env_file` can't: it is read before `zitadel-init` runs). The images carry the wrapper at `/stuf/with-generated-env.sh`, copied in from an `additional_contexts` build context named `wrapper` (`./docker`), so building those two Dockerfiles needs `--build-context wrapper=./docker`, and a change to the wrapper needs `docker compose build api spa`. While the file exists it wins over the shell and `.env`; `make spa-stop` deletes it, for running against another IdP.
- Object storage: `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_REGION`, `S3_BUCKET_NAME`
- API/SPA port configuration

### Testing Structure
- **Unit tests** (`tests/unit/`): Fast, fully mocked
- **Integration tests** (`tests/integration/`): API tests with mocked external services
- **E2E tests** (`tests/e2e/`): Full workflow tests requiring Docker services
- **zitadel-init tests** (`docker/zitadel-init/tests/`): `provision.py` against a faked Zitadel (`fake_zitadel.py`, an httpx transport); `make test` runs them after the API's
- **Shared fixtures** in `conftest.py` files for consistent test data

## Security Model

### Authentication Flow

#### User Authentication
1. React SPA uses `react-oidc-context` for OIDC flow (configured via `OIDC_AUTHORITY`)
2. FastAPI backend validates tokens via JWT signature verification using OIDC discovery (`OIDC_ISSUER_URL`)
3. Users must have appropriate collection permissions in their JWT collections claim or admin role

#### Clients Without a Browser
1. A CLI or agent skill acting for a person gets that person's token by the device authorization grant (RFC 8628), through the `stuf-cli` Native app that `docker/zitadel-init/provision.py` creates (client ID `ZITADEL_CLI_CLIENT_ID` in `.zitadel-bootstrap/generated.env`)
2. Its tokens carry `idtyp: user`, so the API treats them as the person's, not the client's (`docs/technical/device-flow.md`)

#### Service Account Authentication
1. External services use client credentials flow to obtain JWT tokens
2. FastAPI backend validates service account tokens using same JWT verification
3. Service accounts identified by `client_id`/`azp` instead of username
4. The access token's `idtyp` claim (`user` or `app`, set by the Zitadel Action in `docker/zitadel-init/provision.py`) says which it is; only without it does `get_current_principal` fall back to looking for profile claims (`docs/technical/service-accounts.md`)
5. Service accounts follow same collection-based permission model

### File Organization
- Files organized by collections with attribute-based access
- Storage paths are `{collection}/{sha256}/{username}/{timestamp}-{filename}`. The `sha256` is the content hash the client sends with the upload (stuf computes it when absent) and checks against the content before storing anything, refusing the upload on a mismatch (while uploads are read into memory; streaming, #172, will need store-then-check-and-delete); a collection's files with given content are one prefix listing, `GET /api/files/{collection}?sha256=…`. Two uploads of the same content stay separate files.
- Admin users have global access across all collections

### Collection-Based Multi-Tenancy
- Users can access multiple collections based on permissions in their JWT collections claim
- Collection-specific permissions prevent cross-collection access
- Admin role provides global access for management functions

## Dependencies and Versions

### API Requirements
- FastAPI >=0.104.0 with Uvicorn
- OIDC integration via python-jose (JWT) and requests (discovery/JWKS)
- boto3 for S3-compatible storage
- Pydantic 2.3.0 for data validation

### Frontend Dependencies
- React 18 with react-scripts
- react-oidc-context for authentication
- react-router-dom for routing

## Development Workflow

### Authentication Setup
1. Zitadel is provisioned by `docker/zitadel-init/` (run by `make spa-dev` or `docker compose --profile zitadel up`); it is safe to re-run against a provisioned Zitadel, and `docs/technical/deploying-zitadel-init.md` describes deploying it
2. Default admin user: `admin@example.com` / `Password1!`
3. Collection permissions stored in JWT collections claim as JSON: `{"collection-name": ["read", "write", "delete"]}`
4. Service accounts: Zitadel machine users with JWT access tokens
5. Both users and service accounts use same collection permission format

### File Upload Flow
1. User authenticates via OIDC
2. Frontend uploads files with metadata to API
3. API validates permissions and stores in the object store with user-specific paths
4. Metadata and audit information stored with files

### Testing Authentication
- Use `@pytest.fixture` for auth tokens in tests
- Integration tests mock JWT verification with Zitadel-shaped token payloads
- E2E tests use real Zitadel; user tokens obtained via Playwright browser login
- Device-flow tokens (`test_device_flow_e2e.py`) are approved without a browser, through Zitadel's session and device authorization APIs with the login UI's PAT from `/bootstrap`
- Test both user and service account authentication flows
- Service account tokens obtained via client credentials grant (`requests.post` to token endpoint)

## Service Endpoints

### Development URLs
- SPA: http://localhost:3000
- API: http://localhost:8000
- Zitadel Admin: http://localhost:8080/ui/console (admin@example.com / Password1!)
- Zitadel Login UI: http://localhost:8090
- RustFS Console: http://localhost:9001 (rustfsadmin/rustfsadmin)

### API Endpoints
- `GET /api/health`: Health check
- `GET /api/me`: Current user/service account info
- `POST /api/files/upload`: File upload with collection and metadata
- `GET /api/files/list/{collection}`: List files in collection
- `GET /api/files/download/{collection}/{path}`: Stream file download
- `DELETE /api/files/{collection}/{object}`: Delete file (admin only)

All endpoints support both user and service account authentication via Bearer token.

## File Organization Notes
- **spec/**: Contains important org-mode files for project planning and specifications - DO NOT DELETE

## Git Commit Guidelines
- NEVER use emojis in commit messages
- NEVER advertise Claude Code in commit messages
- Use clear, descriptive commit messages following conventional commit format
- Keep commits focused on a single change or feature
