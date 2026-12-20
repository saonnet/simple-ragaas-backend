# Project Organisation

`simple-ragaas` is a FastAPI application organised around an MVC-style layout
with a dedicated service layer for business logic. Because this is a JSON API
rather than a server-rendered application, the MVC roles are adapted to HTTP
concerns:

- **Model (M)** — domain entities and persistence models.
- **View (V)** — Pydantic schemas that define the shape of data exposed to
  clients (view models / serialisation contracts).
- **Controller (C)** — HTTP controllers: `APIRouter` definitions that map
  routes to service calls and return schema objects.
- **Service** — business logic and use cases, independent of FastAPI routing.

Cross-cutting configuration lives in `core/`, and persistence infrastructure
lives in `db/`.

## Directory Structure

```text
simple-ragaas/
├── app/
│   ├── __init__.py
│   ├── main.py                 # App factory and composition root
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py           # Environment-driven settings
│   │   └── exceptions.py       # Application-level service exceptions
│   ├── db/
│   │   ├── __init__.py
│   │   └── session.py          # Engine/session wiring (placeholder)
│   ├── models/
│   │   ├── __init__.py
│   │   └── base.py             # ORM base class (placeholder)
│   ├── schemas/
│   │   ├── __init__.py
│   │   ├── common.py           # Shared Pydantic request/response models
│   │   └── ingest.py           # Ingestion request/response models
│   ├── services/
│   │   ├── __init__.py
│   │   ├── health_service.py   # Business logic for health checks
│   │   └── ingest_service.py   # Ingestion validation and business logic
│   └── controllers/
│       ├── __init__.py
│       ├── router.py           # Router aggregation
│       ├── health_controller.py
│       └── ingest_controller.py
├── docs/
│   └── project_organisation.md
├── main.py                     # Thin ASGI entry point (`main:app`)
├── pyproject.toml
└── test_main.http
```

## Layer Responsibilities

| Layer / Package | Responsibility | May depend on |
| --- | --- | --- |
| `app/controllers/` | Defines routes, parses request parameters, delegates to services, sets `response_model` and status codes. No business logic. | `services`, `schemas`, `core` |
| `app/services/` | Implements business rules and use cases, coordinates models and data access. Must not depend on FastAPI routing or request objects. | `models`, `schemas`, `db`, `core` |
| `app/models/` | Domain/ORM entities and persistence mappings. No FastAPI imports. | `db` |
| `app/schemas/` | Pydantic models defining API request and response contracts (view models). | — |
| `app/db/` | Database engine, session factory, and session dependencies. | `core` |
| `app/core/` | Settings and other cross-cutting concerns (security, logging, exceptions). | — |
| `app/main.py` | Builds the `FastAPI` instance, registers routers and middleware. | `controllers`, `core` |

Dependencies point inward: controllers call services; services use models and
schemas; models know nothing about HTTP. Controllers must stay thin — any
non-trivial logic belongs in a service.

## Request Flow

```text
Client
  │
  ▼
app/controllers/<feature>_controller.py    route matching, input parsing, delegation
  │
  ▼
app/services/<feature>_service.py          business logic / use cases
  │            │
  ▼            ▼
app/models/   app/schemas/ + app/db/       persistence + data contracts
```

Example — `GET /api/v1/health`:

1. `app/controllers/router.py` defines `api_router` with `prefix=settings.api_prefix` (`/api/v1`).
2. `app/controllers/router.py` includes `health_controller.router`.
3. `health_controller.health_check` handles the route and calls
   `health_service.get_health()`.
4. The service builds a `HealthResponse` from application settings.
5. FastAPI serialises the schema using the declared `response_model`.

The ingestion endpoint (`POST /ingest`) is mounted at the root through
`root_router` and follows the same controller → service flow.

## Package Conventions

- Each feature has a controller module in `controllers/` exposing
  `router = APIRouter(...)` and a matching `*_service.py` in `services/`
  containing the business logic. Register new routers in
  `app/controllers/router.py` under either `root_router` (unversioned) or
  `api_router` (which already applies `settings.api_prefix` as its prefix).
- Controllers accept only what FastAPI needs to parse the request, call a
  service, and return a schema. No database queries or business rules inline.
- Services expose async functions with explicit return types. They should not
  accept FastAPI `Request`/`Response` objects or know about HTTP status codes,
  keeping them framework-agnostic and directly unit-testable.
- Shared schemas go in `schemas/`; feature-specific schemas can be added as
  `schemas/<feature>.py`.
- Use `from app...` absolute imports.

## Adding a New Feature

1. Create `app/models/<feature>.py` for the entity / persistence model.
2. Create `app/schemas/<feature>.py` for request and response Pydantic models.
3. Create `app/services/<feature>_service.py` with the business logic.
4. Create `app/controllers/<feature>_controller.py` with an `APIRouter` and
   endpoint functions that delegate to the service.
5. Register the router in `app/controllers/router.py` (usually on
   `api_router`).

## Running the Application

```bash
uv run uvicorn main:app --reload
```

Settings are read from environment variables:

| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_NAME` | `simple-ragaas` | OpenAPI title / display name |
| `APP_VERSION` | `0.1.0` | Application version |
| `APP_DEBUG` | `false` | Enables FastAPI debug mode |
| `API_PREFIX` | `/api/v1` | Prefix for versioned API routers |
| `DATABASE_URL` | `sqlite:///./simple_ragaas.db` | Persistence connection string |

## Future Extension Points

- Add SQLAlchemy (or another ORM) in `app/models/base.py` and
  `app/db/session.py`, then expose a `get_db` session dependency.
- Add a `tests/` package mirroring `app/` (for example `tests/services/`,
  `tests/controllers/`) as the test suite grows.
- Add middleware, exception handlers, and lifespan setup in `app/main.py`.
