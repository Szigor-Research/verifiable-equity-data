from __future__ import annotations

import csv
import hashlib
import io
import re
import shutil
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

from .core import as_utc, canonical_json, utc_now
from .models import (
    FREE_COMPOSITE_UNIVERSE,
    CapabilityStatus,
    DatasetFile,
    FreeCapabilityAssessment,
    FreeCompositeManifest,
    FreeDataCapability,
    FreeSourceRetrieval,
)
from .normalized import (
    BAR_COLUMNS,
    CORPORATE_ACTION_COLUMNS,
    INSTRUMENT_COLUMNS,
    MEMBERSHIP_COLUMNS,
    load_normalized_bars,
    load_normalized_corporate_actions,
    load_normalized_instruments,
    load_normalized_memberships,
)
from .sources import (
    ALPACA_TERMS_URL,
    NASDAQ_OTHER_URL,
    NASDAQ_PRIMARY_URL,
    NASDAQ_TERMS_URL,
    SEC_TERMS_URL,
    SEC_TICKER_EXCHANGE_URL,
    AlpacaBar,
    AlpacaCredentials,
    DirectorySecurity,
    FreeHTTPClient,
    HTTPPayload,
    SECIssuer,
    fetch_alpaca_daily_bars,
    merge_nasdaq_directories,
    parse_alpaca_bars,
    parse_nasdaq_directory_date,
    parse_nasdaq_other,
    parse_nasdaq_primary,
    parse_sec_ticker_exchange,
)

CONTACT_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
RESERVED_CONTACT_DOMAINS = {"example.com", "example.net", "example.org", "localhost"}

SECURITY_DIRECTORY_COLUMNS = (
    "instrument_id",
    "symbol",
    "security_name",
    "primary_exchange",
    "asset_class",
    "financial_status",
    "source_role",
    "sec_cik",
    "sec_name",
    "sec_exchange",
    "crosswalk_status",
    "snapshot_date",
    "captured_at",
)
ARTIFACT_PATHS = {
    "free_source_coverage": "quality/source_coverage.json",
    "normalized_corporate_actions": "normalized/corporate_actions.csv",
    "normalized_execution_bars": "normalized/execution_bars.csv",
    "normalized_feature_bars": "normalized/feature_bars.csv",
    "normalized_instruments": "normalized/instruments.csv",
    "normalized_memberships": "normalized/memberships.csv",
    "security_directory": "normalized/security_directory.csv",
}


@dataclass(frozen=True)
class FreeCompositeBuildResult:
    root: Path
    manifest: FreeCompositeManifest


@dataclass(frozen=True)
class _RenderedArtifact:
    role: str
    path: str
    content: bytes
    row_count: int


def _sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _inside_git_worktree(path: Path) -> bool:
    return any((parent / ".git").exists() for parent in (path, *path.parents))


