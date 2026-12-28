# 🔌 API Documentation

Migasfree Backend provides a comprehensive REST API for automation and integration.

## 📖 Interactive Documentation

When the server is running, you can access interactive documentation generated from the OpenAPI 3.0 schema:

- **Swagger UI**: `/docs/`
  - Visual interface to explore and test endpoints.

## 🔐 Authentication

The API supports multiple authentication methods tailored to different clients:

### 1. Token Authentication (Frontend)

Used by the **Migasfree Frontend** (`migasfree-frontend`). This is a standard Django REST Framework Token authentication.

**Get Token:**

```bash
POST /token-auth/
Content-Type: application/json

{
    "username": "your_user",
    "password": "your_password"
}
```

**Response:**

```json
{
    "token": "9944b09199c62bcf9418ad846dd0e4bbdfc6ee4b"
}
```

**Use Token:**

Include the token in the `Authorization` header with the `Token` prefix:

```text
Authorization: Token 9944b09199c62bcf9418ad846dd0e4bbdfc6ee4b
```

### 2. JWT Authentication (Client)

Used by the **Migasfree Client** (`migasfree-client`) and external integrations.

**Get Token:**

```bash
POST /token-auth-jwt/
Content-Type: application/json

{
    "username": "your_user",
    "password": "your_password"
}
```

**Response:**

```json
{
    "access": "eyJ0eX...",
    "refresh": "eyJ0eX..."
}
```

**Use Token:**

Include the token in the `Authorization` header with the `Bearer` prefix:

```text
Authorization: Bearer <access_token>
```

> [!NOTE]
> The Client also uses **JWE/JWS (JSON Web Encryption/Signature)** for securing payloads (Inventory, Sync) ensuring end-to-end integrity and confidentiality.

### 3. Mutual TLS (mTLS)

Used for device identity verification during the synchronization cycle.

### 4. Alerts WebSocket Authentication (`/alerts/`)

Browser WebSocket connections cannot send custom `Authorization` headers, and keeping tokens out of the URL prevents leakage in proxy logs. When `MIGASFREE_ALERTS_WS_REQUIRE_AUTH = True` (default), clients authenticate with the first JSON frame after connecting:

```mermaid
sequenceDiagram
    participant C as Alerts.vue
    participant S as StatsConsumer
    C->>S: WebSocket connect "/alerts/"
    S-->>C: accept (5s auth timeout, not subscribed yet)
    C->>S: {"type": "auth", "token": "<DRF Token or JWT>"}
    alt Valid active user token with global alerts access
        S-->>C: {"type": "auth_ok"}
        S-->>C: Real-time alerts broadcast
    else Valid user lacking global alerts scope
        S-->>C: {"type": "auth_error", "detail": "..."}
        S->>C: close (code 4403)
    else Invalid token or timeout
        S-->>C: {"type": "auth_error", "detail": "..."}
        S->>C: close (code 4401)
    end
```

Global alerts access requires either `is_superuser` or (`is_staff=True` and `UserProfile.is_view_all()`).

## 🛠️ Common Endpoints

Most management endpoints are available under the `/api/v1/token/` prefix (requiring authentication).

### Computers

List and manage computers.

```url
GET    /api/v1/token/computers/
GET    /api/v1/token/computers/{id}/
DELETE /api/v1/token/computers/{id}/software/inventory/  # is_superuser only (403 otherwise)
DELETE /api/v1/token/computers/{id}/software/history/    # is_superuser only (403 otherwise)
GET    /api/v1/token/{resource}/export/                  # Streamed CSV (StreamingHttpResponse + iterator, nosniff)
```

### Packages & Package Sets

Package upload endpoints enforce MIME validation (`MimetypeValidator`), filename sanitization, and store-root path confinement. When metadata extraction is delegated to Celery, requests wait up to `PMS_TASK_TIMEOUT_SECONDS = 15` and return HTTP `504 Gateway Timeout` if the worker does not respond in time. Creating a `PackageSet` with uploaded files verifies that the target `Store` belongs to the specified `Project`.

### Projects

Manage software projects (Operating System scopes), templates, and imports/exports.

