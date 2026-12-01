# Secure Trusted Upload Facility (STUF)

## Purpose and Intent

The Secure Trusted Upload Facility (STUF) is designed to solve a critical challenge faced by organizations: **How to securely receive confidential files from project participants while maintaining the highest standards of security, privacy, and trust.**

### Core Problem

Organizations frequently need to collect sensitive information from external collaborators, including:

- Intellectual property
- Confidential documents
- Research data
- Compliance materials
- Proprietary code

Traditional file sharing methods often fall short in security, auditability, or ease of use, forcing organizations to choose between security and usability.

### The STUF Solution

STUF provides a trusted, secure mechanism for receiving confidential files with:

1. **Strong Security by Design**

   - Two-factor authentication (email + SMS verification)
   - Encrypted storage with strict access controls
   - Comprehensive audit logging
   - Secure file validation and scanning

2. **Trust Through Transparency**

   - "Code under glass" approach provides complete visibility
   - All deployed code and configuration is preserved in a private git repository
   - Trust Architects have read access to verify security implementations
   - No hidden processes or black-box operations

3. **Flexible Deployment Options**

   - Fully managed (Pyx-hosted Zulip + Pyx-hosted STUF)
   - Hybrid (Pyx-hosted Zulip + Self-hosted STUF)
   - Fully self-hosted (Self-hosted Zulip + Self-hosted STUF)
   - Clear migration paths between deployment models

4. **Seamless Integration**

   - Deep integration with Zulip for notifications and management
   - Pluggable Django app for Trust Architect administration
   - API-based architecture for future integrations

5. **Governance-Focused Metadata**
   - Configurable metadata collection for uploads
   - IP ownership declarations
   - License condition tracking
   - Customizable fields based on project requirements

## Key Differentiators

What makes STUF different from other file upload solutions:

- **Earned Trust**: Complete transparency into the system's operation
- **Governance First**: Built for sensitive IP and compliance scenarios
- **User-Centric**: Simple, intuitive interfaces for all technical levels
- **Deployment Freedom**: No vendor lock-in with multiple hosting options
- **Purpose-Built**: Designed specifically for secure, trusted file collection

## Architecture

STUF consists of five main components:

1. **Single Page Application (SPA)** - User-facing interface for file uploads
2. **API Service** - Backend service handling authentication and file uploads
3. **Storage Bucket** - Cloud-based storage for files and configuration
4. **Pluggable Django App** - Management interface for Trust Architects
5. **Database** - Stores system configuration and user information

## Getting Started

For detailed information on deploying and using STUF, please refer to:

- [Technical Architecture](docs/technical_architecture.md)
- [User Guides](docs/user_guides/index.md)
- [Deployment Documentation](docs/deployment/index.md)
- [Implementation Guide](docs/implementation_guide.md)
- [Operations Guide](docs/operations_guide.md)

## Vision and Roadmap

STUF is continuously evolving to meet the needs of organizations requiring secure file uploads. For information on upcoming features and enhancements, see our [Vision and Roadmap](docs/vision_and_roadmap.md).

## License

This project is licensed under the Apache License 2.0 - see the [LICENSE](LICENSE) file for details.

## Local Development with Docker Compose

STUF can be run locally using Docker Compose for development and testing purposes.

### Prerequisites

- Docker and Docker Compose installed on your system
- Git for cloning the repository

### Setup Instructions

1. Clone the repository:

   ```bash
   git clone https://github.com/pyx-industries/stuf.git
   cd stuf
   ```

2. Run the test suite to verify setup:

   ```bash
   make test
   ```

   This will automatically create a Python virtual environment and install dependencies.
   If you want to run tests individually, say for the api service, you can activate
   the virtualenv in your console manually with `source .venv/bin/activate` and run
   tests with `pytest api/`, for example.

3. Create a `.env` file from the example and edit as needed:

   ```bash
   cp .env.example .env
   ```

   Note: The `.env` file contains configuration for the OIDC provider and object store. The local
   Zitadel's client IDs come from `.zitadel-bootstrap/generated.env`, not from `.env`.