def _csv_bytes(columns: tuple[str, ...], rows: Sequence[Mapping[str, str]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def _json_bytes(value: object) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


def _source_details(role: str) -> tuple[str, str, str]:
    if role.startswith("nasdaq_"):
        return "nasdaq_trader", NASDAQ_TERMS_URL, ".txt"
    if role == "sec_ticker_exchange":
        return "sec", SEC_TERMS_URL, ".json"
    if role.startswith("alpaca_"):
        return "alpaca", ALPACA_TERMS_URL, ".json"
    raise ValueError(f"unsupported free source role: {role}")


def _archive_retrieval(staging: Path, *, role: str, payload: HTTPPayload) -> FreeSourceRetrieval:
    source_name, terms_url, suffix = _source_details(role)
    digest = _sha256_bytes(payload.content)
    relative = Path("source") / f"{role}-{digest}{suffix}"
    target = staging / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload.content)
    if _sha256_file(target) != digest:
        raise ValueError("free source changed while being archived")
    return FreeSourceRetrieval(
        source_name=source_name,
        role=role,
        requested_url=payload.requested_url,
        response_url=payload.response_url,
        terms_url=terms_url,
        retrieved_at=as_utc(payload.retrieved_at),
        content_type=payload.content_type,
        etag=payload.etag,
        last_modified=payload.last_modified,
        path=relative.as_posix(),
        sha256=digest,
        byte_count=len(payload.content),
    )


def _validate_sec_user_agent(user_agent: str) -> str:
    normalized = user_agent.strip()
    email = CONTACT_EMAIL.search(normalized)
    domain = email.group(1).lower() if email else ""
    if (
        email is None
        or domain in RESERVED_CONTACT_DOMAINS
        or domain.endswith((".example", ".invalid", ".localhost", ".test"))
    ):
        raise ValueError("SEC user agent must contain a real contact email")
    return normalized


def _select_securities(
    directory: Sequence[DirectorySecurity],
    *,
    requested_symbols: Sequence[str],
    maximum_instruments: int | None,
) -> tuple[DirectorySecurity, ...]:
    if maximum_instruments is not None and maximum_instruments <= 0:
        raise ValueError("free snapshot maximum instrument count must be positive")
    requested = tuple(sorted({item.strip().upper() for item in requested_symbols}))
    if any(not item for item in requested):
        raise ValueError("free snapshot requested symbols cannot be empty")
    if len(requested) != len(tuple(requested_symbols)):
        raise ValueError("free snapshot requested symbols must be unique")
    if requested and maximum_instruments is not None:
        raise ValueError("free snapshot symbol selection cannot use a maximum count")
    by_symbol = {item.symbol: item for item in directory}
    if requested:
        missing = sorted(set(requested) - set(by_symbol))
        if missing:
            raise ValueError(f"free security directory is missing requested symbols: {missing}")
        selected = tuple(by_symbol[symbol] for symbol in requested)
    else:
        selected = tuple(sorted(directory))
        if maximum_instruments is not None:
            selected = selected[:maximum_instruments]
    if not selected:
        raise ValueError("free snapshot selected no securities")
    return selected


def _exchange_key(value: str) -> str:
    return "".join(character for character in value.upper() if character.isalnum())


def _instrument_identity(
    security: DirectorySecurity,
    issuer: SECIssuer | None,
    *,
    schema_version: str,
) -> tuple[str, str]:
    identifier = f"FREE-DIRECTORY:{_exchange_key(security.primary_exchange)}:{security.symbol}"
    if issuer is None:
        return identifier, "missing"
    if _exchange_key(issuer.exchange) != _exchange_key(security.primary_exchange):
        return identifier, "exchange_mismatch"
    if schema_version == "1":
        return f"FREE-SEC:{issuer.cik}:{security.symbol}", "matched"
    return identifier, "matched"


def _merge_page_bars(
    retrievals: Sequence[FreeSourceRetrieval],
    contents: Mapping[str, bytes],
    *,
    prefix: str,
    start_date: date,
    end_date: date,
) -> tuple[AlpacaBar, ...]:
    values: list[AlpacaBar] = []
    for retrieval in retrievals:
        if retrieval.role.startswith(prefix):
            parsed, _ = parse_alpaca_bars(
                contents[retrieval.path],
                retrieved_at=retrieval.retrieved_at,
                start_date=start_date,
                end_date=end_date,
            )
            values.extend(parsed)
    keys = [(item.symbol, item.event_ts) for item in values]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{prefix} source pages contain duplicate bars")
    return tuple(sorted(values))


def _coverage(
    *,
    has_sec: bool,
    has_bars: bool,
) -> tuple[FreeCapabilityAssessment, ...]:
    values = {
        FreeDataCapability.CURRENT_SECURITY_DIRECTORY: FreeCapabilityAssessment(
            capability=FreeDataCapability.CURRENT_SECURITY_DIRECTORY,
            status=CapabilityStatus.OBSERVED,
            sources=("nasdaq_trader",),
            detail="Official current Nasdaq Trader listed-security files were archived.",
        ),
        FreeDataCapability.ISSUER_CROSSWALK: FreeCapabilityAssessment(
            capability=FreeDataCapability.ISSUER_CROSSWALK,
            status=CapabilityStatus.PARTIAL if has_sec else CapabilityStatus.NOT_REQUESTED,
            sources=("sec",) if has_sec else (),
            detail=(
                "SEC ticker and exchange rows provide current issuer-level CIK links only."
                if has_sec
                else "Set VED_SEC_USER_AGENT to archive the free SEC ticker crosswalk."
            ),
        ),
        FreeDataCapability.RAW_DAILY_BARS: FreeCapabilityAssessment(
            capability=FreeDataCapability.RAW_DAILY_BARS,
            status=CapabilityStatus.PARTIAL if has_bars else CapabilityStatus.NOT_REQUESTED,
            sources=("alpaca_iex",) if has_bars else (),
            detail=(
                "Archived Alpaca raw daily IEX-feed bars; historical first-known latency "
                "is retrieval time."
                if has_bars
                else "Configure free Alpaca credentials and request a completed date range."
            ),
        ),
        FreeDataCapability.ADJUSTED_DAILY_BARS: FreeCapabilityAssessment(
            capability=FreeDataCapability.ADJUSTED_DAILY_BARS,
            status=CapabilityStatus.PARTIAL if has_bars else CapabilityStatus.NOT_REQUESTED,
            sources=("alpaca_iex",) if has_bars else (),
            detail=(
                "Archived Alpaca all-adjustment bars; this project has not accepted adjustment "
                "semantics as investment evidence."
                if has_bars
                else "Configure free Alpaca credentials and request a completed date range."
            ),
        ),
        FreeDataCapability.HISTORICAL_MEMBERSHIP: FreeCapabilityAssessment(
            capability=FreeDataCapability.HISTORICAL_MEMBERSHIP,
            status=CapabilityStatus.UNAVAILABLE,
            detail=(
                "Only membership observed on this capture date is known; no history is backfilled."
            ),
        ),
        FreeDataCapability.STABLE_INSTRUMENT_HISTORY: FreeCapabilityAssessment(
            capability=FreeDataCapability.STABLE_INSTRUMENT_HISTORY,
            status=CapabilityStatus.PARTIAL if has_sec else CapabilityStatus.UNAVAILABLE,
            sources=("nasdaq_trader", "sec") if has_sec else ("nasdaq_trader",),
            detail=(
                "Current symbols and optional issuer CIKs do not identify share classes "
                "through symbol changes."
            ),
        ),
        FreeDataCapability.CORPORATE_ACTIONS: FreeCapabilityAssessment(
            capability=FreeDataCapability.CORPORATE_ACTIONS,
            status=CapabilityStatus.UNAVAILABLE,
            detail=(
                "No exact, source-accepted split, dividend, symbol-change, and delisting "
                "event set is present."
            ),
        ),
        FreeDataCapability.DELISTING_TERMINAL_VALUES: FreeCapabilityAssessment(
            capability=FreeDataCapability.DELISTING_TERMINAL_VALUES,
            status=CapabilityStatus.UNAVAILABLE,
            detail=(
                "Explicit delisting terminal values are not available from the selected "
                "free sources."
            ),
        ),
        FreeDataCapability.REVISION_HISTORY: FreeCapabilityAssessment(
            capability=FreeDataCapability.REVISION_HISTORY,
            status=CapabilityStatus.PARTIAL,
            sources=("verifiable_snapshot_archive",),
            detail=(
                "Immutable snapshots accumulate prospective revisions from the first "
                "scheduled capture onward."
            ),
        ),
        FreeDataCapability.CROSS_SOURCE_PRICE_VALIDATION: FreeCapabilityAssessment(
            capability=FreeDataCapability.CROSS_SOURCE_PRICE_VALIDATION,
            status=CapabilityStatus.UNAVAILABLE,
            detail=(
                "IBKR or another independent free entitlement must validate overlapping "
                "prices and actions."
            ),
        ),
    }
    return tuple(values[item] for item in sorted(FreeDataCapability, key=lambda item: item.value))


def _render(
    *,
    retrievals: Sequence[FreeSourceRetrieval],
    contents: Mapping[str, bytes],
    selected_symbols: Sequence[str],
    captured_at: datetime,
    directory_date: date,
    schema_version: str,
    start_date: date | None,
    end_date: date | None,
) -> tuple[tuple[_RenderedArtifact, ...], tuple[FreeCapabilityAssessment, ...], int]:
    by_role = {item.role: item for item in retrievals}
    primary = parse_nasdaq_primary(contents[by_role["nasdaq_primary_listed"].path])
    other = parse_nasdaq_other(contents[by_role["nasdaq_other_listed"].path])
    source_dates = {
        parse_nasdaq_directory_date(contents[by_role["nasdaq_primary_listed"].path]),
        parse_nasdaq_directory_date(contents[by_role["nasdaq_other_listed"].path]),
    }
    if schema_version == "2" and (len(source_dates) != 1 or source_dates != {directory_date}):
        raise ValueError("Nasdaq directory source dates are inconsistent")
    directory = merge_nasdaq_directories(primary, other)
    selected_by_symbol = {item.symbol: item for item in directory}
    selected = tuple(selected_by_symbol[symbol] for symbol in selected_symbols)

    sec_by_symbol: dict[str, SECIssuer] = {}
    if "sec_ticker_exchange" in by_role:
        sec_by_symbol = {
            item.symbol: item
            for item in parse_sec_ticker_exchange(contents[by_role["sec_ticker_exchange"].path])
        }
    capture = as_utc(captured_at)
    identity_available_at = (
        capture
        if schema_version == "1"
        else max(
            as_utc(item.retrieved_at)
            for item in retrievals
            if item.role.startswith("nasdaq_") or item.role == "sec_ticker_exchange"
        )
    )
    security_rows: list[dict[str, str]] = []
    instrument_rows: list[dict[str, str]] = []
    membership_rows: list[dict[str, str]] = []
    instrument_ids: dict[str, str] = {}
    crosswalk_count = 0
    for security in selected:
        issuer = sec_by_symbol.get(security.symbol)
        instrument_id, crosswalk_status = _instrument_identity(
            security,
            issuer,
            schema_version=schema_version,
        )
        if crosswalk_status == "matched":
            crosswalk_count += 1
        instrument_ids[security.symbol] = instrument_id
        asset_class = (
            "us_etf"
            if security.is_etf
            else ("us_equity" if schema_version == "1" else "us_listed_unclassified")
        )
        security_rows.append(
            {
                "instrument_id": instrument_id,
                "symbol": security.symbol,
                "security_name": security.security_name,
                "primary_exchange": security.primary_exchange,
                "asset_class": asset_class,
                "financial_status": security.financial_status,
                "source_role": security.source_role,
                "sec_cik": issuer.cik if issuer is not None else "",
                "sec_name": issuer.name if issuer is not None else "",
                "sec_exchange": issuer.exchange if issuer is not None else "",
                "crosswalk_status": crosswalk_status,
                "snapshot_date": directory_date.isoformat(),
                "captured_at": identity_available_at.isoformat(),
            }
        )
        instrument_rows.append(
            {
                "instrument_id": instrument_id,
                "symbol": security.symbol,
                "asset_class": asset_class,
                "primary_exchange": security.primary_exchange,
                "currency": "USD",
                "sector": "UNKNOWN",
                "valid_from": directory_date.isoformat(),
                "valid_to": "",
                "available_at": identity_available_at.isoformat(),
                "source": "verifiable_equity_data:nasdaq_sec_current",
            }
        )
        membership_rows.append(
            {
                "universe": FREE_COMPOSITE_UNIVERSE,
                "instrument_id": instrument_id,
                "valid_from": directory_date.isoformat(),
                "valid_to": "",
                "available_at": identity_available_at.isoformat(),
                "source": "verifiable_equity_data:observed_current_listing",
            }
        )

    has_bars = start_date is not None and end_date is not None
    feature_rows: list[dict[str, str]] = []
    execution_rows: list[dict[str, str]] = []
    if has_bars:
        assert start_date is not None and end_date is not None
        raw = _merge_page_bars(
            retrievals,
            contents,
            prefix="alpaca_raw_bars_",
            start_date=start_date,
            end_date=end_date,
        )
        adjusted = _merge_page_bars(
            retrievals,
            contents,
            prefix="alpaca_adjusted_bars_",
            start_date=start_date,
            end_date=end_date,
        )
        raw_keys = tuple((item.symbol, item.event_ts) for item in raw)
        adjusted_keys = tuple((item.symbol, item.event_ts) for item in adjusted)
        if not raw_keys or raw_keys != adjusted_keys:
            raise ValueError("free raw and adjusted bars are empty or not aligned")
        observed_symbols = {item.symbol for item in raw}
        missing = sorted(set(selected_symbols) - observed_symbols)
        if missing:
            raise ValueError(f"Alpaca bars are missing selected symbols: {missing}")

        def row(value: AlpacaBar, *, basis: str, source: str) -> dict[str, str]:
            return {
                "instrument_id": instrument_ids[value.symbol],
                "symbol": value.symbol,
                "timeframe": "1d",
                "event_ts": value.event_ts.isoformat(),
                "available_at": value.available_at.isoformat(),
                "open": format(value.open, "f"),
                "high": format(value.high, "f"),
                "low": format(value.low, "f"),
                "close": format(value.close, "f"),
                "volume": str(value.volume),
                "session": "regular",
                "price_basis": basis,
                "source": source,
            }

        execution_rows = [row(item, basis="raw", source="alpaca_iex:raw") for item in raw]
        feature_rows = [
            row(
                item,
                basis="total_return_adjusted",
                source="alpaca_iex:all_adjustments_unaccepted",
            )
            for item in adjusted
        ]

    coverage = _coverage(has_sec=bool(sec_by_symbol), has_bars=has_bars)
    rendered = [
        _RenderedArtifact(
            role="free_source_coverage",
            path=ARTIFACT_PATHS["free_source_coverage"],
            content=_json_bytes([item.model_dump(mode="json") for item in coverage]),
            row_count=len(coverage),
        ),
        _RenderedArtifact(
            role="normalized_corporate_actions",
            path=ARTIFACT_PATHS["normalized_corporate_actions"],
            content=_csv_bytes(CORPORATE_ACTION_COLUMNS, ()),
            row_count=0,
        ),
        _RenderedArtifact(
            role="normalized_instruments",
            path=ARTIFACT_PATHS["normalized_instruments"],
            content=_csv_bytes(INSTRUMENT_COLUMNS, instrument_rows),
            row_count=len(instrument_rows),
        ),
        _RenderedArtifact(
            role="normalized_memberships",
            path=ARTIFACT_PATHS["normalized_memberships"],
            content=_csv_bytes(MEMBERSHIP_COLUMNS, membership_rows),
            row_count=len(membership_rows),
        ),
        _RenderedArtifact(
            role="security_directory",
            path=ARTIFACT_PATHS["security_directory"],
            content=_csv_bytes(SECURITY_DIRECTORY_COLUMNS, security_rows),
            row_count=len(security_rows),
        ),
    ]
    if has_bars:
        rendered.extend(
            [
                _RenderedArtifact(
                    role="normalized_execution_bars",
                    path=ARTIFACT_PATHS["normalized_execution_bars"],
                    content=_csv_bytes(BAR_COLUMNS, execution_rows),
                    row_count=len(execution_rows),
                ),
                _RenderedArtifact(
                    role="normalized_feature_bars",
                    path=ARTIFACT_PATHS["normalized_feature_bars"],
                    content=_csv_bytes(BAR_COLUMNS, feature_rows),
                    row_count=len(feature_rows),
                ),
            ]
        )
    return tuple(sorted(rendered, key=lambda item: item.role)), coverage, crosswalk_count


class FreeCompositeBuilder:
    def __init__(
        self,
        client: FreeHTTPClient,
        *,
        clock: Callable[[], datetime] = utc_now,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.clock = clock
        self.sleeper = sleeper

    def _fetch_directory_pair(self) -> tuple[HTTPPayload, HTTPPayload, date]:
        for attempt in range(1, 4):
            primary = self.client.get(NASDAQ_PRIMARY_URL)
            other = self.client.get(NASDAQ_OTHER_URL)
            dates = {
                parse_nasdaq_directory_date(primary.content),
                parse_nasdaq_directory_date(other.content),
            }
            if len(dates) == 1:
                return primary, other, dates.pop()
            if attempt < 3:
                self.sleeper(float(attempt))
        raise ValueError("Nasdaq directory source dates remained inconsistent after retries")

    def build(
        self,
        output_root: Path,
        *,
        requested_symbols: Sequence[str] = (),
        maximum_instruments: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        sec_user_agent: str = "",
        alpaca_credentials: AlpacaCredentials | None = None,
        alpaca_feed: str = "iex",
    ) -> FreeCompositeBuildResult:
        output = output_root.expanduser().resolve()
        if output.exists():
            raise FileExistsError(f"free composite output already exists: {output}")
        if _inside_git_worktree(output):
            raise ValueError("free composite output must remain outside Git worktrees")
        if (start_date is None) != (end_date is None):
            raise ValueError("free composite start and end dates must be supplied together")
        if start_date is not None and alpaca_credentials is None:
            raise ValueError("free historical bars require configured Alpaca credentials")
        if start_date is None and alpaca_credentials is not None:
            raise ValueError("Alpaca credentials were supplied without a bar date range")

        primary_payload, other_payload, directory_date = self._fetch_directory_pair()
        directory = merge_nasdaq_directories(
            parse_nasdaq_primary(primary_payload.content),
            parse_nasdaq_other(other_payload.content),
        )
        selected = _select_securities(
            directory,
            requested_symbols=requested_symbols,
            maximum_instruments=maximum_instruments,
        )
        selected_symbols = tuple(item.symbol for item in selected)
        if start_date is not None and not requested_symbols and maximum_instruments is None:
            raise ValueError("free bar snapshots require explicit symbols or a bounded maximum")

        payloads: list[tuple[str, HTTPPayload]] = [
            ("nasdaq_other_listed", other_payload),
            ("nasdaq_primary_listed", primary_payload),
        ]
        if sec_user_agent.strip():
            user_agent = _validate_sec_user_agent(sec_user_agent)
            payloads.append(
                (
                    "sec_ticker_exchange",
                    self.client.get(
                        SEC_TICKER_EXCHANGE_URL,
                        headers={"User-Agent": user_agent},
                    ),
                )
            )
        if start_date is not None and end_date is not None:
            assert alpaca_credentials is not None
            raw = fetch_alpaca_daily_bars(
                self.client,
                credentials=alpaca_credentials,
                symbols=selected_symbols,
                start_date=start_date,
                end_date=end_date,
                adjustment="raw",
                feed=alpaca_feed,
            )
            adjusted = fetch_alpaca_daily_bars(
                self.client,
                credentials=alpaca_credentials,
                symbols=selected_symbols,
                start_date=start_date,
                end_date=end_date,
                adjustment="all",
                feed=alpaca_feed,
            )
            payloads.extend(
                (f"alpaca_raw_bars_{index:04d}", payload)
                for index, payload in enumerate(raw.pages, start=1)
            )
            payloads.extend(
                (f"alpaca_adjusted_bars_{index:04d}", payload)
                for index, payload in enumerate(adjusted.pages, start=1)
            )

        captured_at = max(as_utc(payload.retrieved_at) for _, payload in payloads)
        if directory_date > captured_at.date():
            raise ValueError("Nasdaq directory source date cannot follow capture")
        if end_date is not None and end_date > directory_date:
            raise ValueError("free composite bars cannot follow the observed directory date")
        created_at = as_utc(self.clock())
        if created_at < captured_at:
            raise ValueError("free composite build clock moved backwards")
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = output.parent / f".{output.name}.tmp-{uuid4().hex}"
        staging.mkdir()
        try:
            retrievals = tuple(
                sorted(
                    (
                        _archive_retrieval(staging, role=role, payload=payload)
                        for role, payload in payloads
                    ),
                    key=lambda item: item.role,
                )
            )
            contents = {item.path: (staging / item.path).read_bytes() for item in retrievals}
            rendered, coverage, crosswalk_count = _render(
                retrievals=retrievals,
                contents=contents,
                selected_symbols=selected_symbols,
                captured_at=captured_at,
                directory_date=directory_date,
                schema_version="2",
                start_date=start_date,
                end_date=end_date,
            )
            artifacts: list[DatasetFile] = []
            for item in rendered:
                target = staging / item.path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(item.content)
                artifacts.append(
                    DatasetFile(
                        role=item.role,
                        path=item.path,
                        sha256=_sha256_bytes(item.content),
                        byte_count=len(item.content),
                        row_count=item.row_count,
                    )
                )
            raw_bar_count = next(
                (item.row_count for item in artifacts if item.role == "normalized_execution_bars"),
                0,
            )
            adjusted_bar_count = next(
                (item.row_count for item in artifacts if item.role == "normalized_feature_bars"),
                0,
            )
            requested = tuple(sorted(item.strip().upper() for item in requested_symbols))
            draft = FreeCompositeManifest(
                schema_version="2",
                bundle_id="0" * 64,
                created_at=created_at,
                captured_at=captured_at,
                snapshot_date=captured_at.date(),
                directory_date=directory_date,
                requested_symbols=requested,
                selected_symbols=selected_symbols,
                start_date=start_date,
                end_date=end_date,
                security_count=len(selected_symbols),
                sec_crosswalk_count=crosswalk_count,
                raw_bar_count=raw_bar_count,
                adjusted_bar_count=adjusted_bar_count,
                source_retrievals=retrievals,
                artifacts=tuple(sorted(artifacts, key=lambda item: item.role)),
                coverage=coverage,
            )
            manifest = FreeCompositeManifest.model_validate(
                draft.model_dump() | {"bundle_id": draft.identity_hash()}
            )
            (staging / "manifest.json").write_text(
                manifest.model_dump_json(indent=2) + "\n",
                encoding="utf-8",
            )
            verify_free_composite(staging)
            if output.exists():
                raise FileExistsError(f"free composite output already exists: {output}")
            staging.replace(output)
            return FreeCompositeBuildResult(root=output, manifest=manifest)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise


def verify_free_composite(root: Path) -> FreeCompositeManifest:
    resolved = root.expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f"free composite root does not exist: {resolved}")
    manifest_path = resolved / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("free composite manifest is missing")
    manifest = FreeCompositeManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    if manifest.identity_hash() != manifest.bundle_id:
        raise ValueError("free composite identity hash mismatch")
    contents: dict[str, bytes] = {}
    for source in manifest.source_retrievals:
        path = (resolved / source.path).resolve()
        if not path.is_relative_to(resolved) or not path.is_file():
            raise ValueError(f"free source file is missing or escapes root: {source.path}")
        content = path.read_bytes()
        if len(content) != source.byte_count or _sha256_bytes(content) != source.sha256:
            raise ValueError(f"free source file checksum mismatch: {source.path}")
        contents[source.path] = content

    rendered, coverage, crosswalk_count = _render(
        retrievals=manifest.source_retrievals,
        contents=contents,
        selected_symbols=manifest.selected_symbols,
        captured_at=manifest.captured_at,
        directory_date=manifest.directory_date or manifest.snapshot_date,
        schema_version=manifest.schema_version,
        start_date=manifest.start_date,
        end_date=manifest.end_date,
    )
    if coverage != manifest.coverage:
        raise ValueError("free composite capability coverage cannot be reproduced")
    if crosswalk_count != manifest.sec_crosswalk_count:
        raise ValueError("free composite SEC crosswalk count cannot be reproduced")
    expected = {item.role: item for item in rendered}
    declared = {item.role: item for item in manifest.artifacts}
    if set(expected) != set(declared):
        raise ValueError("free composite artifact roles cannot be reproduced")
    for role, rendered_item in expected.items():
        descriptor = declared[role]
        path = (resolved / descriptor.path).resolve()
        if not path.is_relative_to(resolved) or not path.is_file():
            raise ValueError(
                f"free composite artifact is missing or escapes root: {descriptor.path}"
            )
        content = path.read_bytes()
        if (
            descriptor.path != rendered_item.path
            or descriptor.row_count != rendered_item.row_count
            or descriptor.byte_count != len(rendered_item.content)
            or descriptor.sha256 != _sha256_bytes(rendered_item.content)
            or content != rendered_item.content
        ):
            raise ValueError(f"free composite artifact cannot be reproduced: {role}")

    artifact_paths = {item.role: resolved / item.path for item in manifest.artifacts}
    instruments = load_normalized_instruments(artifact_paths["normalized_instruments"])
    memberships = load_normalized_memberships(artifact_paths["normalized_memberships"])
    actions = load_normalized_corporate_actions(artifact_paths["normalized_corporate_actions"])
    if len(instruments) != manifest.security_count or len(memberships) != manifest.security_count:
        raise ValueError("free composite normalized identity counts disagree")
    if actions:
        raise ValueError("free composite cannot claim unavailable corporate actions")
    if manifest.raw_bar_count:
        execution = load_normalized_bars(artifact_paths["normalized_execution_bars"])
        feature = load_normalized_bars(artifact_paths["normalized_feature_bars"])
        if len(execution) != manifest.raw_bar_count or len(feature) != manifest.adjusted_bar_count:
            raise ValueError("free composite normalized bar counts disagree")
    return manifest
