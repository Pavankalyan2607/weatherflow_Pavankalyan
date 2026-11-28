"""Load step for PostgreSQL: same star schema, ONE transaction, upsert."""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import pandas as pd
import psycopg

from weatherflow.env import require_env
from weatherflow.load import (
    DEFAULT_COUNTRY,
    FACT_COLUMNS,
    FACT_KEY,
    SOURCE,
    build_dim_date,
)

logger = logging.getLogger(__name__)

SCHEMA_FILE = Path(__file__).resolve().parents[2] / "sql" / "schema_postgres.sql"

_updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in FACT_COLUMNS if c not in FACT_KEY)
FACT_UPSERT_SQL = (
    f"INSERT INTO fact_weather_hourly ({', '.join(FACT_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(FACT_COLUMNS))}) "
    f"ON CONFLICT (city_id, observed_at_utc, source) DO UPDATE SET {_updates} "
    "RETURNING (xmax = 0) AS inserted"
)

CITY_UPSERT_SQL = """
INSERT INTO dim_city (city_name, country, latitude, longitude)
VALUES (%s, %s, %s, %s)
ON CONFLICT (city_name) DO UPDATE SET
    country = EXCLUDED.country,
    latitude = EXCLUDED.latitude,
    longitude = EXCLUDED.longitude
"""

DATE_INSERT_SQL = """
INSERT INTO dim_date
(date_id, full_date, year, quarter, month, month_name, day,
 day_of_week, day_of_week_num, is_weekend)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (date_id) DO NOTHING
"""


def _to_python(value):
    """Convert pandas/numpy values into plain Python values psycopg understands."""
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        if value.tzinfo is None:
            value = value.tz_localize("UTC")
        return value.to_pydatetime()
    if value is None:
        return None
    if not isinstance(value, str) and pd.isna(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return value


def to_fact_rows_pg(
    df: pd.DataFrame, city_ids: dict[str, int], source: str = SOURCE
) -> list[tuple]:
    """Turn the transformed frame into rows for fact_weather_hourly (PostgreSQL)."""
    fact = df.copy()
    fact["city_id"] = fact["city"].map(city_ids)
    if fact["city_id"].isna().any():
        missing = sorted(fact.loc[fact["city_id"].isna(), "city"].unique())
        raise ValueError(f"Cities missing from dim_city: {missing}")
    fact["date_id"] = fact["observed_at_local"].dt.strftime("%Y%m%d").astype(int)
    fact["hour_local"] = fact["observed_at_local"].dt.hour
    fact["is_daylight"] = fact["is_daylight"].astype(bool)
    fact["source"] = source
    out = fact[FACT_COLUMNS].astype(object)
    return [
        tuple(_to_python(v) for v in row)
        for row in out.itertuples(index=False, name=None)
    ]


def load_postgres(df: pd.DataFrame, cfg: dict, source: str = SOURCE) -> int:
    """Upsert dimensions and facts in ONE transaction. Returns fact rows written."""
    url = require_env("DATABASE_URL")  # never logged
    cities = [
        (c["name"], c.get("country", DEFAULT_COUNTRY), c["latitude"], c["longitude"])
        for c in cfg["cities"]
    ]
    dates = []
    for d in build_dim_date(cfg["dim_date"]["start"], cfg["dim_date"]["end"]):
        dates.append(
            (d[0], date.fromisoformat(d[1]), d[2], d[3], d[4], d[5], d[6], d[7], d[8],
             bool(d[9]))
        )

    inserted = 0
    with psycopg.connect(url) as conn:
        with conn.transaction():  # commit on success, rollback on any error
            with conn.cursor() as cur:
                cur.execute(SCHEMA_FILE.read_text(encoding="utf-8"))
                cur.executemany(CITY_UPSERT_SQL, cities)
                cur.executemany(DATE_INSERT_SQL, dates)
                cur.execute("SELECT city_name, city_id FROM dim_city")
                city_ids = dict(cur.fetchall())
                rows = to_fact_rows_pg(df, city_ids, source)
                if rows:
                    cur.executemany(FACT_UPSERT_SQL, rows, returning=True)
                    while True:
                        res = cur.fetchone()
                        if res is not None and res[0]:
                            inserted += 1
                        if not cur.nextset():
                            break
    logger.info(
        "Loaded %d fact rows (%d new, %d updated) into PostgreSQL",
        len(rows), inserted, len(rows) - inserted,
    )
    return len(rows)