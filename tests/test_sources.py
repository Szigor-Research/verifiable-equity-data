import json
from datetime import UTC, date, datetime
from email.message import Message
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse

import pytest

from verifiable_equity_data.sources import (
    ALPACA_BARS_URL,
    AlpacaCredentials,
    DirectorySecurity,
    FreeHTTPClient,
    HTTPPayload,
    UrllibFreeHTTPClient,
    fetch_alpaca_daily_bars,
    merge_nasdaq_directories,
    parse_alpaca_bars,
    parse_nasdaq_directory_date,
    parse_nasdaq_other,
    parse_nasdaq_primary,
    parse_sec_ticker_exchange,
)

NOW = datetime(2026, 7, 16, 10, tzinfo=UTC)
NASDAQ_PRIMARY = b"""Symbol|Security Name|Market Category|Test Issue|Financial Status|\
Round Lot Size|ETF|NextShares
ALFA|Alpha Inc Common Stock|Q|N|N|100|N|N
FUND|Example Exchange Traded Fund|G|N|N|100|Y|N
TEST|Test Security|Q|Y|N|100|N|N
File Creation Time: 0716202610:00|||||||
"""
NASDAQ_OTHER = b"""ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|\
Test Issue|NASDAQ Symbol
BETA|Beta Inc Common Stock|N|BETA|N|100|N|BETA
File Creation Time: 0716202610:00|||||||
"""
SEC_CROSSWALK = (
    b'{"fields":["cik","name","ticker","exchange"],"data":['
    b'[10,"Alpha Inc","ALFA","Nasdaq"],[20,"Beta Inc","BETA","NYSE"]]}'
)


class PagingClient(FreeHTTPClient):
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(self, url: str, *, headers=None) -> HTTPPayload:
        captured_headers = dict(headers or {})
        self.calls.append((url, captured_headers))
        query = parse_qs(urlparse(url).query)
        token = query.get("page_token", [None])[0]
        if token is None:
            content = (
                b'{"bars":{"ALFA":[{"t":"2026-07-13T04:00:00Z","o":10,'
                b'"h":12,"l":9,"c":11,"v":1000}]},"next_page_token":"next"}'
            )
        else:
            content = (
                b'{"bars":{"ALFA":[{"t":"2026-07-14T04:00:00Z","o":11,'
                b'"h":13,"l":10,"c":12,"v":1100}]},"next_page_token":null}'
            )
        return HTTPPayload(
            requested_url=url,
            response_url=url,
            content=content,
            content_type="application/json",
            retrieved_at=NOW,
        )


class FakeResponse:
    def __init__(
        self,
        content: bytes,
        *,
        url: str = "https://www.nasdaqtrader.com/response.txt",
        content_length: str | None = None,
    ) -> None:
        self.content = content
        self.url = url
        self.headers = Message()
        self.headers["Content-Type"] = "text/plain"
        self.headers["ETag"] = '"source-etag"'
        self.headers["Last-Modified"] = "Thu, 16 Jul 2026 10:00:00 GMT"
        if content_length is not None:
            self.headers["Content-Length"] = content_length

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def geturl(self) -> str:
        return self.url

    def read(self, _maximum: int) -> bytes:
        return self.content


def test_free_directory_and_sec_parsers_preserve_source_identity() -> None:
    primary = parse_nasdaq_primary(NASDAQ_PRIMARY)
    other = parse_nasdaq_other(NASDAQ_OTHER)
    directory = merge_nasdaq_directories(primary, other)
    issuers = parse_sec_ticker_exchange(SEC_CROSSWALK)

    assert [item.symbol for item in directory] == ["ALFA", "BETA", "FUND"]
    assert [item.symbol for item in primary] == ["ALFA", "FUND"]
    assert primary[1].is_etf
    assert other[0].primary_exchange == "NYSE"
    assert issuers[0].cik == "0000000010"
    assert parse_nasdaq_directory_date(NASDAQ_PRIMARY) == date(2026, 7, 16)


