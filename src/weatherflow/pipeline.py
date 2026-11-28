"""Wire Extract, Transform, Validate and Load together."""
from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from weatherflow.config import load_config
from weatherflow.env import require_env
from weatherflow.extract import extract, extract_backfill, extract_weatherapi
from weatherflow.load import (
    SOURCE_ARCHIVE,
    SOURCE_FORECAST,
    SOURCE_WEATHERAPI,
    load,
    write_parquet,
)
from weatherflow.load_postgres import load_postgres
from weatherflow.lookups import load_weatherapi_codes, load_wmo_codes
from weatherflow.transform import normalise_open_meteo, normalise_weatherapi, transform
from weatherflow.validate import (
    cross_source_check,
    raise_for_blocking,
    validate,
    write_dq_report,
    write_quarantine,
)
from weatherflow.watermark import TS_FORMAT, compute_window, get_high_water_mark

logger = logging.getLogger(__name__)

SOURCE_CHOICES = ("open_meteo", "weatherapi", "all")
TARGET_CHOICES = ("sqlite", "postgres")


def _target(cfg: dict[str, Any]) -> str:
    """Warehouse target: env WAREHOUSE_TARGET, then config warehouse.target, else sqlite."""
    target = os.environ.get("WAREHOUSE_TARGET") or cfg.get("warehouse", {}).get(
        "target", "sqlite"
    )
    if target not in TARGET_CHOICES:
        raise ValueError(f"warehouse target must be one of {TARGET_CHOICES}, got {target!r}")
    return target


def _process(
    raw: list,
    cfg: dict[str, Any],
    source: str,
    incremental: bool,
    collect: dict | None = None,
) -> int:
    """Shared Transform -> Validate -> Load path used by run and backfill.

    The source decides which normaliser and which weather-code lookup are used.
    Everything after that is identical for every source. If collect is given,
    the validated rows are stored in it under the source name (used for the
    cross-source check).
    """
    ingested_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    if source == SOURCE_WEATHERAPI:
        normalise, lookup = normalise_weatherapi, load_weatherapi_codes()
    else:
        normalise, lookup = normalise_open_meteo, load_wmo_codes()
    df = transform(raw, lookup, ingested_at, normalise)

    good, bad, results = validate(df, cfg, incremental=incremental)
    write_quarantine(bad, Path(cfg["paths"]["quarantine_dir"]))
    write_dq_report(results, len(df), len(bad), cfg["data_quality"]["report_dir"])
    raise_for_blocking(results)

    if collect is not None:
        collect[source] = good
    write_parquet(good, Path(cfg["paths"]["processed_dir"]))
    if _target(cfg) == "postgres":
        return load_postgres(good, cfg, source=source)
    return load(good, Path(cfg["paths"]["database"]), cfg, source=source)


def build_windows(cfg: dict[str, Any], now_utc: datetime) -> dict:
    """Per city: the (start, end) dates to request, or None to fall back to past_days=1."""
    db_path = Path(cfg["paths"]["database"])
    overlap = cfg["incremental"]["overlap_hours"]
    windows = {}
    for city in cfg["cities"]:
        mark = get_high_water_mark(db_path, city["name"], SOURCE_FORECAST, now_utc)
        window = compute_window(mark, now_utc, overlap)
        windows[city["name"]] = window
        if window is None:
            logger.info("%s: nothing loaded yet, falling back to past_days=1", city["name"])
        else:
            logger.info("%s: high-water mark %s UTC, requesting %s to %s",
                        city["name"], mark.strftime(TS_FORMAT), window[0], window[1])
    return windows


def run(source: str = "open_meteo") -> int:
    """Incremental run for one or both sources. Returns rows loaded.

    source is "open_meteo", "weatherapi" or "all". The API key is checked first,
    so a missing key fails before any request is sent. When both sources run,
    a warn-level cross-source check compares their temperatures.
    """
    if source not in SOURCE_CHOICES:
        raise ValueError(f"source must be one of {SOURCE_CHOICES}, got {source!r}")
    start = time.perf_counter()
    cfg = load_config()
    api_key = require_env("WEATHERAPI_KEY") if source in ("weatherapi", "all") else None

    rows = 0
    collected: dict = {}
    if source in ("open_meteo", "all"):
        windows = build_windows(cfg, datetime.now(timezone.utc))
        raw = extract(cfg, windows)
        if raw:
            rows += _process(raw, cfg, SOURCE_FORECAST, incremental=True, collect=collected)
        else:
            logger.error("No data extracted, nothing to load")
    if source in ("weatherapi", "all"):
        raw = extract_weatherapi(cfg, api_key)
        if raw:
            rows += _process(raw, cfg, SOURCE_WEATHERAPI, incremental=True, collect=collected)
        else:
            logger.error("WeatherAPI: no data extracted, nothing to load")

    if SOURCE_FORECAST in collected and SOURCE_WEATHERAPI in collected:
        first, second = collected[SOURCE_FORECAST], collected[SOURCE_WEATHERAPI]
        result = cross_source_check(
            first, second, cfg["data_quality"]["max_cross_source_diff_c"]
        )
        write_dq_report(
            [result], len(first) + len(second), 0, cfg["data_quality"]["report_dir"], suffix="_cross_source"
        )
        logger.info("Cross-source check: %s", result.details)

    logger.info("Pipeline finished: %d rows in %.1fs", rows, time.perf_counter() - start)
    return rows


def resolve_backfill_range(
    cfg: dict[str, Any],
    days: int | None,
    start_date: date | None,
    end_date: date | None,
    today: date,
) -> tuple[date, date]:
    """Work out the date range. By default it ends lag_days before today."""
    latest_safe = today - timedelta(days=cfg["backfill"]["lag_days"])
    end = end_date or latest_safe
    if start_date is None:
        n = days or cfg["backfill"]["default_days"]
        start = end - timedelta(days=n - 1)
    else:
        start = start_date
    if start > end:
        raise ValueError(f"start date {start} is after end date {end}")
    if end > latest_safe:
        logger.warning("End date %s is newer than %s: the archive lags real time, "
                       "recent hours may be empty and get quarantined", end, latest_safe)
    return start, end


def backfill(
    days: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> int:
    """Load history from the archive API. Safe to re-run (idempotent upsert).

    Open-Meteo only: the WeatherAPI free plan has no long history.
    """
    start_time = time.perf_counter()
    cfg = load_config()
    start, end = resolve_backfill_range(
        cfg, days, start_date, end_date, datetime.now(timezone.utc).date()
    )
    logger.info("Backfill %s to %s", start, end)
    raw = extract_backfill(cfg, start, end)
    if not raw:
        logger.error("No data extracted, nothing to load")
        return 0
    rows = _process(raw, cfg, SOURCE_ARCHIVE, incremental=False)
    logger.info("Backfill finished: %d rows in %.1fs", rows, time.perf_counter() - start_time)
    return rows