4. Start the Docker Compose environment:

   ```bash
   docker compose up -d
   ```

5. Access the components:
   - SPA (Frontend): http://localhost:3000
     - Login with users from the active IDP (see below)
   - API: http://localhost:8000
     - Health check: http://localhost:8000/api/health
     - API info: http://localhost:8000/api/info
   - **Zitadel**: Admin console at http://localhost:8080/ui/console (admin@example.com / Password1!)
   - RustFS (development object store):
     - S3 endpoint: http://localhost:9000
     - Web console: http://localhost:9001 (rustfsadmin/rustfsadmin)

Use `make spa-dev` to start the full development environment (Zitadel + API + SPA with hot reloading).
`docker compose --profile zitadel up` starts the same stack without hot reloading. Either way, the
API and SPA take Zitadel's generated IDs from `.zitadel-bootstrap/generated.env` when they start, so
nothing needs exporting by hand. While that file exists it wins over the shell and `.env`; `make
spa-stop` deletes it, for running against another IdP. The API and SPA images carry the wrapper that
reads it, so after pulling this change, rebuild once with `docker compose build api spa` (and again
after editing `docker/with-generated-env.sh`).

### Environment Components

- **Zitadel**: OIDC identity provider
  - Admin credentials: admin@example.com / Password1!
  - Provisioned by `docker/zitadel-init/` from `docker/zitadel-init/dev/instance.yaml` on every start: its database is not kept, so sessions and users added by hand don't survive a restart
  - Login UI served at http://localhost:8090
  - Test users:
    - admin@example.com / password (admin role)
- **RustFS**: S3-compatible object storage for development; any S3-compatible store works
- **API**: FastAPI backend service
- **SPA**: React frontend application

### Storage Settings

The API stores files in any S3-compatible store, configured by these environment
variables:

| Variable | Meaning | Default |
|---|---|---|
| `S3_ENDPOINT_URL` | The store's URL, such as `http://rustfs:9000`; unset for AWS S3 itself | unset |
| `S3_ACCESS_KEY_ID` | Access key; unset to use boto3's own credential chain (an IAM role, say) | unset |
| `S3_SECRET_ACCESS_KEY` | Secret key, with the access key | unset |
| `S3_REGION` | Region to sign requests for | `us-east-1` |
| `S3_BUCKET_NAME` | Bucket to store files in, created on first use if missing | `stuf-uploads` |

### Development Tools

#### Pre-commit Hooks

This project uses pre-commit hooks with ruff for code formatting and linting:

1. Install development dependencies:

   ```bash
   pip install -r requirements-dev.txt
   ```

2. Install pre-commit hooks:
   ```bash
   pre-commit install
   ```

The hooks will automatically run ruff formatting and linting on changed files during commits. You can also run them manually:

```bash
# Run on all files
pre-commit run --all-files

# Run on staged files only
pre-commit run
```

### Container Publishing

STUF provides built-in container publishing for CI/CD workflows and local development.

#### CI Publishing (Automatic)

Container images are automatically published to GitHub Container Registry when:

- Tests pass on the `master` branch
- Images are tagged with both `latest` and commit SHA

Published images:

- `ghcr.io/owner/repo-api:latest` / `ghcr.io/owner/repo-api:abc1234`
- `ghcr.io/owner/repo-spa:latest` / `ghcr.io/owner/repo-spa:abc1234`

#### Local Publishing

For testing or manual publishing:

```bash
# Build containers locally
make build-containers

# Publish development images (requires GITHUB_TOKEN)
export GITHUB_TOKEN=your_personal_access_token
make publish-dev

# Publish release images (requires git tag)
git tag v1.0.0
make publish-release
```

To create a personal access token for local publishing:

1. GitHub → Settings → Developer settings → Personal access tokens
2. Generate token with `write:packages` and `read:packages` scopes
3. Copy token and export as `GITHUB_TOKEN` environment variable

### Stopping the Environment

To stop the Docker Compose environment:

```bash
docker-compose down
```

To stop and remove volumes (will delete all data):

```bash
docker-compose down -v
```