def test_alpaca_adapter_pages_without_putting_credentials_in_urls() -> None:
    client = PagingClient()
    result = fetch_alpaca_daily_bars(
        client,
        credentials=AlpacaCredentials("free-key", "free-secret"),
        symbols=("ALFA",),
        start_date=date(2026, 7, 13),
        end_date=date(2026, 7, 14),
        adjustment="raw",
    )

    assert len(result.pages) == 2
    assert [item.close for item in result.bars] == [11, 12]
    assert all(url.startswith(ALPACA_BARS_URL) for url, _ in client.calls)
    assert all("free-key" not in url and "free-secret" not in url for url, _ in client.calls)
    assert all(headers["APCA-API-KEY-ID"] == "free-key" for _, headers in client.calls)


def test_nasdaq_parser_rejects_schema_drift() -> None:
    changed = NASDAQ_PRIMARY.replace(b"NextShares", b"Unexpected")

    with pytest.raises(ValueError, match="columns changed"):
        parse_nasdaq_primary(changed)


def test_free_http_client_captures_response_metadata(monkeypatch) -> None:
    response = FakeResponse(b"source", content_length="6")
    monkeypatch.setattr(
        "verifiable_equity_data.sources.urlopen", lambda *_args, **_kwargs: response
    )
    client = UrllibFreeHTTPClient(clock=lambda: NOW)

    payload = client.get("https://www.nasdaqtrader.com/source.txt")

    assert payload.content == b"source"
    assert payload.retrieved_at == NOW
    assert payload.etag == '"source-etag"'
    assert payload.last_modified.startswith("Thu")


def test_free_http_client_retries_rate_limit_and_network_errors(monkeypatch) -> None:
    retry_headers = Message()
    retry_headers["Retry-After"] = "0"
    responses = [
        HTTPError(
            "https://www.nasdaqtrader.com/source.txt",
            429,
            "limited",
            retry_headers,
            None,
        ),
        FakeResponse(b"ready"),
    ]
    sleeps: list[float] = []

    def rate_limited(*_args, **_kwargs):
        value = responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr("verifiable_equity_data.sources.urlopen", rate_limited)
    client = UrllibFreeHTTPClient(clock=lambda: NOW, sleeper=sleeps.append)
    assert client.get("https://www.nasdaqtrader.com/source.txt").content == b"ready"
    assert sleeps == [0]

    monkeypatch.setattr(
        "verifiable_equity_data.sources.urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(URLError("offline")),
    )
    with pytest.raises(RuntimeError, match="failed after retries"):
        UrllibFreeHTTPClient(
            maximum_attempts=2,
            sleeper=sleeps.append,
        ).get("https://www.nasdaqtrader.com/source.txt")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"user_agent": ""}, "invalid"),
        ({"maximum_bytes": 0}, "invalid"),
        ({"maximum_attempts": 0}, "between one and five"),
    ],
)
def test_free_http_client_rejects_invalid_configuration(kwargs, message) -> None:
    with pytest.raises(ValueError, match=message):
        UrllibFreeHTTPClient(**kwargs)


