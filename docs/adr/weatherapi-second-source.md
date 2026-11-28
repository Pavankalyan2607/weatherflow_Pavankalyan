# ADR: WeatherAPI.com as a second source

Status: accepted, 28 Nov 2026

## Context

weatherflow only used Open-Meteo. One source means no way to notice when it is wrong,
and no practice with API keys. We add WeatherAPI.com (free plan, forecast endpoint)
as a second source for the same five cities.

## Decisions

1. **Same star schema, source is part of the key.** Rows from `open_meteo_forecast`,
   `open_meteo_archive` and `weatherapi_forecast` live in the same fact table. No
   source ever overwrites another.
2. **One normaliser per source, one shared pipeline.** `normalise_open_meteo` and
   `normalise_weatherapi` are pure functions that return the same canonical columns.
   Everything after that (derived metrics, validation, load) is shared, so a third
   source only needs a normaliser and a code mapping.
3. **Weather codes are mapped by a CSV, not in code.** WeatherAPI has its own 60
   condition codes (1000, 1003, ...), not WMO codes. `weatherapi_codes.csv` maps each
   to a description and to the same `weather_category` values the WMO table uses, so
   the outdoor work risk rules work for both sources. The CSV was checked against the
   official WeatherAPI condition list (60 of 60 codes present).
4. **No WeatherAPI backfill.** The free plan has no long history, so `backfill` stays
   Open-Meteo only.
5. **Secrets live in `.env`, never in Git.** The key is read with python-dotenv from
   `.env` (ignored by Git). `.env.example` shows the variable name with a fake value.
   A missing or placeholder key stops the run with exit code 1 before any request.
6. **The key must never reach the logs.** `requests` puts the full URL, including the
   key, into exception messages, so we log only the HTTP status or the exception class.
   The `urllib3` logger is set to WARNING so DEBUG logs cannot print URLs either.
7. **Retry policy.** Retry timeouts, connection errors and 5xx. Never retry 4xx.
   A 401/403 from WeatherAPI means the key is wrong, so the extract stops at once.

## Timezone: why we use `time_epoch`

WeatherAPI gives each hour as a local `time` string and as `time_epoch`. The docs do
not clearly say which timezone `time` uses, but a Unix epoch is UTC by definition. So
we build `observed_at_utc` from `time_epoch` and derive London time from it.

Proof (test `test_time_epoch_is_utc_and_matches_local_time_string`): in the July
sample, London is on BST (UTC+1). The first hour has `time` = `2026-07-15 00:00`
and `time_epoch` = 1784070000, which is 2026-07-14 23:00 UTC. Converting the UTC value
to Europe/London gives back exactly the `time` string for all six hours, and
`location.tz_id` is `Europe/London`. In winter London is on GMT, so local time and UTC
look the same and would not prove anything; that is why the proof uses a summer sample.

## When the two sources disagree

A warn-level check compares temperature for the same city and hour and warns when
the difference is above `max_cross_source_diff_c` (3.0 C, in `config.yaml`). The check
only warns: it never blocks the load and never deletes a row.

If the sources differ by 5 C or more, neither is declared right automatically. Open-Meteo
stays the primary source for reporting, because it also has the archive and a long
history and needs no key. WeatherAPI is used to validate it. A single large gap is
reviewed by hand (compare with a third reference); a gap that keeps repeating for one
city means a data or mapping problem and is investigated before anyone uses that data.

## Consequences

- More rows per hour (one per source), so queries must filter or group by `source`.
- The cross-source check only runs when both sources run in the same `run --source all`.
- Free plan limits (about 24 hours of forecast, a call limit) apply to WeatherAPI.