from __future__ import annotations

import hashlib
from datetime import date
from enum import StrEnum
from pathlib import PurePosixPath

from pydantic import AwareDatetime, Field, field_validator, model_validator

from .core import ContractModel, as_utc, canonical_json


def _relative_path(value: str) -> str:
    normalized = PurePosixPath(value)
    if (
        not value
        or not normalized.parts
        or "\\" in value
        or normalized.is_absolute()
        or ".." in normalized.parts
        or ":" in normalized.parts[0]
        or normalized.as_posix() != value
    ):
        raise ValueError("manifest paths must be normalized relative POSIX paths")
    return value


class DatasetFile(ContractModel):
    role: str = Field(min_length=1)
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    byte_count: int = Field(ge=0)
    row_count: int = Field(ge=0)

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return _relative_path(value)


class FreeDataCapability(StrEnum):
    CURRENT_SECURITY_DIRECTORY = "current_security_directory"
    ISSUER_CROSSWALK = "issuer_crosswalk"
    RAW_DAILY_BARS = "raw_daily_bars"
    ADJUSTED_DAILY_BARS = "adjusted_daily_bars"
    HISTORICAL_MEMBERSHIP = "historical_membership"
    STABLE_INSTRUMENT_HISTORY = "stable_instrument_history"
    CORPORATE_ACTIONS = "corporate_actions"
    DELISTING_TERMINAL_VALUES = "delisting_terminal_values"
    REVISION_HISTORY = "revision_history"
    CROSS_SOURCE_PRICE_VALIDATION = "cross_source_price_validation"


class CapabilityStatus(StrEnum):
    OBSERVED = "observed"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"
    NOT_REQUESTED = "not_requested"


FREE_COMPOSITE_UNIVERSE = "VERIFIABLE_FREE_US_LISTED"
FREE_COMPOSITE_ACCEPTANCE_BLOCKERS = (
    "historical point-in-time membership is unavailable before daily snapshots begin",
    "free identifiers do not prove stable security identity through symbol and share-class changes",
    "exact corporate actions, delisting terminal values, and source revision latency "
    "are incomplete",
    "single-provider price observations require independent overlap and semantics acceptance",
)