def test_free_http_client_rejects_unsafe_redirects_and_oversized_data(monkeypatch) -> None:
    client = UrllibFreeHTTPClient(maximum_bytes=4, maximum_attempts=1)
    with pytest.raises(ValueError, match="unsupported URL"):
        client.get("http://www.nasdaqtrader.com/source.txt")
    with pytest.raises(ValueError, match="credentials"):
        client.get("https://user:pass@www.nasdaqtrader.com/source.txt")

    monkeypatch.setattr(
        "verifiable_equity_data.sources.urlopen",
        lambda *_args, **_kwargs: FakeResponse(b"five!", content_length="5"),
    )
    with pytest.raises(ValueError, match="size limit"):
        client.get("https://www.nasdaqtrader.com/source.txt")

    monkeypatch.setattr(
        "verifiable_equity_data.sources.urlopen",
        lambda *_args, **_kwargs: FakeResponse(b"five!"),
    )
    with pytest.raises(ValueError, match="size limit"):
        client.get("https://www.nasdaqtrader.com/source.txt")

    monkeypatch.setattr(
        "verifiable_equity_data.sources.urlopen",
        lambda *_args, **_kwargs: FakeResponse(b"ok", url="https://evil.invalid/redirect"),
    )
    with pytest.raises(ValueError, match="unsupported URL"):
        client.get("https://www.nasdaqtrader.com/source.txt")

    monkeypatch.setattr(
        "verifiable_equity_data.sources.urlopen",
        lambda *_args, **_kwargs: FakeResponse(b""),
    )
    with pytest.raises(ValueError, match="empty response"):
        client.get("https://www.nasdaqtrader.com/source.txt")


def test_free_http_client_reports_nonretryable_http_error(monkeypatch) -> None:
    monkeypatch.setattr(
        "verifiable_equity_data.sources.urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            HTTPError(
                "https://www.nasdaqtrader.com/source.txt",
                404,
                "missing",
                Message(),
                None,
            )
        ),
    )
    with pytest.raises(RuntimeError, match="HTTPError"):
        UrllibFreeHTTPClient(maximum_attempts=1).get("https://www.nasdaqtrader.com/source.txt")
    with pytest.raises(NotImplementedError):
        FreeHTTPClient().get("https://www.nasdaqtrader.com/source.txt")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"not-json", "invalid JSON"),
        (b'{"message":"forbidden"}', "rejected"),
        (b'{"bars":[]}', "grouped bars"),
        (
            b'{"bars":{"ALFA":[{"t":"2026-07-13T04:00:00Z","o":10,"h":8,"l":9,"c":11,"v":1000}]}}',
            "high is inconsistent",
        ),
        (b'{"bars":{},"next_page_token":7}', "token is invalid"),
    ],
)
def test_alpaca_parser_rejects_malformed_responses(content, message) -> None:
    with pytest.raises((ValueError, RuntimeError), match=message):
        parse_alpaca_bars(
            content,
            retrieved_at=NOW,
            start_date=date(2026, 7, 13),
            end_date=date(2026, 7, 14),
        )


def test_alpaca_adapter_rejects_invalid_requests() -> None:
    client = PagingClient()
    credentials = AlpacaCredentials("key", "secret")
    with pytest.raises(ValueError, match="unsupported Alpaca adjustment"):
        fetch_alpaca_daily_bars(
            client,
            credentials=credentials,
            symbols=("ALFA",),
            start_date=date(2026, 7, 13),
            end_date=date(2026, 7, 14),
            adjustment="split",
        )
    with pytest.raises(ValueError, match="at least one symbol"):
        fetch_alpaca_daily_bars(
            client,
            credentials=credentials,
            symbols=(),
            start_date=date(2026, 7, 13),
            end_date=date(2026, 7, 14),
            adjustment="raw",
        )
    with pytest.raises(ValueError, match="free IEX"):
        fetch_alpaca_daily_bars(
            client,
            credentials=credentials,
            symbols=("ALFA",),
            start_date=date(2026, 7, 13),
            end_date=date(2026, 7, 14),
            adjustment="raw",
            feed="sip",
        )
    with pytest.raises(ValueError, match="nonempty"):
        AlpacaCredentials("", "secret")
    with pytest.raises(ValueError, match="surrounding whitespace"):
        AlpacaCredentials(" key", "secret")
    with pytest.raises(ValueError, match="date range"):
        fetch_alpaca_daily_bars(
            client,
            credentials=credentials,
            symbols=("ALFA",),
            start_date=date(2026, 7, 14),
            end_date=date(2026, 7, 13),
            adjustment="raw",
        )


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"\xff", "not UTF-8"),
        (NASDAQ_PRIMARY.replace(b"|100|N|N\n", b"|100|X|N\n", 1), "ETF flag"),
        (NASDAQ_PRIMARY.replace(b"Alpha Inc Common Stock", b""), "security name"),
        (
            NASDAQ_OTHER.replace(b"|N|BETA|N|", b"|X|BETA|N|"),
            "exchange code",
        ),
        (NASDAQ_OTHER.replace(b"|BETA|N|100|", b"|BETA|X|100|"), "ETF flag"),
        (NASDAQ_OTHER.replace(b"Beta Inc Common Stock", b""), "security name"),
    ],
)
def test_free_directory_parsers_reject_invalid_values(content, message) -> None:
    parser = parse_nasdaq_primary if b"Market Category" in content else parse_nasdaq_other
    with pytest.raises(ValueError, match=message):
        parser(content)


