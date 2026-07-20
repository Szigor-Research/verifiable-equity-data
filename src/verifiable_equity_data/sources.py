from __future__ import annotations

import csv
import io
import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from email.message import Message
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from .core import as_utc, utc_now

NASDAQ_PRIMARY_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
NASDAQ_OTHER_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
NASDAQ_TERMS_URL = "https://www.nasdaqtrader.com/Trader.aspx?id=Disclaimer"
SEC_TICKER_EXCHANGE_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SEC_TERMS_URL = "https://www.sec.gov/about/privacy-information"
ALPACA_BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
ALPACA_TERMS_URL = "https://alpaca.markets/disclosures"

ALLOWED_FREE_SOURCE_HOSTS = {
    "data.alpaca.markets",
    "data.sec.gov",
    "nasdaqtrader.com",
    "sec.gov",
    "www.nasdaqtrader.com",
    "www.sec.gov",
}
NASDAQ_PRIMARY_COLUMNS = (
    "Symbol",
    "Security Name",
    "Market Category",
    "Test Issue",
    "Financial Status",
    "Round Lot Size",
    "ETF",
    "NextShares",
)
NASDAQ_OTHER_COLUMNS = (
    "ACT Symbol",
    "Security Name",
    "Exchange",
    "CQS Symbol",
    "ETF",
    "Round Lot Size",
    "Test Issue",
    "NASDAQ Symbol",
)
OTHER_EXCHANGES = {
    "A": "NYSE AMERICAN",
    "N": "NYSE",
    "P": "NYSE ARCA",
    "V": "IEX",
    "Z": "CBOE BZX",
}
ALPACA_ADJUSTMENTS = {"raw", "all"}
NASDAQ_CREATION_TIME = re.compile(r"^File Creation Time: (\d{8})\d{2}:\d{2}\|+")


@dataclass(frozen=True)
class HTTPPayload:
    requested_url: str
    response_url: str
    content: bytes
    content_type: str
    retrieved_at: datetime
    etag: str = ""
    last_modified: str = ""


class FreeHTTPClient:
    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> HTTPPayload:
        raise NotImplementedError