```url
GET  /api/v1/token/projects/
POST /api/v1/token/projects/
GET  /api/v1/token/projects/templates/            # Get templates catalog from manager
POST /api/v1/token/projects/templates/import/      # Import project from template
POST /api/v1/token/projects/templates/export/      # Export project as template
```

### Deployments

Manage repository deployments.

```url
GET /api/v1/token/deployments/
```

### 📀 MGI Golden Images

Manage Golden Image builds, configurations, and releases. All `/api/v1/token/mgi/*` endpoints require `is_superuser`; `Flavour.password` is `write_only` and `Build.task_id` is `read_only`.

```url
GET/POST/PATCH/DELETE /api/v1/token/mgi/configs/      # Manage MGI configuration templates
GET/POST/PATCH/DELETE /api/v1/token/mgi/flavours/     # Manage configuration flavours (tags, names)
GET/POST/PATCH/DELETE /api/v1/token/mgi/releases/     # Manage versioned releases
POST                  /api/v1/token/mgi/releases/{id}/build/  # Trigger Golden Image build
GET/POST/PATCH/DELETE /api/v1/token/mgi/builds/       # Track build history and logs
```

### Remote Access Tunnel

WebSocket tunneling (`/ws/tunnel/computers/{id}/`) uses short-lived single-use tickets instead of passing API tokens in the query string:

```url
GET  /api/v1/token/computers/{id}/remote-access/         # Check agent status (requires remote_access_computer; returns status/services/relay/name)
POST /api/v1/token/computers/{id}/remote-access/ticket/  # Issue single-use ticket (TTL 30s) for ssh/vnc/exec
```

Connect to `wss://<host>/ws/tunnel/computers/{id}/?ticket=<ticket>&service=<ssh|vnc|exec>` (optional `&user=<name>` for `service=ssh` only, validated against `^[a-zA-Z0-9._][a-zA-Z0-9._-]{0,63}$` or rejected with close code `4000`). Non-SSH services ignore `user` (VNC passwords travel inside the RFB protocol, never in the query string). Legacy `?token=` authentication is rejected.

**Authorization & Auditing:**

- Checking status (`GET .../remote-access/`), issuing a ticket (`POST .../remote-access/ticket/`), and opening the WebSocket (`TunnelConsumer`) all require an active user who has access to the computer's scope **and** is either `is_superuser` or (`is_staff=True` with the `client.remote_access_computer` permission).
- `client.view_computer` alone (e.g., the `Reader` group) and non-staff accounts (e.g., `migasfree-play`) are rejected with HTTP `403` on ticket issuance and WebSocket close code `4003` if revalidated on connect.
- In default fixtures (`configure_default_users()`), `client.remote_access_computer` is granted to the **`Domain Admin`** group.
- Every issued ticket is audit-logged at `INFO` level on the `migasfree` logger with `user_id`, `computer_id`, `service`, and `client_ip`.

> [!IMPORTANT]
> **Upgrading existing installations:** Apply migration `client.0006_alter_computer_options` (`python manage.py migrate client`) to register the `client.remote_access_computer` permission in `auth_permission`. Then either re-run `configure_default_users()` or manually grant `client.remote_access_computer` to `Domain Admin` (and any custom support group that should keep remote access).

### Devices & Peripherals

Manage physical and logical devices.

- **Physical Devices**: `GET /api/v1/token/devices/devices/`
- **Logical Devices**: `GET /api/v1/token/devices/logical/`
- **Drivers**: `GET /api/v1/token/devices/drivers/`

> [!TIP]
> Assigning logical devices to computers is done via a `PATCH` request to the computer endpoint, using the `assigned_logical_devices_to_cid` field with a list of logical device IDs.

## 🕸️ GraphQL API

> [!WARNING]
> **Experimental Feature**: The GraphQL API is currently under active development. Its schema, types, and querying patterns might change in future minor releases without prior deprecation notices. Use it with caution in production environments.

Migasfree provides a powerful **GraphQL API** designed to resolve complex hierarchical data efficiently, specifically optimizing N+1 query problems common in relational architectures.

