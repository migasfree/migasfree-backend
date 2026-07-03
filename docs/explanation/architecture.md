# Architecture

This document describes the architecture and organization of the **migasfree-backend** project.

## Overview

Migasfree-backend is a Django REST Framework application that provides the backend API for the migasfree computer management system. It manages software deployment, device configuration, and computer inventory across organizations.

## 🏗️ System Architecture

The following diagram illustrates the high-level architecture of the Migasfree Backend, highlighting the interaction between the Client Layer, API Layer, Async Engine, and Data Storage.

```mermaid
graph TB
    subgraph Clients [Client Layer]
        MF_C[migasfree-client]
        MF_P[migasfree-play]
        MF_F[migasfree-frontend]
    end

    subgraph API_Layer [API & Logic]
        Django[Django 5.x / DRF]
        API_v4[Legacy API v4]
        Channels[Django Channels]
        PMS[PMS Handlers: apt, dnf, wpt...]
    end

    subgraph Async_Engine [Background Processing]
        Celery[Celery Workers]
        Redis[(Redis: Broker/Cache)]
        Beat[Celery Beat: Schedules]
    end

    subgraph Data_Storage [Persistence]
        Postgres[(PostgreSQL)]
    end

    %% Interactions
    MF_C <-->|Legacy Protocol| API_v4
    MF_C <-->|REST API| Django
    MF_P <-->|REST API| Django
    MF_F <-->|REST API| Django
    MF_F ---|WebSocket| Channels
    
    Django <--> Postgres
    Django <--> Redis
    Celery <--> Redis
    Celery <--> Postgres
    Channels <--> Redis
```

## Technology Stack

- **Python**: 3.10+
- **Django**: 5.2+
- **Django REST Framework**: 3.16+
- **Database**: PostgreSQL (via psycopg2)
- **Cache / Message Broker**: Redis
- **Task Queue**: Celery
- **WebSockets**: Django Channels + Daphne
- **API Documentation**: drf-spectacular (OpenAPI 3.0)

## Project Structure

```text
migasfree-backend/
├── migasfree/              # Main Django application package
│   ├── api_v4/             # Legacy API v4 (compatibility layer)
│   ├── app_catalog/        # Application catalog management
│   ├── client/             # Computer/client management
│   ├── core/               # Core models and utilities
│   ├── device/             # Device and driver management
│   ├── hardware/           # Hardware inventory
│   ├── stats/              # Statistics and reporting
│   ├── settings/           # Django settings (base, dev, prod)
│   └── i18n/               # Internationalization
├── tests/                  # Test suite
├── manage.py               # Django management script
├── pyproject.toml          # Project configuration
└── pytest.ini              # Test configuration
```

## Django Apps

### Core (`migasfree/core/`)

The foundation of the system. Contains:

- **Models**: `Platform`, `Project`, `Deployment`, `Package`, `Store`, `Attribute`, `Property`, `Domain`, `Scope`, `UserProfile`
- **PMS Modules**: Package Management System handlers (apt, dnf, yum, pacman, zypper, winget)
- **Serializers**: REST API data serialization
- **Views**: API endpoints (ViewSets)

### Client (`migasfree/client/`)

Manages computer entities:

- **Models**: `Computer`, `Error`, `Fault`, `FaultDefinition`, `Message`, `Migration`, `Notification`, `StatusLog`, `Synchronization`, `User`
- **Tasks**: Celery async tasks for computer operations

### Device (`migasfree/device/`)

Device and printer management:

- **Models**: `Type`, `Manufacturer`, `Model`, `Connection`, `Capability`, `Driver`, `Device`, `Logical`
- **Features**: Logical device allocation, driver management

### Hardware (`migasfree/hardware/`)

Hardware inventory:

- **Models**: `Node`, `Capability`, `Configuration`, `LogicalName`
- **Features**: Hardware tree parsing (lshw format)

### App Catalog (`migasfree/app_catalog/`)

Application catalog for end users:

- **Models**: `Application`, `Category`, `PackagesByProject`, `Policy`, `PolicyGroup`

### Stats (`migasfree/stats/`)

Statistics and dashboard:

- **Views**: Dashboard data, charts, alerts
- **Consumers**: WebSocket consumers for real-time updates

### API v4 (`migasfree/api_v4/`)

Legacy compatibility layer for older migasfree-client versions.

## Django App Internal Structure

Each Django app follows a consistent structure:

```text
app_name/
├── __init__.py
├── admin.py               # Django admin configuration
├── apps.py                # App configuration
├── filters.py             # django-filter FilterSets
├── migrations/            # Database migrations
├── models/                # Model definitions (one file per model)
│   ├── __init__.py        # Exports all models
│   └── *.py               # Individual model files
├── permissions.py         # DRF permission classes
├── resources.py           # django-import-export resources
├── routers.py             # DRF router configuration
├── serializers.py         # DRF serializers
├── tasks.py               # Celery tasks
├── urls.py                # URL patterns
└── views/                 # ViewSets (one file per viewset or grouped)
    └── __init__.py
```

