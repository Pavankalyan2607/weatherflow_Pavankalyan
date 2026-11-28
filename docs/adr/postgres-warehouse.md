# PostgreSQL warehouse in Docker

## Decision
The warehouse now runs as PostgreSQL 18 in Docker (`docker-compose.yml`, service `warehouse`).
SQLite is still the default target, so the old flow and its tests are unchanged.
Switch with `WAREHOUSE_TARGET=postgres` (env var) or `warehouse.target` in `config.yaml`.

## How to run
```powershell
docker compose up -d warehouse
docker compose ps                      # STATUS must say (healthy)
$env:WAREHOUSE_TARGET="postgres"
python -m weatherflow backfill         # rebuild history in PostgreSQL
python -m weatherflow run              # incremental run
Get-Content sql\analysis_queries.sql -Raw | docker compose exec -T warehouse psql -U weatherflow -d weatherflow
```
Credentials come from `.env` (`POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `DATABASE_URL`).
`.env.example` has fake values only. No password is committed.

## Design
- Schema: `sql/schema_postgres.sql` (identity keys, PK/FK, NOT NULL, CHECK on `outdoor_work_risk`, TIMESTAMPTZ, BOOLEAN, DOUBLE PRECISION).
- Loader: `src/weatherflow/load_postgres.py` using psycopg 3. Dimensions and facts are written in ONE transaction, so any error rolls everything back.
- Upsert: `INSERT ... ON CONFLICT (city_id, observed_at_utc, source) DO UPDATE ... RETURNING (xmax = 0) AS inserted`. `xmax = 0` means the row was newly inserted, otherwise it was updated. This gives the "new / updated" log line.
- The volume is mounted at `/var/lib/postgresql` (PostgreSQL 18 image layout), host port 5433 so it does not clash with a local PostgreSQL.

## Evidence
- `docker compose ps` shows `healthy`.
- Backfill into an empty PostgreSQL: `Loaded 2568 fact rows (2568 new, 0 updated)`. Cardiff archive requests returned HTTP 500 for some windows, so those chunks were missing, which is an API issue.
- `run` three times in a row: `Loaded 120 fact rows (0 new, 120 updated)` each time, total fact rows stayed 2808.
- Forced error (one row with `outdoor_work_risk = 'extreme'`, all other rows new): `CheckViolation`, rows before 2808, rows after 2808. Nothing was written.
- `docker compose down` then `up`: rows per source after = 2568 archive, 120 open-meteo forecast, 120 weatherapi forecast (2808 total).
- `sql/analysis_queries.sql` runs on PostgreSQL. Changes: `ROUND(x::numeric, 1)`, `is_weekend` is a boolean, `COUNT(*) FILTER (WHERE ...)` instead of `SUM(condition)`.

## Check your understanding
**1. Why a named volume instead of keeping data inside the container?**
The container's own filesystem lives and dies with the container. `docker compose down` (or recreating the container for a new image) deletes it, and the warehouse would be empty again. A named volume is managed by Docker outside the container's life, so a new container mounts the same data. I proved it: the row count was the same before and after `down` and `up`.

**2. Why rebuild PostgreSQL from the raw zone instead of copying weather.db?**
`weather.db` is a derived copy with SQLite types (timestamps as text, booleans as 0/1, SQLite-generated ids). Copying it would carry those over and skip the real pipeline. Reprocessing from raw runs the same transform, validate and load code on the new schema, so I get proper types (TIMESTAMPTZ, BOOLEAN), validated rows, and proof that the warehouse can be rebuilt at any time. The raw data is the source of truth, and the warehouse is something I can throw away and recreate.