class FreeCapabilityAssessment(ContractModel):
    capability: FreeDataCapability
    status: CapabilityStatus
    sources: tuple[str, ...] = ()
    detail: str = Field(min_length=1)

    @field_validator("sources")
    @classmethod
    def validate_sources(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(item.strip() for item in value)
        if any(not item for item in normalized) or normalized != tuple(sorted(set(normalized))):
            raise ValueError("capability sources must be normalized, sorted, and unique")
        return normalized


class FreeSourceRetrieval(ContractModel):
    source_name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    requested_url: str = Field(pattern=r"^https://")
    response_url: str = Field(pattern=r"^https://")
    terms_url: str = Field(pattern=r"^https://")
    retrieved_at: AwareDatetime
    content_type: str = Field(min_length=1)
    etag: str = ""
    last_modified: str = ""
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    byte_count: int = Field(gt=0)

    @field_validator("source_name", "role", "content_type", "etag", "last_modified")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return _relative_path(value)


class FreeCompositeManifest(ContractModel):
    """Content-addressed snapshot whose capability limits remain explicit."""

    schema_version: str = "2"
    bundle_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    created_at: AwareDatetime
    captured_at: AwareDatetime
    snapshot_date: date
    directory_date: date | None = None
    universe: str = FREE_COMPOSITE_UNIVERSE
    requested_symbols: tuple[str, ...] = ()
    selected_symbols: tuple[str, ...]
    start_date: date | None = None
    end_date: date | None = None
    security_count: int = Field(gt=0)
    sec_crosswalk_count: int = Field(ge=0)
    raw_bar_count: int = Field(ge=0)
    adjusted_bar_count: int = Field(ge=0)
    source_retrievals: tuple[FreeSourceRetrieval, ...]
    artifacts: tuple[DatasetFile, ...]
    coverage: tuple[FreeCapabilityAssessment, ...]
    normalized_dataset_eligible: bool = False
    investment_evidence: bool = False
    release_eligible: bool = False
    paper_observation_eligible: bool = False
    acceptance_blockers: tuple[str, ...] = FREE_COMPOSITE_ACCEPTANCE_BLOCKERS

    @field_validator("requested_symbols", "selected_symbols")
    @classmethod
    def validate_symbols(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(item.strip().upper() for item in value)
        if any(not item for item in normalized) or normalized != tuple(sorted(set(normalized))):
            raise ValueError("snapshot symbols must be normalized, sorted, and unique")
        return normalized

    @model_validator(mode="after")
    def validate_manifest(self) -> FreeCompositeManifest:
        if self.schema_version != "2":
            raise ValueError("unsupported snapshot schema version")
        if self.universe != FREE_COMPOSITE_UNIVERSE:
            raise ValueError("unsupported snapshot universe")
        if as_utc(self.created_at) < as_utc(self.captured_at):
            raise ValueError("snapshot creation cannot predate capture")
        if self.snapshot_date != as_utc(self.captured_at).date():
            raise ValueError("snapshot date must equal its UTC capture date")
        if self.directory_date is None or self.directory_date > self.snapshot_date:
            raise ValueError("snapshot requires a valid Nasdaq directory date")
        if not self.selected_symbols or self.security_count != len(self.selected_symbols):
            raise ValueError("security count disagrees with selected symbols")
        if self.requested_symbols and not set(self.requested_symbols).issubset(
            self.selected_symbols
        ):
            raise ValueError("snapshot is missing requested symbols")
        if (self.start_date is None) != (self.end_date is None):
            raise ValueError("bar dates must be supplied together")
        if self.start_date is not None and self.end_date is not None:
            if self.start_date > self.end_date or self.end_date > self.directory_date:
                raise ValueError("snapshot bar date range is invalid")
            if not self.raw_bar_count or self.raw_bar_count != self.adjusted_bar_count:
                raise ValueError("dual-price bars must be nonempty and aligned")
        elif self.raw_bar_count or self.adjusted_bar_count:
            raise ValueError("bar counts require a declared date range")

        source_roles = [item.role for item in self.source_retrievals]
        source_paths = [item.path for item in self.source_retrievals]
        if (
            not source_roles
            or len(source_roles) != len(set(source_roles))
            or len(source_paths) != len(set(source_paths))
            or source_roles != sorted(source_roles)
        ):
            raise ValueError("source retrieval roles and paths must be sorted and unique")
        if not {"nasdaq_other_listed", "nasdaq_primary_listed"}.issubset(source_roles):
            raise ValueError("snapshot requires both Nasdaq Trader directory files")

        artifact_roles = [item.role for item in self.artifacts]
        artifact_paths = [item.path for item in self.artifacts]
        required = {
            "free_source_coverage",
            "normalized_corporate_actions",
            "normalized_instruments",
            "normalized_memberships",
            "security_directory",
        }
        if not required.issubset(artifact_roles):
            raise ValueError("snapshot artifacts are incomplete")
        if (
            len(artifact_roles) != len(set(artifact_roles))
            or len(artifact_paths) != len(set(artifact_paths))
            or artifact_roles != sorted(artifact_roles)
        ):
            raise ValueError("artifact roles and paths must be sorted and unique")
        bar_roles = {"normalized_execution_bars", "normalized_feature_bars"}
        if bool(self.raw_bar_count) != bar_roles.issubset(artifact_roles):
            raise ValueError("normalized bar artifacts disagree with counts")

        capabilities = [item.capability for item in self.coverage]
        if capabilities != sorted(FreeDataCapability, key=lambda item: item.value):
            raise ValueError("snapshot must assess every capability in stable order")
        if any(
            (
                self.normalized_dataset_eligible,
                self.investment_evidence,
                self.release_eligible,
                self.paper_observation_eligible,
            )
        ):
            raise ValueError("free-source snapshots cannot claim downstream eligibility")
        if self.acceptance_blockers != FREE_COMPOSITE_ACCEPTANCE_BLOCKERS:
            raise ValueError("snapshot must retain every acceptance blocker")
        return self

    def identity_hash(self) -> str:
        payload = self.model_dump(mode="json", exclude={"bundle_id"})
        return hashlib.sha256(canonical_json(payload).encode()).hexdigest()