- **Endpoint**: `/graphql`
- **Method**: `POST` (or `GET` for debugging in GraphiQL)
- **Authentication**: Required (`Authorization: Token <key>`, `Authorization: Bearer <jwt>`, or Django session cookie). Unauthenticated or invalid requests return HTTP `401`.
- **Authorization & Scoping**: Resolvers (including nested `ComputerType` and `DeploymentType` resolvers) enforce Django `view_*` model permissions (`core`, `client`, `device`, `app_catalog`) via `get_authorized_user(info, perm)`. All GraphQL types expose explicit field allowlists (no `fields = '__all__'`). Queries on scoped models (`Platform`, `Project`, `Deployment`, `Computer`, `Error`, `Package`, `FaultDefinition`, `PackagesByProject`, `Device`, `Logical`, `Driver`, `Policy`, `PolicyGroup`) are filtered by the authenticated user's `UserProfile` scope.
- **Hardening**: Maximum query depth is `8` (`GRAPHQL_MAX_DEPTH`), maximum expanded field count is `100` (`GRAPHQL_MAX_FIELDS`) with memoized fragment counting (including `__typename`) and cycle detection, `UserRateThrottle` enforces the `'user'` rate (`429` with `Retry-After`), and schema introspection is disabled when `DEBUG=False`.
- **Explorer**: `/graphql` (GraphiQL is only available when `DEBUG=True` in development environments).

It currently provides full type querying capabilities mimicking the REST architecture hierarchies for:

- **App Catalog**: `allApplications`, `allCategories`, `allPolicies`, `allPackagesByProjects`, `allPolicyGroups`.
- **Devices**: `allDevices`, `allDrivers`, `allLogicalDevices`, `allCapabilities`, `allConnections`, `allDeviceModels`, `allDeviceTypes`, `allManufacturers`.
- **Client & Core**: `allComputers`, `allProjects`, `allDeployments`, `allSchedules`, `allDomains`.

> [!TIP]
> Use standard GraphQL syntax to heavily reduce the number of HTTP roundtrips needed to hydrate user interface tables and complex dashboards. For example, querying an application along with its category and attributes in a single request.

## 📦 Client API

### Modern Client (v5+)

The **Migasfree Client v5.0+** uses a RESTful API with mTLS and JWT/JWE security.

- **Base URL**: `/api/v1/`
- **Authentication**: mTLS (Certificate) + JWT (Token)
- **Endpoints**:
  - **Availability**: `/manager/v1/public/synchronizations/availability/`
  - **Registration**: `/api/v1/public/keys/project/` (Project keys)
  - **Inventory (Safe)**:
    - Hardware: `/api/v1/safe/computers/hardware/`
    - Software: `/api/v1/safe/computers/software/`
    - Attributes: `/api/v1/safe/computers/attributes/`
  - **Configuration**:
    - Repositories: `/api/v1/safe/computers/repositories/`
    - Faults: `/api/v1/safe/computers/faults/`

### Legacy Client (v4)

The `api_v4` application provides backward compatibility for **Migasfree Client v4**. This is a monolithic, file-based API.

- **Endpoint**: `/api/`
- **Mechanism**: POST request with a signed `message` file.
- **Authentication**: Custom signature verification and `verify_mtls_identity()` on `API_PROJECT`.
- **Auto-Registration**: Enforces `MIGASFREE_AUTOREGISTER`, `MIGASFREE_ALLOW_PROJECT_AUTOCREATE`, and `MIGASFREE_AUTOREGISTER_ALLOWED_NETWORKS` (even when global `MIGASFREE_AUTOREGISTER = False`) identically to v5, rejects `unsubscribed` computers, verifies `check_scope()`, and blocks cross-project computer hijacking.
- **Public Views & Packager Parity**: Plain public v4 views (`get_computer_info`, `computer_label`, `get_key_repositories`) apply cache-based per-IP rate limiting (`anon` / `project_keys`, `429` with `Retry-After`). Obtaining packager keys in v5 (`IsPackager`) requires both `core.add_package` and `core.change_package`, matching v4.
