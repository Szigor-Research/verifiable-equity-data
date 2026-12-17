![Fire in Stone / Verifiable Equity Data](fire-in-stone.png)

# Verifiable Equity Data

[![CI](https://github.com/Szigor-Research/verifiable-equity-data/actions/workflows/ci.yml/badge.svg)](https://github.com/Szigor-Research/verifiable-equity-data/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

Capture the US equity directory today. Rebuild it offline from the original responses,
even after the listings change.

`ved` records when each source was retrieved and hashes the source bytes and output files.
Verification checks that the archived responses reproduce the same tables byte for byte.
It cannot establish which securities were listed before your first capture.

## First snapshot

From the repository root, use **Python 3.12+** in a virtual environment. This example
downloads the current Nasdaq Trader directories without an account. Leave the optional
Alpaca variables unset and choose a new output directory outside any Git worktree.

```bash
python -m pip install -e .
ved preflight
ved snapshot --output ~/ved/directory-01
ved verify ~/ved/directory-01
```

Only `snapshot` contacts data providers. Run `verify` offline and compare its
`bundle_id` with the one printed during capture. See `quality/source_coverage.json`
for gaps in the data, including missing delisting values.

## What It Collects

| Capability | Source | Status |
| --- | --- | --- |
| Current US-listed directory | Nasdaq Trader symbol directories | Observed at capture time |
| Issuer ticker/CIK crosswalk | SEC ticker/exchange JSON | Optional, partial identity |
| Raw daily bars | Alpaca free IEX feed | Optional, explicit symbols or bounded prefix |
| All-adjustment daily bars | Alpaca free IEX feed | Optional, stored separately from raw bars |
| Historical membership | Repeated daily snapshots | Prospective from first capture only |
| Corporate actions and delisting values | No complete free authority | Explicitly unavailable |

This project does **not** claim survivorship-free history before collection begins. It does not
turn current symbols into a historical universe, infer missing delisting proceeds, or treat one
price provider as independently validated investment evidence.

## Optional sources

Set these variables in the environment or a local `.env` file. The archive excludes
credentials and authorization headers. A bar downloaded today keeps today's retrieval
time even if the trading date was years ago.

Add an SEC issuer crosswalk by setting a real operator contact:

```dotenv
VED_SEC_USER_AGENT=Research Operator operator@example.org
```

For raw and adjusted Alpaca IEX bars, set both credentials and supply a date range:

```dotenv
VED_ALPACA_API_KEY_ID=...
VED_ALPACA_API_SECRET_KEY=...
```

```bash
ved preflight --require-bars
ved snapshot \
  --output ~/ved/bars-01 \
  --symbol AAPL \
  --symbol MSFT \
  --start 2026-07-17 \
  --end 2026-07-17
```

`--symbol` can be repeated. `--max-instruments N` selects the first `N` normalized directory
symbols deterministically. An unbounded price request is rejected.

The same workflow is available as a Python API:

```python
from pathlib import Path

from verifiable_equity_data import SnapshotBuilder, verify_snapshot
from verifiable_equity_data.sources import UrllibFreeHTTPClient

builder = SnapshotBuilder(UrllibFreeHTTPClient())
result = builder.build(Path.home() / "ved" / "sample-100", maximum_instruments=100)
verified = verify_snapshot(result.root)
assert verified.bundle_id == result.manifest.bundle_id
```

## Snapshot Layout

```text
snapshot/
├── manifest.json
├── source/
│   ├── <role>-<sha256>.bin
│   └── ...
├── normalized/
│   ├── corporate_actions.csv
│   ├── execution_bars.csv       # only when bars were requested
│   ├── feature_bars.csv         # only when bars were requested
│   ├── instruments.csv
│   ├── memberships.csv
│   └── security_directory.csv
└── quality/
    └── source_coverage.json
```

`manifest.json` binds every source and artifact path, byte count, row count, SHA-256 digest,
retrieval timestamp, selected symbol, capability result, and acceptance blocker. `ved verify`
reparses the archived Nasdaq, SEC, and Alpaca responses, rerenders every normalized file, and
rejects any mismatch.

## Data Flow

```mermaid
flowchart LR
    N["Nasdaq Trader"] --> A["Immutable source archive"]
    S["SEC identity"] --> A
    P["Alpaca IEX bars"] --> A
    A --> R["Deterministic offline rebuild"]
    R --> M["Content-addressed manifest"]
    R --> C["Capability matrix"]
    M --> V["ved verify"]
    C --> V
```

## Source Terms

The Apache-2.0 license covers this software, not downloaded data. Users are responsible for each
source's terms, account restrictions, pacing limits, and redistribution rules. The manifest records
the relevant terms URL for every archived response.

- [Nasdaq Trader disclaimer](https://www.nasdaqtrader.com/Trader.aspx?id=Disclaimer)
- [SEC privacy and website policies](https://www.sec.gov/about/privacy-information)
- [Alpaca disclosures](https://alpaca.markets/disclosures)

Raw responses should remain local unless their source terms explicitly permit redistribution.

## Offline tests

The tests use synthetic responses. They exercise parser errors, mismatched price
series and changes to archived sources, output files and the manifest.

```bash
python -m pip install -e ".[dev]"
python -m pytest
```

## Project Status

Version `0.1` is an alpha evidence pipeline. The next planned capabilities are:

1. daily snapshot-chain manifests and continuity verification;
2. provider-neutral bar adapters;
3. independent price overlap reports;
4. source-bound corporate-action plugins;
5. explicit delisting and terminal-value evidence.

See [Snapshot Contract](docs/SNAPSHOT_CONTRACT.md) for the validation rules.

The implementation was originally developed inside Szigor Research's private JANOS market lab,
then separated and generalized so the evidence layer can evolve in public without exposing JANOS
research, data, credentials, or execution code.

## License

Apache License 2.0. Copyright 2026 Szigor Research.
