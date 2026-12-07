# Optional PostgreSQL backend

The default `LUMINA_BACKEND=memory` stores sessions and file registrations in process.
Desktop and ordinary local use do not require PostgreSQL. Setting
`LUMINA_BACKEND=postgres` explicitly selects the existing PostgreSQL backends;
a missing `LUMINA_DATABASE_URL` is an error, not a fallback to memory.

## Configuration

Install the normal runtime dependencies first, then the optional database dependencies:

```sh
python -m pip install -r api/requirements-postgres.txt
```

Provision a PostgreSQL service and database independently. Set a SQLAlchemy psycopg
connection URL in `LUMINA_DATABASE_URL` using the credentials for that deployment.
Keep credentials outside source control and logs. Apply migrations before starting
an API process that uses this backend:

```sh
alembic -c api/migrations/alembic.ini upgrade head
```

Then set `LUMINA_BACKEND=postgres` and start `python api_server.py` or the normal
application launcher. Set `LUMINA_BACKEND=memory` to select the default backend.
Redis is not required by the session and file registry implementations.

## Verification

Factory and codec tests run without a database:

```sh
python -m pytest tests/test_backend_factory_unit.py tests/test_session_value_codec_unit.py -q
```

For database integration, point `LUMINA_INTEGRATION_DB_URL` at a **disposable test
database**, then run:

```sh
python -m pytest tests/test_postgres_backend_integration_unit.py -q
```

The integration fixture applies migrations and clears test tables. Do not point
it at a database containing user data. Without the test URL these checks skip;
a skipped check does not establish that a deployment works.

## Implementation and operations

- [Backend selection](../api/dependencies.py) owns the environment switch and lazy imports.
- [Database setup](../api/postgres_db.py) owns connection URL resolution and engine creation.
- [Session storage](../api/session_store_postgres.py) and [file registration](../api/file_registry_postgres.py) implement the existing storage interfaces.
- [Value codec](../api/session_value_codec.py) preserves supported session values in database storage.
- [Migrations](../api/migrations/versions/) own the schema, including file owner identity.

Persisted file registrations still refer to filesystem paths; a shared database
alone does not supply shared file storage or make multiple API replicas safe.
Plan filesystem access, migrations, backup/restore and connection capacity for the
actual deployment. Inspect initialization and disposal failures using the
[logging guide](logging-guide.md), and verify real session and download workflows
before relying on the deployment.
