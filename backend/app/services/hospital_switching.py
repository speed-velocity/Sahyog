"""Deterministic hospital destination switching for demo operation.

Design constraints (verified against the current architecture):

- There is **no hospital acknowledgement integration** (HandOff N6.4/N6.5 are
  NOT_STARTED) and the notifier transport is a local mock with no external
  delivery. Therefore every response window here is an explicitly labelled
  simulation and no hospital is ever contacted by this module.
- Notification *delivery* results (ACCEPTED / DELIVERED / FAILED / UNKNOWN) are
  never treated as acknowledgement: FAILED or unconfirmed delivery blocks a
  switch instead of implying a hospital was unresponsive.
- The backend clock (``utc_now``) is the single authoritative time source; it is
  injected as ``now`` so behaviour is deterministic under test.
- Persistence reuses the existing ``incident_timeline_events`` table: its
  ``(incident_id, event_idempotency_key)`` uniqueness plus an incident row lock
  makes repeated or concurrent switch processing idempotent, and the incident
  foreign key guarantees correct incident/subject association. No migration.
- Alternative selection is a pure function over directory distances only. It
  never claims suitability, availability, capacity or acceptance, and it never
  revisits a hospital that is already recorded (current or historical).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models.incidents import EscalationAttempt, Incident, IncidentTimelineEvent
from backend.app.schemas.hospital_switching import (
    AcknowledgementInfo,
    AcknowledgementOutcome,
    AcknowledgementState,
    DestinationRecord,
    HospitalDestinationState,
    HospitalOption,
    LocationInfo,
    ResponseWindowInfo,
    ResponseWindowState,
    SwitchEvaluation,
    SwitchReasonCode,
)
from backend.app.services.hospital.protocol import NearbyHospital, NearbyHospitalsResponse
from backend.app.services.location import LocationService, LocationSnapshot

logger = logging.getLogger(__name__)

SWITCH_EVENT_TYPE = "HOSPITAL_DESTINATION_SWITCHED"
SWITCH_IDEMPOTENCY_PREFIX = "hospital-destination-switch"

# Terminal incident states: switching must never touch them.
RESOLVED_STATUSES: frozenset[str] = frozenset({"RESOLVED", "RESOLVED_FALSE_ALARM"})

# Notification delivery results that make an acknowledgement window meaningful.
# MockEscalationNotifier returns ACCEPTED; a real integration may return DELIVERED.
CONFIRMED_DELIVERY_STATUSES: frozenset[str] = frozenset({"ACCEPTED", "DELIVERED"})

ACKNOWLEDGEMENT_DETAIL = (
    "No hospital acknowledgement integration exists in this build "
    "(handoff N6.4 hospital gateway: NOT_STARTED). The response window below is a "
    "labelled demo simulation evaluated against the backend clock; no hospital is "
    "contacted, and notification delivery results are never treated as acknowledgement."
)

LATE_RESPONSE_RULE = (
    "If an acknowledgement arrives after the response window has expired, it is "
    "classified LATE: the late response is recorded and the recorded destination is "
    "not reverted automatically; reverting requires an authorised action."
)

_ACKNOWLEDGEMENT_INFO = AcknowledgementInfo(
    state=AcknowledgementState.NOT_AVAILABLE,
    detail=ACKNOWLEDGEMENT_DETAIL,
)


class HospitalSwitchingError(RuntimeError):
    """Raised when a switch request cannot be applied to the requested incident."""


def _as_utc(value: datetime | None) -> datetime | None:
    """Normalize aware values; treat legacy naive DB values as UTC (SQLite tests)."""

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


# ---------------------------------------------------------------------------
# Pure, independently testable rules
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResponseWindowResult:
    state: ResponseWindowState
    started_at: datetime | None
    deadline_at: datetime | None
    remaining_seconds: int | None


def evaluate_response_window(
    *,
    anchor_completed_at: datetime | None,
    now: datetime,
    window_seconds: int,
) -> ResponseWindowResult:
    """Evaluate the simulated acknowledgement window for the current destination.

    Boundary rule: the window expires exactly at the deadline
    (``now >= deadline`` is EXPIRED). Remaining seconds are ceiled while open so
    the UI never shows "0s remaining" for a still-open window.
    """

    if window_seconds < 1:
        raise ValueError("window_seconds must be >= 1")
    anchor = _as_utc(anchor_completed_at)
    current = _as_utc(now)
    if anchor is None:
        return ResponseWindowResult(
            state=ResponseWindowState.NOT_STARTED,
            started_at=None,
            deadline_at=None,
            remaining_seconds=None,
        )
    deadline = anchor + timedelta(seconds=window_seconds)
    if current >= deadline:
        return ResponseWindowResult(
            state=ResponseWindowState.EXPIRED,
            started_at=anchor,
            deadline_at=deadline,
            remaining_seconds=0,
        )
    remaining = (deadline - current).total_seconds()
    # Ceil so the UI never shows "0s remaining" for a window that is still open.
    remaining_seconds = max(1, int(remaining) + (0 if remaining == int(remaining) else 1))
    return ResponseWindowResult(
        state=ResponseWindowState.OPEN,
        started_at=anchor,
        deadline_at=deadline,
        remaining_seconds=remaining_seconds,
    )


def classify_acknowledgement(
    acknowledged_at: datetime | None,
    window_deadline_at: datetime | None,
) -> AcknowledgementOutcome:
    """Explicit late-response lifecycle rule.

    Defined and tested now so the rule exists the moment an acknowledgement
    integration lands; nothing in this build fabricates an acknowledgement.
    """

    if acknowledged_at is None or window_deadline_at is None:
        return AcknowledgementOutcome.NONE
    ack = _as_utc(acknowledged_at)
    deadline = _as_utc(window_deadline_at)
    if ack <= deadline:
        return AcknowledgementOutcome.ON_TIME
    return AcknowledgementOutcome.LATE


def _candidate_key(hospital: NearbyHospital) -> tuple[float, str, str]:
    # Deterministic total order: distance, then name, then id. Nothing else —
    # no capacity, availability or suitability signal exists to rank on.
    return (hospital.distance_meters, hospital.name, str(hospital.hospital_id))


def _deduplicate(
    candidates: Sequence[NearbyHospital],
) -> list[NearbyHospital]:
    """Keep the best-ranked entry per hospital id so duplicates never surface."""

    best: dict[UUID, NearbyHospital] = {}
    for hospital in candidates:
        current = best.get(hospital.hospital_id)
        if current is None or _candidate_key(hospital) < _candidate_key(current):
            best[hospital.hospital_id] = hospital
    return sorted(best.values(), key=_candidate_key)


def eligible_alternatives(
    candidates: Sequence[NearbyHospital],
    *,
    current_hospital_id: UUID | None,
    previously_selected_ids: Iterable[UUID] = (),
) -> list[NearbyHospital]:
    """Directory entries that are neither the current destination nor already used.

    Excludes duplicates by hospital id. Never repeats a hospital that is already
    recorded, so switching cannot cycle between destinations indefinitely.
    """

    excluded: set[UUID] = set(previously_selected_ids)
    if current_hospital_id is not None:
        excluded.add(current_hospital_id)
    return [h for h in _deduplicate(candidates) if h.hospital_id not in excluded]


def select_alternative_hospital(
    candidates: Sequence[NearbyHospital],
    *,
    current_hospital_id: UUID | None,
    previously_selected_ids: Iterable[UUID] = (),
) -> NearbyHospital | None:
    """Return the single closest eligible alternative, or None when there is none.

    Ranked by verified directory distance only — this selection does not and
    cannot assert that the nearest hospital is the most suitable option.
    """

    eligible = eligible_alternatives(
        candidates,
        current_hospital_id=current_hospital_id,
        previously_selected_ids=previously_selected_ids,
    )
    return eligible[0] if eligible else None


# ---------------------------------------------------------------------------
# Session-scoped evaluation and persistence
# ---------------------------------------------------------------------------


def _load_history(session: Session, incident_id: UUID) -> list[DestinationRecord]:
    """Read recorded switches from the incident timeline (audit trail)."""

    rows = session.scalars(
        select(IncidentTimelineEvent)
        .where(
            IncidentTimelineEvent.incident_id == incident_id,
            IncidentTimelineEvent.event_type == SWITCH_EVENT_TYPE,
        )
        .order_by(IncidentTimelineEvent.occurred_at, IncidentTimelineEvent.timeline_event_id)
    ).all()
    records: list[DestinationRecord] = []
    for row in rows:
        if not row.details:
            continue
        try:
            payload = json.loads(row.details)
            records.append(DestinationRecord.model_validate(payload))
        except Exception:  # noqa: BLE001 - a malformed audit row must not break the view
            logger.warning(
                "Skipping unreadable hospital switch record %s on incident %s",
                row.timeline_event_id,
                incident_id,
            )
    return records


def _latest_attempt(session: Session, incident_id: UUID) -> EscalationAttempt | None:
    return session.scalar(
        select(EscalationAttempt)
        .where(EscalationAttempt.incident_id == incident_id)
        .order_by(EscalationAttempt.started_at.desc(), EscalationAttempt.escalation_attempt_id.desc())
        .limit(1)
    )


def _resolve_location(
    location_service: LocationService,
    incident: Incident,
) -> tuple[LocationSnapshot | None, str | None]:
    """Incident-scoped snapshot first, subject-scoped fallback, else none."""

    snapshot = location_service.latest_for_incident(incident.incident_id)
    if snapshot is not None:
        return snapshot, "INCIDENT"
    snapshot = location_service.latest_for_subject(incident.subject_user_id)
    if snapshot is not None:
        return snapshot, "SUBJECT"
    return None, None


def _window_anchor(
    history: Sequence[DestinationRecord],
    attempt: EscalationAttempt | None,
) -> datetime | None:
    """The response window follows the *current* destination.

    Before any destination exists the window starts when the escalation
    notification completed (the alert was handed off). After a switch it restarts
    from that switch, giving each destination its own window.
    """

    if history:
        last_switched_at = _as_utc(history[-1].switched_at)
        if last_switched_at is not None:
            return last_switched_at
    if attempt is not None:
        return _as_utc(attempt.completed_at)
    return None


def _option(hospital: NearbyHospital) -> HospitalOption:
    return HospitalOption(
        hospital_id=hospital.hospital_id,
        name=hospital.name,
        distance_meters=hospital.distance_meters,
        source_kind=hospital.source_kind,
    )


def evaluate_destination_state(
    session: Session,
    *,
    incident: Incident,
    location_service: LocationService,
    window_seconds: int,
    now: datetime,
) -> HospitalDestinationState:
    """Compute the full destination state. Read-only: never writes, never contacts."""

    current_time = _as_utc(now)
    status = incident.status.upper()

    history = _load_history(session, incident.incident_id)
    current_destination = history[-1] if history else None
    attempt = _latest_attempt(session, incident.incident_id)
    delivery_status = attempt.status if attempt is not None else None

    anchor = _window_anchor(history, attempt)
    window = evaluate_response_window(
        anchor_completed_at=anchor,
        now=current_time,
        window_seconds=window_seconds,
    )

    snapshot, location_scope = _resolve_location(location_service, incident)
    location_info: LocationInfo | None = None
    if snapshot is not None:
        location_info = LocationInfo(
            location_snapshot_id=snapshot.location_snapshot_id,
            scope=location_scope or "SUBJECT",
            captured_at=_as_utc(snapshot.captured_at) or current_time,
            is_stale=bool(snapshot.is_stale),
            stale_after_seconds=int(snapshot.stale_after_seconds),
            source_kind=snapshot.source_kind,
        )

    directory: NearbyHospitalsResponse | None = None
    directory_error = False
    if snapshot is not None:
        try:
            directory = location_service.nearby_hospitals(
                snapshot.latitude, snapshot.longitude
            )
        except Exception:  # noqa: BLE001 - directory failure must not crash the view
            logger.exception("hospital directory lookup failed for incident %s", incident.incident_id)
            directory_error = True

    used_ids = [record.hospital_id for record in history]
    current_id = current_destination.hospital_id if current_destination else None
    alternatives: list[HospitalOption] = []
    proposed: HospitalOption | None = None
    if directory is not None:
        eligible = eligible_alternatives(
            directory.hospitals,
            current_hospital_id=current_id,
            previously_selected_ids=used_ids,
        )
        alternatives = [_option(h) for h in eligible]
        if eligible:
            proposed = _option(eligible[0])

    reason_code, reason = _evaluate_reason(
        status=status,
        attempt=attempt,
        window=window,
        snapshot=snapshot,
        directory=directory,
        directory_error=directory_error,
        alternatives=alternatives,
    )

    return HospitalDestinationState(
        incident_id=incident.incident_id,
        subject_user_id=incident.subject_user_id,
        incident_status=incident.status,
        evaluated_at=current_time,
        response_window=ResponseWindowInfo(
            state=window.state,
            window_seconds=window_seconds,
            started_at=window.started_at,
            deadline_at=window.deadline_at,
            remaining_seconds=window.remaining_seconds,
            anchor_attempt_id=attempt.escalation_attempt_id if attempt is not None else None,
            delivery_status=delivery_status,
        ),
        acknowledgement=_ACKNOWLEDGEMENT_INFO,
        late_response_rule=LATE_RESPONSE_RULE,
        location=location_info,
        directory_provider=directory.provider if directory is not None else None,
        directory_disclaimer=directory.disclaimer if directory is not None else None,
        current_destination=current_destination,
        history=list(history),
        alternatives=alternatives,
        evaluation=SwitchEvaluation(
            reason_code=reason_code,
            reason=reason,
            can_switch=reason_code is SwitchReasonCode.READY,
            proposed_destination=proposed if reason_code is SwitchReasonCode.READY else None,
        ),
    )


def _evaluate_reason(
    *,
    status: str,
    attempt: EscalationAttempt | None,
    window: ResponseWindowResult,
    snapshot: LocationSnapshot | None,
    directory: NearbyHospitalsResponse | None,
    directory_error: bool,
    alternatives: Sequence[HospitalOption],
) -> tuple[SwitchReasonCode, str]:
    """First matching rule wins; order defines precedence and is unit tested."""

    if status in RESOLVED_STATUSES:
        return (
            SwitchReasonCode.INCIDENT_NOT_ACTIVE,
            f"Incident is {status}; destination switching applies only to active incidents.",
        )
    if status != "ESCALATED":
        return (
            SwitchReasonCode.ESCALATION_NOT_COMPLETE,
            "Automatic destination switching requires an ESCALATED incident "
            f"(current status: {status}).",
        )
    if attempt is None or attempt.completed_at is None:
        return (
            SwitchReasonCode.RESPONSE_WINDOW_NOT_STARTED,
            "The escalation notification has not completed, so the simulated "
            "response window has not started.",
        )
    if attempt.status.upper() == "FAILED":
        return (
            SwitchReasonCode.DELIVERY_FAILED,
            "Notification delivery failed. A delivery failure is not evidence that "
            "a hospital did not respond, so no response window is evaluated and no "
            "switch is performed.",
        )
    if attempt.status.upper() not in CONFIRMED_DELIVERY_STATUSES:
        return (
            SwitchReasonCode.DELIVERY_NOT_CONFIRMED,
            "The backend has not confirmed notification delivery "
            f"(result: {attempt.status}), so a response window cannot be evaluated.",
        )
    if window.state is ResponseWindowState.OPEN:
        return (
            SwitchReasonCode.RESPONSE_WINDOW_OPEN,
            "The simulated acknowledgement window is still open "
            f"({window.remaining_seconds}s remaining). No acknowledgement integration "
            "exists, so no switch is evaluated yet.",
        )
    if snapshot is None:
        return (
            SwitchReasonCode.LOCATION_UNAVAILABLE,
            "No authorised location snapshot is available, so SAHYOG cannot compute "
            "distance-based alternatives for this incident.",
        )
    if snapshot.is_stale:
        return (
            SwitchReasonCode.LOCATION_STALE,
            "The authorised location snapshot is stale, so SAHYOG cannot verify a "
            "current distance-based alternative.",
        )
    if directory is None:
        if directory_error:
            return (
                SwitchReasonCode.DIRECTORY_UNAVAILABLE,
                "The hospital directory is unavailable; alternatives cannot be verified.",
            )
        return (
            SwitchReasonCode.NO_ALTERNATIVE,
            "The hospital directory returned no entries for the verified location.",
        )
    if not alternatives:
        return (
            SwitchReasonCode.NO_ALTERNATIVE,
            "Every directory hospital is already the current destination or has been "
            "recorded previously, and no further alternative can be verified.",
        )
    return (
        SwitchReasonCode.READY,
        "The simulated acknowledgement window expired without any acknowledgement "
        "(no acknowledgement integration exists). The closest unvisited directory "
        "hospital is proposed; distance is the only verified criterion.",
    )


def record_destination_switch(
    session: Session,
    *,
    incident_id: UUID,
    location_service: LocationService,
    window_seconds: int,
    now: datetime,
) -> tuple[HospitalDestinationState, bool, bool]:
    """Evaluate and, only when READY, record one simulated destination switch.

    Returns ``(state, switched, duplicate)``:

    - locks the incident row so concurrent processing serializes per incident;
    - re-evaluates against the authoritative clock inside the transaction;
    - is idempotent per response window via ``event_idempotency_key`` (backed by
      a unique constraint) — repeated processing records nothing new;
    - never touches incident lifecycle status and never contacts anyone.
    """

    current_time = _as_utc(now)
    incident = session.scalar(
        select(Incident).where(Incident.incident_id == incident_id).with_for_update()
    )
    if incident is None:
        raise HospitalSwitchingError("incident was not found")

    state = evaluate_destination_state(
        session,
        incident=incident,
        location_service=location_service,
        window_seconds=window_seconds,
        now=current_time,
    )
    if not state.evaluation.can_switch:
        return state, False, False

    proposed = state.evaluation.proposed_destination
    deadline = state.response_window.deadline_at
    if proposed is None or deadline is None:
        # Defensive: READY without a proposal or window is an internal inconsistency.
        raise HospitalSwitchingError("evaluation produced no proposed destination")

    idempotency_key = (
        f"{SWITCH_IDEMPOTENCY_PREFIX}:{incident_id}:{deadline.isoformat()}"
    )
    existing = session.scalar(
        select(IncidentTimelineEvent).where(
            IncidentTimelineEvent.incident_id == incident_id,
            IncidentTimelineEvent.event_idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        return state, False, True

    current_name = state.current_destination.name if state.current_destination else None
    current_id = state.current_destination.hospital_id if state.current_destination else None
    summary = (
        f"Simulated destination switch: {current_name or 'no recorded destination'} -> "
        f"{proposed.name} (reason {state.evaluation.reason_code.value}; response window "
        f"{window_seconds}s). No hospital was contacted by SAHYOG."
    )
    payload = {
        "simulated": True,
        "hospital_id": str(proposed.hospital_id),
        "name": proposed.name,
        "distance_meters": proposed.distance_meters,
        "reason_code": state.evaluation.reason_code.value,
        "reason": state.evaluation.reason,
        "switched_at": current_time.isoformat(),
        "response_window_started_at": (
            state.response_window.started_at.isoformat()
            if state.response_window.started_at
            else None
        ),
        "response_window_deadline_at": deadline.isoformat(),
        "window_seconds": window_seconds,
        "delivery_status": state.response_window.delivery_status,
        "location_snapshot_id": (
            str(state.location.location_snapshot_id) if state.location else None
        ),
        "location_is_stale": state.location.is_stale if state.location else None,
        "provider": state.directory_provider,
        "summary": summary,
    }

    event = IncidentTimelineEvent(
        timeline_event_id=uuid4(),
        incident_id=incident_id,
        event_type=SWITCH_EVENT_TYPE,
        occurred_at=current_time,
        event_idempotency_key=idempotency_key,
        details=json.dumps(payload),
    )
    try:
        # SAVEPOINT backstop: under concurrency the unique constraint rejects the
        # duplicate after the row lock is released, so no second event is written.
        with session.begin_nested():
            session.add(event)
            session.flush()
    except IntegrityError:
        logger.info(
            "Concurrent duplicate switch suppressed for incident %s key %s",
            incident_id,
            idempotency_key,
        )
        state = evaluate_destination_state(
            session,
            incident=incident,
            location_service=location_service,
            window_seconds=window_seconds,
            now=current_time,
        )
        return state, False, True

    # Re-evaluate inside the same transaction so the returned state includes the
    # freshly recorded destination and the restarted response window.
    state = evaluate_destination_state(
        session,
        incident=incident,
        location_service=location_service,
        window_seconds=window_seconds,
        now=current_time,
    )
    return state, True, False
