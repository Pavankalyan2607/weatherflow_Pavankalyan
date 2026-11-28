"""Tests for the WeatherAPI extract step: no key in logs, 401 stops, retries only on 5xx."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import requests

from weatherflow import extract

FIXTURE = Path(__file__).parent / "fixtures" / "weatherapi_london.json"
FAKE_KEY = "FAKE-KEY-FOR-TESTS-123"
URL = "https://api.weatherapi.com/v1/forecast.json"


class FakeResponse:
    def __init__(self, status: int, payload: dict | None = None):
        self.status_code = status
        self._payload = payload or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            # real requests puts the full URL (with the key) into this message
            raise requests.HTTPError(
                f"{self.status_code} Error for url: {URL}?key={FAKE_KEY}&q=51.5,-0.1",
                response=self,
            )

    def json(self) -> dict:
        return self._payload


@pytest.fixture()
def payload() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture()
def cfg(tmp_path) -> dict:
    return {
        "cities": [
            {"name": "London", "latitude": 51.5, "longitude": -0.1},
            {"name": "Cardiff", "latitude": 51.48, "longitude": -3.18},
        ],
        "api": {
            "weatherapi_url": URL,
            "weatherapi_days": 1,
            "timeout_seconds": 5,
            "max_retries": 2,
        },
        "paths": {"raw_dir": tmp_path / "raw"},
    }


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(extract.time, "sleep", lambda s: None)


def install_fake_get(monkeypatch, responses: list):
    """Each call to requests.get returns (or raises) the next item. Returns the call log."""
    calls: list[dict] = []

    def fake_get(url, params=None, timeout=None):
        calls.append({"url": url, "params": params})
        item = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(extract.requests, "get", fake_get)
    return calls


def test_success_saves_raw_files_and_sends_expected_params(monkeypatch, cfg, payload):
    calls = install_fake_get(monkeypatch, [FakeResponse(200, payload)])
    results = extract.extract_weatherapi(cfg, FAKE_KEY)
    assert [name for name, _ in results] == ["London", "Cardiff"]
    assert calls[0]["params"] == {"key": FAKE_KEY, "q": "51.5,-0.1", "days": 1}
    saved = list(cfg["paths"]["raw_dir"].rglob("*_weatherapi.json"))
    assert len(saved) == 2
    assert FAKE_KEY not in saved[0].read_text(encoding="utf-8")


def test_401_stops_immediately_and_is_not_retried(monkeypatch, cfg, caplog):
    caplog.set_level(logging.DEBUG)
    calls = install_fake_get(monkeypatch, [FakeResponse(401)])
    results = extract.extract_weatherapi(cfg, FAKE_KEY)
    assert results == []
    assert len(calls) == 1  # one request only: no retry, no second city
    assert "rejected the key" in caplog.text
    assert FAKE_KEY not in caplog.text


def test_500_is_retried_then_succeeds(monkeypatch, cfg, payload, caplog):
    caplog.set_level(logging.DEBUG)
    calls = install_fake_get(
        monkeypatch, [FakeResponse(500), FakeResponse(200, payload)]
    )
    results = extract.extract_weatherapi(cfg, FAKE_KEY)
    assert len(results) == 2
    assert len(calls) == 3  # London: 500 then 200, Cardiff: 200
    assert FAKE_KEY not in caplog.text


def test_persistent_500_gives_up_per_city_without_leaking_key(monkeypatch, cfg, caplog):
    caplog.set_level(logging.DEBUG)
    calls = install_fake_get(monkeypatch, [FakeResponse(503)])
    results = extract.extract_weatherapi(cfg, FAKE_KEY)
    assert results == []
    assert len(calls) == 6  # 3 attempts x 2 cities
    assert "HTTP 503" in caplog.text
    assert FAKE_KEY not in caplog.text


def test_connection_error_is_retried_and_does_not_leak_key(monkeypatch, cfg, caplog):
    caplog.set_level(logging.DEBUG)
    err = requests.ConnectionError(f"Max retries exceeded with url: {URL}?key={FAKE_KEY}")
    calls = install_fake_get(monkeypatch, [err])
    results = extract.extract_weatherapi(cfg, FAKE_KEY)
    assert results == []
    assert len(calls) == 6
    assert "ConnectionError" in caplog.text
    assert FAKE_KEY not in caplog.text


def test_describe_error_never_contains_url():
    http_err = requests.HTTPError(f"boom {URL}?key={FAKE_KEY}", response=FakeResponse(500))
    assert extract._describe_error(http_err) == "HTTP 500"
    conn_err = requests.ConnectionError(f"boom {URL}?key={FAKE_KEY}")
    assert extract._describe_error(conn_err) == "ConnectionError"


@pytest.mark.parametrize("status, expected", [(401, False), (403, False), (404, False), (500, True)])
def test_is_retryable_by_status(status, expected):
    exc = requests.HTTPError("x", response=FakeResponse(status))
    assert extract._is_retryable(exc) is expected