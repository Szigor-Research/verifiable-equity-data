# Snapshot Contract

## Invariants

1. Remote bytes are archived before any transformation.
2. Authorization headers and credentials are never serialized.
3. Every source URL is HTTPS and belongs to the declared source allowlist.
4. `retrieved_at` is the local observation clock; it is never replaced by a historical bar date.
5. Nasdaq directory membership begins on the common source footer date, not an inferred IPO date.
6. Raw and all-adjustment bars remain separate artifacts with identical symbol/time coordinates.
7. Every output is rendered deterministically from archived source bytes.
8. Manifest identity excludes only `bundle_id`; the resulting SHA-256 becomes `bundle_id`.
9. All file paths are normalized relative POSIX paths and cannot escape the snapshot root.
10. Missing historical membership, stable identity, corporate actions, delisting values, revision
    history, or independent price overlap remains an explicit blocker.

## Clocks

`directory_date` comes from the matching `File Creation Time` footer in both Nasdaq Trader files.
`captured_at` is the latest retrieval time among archived responses. `created_at` is when the local
builder finishes assembling the bundle and cannot precede `captured_at`.

Alpaca bar `event_ts` is market event time. Its `available_at` is the response retrieval time, not
the bar date. A bar downloaded today is not represented as having been locally available in the
past.

## Identity

Directory-derived instrument IDs use exchange plus current symbol. Optional SEC CIK enrichment
does not change that identity because a CIK identifies an issuer rather than a permanent share
class. Stable security identity through reorganizations and symbol changes remains unavailable.

## Price Bases

The builder requests Alpaca twice:

- `adjustment=raw` produces execution/accounting preview bars;
- `adjustment=all` produces feature preview bars.

The two results must cover exactly the same `(symbol, event_ts)` coordinates. Neither basis is
declared accepted investment evidence, and both preserve their common retrieval availability.

## Verification

Verification performs no network requests. It checks source hashes and byte counts, reparses every
source, rerenders every artifact, checks artifact bytes and descriptors, validates normalized CSV
schemas, and recomputes the manifest identity. A missing, additional, edited, or reordered field
fails verification.

## Capability Semantics

`observed` means the archived bytes directly support the capability for this snapshot. `partial`
means the source is useful but insufficient for the stronger claim. `unavailable` means no source
in the bundle supports it. `not_requested` means the adapter was deliberately not invoked.

Capabilities never become `observed` because a user supplies a favorable flag.
