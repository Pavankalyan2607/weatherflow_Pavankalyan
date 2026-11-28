"""Tests for the second source (WeatherAPI), secrets handling and the cross-source check."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import pytest

from weatherflow import env as env_module
from weatherflow.env import MissingSecretError, require_env
from weatherflow.lookups import load_weatherapi_codes
from weatherflow.transform import (
    COLUMNS,
    normalise_open_meteo,
    normalise_weatherapi,
    transform,
)
from weatherflow.validate import cross_source_check

FIXTURE = Path(__file__).parent / "fixtures" / "weatherapi_london.json"


@pytest.fixture()
def payload() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


# ---------- normalise_weatherapi ----------

def test_weatherapi_fixture_has_no_key_or_secret():
    text = FIXTURE.read_text(encoding="utf-8").lower()
    assert "key" not in text


def test_normalise_weatherapi_shape_and_values(payload):
    df = normalise_weatherapi(payload, "London")
    assert len(df) == 6
    assert (df["city"] == "London").all()
    assert df["temperature_c"].tolist() == [14.1, 13.8, 13.5, 13.2, 13.0, 13.4]
    assert df["weather_code"].tolist() == [1000, 1000, 1003, 1006, 1183, 1009]
    assert df["is_daylight"].tolist() == [False] * 5 + [True]
    assert df["precipitation_mm"].iloc[4] == 0.4


def test_time_epoch_is_utc_and_matches_local_time_string(payload):
    """Timezone proof: epoch -> UTC, converted to London == the API's local 'time' string.

    On 15 July London is on BST (UTC+1), so local 00:00 is UTC 23:00 the day before.
    """
    df = normalise_weatherapi(payload, "London")
    assert str(df["observed_at_utc"].dt.tz) == "UTC"
    assert df["observed_at_utc"].iloc[0] == pd.Timestamp("2026-07-14 23:00", tz="UTC")
    local = df["observed_at_local"].dt.strftime("%Y-%m-%d %H:%M").tolist()
    expected = [h["time"] for h in payload["forecast"]["forecastday"][0]["hour"]]
    assert local == expected
    assert payload["location"]["tz_id"] == "Europe/London"


# ---------- normalise_open_meteo ----------

def test_normalise_open_meteo_renames_and_parses_utc():
    payload = {"hourly": {
        "time": ["2026-11-28T10:00", "2026-11-28T11:00"],
        "temperature_2m": [8.0, 9.5],
        "relative_humidity_2m": [80, 78],
        "apparent_temperature": [6.0, 7.5],
        "precipitation": [0.0, 0.2],
        "wind_speed_10m": [10.0, 12.0],
        "weather_code": [3, 61],
        "is_day": [1, 1],
    }}
    df = normalise_open_meteo(payload, "London")
    assert str(df["observed_at_utc"].dt.tz) == "UTC"
    assert df["temperature_c"].tolist() == [8.0, 9.5]
    assert df["is_daylight"].all()


# ---------- code mapping + full transform ----------

def test_weatherapi_code_mapping_is_complete_and_unique():
    codes = load_weatherapi_codes()
    assert list(codes.columns) == ["weather_code", "weather_description", "weather_category"]
    assert len(codes) == 60
    assert codes["weather_code"].is_unique
    assert 1000 in set(codes["weather_code"])
    assert codes["weather_category"].notna().all()


def test_transform_with_weatherapi_normaliser(payload):
    out = transform(
        [("London", payload)], load_weatherapi_codes(), "2026-07-15T00:00:00", normalise_weatherapi
    )
    assert list(out.columns) == COLUMNS
    assert len(out) == 6
    assert (out["weather_category"] != "unknown").all()


# ---------- secrets ----------

@pytest.fixture()
def no_dotenv(monkeypatch):
    """Stop require_env reading the real .env file during tests."""
    monkeypatch.setattr(env_module, "load_dotenv", lambda *a, **k: None)


def test_require_env_returns_value(monkeypatch, no_dotenv):
    monkeypatch.setenv("WEATHERAPI_KEY", "fake-test-value")
    assert require_env("WEATHERAPI_KEY") == "fake-test-value"


def test_require_env_missing_raises_without_leaking(monkeypatch, no_dotenv):
    monkeypatch.delenv("WEATHERAPI_KEY", raising=False)
    with pytest.raises(MissingSecretError) as exc:
        require_env("WEATHERAPI_KEY")
    assert "WEATHERAPI_KEY" in str(exc.value)
    assert ".env.example" in str(exc.value)


def test_require_env_rejects_placeholder(monkeypatch, no_dotenv):
    monkeypatch.setenv("WEATHERAPI_KEY", "your_key_here")
    with pytest.raises(MissingSecretError):
        require_env("WEATHERAPI_KEY")


def test_cli_missing_key_exits_1_before_any_request(monkeypatch, no_dotenv):
    import requests

    from weatherflow import __main__ as cli

    def no_network(*args, **kwargs):
        raise AssertionError("a request was sent even though the key is missing")

    monkeypatch.setattr(requests, "get", no_network)
    monkeypatch.delenv("WEATHERAPI_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["weatherflow", "run", "--source", "weatherapi"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1


# ---------- cross-source check ----------

def _frame(temps: list[float], city: str = "London") -> pd.DataFrame:
    times = pd.date_range("2026-11-28 10:00", periods=len(temps), freq="h", tz="UTC")
    return pd.DataFrame({"city": city, "observed_at_utc": times, "temperature_c": temps})


def test_cross_source_passes_within_threshold():
    result = cross_source_check(_frame([8.0, 9.0]), _frame([9.5, 8.0]), 3.0)
    assert result.passed
    assert result.severity == "warn"
    assert result.failed_rows == 0


def test_cross_source_warns_and_names_worst_city():
    a = pd.concat([_frame([8.0, 9.0], "London"), _frame([5.0, 5.0], "Cardiff")], ignore_index=True)
    b = pd.concat([_frame([8.5, 9.5], "London"), _frame([10.0, 5.5], "Cardiff")], ignore_index=True)
    result = cross_source_check(a, b, 3.0)
    assert not result.passed
    assert result.failed_rows == 1
    assert "Cardiff" in result.details
    assert "5.0" in result.details


def test_cross_source_no_overlap_is_not_a_failure():
    other = _frame([8.0]).assign(city="Leeds")
    result = cross_source_check(_frame([8.0]), other, 3.0)
    assert result.passed
    assert "no overlapping" in result.details