def test_free_directory_rejects_empty_and_conflicting_symbols() -> None:
    header, footer = NASDAQ_PRIMARY.splitlines()[0], NASDAQ_PRIMARY.splitlines()[-1]
    with pytest.raises(ValueError, match="no eligible securities"):
        parse_nasdaq_primary(b"\n".join((header, footer, b"")))
    primary = parse_nasdaq_primary(NASDAQ_PRIMARY)
    conflict = DirectorySecurity(
        symbol="ALFA",
        security_name="Different Security",
        primary_exchange="NYSE",
        is_etf=False,
        financial_status="NORMAL",
        source_role="nasdaq_other_listed",
    )
    with pytest.raises(ValueError, match="conflicting symbol"):
        merge_nasdaq_directories(primary, (conflict,))
    with pytest.raises(ValueError, match="invalid symbol"):
        parse_nasdaq_primary(NASDAQ_PRIMARY.replace(b"ALFA", b"BAD SYMBOL", 1))
    with pytest.raises(ValueError, match="file-creation timestamp"):
        parse_nasdaq_directory_date(NASDAQ_PRIMARY.replace(b"File Creation Time", b"Missing"))
    with pytest.raises(ValueError, match="date is invalid"):
        parse_nasdaq_directory_date(NASDAQ_PRIMARY.replace(b"07162026", b"13322026"))


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"not-json", "invalid JSON"),
        (b'{"fields":[],"data":[]}', "schema changed"),
        (
            b'{"fields":["cik","name","ticker","exchange"],"data":{}}',
            "must be a list",
        ),
        (
            b'{"fields":["cik","name","ticker","exchange"],"data":[[1]]}',
            "row is invalid",
        ),
        (
            b'{"fields":["cik","name","ticker","exchange"],"data":[["bad","Name","BAD","NYSE"]]}',
            "CIK is invalid",
        ),
        (
            b'{"fields":["cik","name","ticker","exchange"],"data":[[0,"Name","BAD","NYSE"]]}',
            "must be positive",
        ),
        (
            b'{"fields":["cik","name","ticker","exchange"],"data":[[1,"","BAD","NYSE"]]}',
            "cannot be empty",
        ),
    ],
)
def test_sec_crosswalk_rejects_invalid_rows(content, message) -> None:
    with pytest.raises(ValueError, match=message):
        parse_sec_ticker_exchange(content)