## Key Design Patterns

### Models

- **MigasLink mixin**: Provides common functionality (admin links, scoping)
- **Managers**: Custom querysets with `scope()` method for domain filtering
- **One model per file**: Models are organized in separate files within a `models/` directory

### Views

- **ViewSets**: REST API endpoints using DRF ModelViewSet
- **Mixins**: `DatabaseCheckMixin`, `ExportViewSet`, `MigasViewSet`
- **Pagination**: Cursor-based pagination by default
- **Filtering**: django-filter integration with FilterSets

### Serializers

- **Read/Write separation**: Separate serializers for read and write operations
- **Nested serializers**: Related objects are serialized with minimal data

### Security

- **JWT Authentication**: djangorestframework-simplejwt
- **Permission classes**: DRF permission classes per viewset
- **Scoping**: Domain-based data isolation

## Configuration

### Settings Files

```text
migasfree/settings/
├── __init__.py            # Settings selector
├── base.py                # Base settings (common)
├── development.py         # Development settings
├── production.py          # Production settings
├── celery.py              # Celery configuration
├── functions.py           # Helper functions
└── migasfree.py           # Migasfree-specific settings
```

Select environment via `DJANGO_SETTINGS_MODULE`:

- `migasfree.settings.development`
- `migasfree.settings.production`

## Testing

### Test Structure

```text
tests/
├── test_<app>_<model>_views.py     # API ViewSet tests
├── test_<app>_<feature>.py         # Feature tests
└── ...
```

### Conventions

- One test class per ViewSet
- One test file per test class
- Uses `pytest-django` and `APITestCase`

### Running Tests

```bash
# Activate virtualenv
source /home/tux/.virtualenvs/migasfree-backend/bin/activate

# Run all tests
pytest

# Run with coverage
pytest --cov=migasfree

# Run specific test file
pytest tests/test_device_type_views.py -v
```

## API Documentation

The API is documented using OpenAPI 3.0 (drf-spectacular):

- **Schema**: `/api/schema/`
- **Swagger UI**: `/api/schema/swagger-ui/`
- **Redoc**: `/api/schema/redoc/`

## Async Tasks (Celery)

Background processing and scheduled maintenance are handled by Celery:

- **Broker**: Redis
- **Result Backend**: Redis
- **Tasks Location**: `<app>/tasks.py`

### Scheduled Maintenance (Celery Beat)

The system includes a pre-configured schedule (`CELERY_BEAT_SCHEDULE`) in `migasfree/settings/celery.py`:

| Task Name | Schedule | Description |
| :--- | :--- | :--- |
| `alerts` | Every 10s | Evaluates system alerts and notifications. |
| `process_notification_queue` | Every 1m | Consumes notification queue messages from Redis into PostgreSQL. |
| `update_deployment_start_date` | Daily (00:00) | Advances start dates for auto-restarting deployments once completed. |
| `computers_deployments` | Daily (00:01) | Recalculates computer deployment metrics and live statistics. |
| `remove_orphan_files_from_external_deployments` | Weekly (Sun 01:00) | Purges orphaned files from external package repositories. |
| `purge_orphan_attributes` | Weekly (Sun 03:00) | Safely removes unreferenced attributes without active computers or configuration links. |

### Task Highlight: `purge_orphan_attributes`

To prevent data bloat caused by dynamic attributes (such as changing IP addresses, transient logged-in users, or disconnected displays), the `purge_orphan_attributes` task cleans up unused records safely:

1. **Safety Exclusions**: Only targets dynamic client attributes (`p.sort = 'client'`). Excludes basic attributes (`SET`, `CID`, `PLT`, `IP`, `PRJ`, `USR`) and server attributes (Tags created manually in the administration console) to guarantee administrative tags are never deleted even if temporarily unassigned.
2. **Cross-Reference Verification**: Checks all 22 database M2M relationships (including deployments, scopes, domains, attribute sets, schedule delays, singularities, fault definitions, policies, policy groups, application catalog availability, and device mappings) using SQL `NOT EXISTS` clauses.
3. **Audit & Visibility**: Logged directly via Celery logger and emits a system `Notification` summarizing the number of purged attributes.

## WebSockets (Channels)

Real-time updates via Django Channels:

- **Consumers**: `migasfree/stats/consumers.py`
- **Routing**: `migasfree/stats/routing.py`
- **Server**: Daphne (ASGI)

## Database Schema

The main entities and their relationships:

```text
Platform → Project → Computer
                   ↓
              Deployment → Package
                   ↓
                Store

Property → Attribute → AttributeSet

Device → Model → Driver
   ↓
Logical → Capability
```

## Code Quality

- **Linter**: Ruff
- **Line length**: 120 characters
- **Style**: PEP 8 with single quotes

```bash
# Check linting
ruff check migasfree/

# Format code
ruff format migasfree/
```
