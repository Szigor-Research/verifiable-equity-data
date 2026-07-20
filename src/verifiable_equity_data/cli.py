from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv

from .snapshot import FreeCompositeBuilder, verify_free_composite
from .sources import AlpacaCredentials, UrllibFreeHTTPClient

app = typer.Typer(
    no_args_is_help=True,
    help="Build and verify content-addressed free-source US-listed snapshots.",
)


def _load_environment() -> None:
    path = Path.cwd() / ".env"
    if path.is_file():
        load_dotenv(path, override=False)


def _credentials() -> AlpacaCredentials | None:
    key_id = os.environ.get("VED_ALPACA_API_KEY_ID", "").strip()
    secret = os.environ.get("VED_ALPACA_API_SECRET_KEY", "").strip()
    if bool(key_id) != bool(secret):
        raise typer.BadParameter("both Alpaca credential variables must be configured")
    return AlpacaCredentials(key_id, secret) if key_id else None


def _date(value: str | None, *, option: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise typer.BadParameter(f"{option} must use YYYY-MM-DD") from error


@app.command()
def preflight(
    require_bars: Annotated[
        bool,
        typer.Option(help="Fail unless free Alpaca IEX credentials are configured."),
    ] = False,
) -> None:
    """Report local configuration without downloading source data."""

    _load_environment()
    sec_ready = bool(os.environ.get("VED_SEC_USER_AGENT", "").strip())
    bars_ready = _credentials() is not None
    result = {
        "schema_version": "1",
        "nasdaq_directory": "ready",
        "sec_crosswalk": "ready" if sec_ready else "configure_VED_SEC_USER_AGENT",
        "alpaca_iex_bars": "ready" if bars_ready else "configure_free_Alpaca_keys",
        "ready": bars_ready if require_bars else True,
    }
    typer.echo(json.dumps(result, indent=2, sort_keys=True))
    if not result["ready"]:
        raise typer.Exit(2)


@app.command()
def snapshot(
    output: Annotated[Path, typer.Option(help="New output directory outside a Git worktree.")],
    symbol: Annotated[
        list[str] | None,
        typer.Option("--symbol", help="Ticker to include; repeat for multiple tickers."),
    ] = None,
    max_instruments: Annotated[
        int | None,
        typer.Option(min=1, help="Deterministic directory prefix size."),
    ] = None,
    start: Annotated[str | None, typer.Option(help="First daily bar date (YYYY-MM-DD).")] = None,
    end: Annotated[str | None, typer.Option(help="Last daily bar date (YYYY-MM-DD).")] = None,
) -> None:
    """Download, archive, normalize, and verify one immutable snapshot."""

    _load_environment()
    credentials = _credentials()
    result = FreeCompositeBuilder(UrllibFreeHTTPClient()).build(
        output,
        requested_symbols=tuple(symbol or ()),
        maximum_instruments=max_instruments,
        start_date=_date(start, option="--start"),
        end_date=_date(end, option="--end"),
        sec_user_agent=os.environ.get("VED_SEC_USER_AGENT", ""),
        alpaca_credentials=credentials,
        alpaca_feed="iex",
    )
    typer.echo(result.manifest.model_dump_json(indent=2))


@app.command()
def verify(
    root: Annotated[Path, typer.Argument(help="Snapshot directory containing manifest.json.")],
) -> None:
    """Rebuild normalized artifacts from archived bytes and verify every hash."""

    manifest = verify_free_composite(root)
    typer.echo(manifest.model_dump_json(indent=2))


def main() -> None:
    app()
