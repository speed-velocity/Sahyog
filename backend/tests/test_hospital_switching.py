"""Phase 3 tests: hospital destination switching (simulation-labelled).

Layered to match the feature: pure window/selection/acknowledgement rules,
session-level evaluation and idempotent persistence on an isolated SQLite
database, and API contract/authorisation tests through FastAPI's TestClient.

The PostgreSQL-backed integration fixtures are not used here: these tests must
run without a database server and touch no production schema.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from backend.app.api.hospital_switching import router as switching_router
from backend.app.api.location import get_location_service
from backend.app.core.auth import require_active_principal
from backend.app.db.base import Base
from backend.app.db.session import get_db
from backend.app.models import EscalationAttempt, Incident, IncidentTimelineEvent
from backend.app.schemas.auth import AuthenticatedPrincipal, UserRole
from backend.app.schemas.hospital_switching import (
    AcknowledgementOutcome,
    ResponseWindowState,
    SwitchReasonCode,
)
from backend.app.schemas.incidents import NotificationResultStatus
from backend.app.services import hospital_switching as switching_service
from backend.app.services.hospital.protocol import NearbyHospital
from backend.app.services.hospital_switching import (
    SWITCH_EVENT_TYPE,
    classify_acknowledgement,
    eligible_alternatives,
    evaluate_destination_state,
    evaluate_response_window,
    record_destination_switch,
    select_alternative_hospital,
)
from backend.app.services.location import LocationService, LocationUpdateRequest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

SUBJECT_ID = uuid4()
OTHER_SUBJECT_ID = uuid4()
CAREGIVER_ID = uuid4()
BASE_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
WINDOW_SECONDS = 60
LOCATION_LAT = 18.5204
LOCATION_LON = 73.8567


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_engine():
    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def session(db_engine):
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    db = factory()
    try:
        yield db
        db.rollback()
    finally:
        db.close()


@pytest.fixture
def location_service():
    """Fresh in-memory location service frozen at BASE_TIME with one snapshot."""

    service = LocationService(stale_after_seconds=300, clock=lambda: BASE_TIME)
    return service


def record_fresh_location(service: LocationService, *, incident_id: UUID | None, captured_at: datetime) -> None:
    service.record_location(
        LocationUpdateRequest(
            subject_user_id=SUBJECT_ID,
            incident_id=incident_id,
            latitude=LOCATION_LAT,
            longitude=LOCATION_LON,
            accuracy_meters=9.0,
            captured_at=captured_at,
            source_kind="simulated",
        )
    )


def make_incident(
    session,
    *,
    status: str = "ESCALATED",
    subject_id: UUID = SUBJECT_ID,
) -> Incident:
    incident = Incident(
        incident_id=uuid4(),
        subject_user_id=subject_id,
        demo_run_id=None,
        run_generation=None,
        triggering_anomaly_event_id=None,
        status=status,
        creation_idempotency_key=None,
        created_at=BASE_TIME - timedelta(minutes=5),
        updated_at=BASE_TIME,
        verification_deadline_at=None,
        resolved_at=BASE_TIME if status.startswith("RESOLVED") else None,
    )
    session.add(incident)
    session.flush()
    return incident


def make_attempt(
    session,
    incident: Incident,
    *,
    status: str = NotificationResultStatus.ACCEPTED.value,
    completed_at: datetime | None = BASE_TIME - timedelta(seconds=120),
    started_at: datetime = BASE_TIME - timedelta(seconds=125),
) -> EscalationAttempt:
    attempt = EscalationAttempt(
        escalation_attempt_id=uuid4(),
        incident_id=incident.incident_id,
        trigger_reason="VERIFICATION_TIMEOUT",
        status=status,
        started_at=started_at,
        completed_at=completed_at,
        idempotency_key=f"verification-timeout:{incident.incident_id}",
    )
    session.add(attempt)
    session.flush()
    return attempt


def switch_event_count(session, incident_id: UUID) -> int:
    return session.scalar(
        select(func.count())
        .select_from(IncidentTimelineEvent)
        .where(
            IncidentTimelineEvent.incident_id == incident_id,
            IncidentTimelineEvent.event_type == SWITCH_EVENT_TYPE,
        )
    )


def evaluate(session, incident, location_service, now, window_seconds=WINDOW_SECONDS):
    return evaluate_destination_state(
        session,
        incident=incident,
        location_service=location_service,
        window_seconds=window_seconds,
        now=now,
    )


def switch(session, incident, location_service, now, window_seconds=WINDOW_SECONDS):
    return record_destination_switch(
        session,
        incident_id=incident.incident_id,
        location_service=location_service,
        window_seconds=window_seconds,
        now=now,
    )


# ---------------------------------------------------------------------------
# 1. Response-window boundary behaviour (pure)
# ---------------------------------------------------------------------------


def test_response_window_boundary_exact_semantics():
    anchor = BASE_TIME
    before = evaluate_response_window(
        anchor_completed_at=anchor, now=anchor + timedelta(seconds=59), window_seconds=60
    )
    assert before.state is ResponseWindowState.OPEN
    assert before.remaining_seconds == 1

    at_deadline = evaluate_response_window(
        anchor_completed_at=anchor, now=anchor + timedelta(seconds=60), window_seconds=60
    )
    assert at_deadline.state is ResponseWindowState.EXPIRED
    assert at_deadline.remaining_seconds == 0

    after = evaluate_response_window(
        anchor_completed_at=anchor, now=anchor + timedelta(seconds=61), window_seconds=60
    )
    assert after.state is ResponseWindowState.EXPIRED

    open_ceil = evaluate_response_window(
        anchor_completed_at=anchor, now=anchor + timedelta(seconds=59, milliseconds=500), window_seconds=60
    )
    assert open_ceil.state is ResponseWindowState.OPEN
    assert open_ceil.remaining_seconds == 1


def test_response_window_not_started_without_anchor():
    result = evaluate_response_window(
        anchor_completed_at=None, now=BASE_TIME, window_seconds=60
    )
    assert result.state is ResponseWindowState.NOT_STARTED
    assert result.started_at is None
    assert result.deadline_at is None
    assert result.remaining_seconds is None


def test_response_window_rejects_invalid_length():
    with pytest.raises(ValueError):
        evaluate_response_window(
            anchor_completed_at=BASE_TIME, now=BASE_TIME, window_seconds=0
        )


# ---------------------------------------------------------------------------
# 2-3. Late/early acknowledgement rule (pure)
# ---------------------------------------------------------------------------


def test_acknowledgement_classification_rule():
    deadline = BASE_TIME + timedelta(seconds=60)
    assert (
        classify_acknowledgement(BASE_TIME + timedelta(seconds=59), deadline)
        is AcknowledgementOutcome.ON_TIME
    )
    assert (
        classify_acknowledgement(deadline, deadline) is AcknowledgementOutcome.ON_TIME
    )
    assert (
        classify_acknowledgement(BASE_TIME + timedelta(seconds=61), deadline)
        is AcknowledgementOutcome.LATE
    )
    assert classify_acknowledgement(None, deadline) is AcknowledgementOutcome.NONE
    assert classify_acknowledgement(BASE_TIME, None) is AcknowledgementOutcome.NONE


# ---------------------------------------------------------------------------
# 4-9. Alternative selection (pure)
# ---------------------------------------------------------------------------


def hospital(distance: float, name: str, hospital_id: UUID | None = None) -> NearbyHospital:
    return NearbyHospital(
        hospital_id=hospital_id or uuid4(),
        name=name,
        address="Demo street",
        latitude=18.5,
        longitude=73.8,
        distance_meters=distance,
        source_kind="SEEDED_DEMO",
    )


def test_selection_picks_closest_and_is_deterministic_under_shuffle():
    far = hospital(5000, "Far Hospital")
    near = hospital(900, "Near Hospital")
    mid = hospital(2500, "Mid Hospital")
    for ordering in ([far, near, mid], [mid, far, near], [near, mid, far]):
        chosen = select_alternative_hospital(
            ordering, current_hospital_id=None, previously_selected_ids=()
        )
        assert chosen is not None
        assert chosen.name == "Near Hospital"


def test_selection_excludes_current_and_all_previously_selected():
    current = hospital(100, "Current Hospital")
    used = hospital(200, "Used Hospital")
    fresh = hospital(3000, "Fresh Hospital")
    chosen = select_alternative_hospital(
        [current, used, fresh],
        current_hospital_id=current.hospital_id,
        previously_selected_ids=[used.hospital_id],
    )
    assert chosen is not None
    assert chosen.hospital_id == fresh.hospital_id


def test_selection_deduplicates_identical_destinations():
    shared_id = uuid4()
    first = hospital(500, "Shared Hospital", hospital_id=shared_id)
    duplicate = hospital(900, "Shared Hospital", hospital_id=shared_id)
    other = hospital(4000, "Other Hospital")
    result = eligible_alternatives(
        [first, duplicate, other],
        current_hospital_id=None,
        previously_selected_ids=(),
    )
    assert [entry.hospital_id for entry in result].count(shared_id) == 1
    assert result[0].distance_meters == 500  # best-ranked duplicate wins


def test_selection_tie_breaks_on_name_then_id():
    id_low = UUID("00000000-0000-4000-8000-000000000001")
    id_high = UUID("00000000-0000-4000-8000-000000000002")
    twin_b = hospital(1000, "B Hospital", hospital_id=id_low)
    twin_a = hospital(1000, "A Hospital", hospital_id=id_high)
    chosen = select_alternative_hospital(
        [twin_b, twin_a], current_hospital_id=None, previously_selected_ids=()
    )
    assert chosen is not None
    assert chosen.name == "A Hospital"

    same_name_1 = hospital(1000, "Twin", hospital_id=id_low)
    same_name_2 = hospital(1000, "Twin", hospital_id=id_high)
    chosen_2 = select_alternative_hospital(
        [same_name_2, same_name_1], current_hospital_id=None, previously_selected_ids=()
    )
    assert chosen_2 is not None
    assert chosen_2.hospital_id == id_low


def test_selection_returns_none_without_eligible_candidate():
    only = hospital(100, "Only Hospital")
    assert (
        select_alternative_hospital(
            [only], current_hospital_id=only.hospital_id, previously_selected_ids=()
        )
        is None
    )
    assert (
        select_alternative_hospital([], current_hospital_id=None, previously_selected_ids=[])
        is None
    )


# ---------------------------------------------------------------------------
# Session-level evaluation and switching
# ---------------------------------------------------------------------------


def test_window_open_blocks_switch_and_writes_nothing(session, location_service):
    incident = make_incident(session)
    make_attempt(session, incident, completed_at=BASE_TIME - timedelta(seconds=30))
    record_fresh_location(
        location_service, incident_id=incident.incident_id, captured_at=BASE_TIME - timedelta(seconds=10)
    )

    state = evaluate(session, incident, location_service, BASE_TIME)

    assert state.evaluation.reason_code is SwitchReasonCode.RESPONSE_WINDOW_OPEN
    assert state.evaluation.can_switch is False
    assert state.response_window.state is ResponseWindowState.OPEN
    outcome = switch(session, incident, location_service, BASE_TIME)
    assert outcome[1] is False and outcome[2] is False
    assert switch_event_count(session, incident.incident_id) == 0


def test_ready_state_proposes_closest_directory_hospital(session, location_service):
    incident = make_incident(session)
    make_attempt(session, incident)
    record_fresh_location(
        location_service, incident_id=incident.incident_id, captured_at=BASE_TIME - timedelta(seconds=10)
    )

    state = evaluate(session, incident, location_service, BASE_TIME + timedelta(seconds=181))

    assert state.evaluation.reason_code is SwitchReasonCode.READY
    assert state.evaluation.can_switch is True
    assert state.evaluation.proposed_destination is not None
    distances = [option.distance_meters for option in state.alternatives]
    assert distances == sorted(distances)
    assert (
        state.evaluation.proposed_destination.distance_meters == distances[0]
    )
    # Nothing fabricated: only directory facts are exposed on an option.
    assert set(state.evaluation.proposed_destination.model_dump()) == {
        "hospital_id",
        "name",
        "distance_meters",
        "source_kind",
    }
    assert state.acknowledgement.state == "NOT_AVAILABLE"
    assert state.simulated is True
    assert state.directory_disclaimer


def test_switch_records_one_audit_event_and_restarts_window(session, location_service):
    incident = make_incident(session)
    make_attempt(session, incident)
    record_fresh_location(
        location_service, incident_id=incident.incident_id, captured_at=BASE_TIME - timedelta(seconds=10)
    )
    now = BASE_TIME + timedelta(seconds=181)

    state, switched, duplicate = switch(session, incident, location_service, now)
    session.commit()

    assert switched is True
    assert duplicate is False
    assert switch_event_count(session, incident.incident_id) == 1
    assert state.current_destination is not None
    assert len(state.history) == 1
    record = state.history[0]
    assert record.simulated is True
    assert record.reason_code is SwitchReasonCode.READY
    assert record.switched_at == now
    assert "No hospital was contacted" in record.summary
    assert record.location_snapshot_id is not None
    assert record.delivery_status == NotificationResultStatus.ACCEPTED.value
    assert state.response_window.started_at == now
    assert state.response_window.state is ResponseWindowState.OPEN
    assert state.evaluation.can_switch is False

    event = session.scalar(
        select(IncidentTimelineEvent).where(
            IncidentTimelineEvent.incident_id == incident.incident_id,
            IncidentTimelineEvent.event_type == SWITCH_EVENT_TYPE,
        )
    )
    assert event is not None
    payload = json.loads(event.details)
    assert payload["simulated"] is True
    assert payload["hospital_id"] == str(state.current_destination.hospital_id)


def test_racing_duplicate_evaluation_records_no_second_event(
    session, location_service, monkeypatch
):
    """Two workers that both evaluated READY before either committed.

    The loser must observe the winner's event through the idempotency key and
    record nothing — duplicate switch processing cannot duplicate the switch.
    """

    incident = make_incident(session)
    make_attempt(session, incident)
    record_fresh_location(
        location_service, incident_id=incident.incident_id, captured_at=BASE_TIME - timedelta(seconds=10)
    )
    now = BASE_TIME + timedelta(seconds=181)

    racing_state = evaluate(session, incident, location_service, now)
    assert racing_state.evaluation.can_switch is True

    _state, switched, _duplicate = switch(session, incident, location_service, now)
    session.commit()
    assert switched is True

    monkeypatch.setattr(
        switching_service, "evaluate_destination_state", lambda *_args, **_kwargs: racing_state
    )
    _state2, switched_2, duplicate_2 = switch(session, incident, location_service, now)

    assert switched_2 is False
    assert duplicate_2 is True
    assert switch_event_count(session, incident.incident_id) == 1


def test_resolved_incident_is_never_switched(session, location_service):
    incident = make_incident(session, status="RESOLVED")
    make_attempt(session, incident)
    record_fresh_location(
        location_service, incident_id=incident.incident_id, captured_at=BASE_TIME - timedelta(seconds=10)
    )
    now = BASE_TIME + timedelta(days=1)

    state = evaluate(session, incident, location_service, now)
    assert state.evaluation.reason_code is SwitchReasonCode.INCIDENT_NOT_ACTIVE
    _state, switched, duplicate = switch(session, incident, location_service, now)
    assert switched is False and duplicate is False
    assert switch_event_count(session, incident.incident_id) == 0

    false_alarm = make_incident(session, status="RESOLVED_FALSE_ALARM")
    make_attempt(session, false_alarm)
    assert (
        evaluate(session, false_alarm, location_service, now).evaluation.reason_code
        is SwitchReasonCode.INCIDENT_NOT_ACTIVE
    )


def test_non_escalated_incident_is_not_switched(session, location_service):
    for status in ("PENDING_VERIFICATION", "ESCALATION_IN_PROGRESS"):
        incident = make_incident(session, status=status)
        state = evaluate(session, incident, location_service, BASE_TIME)
        assert state.evaluation.reason_code is SwitchReasonCode.ESCALATION_NOT_COMPLETE
        _state, switched, duplicate = switch(session, incident, location_service, BASE_TIME)
        assert switched is False and duplicate is False


def test_delivery_failure_is_distinct_from_acknowledgement_timeout(session, location_service):
    incident = make_incident(session)
    make_attempt(session, incident, status=NotificationResultStatus.FAILED.value)
    record_fresh_location(
        location_service, incident_id=incident.incident_id, captured_at=BASE_TIME - timedelta(seconds=10)
    )
    now = BASE_TIME + timedelta(days=1)  # long past any window

    failed = evaluate(session, incident, location_service, now)
    assert failed.evaluation.reason_code is SwitchReasonCode.DELIVERY_FAILED
    assert failed.evaluation.can_switch is False
    assert "not evidence" in failed.evaluation.reason

    unknown_incident = make_incident(session)
    make_attempt(session, unknown_incident, status=NotificationResultStatus.UNKNOWN.value)
    unknown = evaluate(session, unknown_incident, location_service, now)
    assert unknown.evaluation.reason_code is SwitchReasonCode.DELIVERY_NOT_CONFIRMED
    assert unknown.evaluation.can_switch is False

    assert switch_event_count(session, incident.incident_id) == 0


def test_window_not_started_without_completed_attempt(session, location_service):
    incident = make_incident(session)
    make_attempt(session, incident, completed_at=None)
    state = evaluate(session, incident, location_service, BASE_TIME + timedelta(days=1))
    assert state.evaluation.reason_code is SwitchReasonCode.RESPONSE_WINDOW_NOT_STARTED
    assert state.response_window.state is ResponseWindowState.NOT_STARTED


def test_missing_location_blocks_switch(session, location_service):
    incident = make_incident(session)
    make_attempt(session, incident)
    state = evaluate(session, incident, location_service, BASE_TIME + timedelta(days=1))
    assert state.evaluation.reason_code is SwitchReasonCode.LOCATION_UNAVAILABLE
    assert state.location is None
    assert state.alternatives == []
    _state, switched, _duplicate = switch(session, incident, location_service, BASE_TIME + timedelta(days=1))
    assert switched is False
    assert switch_event_count(session, incident.incident_id) == 0


def test_stale_location_blocks_switch(session):
    incident = make_incident(session)
    make_attempt(session, incident)
    stale_service = LocationService(stale_after_seconds=60, clock=lambda: BASE_TIME)
    record_fresh_location(
        stale_service, incident_id=incident.incident_id, captured_at=BASE_TIME - timedelta(seconds=120)
    )

    state = evaluate(session, incident, stale_service, BASE_TIME)
    assert state.evaluation.reason_code is SwitchReasonCode.LOCATION_STALE
    assert state.location is not None
    assert state.location.is_stale is True
    _state, switched, _duplicate = switch(session, incident, stale_service, BASE_TIME)
    assert switched is False


def test_history_is_per_incident_and_subject_associated(session, location_service):
    incident_a = make_incident(session)
    make_attempt(session, incident_a)
    incident_b = make_incident(session, subject_id=OTHER_SUBJECT_ID)
    record_fresh_location(
        location_service, incident_id=incident_a.incident_id, captured_at=BASE_TIME - timedelta(seconds=10)
    )
    now = BASE_TIME + timedelta(days=1)

    _state, switched, _duplicate = switch(session, incident_a, location_service, now)
    session.commit()
    assert switched is True

    state_a = evaluate(session, incident_a, location_service, now)
    state_b = evaluate(session, incident_b, location_service, now)
    assert state_a.subject_user_id == incident_a.subject_user_id
    assert len(state_a.history) == 1
    assert state_b.history == []
    assert state_b.current_destination is None
    assert switch_event_count(session, incident_b.incident_id) == 0


def test_no_alternative_after_exhausting_directory(session, location_service):
    incident = make_incident(session)
    make_attempt(session, incident)
    record_fresh_location(
        location_service, incident_id=incident.incident_id, captured_at=BASE_TIME - timedelta(seconds=10)
    )
    directory = location_service.nearby_hospitals(LOCATION_LAT, LOCATION_LON)
    assert len(directory.hospitals) >= 2

    now = BASE_TIME + timedelta(days=1)
    for _ in range(len(directory.hospitals)):
        state, switched, _duplicate = switch(session, incident, location_service, now)
        session.commit()
        if not switched:
            break
        # Next window opens from the recorded switch; jump past it.
        now = now + timedelta(seconds=WINDOW_SECONDS + 1)

    final_state = evaluate(session, incident, location_service, now + timedelta(seconds=WINDOW_SECONDS + 1))
    assert final_state.evaluation.reason_code is SwitchReasonCode.NO_ALTERNATIVE
    assert final_state.evaluation.can_switch is False
    assert final_state.alternatives == []
    # Never cycles: every directory hospital appears at most once in history.
    ids = [record.hospital_id for record in final_state.history]
    assert len(ids) == len(set(ids))
    assert set(ids) == {entry.hospital_id for entry in directory.hospitals}
    # One event per switch — no duplicates.
    assert switch_event_count(session, incident.incident_id) == len(ids)


def test_incident_without_attempt_reports_not_started(session, location_service):
    incident = make_incident(session)
    state = evaluate(session, incident, location_service, BASE_TIME)
    assert state.evaluation.reason_code is SwitchReasonCode.RESPONSE_WINDOW_NOT_STARTED
    assert state.response_window.anchor_attempt_id is None
    assert state.response_window.delivery_status is None


# ---------------------------------------------------------------------------
# API contract and authorisation
# ---------------------------------------------------------------------------


def build_app(db_session_factory, location_service, window_seconds: int = WINDOW_SECONDS):
    app = FastAPI()
    app.include_router(switching_router)
    app.dependency_overrides[require_active_principal] = lambda: AuthenticatedPrincipal(
        user_id=CAREGIVER_ID, role=UserRole.CAREGIVER
    )
    app.dependency_overrides[get_db] = lambda: db_session_factory()
    app.dependency_overrides[get_location_service] = lambda: location_service
    return app


@pytest.fixture
def api_context(db_engine, location_service, monkeypatch):
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(
        "backend.app.api.hospital_switching.get_settings",
        lambda: SimpleNamespace(hospital_response_window_seconds=WINDOW_SECONDS),
    )
    session = factory()
    incident = make_incident(session, subject_id=SUBJECT_ID)
    make_attempt(session, incident)
    record_fresh_location(
        location_service, incident_id=incident.incident_id, captured_at=BASE_TIME - timedelta(seconds=10)
    )
    session.commit()
    app = FastAPI()
    app.include_router(switching_router)
    # Principal user_id must match the incident's subject_user_id for
    # can_access_subject to succeed via the direct-match rule.
    app.dependency_overrides[require_active_principal] = lambda: AuthenticatedPrincipal(
        user_id=SUBJECT_ID, role=UserRole.CAREGIVER
    )
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_location_service] = lambda: location_service
    client = TestClient(app)
    yield client, session, incident, location_service
    client.close()
    session.close()


def test_get_destination_state_contract(api_context):
    client, session, incident, _service = api_context

    response = client.get(f"/incidents/{incident.incident_id}/hospital-destination")

    assert response.status_code == 200
    body = response.json()
    assert body["incident_id"] == str(incident.incident_id)
    assert body["subject_user_id"] == str(incident.subject_user_id)
    assert body["simulated"] is True
    assert body["acknowledgement"]["state"] == "NOT_AVAILABLE"
    assert body["late_response_rule"]
    assert body["response_window"]["state"] in {"OPEN", "EXPIRED"}
    assert isinstance(body["history"], list)
    assert isinstance(body["alternatives"], list)
    assert {"reason_code", "reason", "can_switch", "proposed_destination"} <= set(body["evaluation"])
    # No fabricated fields anywhere in the contract.
    forbidden = {"capacity", "available", "accepting", "contacted", "eta", "severity"}
    assert forbidden.isdisjoint(body.keys())


def test_get_destination_state_requires_authentication(db_engine, location_service):
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    session = factory()
    incident = make_incident(session)
    session.commit()
    app = FastAPI()
    app.include_router(switching_router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_location_service] = lambda: location_service
    with TestClient(app) as client:
        response = client.get(f"/incidents/{incident.incident_id}/hospital-destination")
    assert response.status_code == 401
    session.close()


def test_get_destination_state_denies_unauthorised_caregiver(api_context):
    client, _session, incident, _service = api_context

    app = client.app
    app.dependency_overrides[require_active_principal] = lambda: AuthenticatedPrincipal(
        user_id=uuid4(), role=UserRole.CAREGIVER
    )
    response = client.get(f"/incidents/{incident.incident_id}/hospital-destination")
    assert response.status_code == 403


def test_get_destination_state_unknown_incident(api_context):
    client, _session, _incident, _service = api_context
    response = client.get(f"/incidents/{uuid4()}/hospital-destination")
    assert response.status_code == 404


def test_subject_cannot_read_another_subjects_destination(db_engine, location_service):
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    session = factory()
    incident = make_incident(session, subject_id=SUBJECT_ID)
    make_attempt(session, incident)
    session.commit()

    app = FastAPI()
    app.include_router(switching_router)
    app.dependency_overrides[require_active_principal] = lambda: AuthenticatedPrincipal(
        user_id=OTHER_SUBJECT_ID, role=UserRole.SUBJECT
    )
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_location_service] = lambda: location_service
    with TestClient(app) as client:
        response = client.get(f"/incidents/{incident.incident_id}/hospital-destination")
    assert response.status_code == 403
    session.close()


def test_post_switch_records_once_and_second_post_is_gated(api_context, db_engine, location_service):
    client, session, incident, _service = api_context

    # Attempt completed 120s ago with a 60s window -> expired -> READY.
    first = client.post(f"/incidents/{incident.incident_id}/hospital-destination/switch", json={})
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["switched"] is True
    assert first_body["duplicate"] is False
    assert first_body["state"]["current_destination"] is not None
    assert first_body["state"]["history"][-1]["simulated"] is True

    second = client.post(f"/incidents/{incident.incident_id}/hospital-destination/switch", json={})
    assert second.status_code == 200
    second_body = second.json()
    # Window restarted from the recorded switch: no second switch can occur.
    assert second_body["switched"] is False
    assert second_body["state"]["evaluation"]["reason_code"] == "RESPONSE_WINDOW_OPEN"
    assert switch_event_count(session, incident.incident_id) == 1


def test_post_switch_blocked_for_resolved_incident(api_context):
    client, session, incident, _service = api_context
    incident.status = "RESOLVED"
    incident.resolved_at = datetime.now(UTC)
    session.commit()

    response = client.post(f"/incidents/{incident.incident_id}/hospital-destination/switch", json={})
    assert response.status_code == 200
    body = response.json()
    assert body["switched"] is False
    assert body["state"]["evaluation"]["reason_code"] == "INCIDENT_NOT_ACTIVE"
    assert switch_event_count(session, incident.incident_id) == 0
