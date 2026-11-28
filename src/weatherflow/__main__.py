"""Command line entry point: python -m weatherflow run | backfill"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

from weatherflow.env import MissingSecretError
from weatherflow.pipeline import SOURCE_CHOICES, backfill, run


def main() -> None:
    """Parse arguments and run the chosen command."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    # Request URLs can contain the API key. Never let urllib3 log them at DEBUG.
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    parser = argparse.ArgumentParser(prog="weatherflow")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser(
        "run", help="Incremental run: fetch only what is new, then validate and load"
    )
    run_parser.add_argument(
        "--source", choices=SOURCE_CHOICES, default="all",
        help="Which weather source to load (default: all)",
    )

    bf = sub.add_parser("backfill", help="Load history from the archive API")
    group = bf.add_mutually_exclusive_group()
    group.add_argument("--days", type=int, help="Number of days, ending 5 days before today")
    group.add_argument("--start-date", type=date.fromisoformat, help="YYYY-MM-DD")
    bf.add_argument("--end-date", type=date.fromisoformat, help="YYYY-MM-DD")

    args = parser.parse_args()
    try:
        if args.command == "run":
            run(args.source)
        elif args.command == "backfill":
            backfill(args.days, args.start_date, args.end_date)
    except MissingSecretError as exc:
        logging.getLogger("weatherflow").error("%s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()