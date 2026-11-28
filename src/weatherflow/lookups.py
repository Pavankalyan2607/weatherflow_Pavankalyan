"""Load reference lookup tables (weather codes for each source)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

REFERENCE_DIR = Path(__file__).resolve().parent / "reference"
WMO_FILE = REFERENCE_DIR / "wmo_codes.csv"
WEATHERAPI_FILE = REFERENCE_DIR / "weatherapi_codes.csv"


def _load_codes(path: Path) -> pd.DataFrame:
    """Read a code lookup as (weather_code, weather_description, weather_category)."""
    df = pd.read_csv(path)
    return df.rename(columns={
        "code": "weather_code",
        "description": "weather_description",
        "category": "weather_category",
    })


def load_wmo_codes(path: Path = WMO_FILE) -> pd.DataFrame:
    """Read the WMO weather code lookup (used for Open-Meteo)."""
    return _load_codes(path)


def load_weatherapi_codes(path: Path = WEATHERAPI_FILE) -> pd.DataFrame:
    """Read the WeatherAPI.com condition code lookup (e.g. 1000 = Sunny)."""
    return _load_codes(path)