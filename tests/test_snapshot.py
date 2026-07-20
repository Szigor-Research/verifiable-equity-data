from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from conftest import NASDAQ_OTHER, NASDAQ_PRIMARY, NOW, SEC_CROSSWALK

from verifiable_equity_data.snapshot import FreeCompositeBuilder, verify_free_composite
from verifiable_equity_data.sources import (
    NASDAQ_OTHER_URL,
    NASDAQ_PRIMARY_URL,
    SEC_TICKER_EXCHANGE_URL,
    AlpacaCredentials,
    FreeHTTPClient,
    HTTPPayload,
)


class FakeClient(FreeHTTPClient):
    def __init__(self, *, misalign_adjusted: bool = False) -> None:
        self.misalign_adjusted = misalign_adjusted
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(self, url: str, *, headers=None) -> HTTPPayload:
        self.calls.append((url, dict(headers or {})))
        if url == NASDAQ_PRIMARY_URL:
            content, content_type = NASDAQ_PRIMARY, "text/plain"
        elif url == NASDAQ_OTHER_URL:
            content, content_type = NASDAQ_OTHER, "text/plain"
        elif url == SEC_TICKER_EXCHANGE_URL:
            content, content_type = SEC_CROSSWALK, "application/json"
        else:
            adjustment = parse_qs(urlparse(url).query)["adjustment"][0]
            event = (
                "2026-07-13T04:00:00Z"
                if adjustment == "raw" or not self.misalign_adjusted
                else "2026-07-14T04:00:00Z"
            )
            multiplier = 1 if adjustment == "raw" else 2
            content = (
                '{"bars":{"ALFA":[{'
                f'"t":"{event}","o":{10 * multiplier},"h":{12 * multiplier},'
                f'"l":{9 * multiplier},"c":{11 * multiplier},"v":1000'
                '}]},"next_page_token":null}'
            ).encode()
            content_type = "application/json"
        return HTTPPayload(
            requested_url=url,
            response_url=url,
            content=content,
            content_type=content_type,
            retrieved_at=NOW,
            etag='"fixture"',
        )


def _build(client: FakeClient, output: Path):
    return FreeCompositeBuilder(client, clock=lambda: NOW).build(
        output,
        requested_symbols=("ALFA",),
        start_date=date(2026, 7, 13),
        end_date=date(2026, 7, 14),
        sec_user_agent="Verifiable Equity Data tests@szigor-research.org",
        alpaca_credentials=AlpacaCredentials("fixture-key", "fixture-secret"),
    )


def test_snapshot_is_reproducible_and_does_not_archive_credentials(tmp_path: Path) -> None:
    result = _build(FakeClient(), tmp_path / "snapshot")
    manifest = verify_free_composite(result.root)

    assert manifest.bundle_id == manifest.identity_hash()
    assert manifest.security_count == 1
    assert manifest.raw_bar_count == manifest.adjusted_bar_count == 1
    assert manifest.investment_evidence is False
    assert len(manifest.acceptance_blockers) == 4
    all_bytes = b"".join(path.read_bytes() for path in result.root.rglob("*") if path.is_file())
    assert b"fixture-key" not in all_bytes
    assert b"fixture-secret" not in all_bytes


def test_verifier_detects_source_artifact_and_manifest_tampering(tmp_path: Path) -> None:
    source = _build(FakeClient(), tmp_path / "source-tamper").root
    source_path = next((source / "source").iterdir())
    source_path.write_bytes(source_path.read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="source file checksum"):
        verify_free_composite(source)

    artifact = _build(FakeClient(), tmp_path / "artifact-tamper").root
    artifact_path = artifact / "normalized" / "instruments.csv"
    artifact_path.write_text(artifact_path.read_text() + "tampered\n")
    with pytest.raises(ValueError, match="cannot be reproduced"):
        verify_free_composite(artifact)

    identity = _build(FakeClient(), tmp_path / "identity-tamper").root
    manifest_path = identity / "manifest.json"
    payload = json.loads(manifest_path.read_text())
    payload["bundle_id"] = "0" * 64
    manifest_path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="identity hash"):
        verify_free_composite(identity)


def test_builder_rejects_unaligned_prices_and_git_outputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not aligned"):
        _build(FakeClient(misalign_adjusted=True), tmp_path / "misaligned")

    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="outside Git worktrees"):
        FreeCompositeBuilder(FakeClient(), clock=lambda: NOW).build(
            repository / "snapshot",
            maximum_instruments=1,
        )


def test_builder_preserves_retrieval_availability(tmp_path: Path) -> None:
    class TimedClient(FakeClient):
        def get(self, url: str, *, headers=None) -> HTTPPayload:
            response = super().get(url, headers=headers)
            retrieved = NOW + (timedelta(minutes=1) if "alpaca.markets" in url else timedelta())
            return HTTPPayload(
                requested_url=response.requested_url,
                response_url=response.response_url,
                content=response.content,
                content_type=response.content_type,
                retrieved_at=retrieved,
                etag=response.etag,
            )

    result = FreeCompositeBuilder(TimedClient(), clock=lambda: NOW + timedelta(minutes=2)).build(
        tmp_path / "timed",
        requested_symbols=("ALFA",),
        start_date=date(2026, 7, 13),
        end_date=date(2026, 7, 14),
        alpaca_credentials=AlpacaCredentials("key", "secret"),
    )
    assert result.manifest.captured_at == NOW + timedelta(minutes=1)
