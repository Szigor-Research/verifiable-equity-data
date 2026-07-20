from __future__ import annotations

import csv
from pathlib import Path

BAR_COLUMNS = (
    "instrument_id",
    "symbol",
    "timeframe",
    "event_ts",
    "available_at",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "session",
    "price_basis",
    "source",
)
INSTRUMENT_COLUMNS = (
    "instrument_id",
    "symbol",
    "asset_class",
    "primary_exchange",
    "currency",
    "sector",
    "valid_from",
    "valid_to",
    "available_at",
    "source",
)
MEMBERSHIP_COLUMNS = (
    "universe",
    "instrument_id",
    "valid_from",
    "valid_to",
    "available_at",
    "source",
)
CORPORATE_ACTION_COLUMNS = (
    "action_id",
    "instrument_id",
    "action_type",
    "effective_date",
    "announced_at",
    "available_at",
    "ratio",
    "cash_amount",
    "new_symbol",
    "terminal_value",
    "source",
)


def _read_rows(path: Path, expected: tuple[str, ...]) -> list[dict[str, str]]:
    if not path.is_file():
        raise ValueError(f"normalized artifact does not exist: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != expected:
            raise ValueError(f"normalized artifact columns changed: {path.name}")
        rows = [dict(row) for row in reader]
    if any(value is None for row in rows for value in row.values()):
        raise ValueError(f"normalized artifact contains malformed rows: {path.name}")
    return rows


def load_normalized_bars(path: Path) -> list[dict[str, str]]:
    return _read_rows(path, BAR_COLUMNS)


def load_normalized_instruments(path: Path) -> list[dict[str, str]]:
    return _read_rows(path, INSTRUMENT_COLUMNS)


def load_normalized_memberships(path: Path) -> list[dict[str, str]]:
    return _read_rows(path, MEMBERSHIP_COLUMNS)


def load_normalized_corporate_actions(path: Path) -> list[dict[str, str]]:
    return _read_rows(path, CORPORATE_ACTION_COLUMNS)
