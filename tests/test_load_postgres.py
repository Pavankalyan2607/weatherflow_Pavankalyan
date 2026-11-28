from datetime import datetime, timezone

import pandas as pd
import pytest

from weatherflow.load import FACT_COLUMNS
from weatherflow.load_postgres import FACT_UPSERT_SQL, to_fact_rows_pg


def make_df():
    return pd.DataFrame(
        {
            "city": ["London", "London"],
            "observed_at_local": pd.to_datetime(
                ["2026-07-01 13:00", "2026-07-01 14:00"]
            ).tz_localize("Europe/London"),
            "observed_at_utc": pd.to_datetime(
                ["2026-07-01 12:00", "2026-07-01 13:00"]
            ).tz_localize("UTC"),
            "temperature_c": [20.0, None],
            "temperature_f": [68.0, None],
            "feels_like_c": [19.0, 19.5],
            "humidity_pct": [60.0, 61.0],
            "precipitation_mm": [0.0, 0.1],
            "wind_speed_kmh": [10.0, 12.0],
            "wind_speed_ms": [2.8, 3.3],
            "beaufort_scale": [2, 3],
            "weather_code": [1, 2],
            "weather_description": ["Mainly clear", "Partly cloudy"],
            "weather_category": ["clear", "cloudy"],
            "is_daylight": [1, 1],
            "outdoor_work_risk": ["low", "low"],
            "ingested_at_utc": ["2026-07-01T14:05:00", "2026-07-01T14:05:00"],
        }
    )


def test_row_shape_and_values():
    rows = to_fact_rows_pg(make_df(), {"London": 1}, "open_meteo_forecast")
    assert len(rows) == 2
    assert len(rows[0]) == len(FACT_COLUMNS)
    row = dict(zip(FACT_COLUMNS, rows[0]))
    assert row["city_id"] == 1
    assert row["date_id"] == 20260701
    assert row["hour_local"] == 13
    assert row["source"] == "open_meteo_forecast"
    assert row["is_daylight"] is True
    assert type(row["temperature_c"]) is float
    assert row["observed_at_utc"] == datetime(2026, 7, 1, 12, tzinfo=timezone.utc)


def test_missing_value_becomes_none():
    rows = to_fact_rows_pg(make_df(), {"London": 1})
    second = dict(zip(FACT_COLUMNS, rows[1]))
    assert second["temperature_c"] is None
    assert second["temperature_f"] is None


def test_unknown_city_raises():
    with pytest.raises(ValueError, match="missing from dim_city"):
        to_fact_rows_pg(make_df(), {"Cardiff": 2})


def test_upsert_sql_is_idempotent_and_reports_new_vs_updated():
    assert "ON CONFLICT (city_id, observed_at_utc, source) DO UPDATE" in FACT_UPSERT_SQL
    assert "RETURNING (xmax = 0) AS inserted" in FACT_UPSERT_SQL
    assert FACT_UPSERT_SQL.count("%s") == len(FACT_COLUMNS)