class UrllibFreeHTTPClient(FreeHTTPClient):
    def __init__(
        self,
        *,
        user_agent: str = "verifiable-equity-data/0.1",
        maximum_bytes: int = 50 * 1024 * 1024,
        timeout_seconds: float = 30,
        maximum_attempts: int = 3,
        clock: Callable[[], datetime] = utc_now,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not user_agent.strip() or maximum_bytes <= 0 or timeout_seconds <= 0:
            raise ValueError("invalid free HTTP client configuration")
        if maximum_attempts < 1 or maximum_attempts > 5:
            raise ValueError("free HTTP client attempts must be between one and five")
        self.user_agent = user_agent.strip()
        self.maximum_bytes = maximum_bytes
        self.timeout_seconds = timeout_seconds
        self.maximum_attempts = maximum_attempts
        self.clock = clock
        self.sleeper = sleeper

    @staticmethod
    def _validate_url(url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_FREE_SOURCE_HOSTS:
            raise ValueError("free source client rejected an unsupported URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("free source URLs cannot contain credentials")

    @staticmethod
    def _response_metadata(headers: Message | Mapping[str, str], field: str) -> str:
        value = headers.get(field, "")
        return str(value).strip()

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> HTTPPayload:
        self._validate_url(url)
        request_headers = {
            "Accept-Encoding": "identity",
            "User-Agent": self.user_agent,
            **dict(headers or {}),
        }
        last_error: Exception | None = None
        for attempt in range(1, self.maximum_attempts + 1):
            try:
                request = Request(url, headers=request_headers)
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    response_url = response.geturl()
                    self._validate_url(response_url)
                    length = response.headers.get("Content-Length")
                    if length is not None and int(length) > self.maximum_bytes:
                        raise ValueError("free source response exceeds configured size limit")
                    content = response.read(self.maximum_bytes + 1)
                    if len(content) > self.maximum_bytes:
                        raise ValueError("free source response exceeds configured size limit")
                    if not content:
                        raise ValueError("free source returned an empty response")
                    return HTTPPayload(
                        requested_url=url,
                        response_url=response_url,
                        content=content,
                        content_type=self._response_metadata(response.headers, "Content-Type")
                        or "application/octet-stream",
                        retrieved_at=as_utc(self.clock()),
                        etag=self._response_metadata(response.headers, "ETag"),
                        last_modified=self._response_metadata(response.headers, "Last-Modified"),
                    )
            except HTTPError as exc:
                last_error = exc
                retryable = exc.code == 429 or 500 <= exc.code < 600
                if not retryable or attempt == self.maximum_attempts:
                    break
                retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
                delay = float(retry_after) if retry_after.isdigit() else float(attempt)
                self.sleeper(min(delay, 10.0))
            except URLError as exc:
                last_error = exc
                if attempt == self.maximum_attempts:
                    break
                self.sleeper(float(attempt))
        error_name = type(last_error).__name__ if last_error is not None else "unknown error"
        raise RuntimeError(
            f"free source request failed after retries ({error_name})"
        ) from last_error


@dataclass(frozen=True, order=True)
class DirectorySecurity:
    symbol: str
    security_name: str
    primary_exchange: str
    is_etf: bool
    financial_status: str
    source_role: str


@dataclass(frozen=True, order=True)
class SECIssuer:
    symbol: str
    cik: str
    name: str
    exchange: str


@dataclass(frozen=True, order=True)
class AlpacaBar:
    symbol: str
    event_ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    available_at: datetime


@dataclass(frozen=True)
class AlpacaCredentials:
    key_id: str
    secret_key: str

    def __post_init__(self) -> None:
        if not self.key_id.strip() or not self.secret_key.strip():
            raise ValueError("Alpaca API credentials must be nonempty")
        if self.key_id != self.key_id.strip() or self.secret_key != self.secret_key.strip():
            raise ValueError("Alpaca API credentials cannot contain surrounding whitespace")


@dataclass(frozen=True)
class AlpacaBarsResult:
    adjustment: str
    feed: str
    pages: tuple[HTTPPayload, ...]
    bars: tuple[AlpacaBar, ...]


def _decode_text(content: bytes, *, source: str) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{source} response is not UTF-8") from exc


def _normalized_symbol(value: object, *, source: str) -> str:
    symbol = str(value).strip().upper()
    if not symbol or len(symbol) > 16 or any(character.isspace() for character in symbol):
        raise ValueError(f"{source} contains an invalid symbol")
    return symbol


def _pipe_rows(content: bytes, expected: tuple[str, ...], *, source: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(_decode_text(content, source=source)), delimiter="|")
    if tuple(reader.fieldnames or ()) != expected:
        raise ValueError(f"{source} directory columns changed")
    return [dict(row) for row in reader]


def parse_nasdaq_primary(content: bytes) -> tuple[DirectorySecurity, ...]:
    values: list[DirectorySecurity] = []
    for row in _pipe_rows(content, NASDAQ_PRIMARY_COLUMNS, source="Nasdaq primary"):
        raw_symbol = row["Symbol"].strip()
        if raw_symbol.startswith("File Creation Time:"):
            continue
        if row["Test Issue"].strip().upper() == "Y":
            continue
        etf = row["ETF"].strip().upper()
        if etf not in {"Y", "N"}:
            raise ValueError("Nasdaq primary directory contains an invalid ETF flag")
        security_name = row["Security Name"].strip()
        if not security_name:
            raise ValueError("Nasdaq primary directory contains an empty security name")
        values.append(
            DirectorySecurity(
                symbol=_normalized_symbol(raw_symbol, source="Nasdaq primary"),
                security_name=security_name,
                primary_exchange="NASDAQ",
                is_etf=etf == "Y",
                financial_status=row["Financial Status"].strip().upper() or "UNKNOWN",
                source_role="nasdaq_primary_listed",
            )
        )
    return _unique_directory(values)


def parse_nasdaq_other(content: bytes) -> tuple[DirectorySecurity, ...]:
    values: list[DirectorySecurity] = []
    for row in _pipe_rows(content, NASDAQ_OTHER_COLUMNS, source="Nasdaq other"):
        raw_symbol = row["ACT Symbol"].strip()
        if raw_symbol.startswith("File Creation Time:"):
            continue
        if row["Test Issue"].strip().upper() == "Y":
            continue
        exchange_code = row["Exchange"].strip().upper()
        if exchange_code not in OTHER_EXCHANGES:
            raise ValueError("Nasdaq other directory contains an unknown exchange code")
        etf = row["ETF"].strip().upper()
        if etf not in {"Y", "N"}:
            raise ValueError("Nasdaq other directory contains an invalid ETF flag")
        security_name = row["Security Name"].strip()
        if not security_name:
            raise ValueError("Nasdaq other directory contains an empty security name")
        values.append(
            DirectorySecurity(
                symbol=_normalized_symbol(raw_symbol, source="Nasdaq other"),
                security_name=security_name,
                primary_exchange=OTHER_EXCHANGES[exchange_code],
                is_etf=etf == "Y",
                financial_status="NORMAL",
                source_role="nasdaq_other_listed",
            )
        )
    return _unique_directory(values)


def parse_nasdaq_directory_date(content: bytes) -> date:
    matches = [
        match
        for line in _decode_text(content, source="Nasdaq directory").splitlines()
        if (match := NASDAQ_CREATION_TIME.fullmatch(line.strip())) is not None
    ]
    if len(matches) != 1:
        raise ValueError("Nasdaq directory requires exactly one file-creation timestamp")
    try:
        return datetime.strptime(matches[0].group(1), "%m%d%Y").date()
    except ValueError as exc:
        raise ValueError("Nasdaq directory file-creation date is invalid") from exc


def _unique_directory(values: Sequence[DirectorySecurity]) -> tuple[DirectorySecurity, ...]:
    by_symbol: dict[str, DirectorySecurity] = {}
    for value in values:
        existing = by_symbol.get(value.symbol)
        if existing is not None and existing != value:
            raise ValueError(f"Nasdaq directory contains conflicting symbol {value.symbol}")
        by_symbol[value.symbol] = value
    if not by_symbol:
        raise ValueError("Nasdaq directory contains no eligible securities")
    return tuple(sorted(by_symbol.values()))


def merge_nasdaq_directories(
    primary: Sequence[DirectorySecurity],
    other: Sequence[DirectorySecurity],
) -> tuple[DirectorySecurity, ...]:
    return _unique_directory((*primary, *other))


def parse_sec_ticker_exchange(content: bytes) -> tuple[SECIssuer, ...]:
    try:
        payload = json.loads(_decode_text(content, source="SEC ticker exchange"))
    except json.JSONDecodeError as exc:
        raise ValueError("SEC ticker-exchange response is invalid JSON") from exc
    if not isinstance(payload, dict) or payload.get("fields") != [
        "cik",
        "name",
        "ticker",
        "exchange",
    ]:
        raise ValueError("SEC ticker-exchange schema changed")
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise ValueError("SEC ticker-exchange data must be a list")
    by_symbol: dict[str, SECIssuer] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("SEC ticker-exchange row is invalid")
        try:
            cik = f"{int(row[0]):010d}"
        except (TypeError, ValueError) as exc:
            raise ValueError("SEC ticker-exchange CIK is invalid") from exc
        if cik == "0000000000":
            raise ValueError("SEC ticker-exchange CIK must be positive")
        symbol = _normalized_symbol(row[2], source="SEC ticker exchange")
        name = "" if row[1] is None else str(row[1]).strip()
        exchange = "" if row[3] is None else str(row[3]).strip().upper()
        if not name:
            raise ValueError("SEC ticker-exchange issuer name cannot be empty")
        value = SECIssuer(symbol=symbol, cik=cik, name=name, exchange=exchange)
        existing = by_symbol.get(symbol)
        if existing is not None and existing != value:
            raise ValueError(f"SEC ticker-exchange contains conflicting symbol {symbol}")
        by_symbol[symbol] = value
    return tuple(sorted(by_symbol.values()))


def _decimal(value: object, *, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Alpaca bar {field} is not numeric") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"Alpaca bar {field} must be finite and positive")
    return result


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Alpaca bar timestamp must be a string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Alpaca bar timestamp is invalid") from exc
    return as_utc(parsed)


def parse_alpaca_bars(
    content: bytes,
    *,
    retrieved_at: datetime,
    start_date: date,
    end_date: date,
) -> tuple[tuple[AlpacaBar, ...], str | None]:
    try:
        payload = json.loads(_decode_text(content, source="Alpaca bars"))
    except json.JSONDecodeError as exc:
        raise ValueError("Alpaca bars response is invalid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("Alpaca bars response must be an object")
    if "message" in payload and "bars" not in payload:
        raise RuntimeError("Alpaca rejected the historical bars request")
    groups = payload.get("bars")
    if not isinstance(groups, dict):
        raise ValueError("Alpaca bars response is missing grouped bars")
    values: list[AlpacaBar] = []
    seen: set[tuple[str, datetime]] = set()
    available_at = as_utc(retrieved_at)
    for raw_symbol, rows in groups.items():
        symbol = _normalized_symbol(raw_symbol, source="Alpaca bars")
        if not isinstance(rows, list):
            raise ValueError("Alpaca symbol bars must be a list")
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("Alpaca bar must be an object")
            event_ts = _timestamp(row.get("t"))
            if not start_date <= event_ts.date() <= end_date:
                raise ValueError("Alpaca returned a bar outside the requested date range")
            open_value = _decimal(row.get("o"), field="open")
            high_value = _decimal(row.get("h"), field="high")
            low_value = _decimal(row.get("l"), field="low")
            close_value = _decimal(row.get("c"), field="close")
            if high_value < max(open_value, low_value, close_value):
                raise ValueError("Alpaca bar high is inconsistent")
            if low_value > min(open_value, high_value, close_value):
                raise ValueError("Alpaca bar low is inconsistent")
            raw_volume = row.get("v")
            if raw_volume is None or isinstance(raw_volume, bool):
                raise ValueError("Alpaca bar volume is invalid")
            try:
                volume = int(raw_volume)
            except (TypeError, ValueError) as exc:
                raise ValueError("Alpaca bar volume is invalid") from exc
            if volume < 0 or Decimal(str(raw_volume)) != Decimal(volume):
                raise ValueError("Alpaca bar volume must be a non-negative integer")
            key = (symbol, event_ts)
            if key in seen:
                raise ValueError("Alpaca response contains duplicate bars")
            seen.add(key)
            values.append(
                AlpacaBar(
                    symbol=symbol,
                    event_ts=event_ts,
                    open=open_value,
                    high=high_value,
                    low=low_value,
                    close=close_value,
                    volume=volume,
                    available_at=available_at,
                )
            )
    token = payload.get("next_page_token")
    if token is not None and (not isinstance(token, str) or not token.strip()):
        raise ValueError("Alpaca next-page token is invalid")
    return tuple(sorted(values)), token


def fetch_alpaca_daily_bars(
    client: FreeHTTPClient,
    *,
    credentials: AlpacaCredentials,
    symbols: Sequence[str],
    start_date: date,
    end_date: date,
    adjustment: str,
    feed: str = "iex",
) -> AlpacaBarsResult:
    if adjustment not in ALPACA_ADJUSTMENTS:
        raise ValueError("unsupported Alpaca adjustment")
    if start_date > end_date:
        raise ValueError("Alpaca bar date range is invalid")
    normalized_symbols = tuple(
        sorted({_normalized_symbol(item, source="Alpaca") for item in symbols})
    )
    if not normalized_symbols:
        raise ValueError("Alpaca bar request requires at least one symbol")
    normalized_feed = feed.strip().lower()
    if normalized_feed != "iex":
        raise ValueError("free snapshots currently require the free IEX feed from Alpaca")
    headers = {
        "APCA-API-KEY-ID": credentials.key_id,
        "APCA-API-SECRET-KEY": credentials.secret_key,
    }
    pages: list[HTTPPayload] = []
    bars: list[AlpacaBar] = []
    for offset in range(0, len(normalized_symbols), 100):
        batch = normalized_symbols[offset : offset + 100]
        token: str | None = None
        seen_tokens: set[str] = set()
        while True:
            query: dict[str, str | int] = {
                "adjustment": adjustment,
                "end": datetime.combine(
                    end_date + timedelta(days=1), datetime.min.time(), UTC
                ).isoformat(),
                "feed": normalized_feed,
                "limit": 10000,
                "sort": "asc",
                "start": datetime.combine(start_date, datetime.min.time(), UTC).isoformat(),
                "symbols": ",".join(batch),
                "timeframe": "1Day",
            }
            if token is not None:
                query["page_token"] = token
            url = f"{ALPACA_BARS_URL}?{urlencode(query)}"
            response = client.get(url, headers=headers)
            parsed, next_token = parse_alpaca_bars(
                response.content,
                retrieved_at=response.retrieved_at,
                start_date=start_date,
                end_date=end_date,
            )
            pages.append(response)
            bars.extend(parsed)
            if next_token is None:
                break
            if next_token in seen_tokens:
                raise ValueError("Alpaca pagination token repeated")
            seen_tokens.add(next_token)
            token = next_token
    keys = [(item.symbol, item.event_ts) for item in bars]
    if len(keys) != len(set(keys)):
        raise ValueError("Alpaca pages contain duplicate bars")
    return AlpacaBarsResult(
        adjustment=adjustment,
        feed=normalized_feed,
        pages=tuple(pages),
        bars=tuple(sorted(bars)),
    )
