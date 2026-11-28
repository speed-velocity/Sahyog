"""Hospital destination switching contracts (clearly labelled demo simulation).

The backend has no hospital acknowledgement integration (handoff tasks N6.4 and
N6.5 are not implemented), so every switching decision exposed by these schemas
is explicitly marked `simulated`. Only verified backend facts appear here:
incident lifecycle status, escalation notification delivery results, location
snapshot freshness, and directory distances. No capacity, availability,
acceptance, contact or ETA field is ever invented.
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ResponseWindowState(StrEnum):
    """Lifecycle of the simulated acknowledgement window for the current destination."""

    NOT_STARTED = "NOT_STARTED"
    OPEN = "OPEN"
    EXPIRED = "EXPIRED"


class AcknowledgementState(StrEnum):
    """Hospital acknowledgement integration state. No integration exists today."""

    NOT_AVAILABLE = "NOT_AVAILABLE"


class AcknowledgementOutcome(StrEnum):
    """Explicit lifecycle rule for a response arriving relative to the window."""

    NONE = "NONE"
    ON_TIME = "ON_TIME"
    LATE = "LATE"


class SwitchReasonCode(StrEnum):
    """Deterministic evaluation outcome. Exactly one code applies per evaluation."""

    READY = "READY"
    INCIDENT_NOT_ACTIVE = "INCIDENT_NOT_ACTIVE"
    ESCALATION_NOT_COMPLETE = "ESCALATION_NOT_COMPLETE"
    RESPONSE_WINDOW_NOT_STARTED = "RESPONSE_WINDOW_NOT_STARTED"
    RESPONSE_WINDOW_OPEN = "RESPONSE_WINDOW_OPEN"
    DELIVERY_FAILED = "DELIVERY_FAILED"
    DELIVERY_NOT_CONFIRMED = "DELIVERY_NOT_CONFIRMED"
    LOCATION_UNAVAILABLE = "LOCATION_UNAVAILABLE"
    LOCATION_STALE = "LOCATION_STALE"
    DIRECTORY_UNAVAILABLE = "DIRECTORY_UNAVAILABLE"
    NO_ALTERNATIVE = "NO_ALTERNATIVE"


class HospitalOption(BaseModel):
    """Directory entry eligible as a destination. Attributes come from the directory."""

    model_config = ConfigDict(extra="forbid")

    hospital_id: UUID
    name: str
    distance_meters: float
    source_kind: str


class ResponseWindowInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: ResponseWindowState
    window_seconds: int
    started_at: datetime | None
    deadline_at: datetime | None
    remaining_seconds: int | None
    anchor_attempt_id: UUID | None
    delivery_status: str | None


class AcknowledgementInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: AcknowledgementState
    detail: str


class LocationInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location_snapshot_id: UUID
    scope: str  # "INCIDENT" or "SUBJECT"
    captured_at: datetime
    is_stale: bool
    stale_after_seconds: int
    source_kind: str


class DestinationRecord(BaseModel):
    """One recorded (simulated) destination switch, sourced from the incident timeline."""

    model_config = ConfigDict(extra="forbid")

    hospital_id: UUID
    name: str
    distance_meters: float | None
    reason_code: SwitchReasonCode
    reason: str
    switched_at: datetime
    response_window_started_at: datetime | None
    response_window_deadline_at: datetime | None
    window_seconds: int
    delivery_status: str | None
    location_snapshot_id: UUID | None
    location_is_stale: bool | None
    provider: str | None
    summary: str
    simulated: bool = True


class SwitchEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason_code: SwitchReasonCode
    reason: str
    can_switch: bool
    proposed_destination: HospitalOption | None


class HospitalDestinationState(BaseModel):
    """Full, backend-authoritative destination state for one incident."""

    model_config = ConfigDict(extra="forbid")

    incident_id: UUID
    subject_user_id: UUID
    incident_status: str
    evaluated_at: datetime
    simulated: bool = True
    response_window: ResponseWindowInfo
    acknowledgement: AcknowledgementInfo
    late_response_rule: str
    location: LocationInfo | None
    directory_provider: str | None
    directory_disclaimer: str | None
    current_destination: DestinationRecord | None
    history: list[DestinationRecord]
    alternatives: list[HospitalOption]
    evaluation: SwitchEvaluation


class SwitchRequest(BaseModel):
    """Empty body: the backend re-evaluates everything; no client decision is trusted."""

    model_config = ConfigDict(extra="forbid")


class HospitalDestinationSwitchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: HospitalDestinationState
    switched: bool
    duplicate: bool