def test_sec_crosswalk_rejects_conflicting_duplicate_symbol() -> None:
    content = (
        b'{"fields":["cik","name","ticker","exchange"],"data":['
        b'[1,"First","DUP","NYSE"],[2,"Second","DUP","NYSE"]]}'
    )
    with pytest.raises(ValueError, match="conflicting symbol"):
        parse_sec_ticker_exchange(content)


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ('"t":7,"o":10,"h":12,"l":9,"c":11,"v":1000', "timestamp"),
        (
            '"t":"bad","o":10,"h":12,"l":9,"c":11,"v":1000',
            "timestamp is invalid",
        ),
        (
            '"t":"2026-07-12T04:00:00Z","o":10,"h":12,"l":9,"c":11,"v":1000',
            "outside the requested",
        ),
        (
            '"t":"2026-07-13T04:00:00Z","o":"bad","h":12,"l":9,"c":11,"v":1000',
            "not numeric",
        ),
        (
            '"t":"2026-07-13T04:00:00Z","o":0,"h":12,"l":9,"c":11,"v":1000',
            "finite and positive",
        ),
        (
            '"t":"2026-07-13T04:00:00Z","o":10,"h":14,"l":13,"c":11,"v":1000',
            "low is inconsistent",
        ),
        (
            '"t":"2026-07-13T04:00:00Z","o":10,"h":12,"l":9,"c":11,"v":true',
            "volume is invalid",
        ),
        (
            '"t":"2026-07-13T04:00:00Z","o":10,"h":12,"l":9,"c":11,"v":1.5',
            "non-negative integer",
        ),
    ],
)
def test_alpaca_parser_rejects_invalid_bar_fields(row, message) -> None:
    content = f'{{"bars":{{"ALFA":[{{{row}}}]}},"next_page_token":null}}'.encode()
    with pytest.raises(ValueError, match=message):
        parse_alpaca_bars(
            content,
            retrieved_at=NOW,
            start_date=date(2026, 7, 13),
            end_date=date(2026, 7, 14),
        )


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"[]", "must be an object"),
        (b'{"bars":{"ALFA":{}}}', "must be a list"),
        (b'{"bars":{"ALFA":[7]}}', "must be an object"),
        (
            b'{"bars":{"ALFA":[{"t":"2026-07-13T04:00:00Z","o":10,'
            b'"h":12,"l":9,"c":11,"v":"bad"}]}}',
            "volume is invalid",
        ),
        (
            b'{"bars":{"ALFA":['
            b'{"t":"2026-07-13T04:00:00Z","o":10,"h":12,"l":9,"c":11,"v":1},'
            b'{"t":"2026-07-13T04:00:00Z","o":10,"h":12,"l":9,"c":11,"v":1}'
            b"]}}",
            "duplicate bars",
        ),
    ],
)
def test_alpaca_parser_rejects_invalid_container_shapes(content, message) -> None:
    with pytest.raises(ValueError, match=message):
        parse_alpaca_bars(
            content,
            retrieved_at=NOW,
            start_date=date(2026, 7, 13),
            end_date=date(2026, 7, 14),
        )


class DuplicatePageClient(FreeHTTPClient):
    def __init__(self, *, repeat_token: bool) -> None:
        self.repeat_token = repeat_token
        self.calls = 0

    def get(self, url: str, *, headers=None) -> HTTPPayload:
        self.calls += 1
        token = "same" if self.repeat_token or self.calls == 1 else None
        content = (
            '{"bars":{"ALFA":[{"t":"2026-07-13T04:00:00Z",'
            '"o":10,"h":12,"l":9,"c":11,"v":1}]},'
            f'"next_page_token":{json.dumps(token)}}}'
        ).encode()
        return HTTPPayload(
            requested_url=url,
            response_url=url,
            content=content,
            content_type="application/json",
            retrieved_at=NOW,
        )


def test_alpaca_adapter_rejects_repeated_tokens_and_cross_page_duplicates() -> None:
    credentials = AlpacaCredentials("key", "secret")
    values = {"symbols": ("ALFA",), "start_date": date(2026, 7, 13), "end_date": date(2026, 7, 14)}
    with pytest.raises(ValueError, match="token repeated"):
        fetch_alpaca_daily_bars(
            DuplicatePageClient(repeat_token=True),
            credentials=credentials,
            adjustment="raw",
            **values,
        )
    with pytest.raises(ValueError, match="pages contain duplicate"):
        fetch_alpaca_daily_bars(
            DuplicatePageClient(repeat_token=False),
            credentials=credentials,
            adjustment="raw",
            **values,
        )
