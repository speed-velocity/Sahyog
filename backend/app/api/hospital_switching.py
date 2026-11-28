"""Protected hospital destination switching routes (simulated demo switching).

Endpoints are additive: no existing route, response model, or incident
lifecycle contract changes. Reads and writes are scoped to incidents the
authenticated principal is authorised to access, and every write lands in the
incident timeline audit trail owned by the existing schema.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.app.api.location import get_location_service
from backend.app.core.auth import can_access_subject, require_active_principal
from backend.app.core.clock import utc_now
from backend.app.core.config import get_settings
from backend.app.db.session import get_db
from backend.app.models.incidents import Incident
from backend.app.schemas.auth import AuthenticatedPrincipal
from backend.app.schemas.hospital_switching import (
    HospitalDestinationState,
    HospitalDestinationSwitchResult,
    SwitchRequest,
)
from backend.app.services.hospital_switching import (
    HospitalSwitchingError,
    evaluate_destination_state,
    record_destination_switch,
)
from backend.app.services.location import LocationService

router = APIRouter(prefix="/incidents", tags=["hospital switching"])


def _load_incident(
    session: Session,
    principal: AuthenticatedPrincipal,
    incident_id: UUID,
) -> Incident:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    if not can_access_subject(session, principal, incident.subject_user_id):
        raise HTTPException(status_code=403, detail="Incident access denied")
    return incident


def _window_seconds() -> int:
    return get_settings().hospital_response_window_seconds


@router.get(
    "/{incident_id}/hospital-destination",
    response_model=HospitalDestinationState,
)
def get_hospital_destination(
    incident_id: UUID,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_active_principal)],
    session: Annotated[Session, Depends(get_db)],
    location_service: Annotated[LocationService, Depends(get_location_service)],
) -> HospitalDestinationState:
    """Read-only destination evaluation: never writes and never contacts anyone."""

    incident = _load_incident(session, principal, incident_id)
    return evaluate_destination_state(
        session,
        incident=incident,
        location_service=location_service,
        window_seconds=_window_seconds(),
        now=utc_now(),
    )


@router.post(
    "/{incident_id}/hospital-destination/switch",
    response_model=HospitalDestinationSwitchResult,
)
def switch_hospital_destination(
    incident_id: UUID,
    request: SwitchRequest,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_active_principal)],
    session: Annotated[Session, Depends(get_db)],
    location_service: Annotated[LocationService, Depends(get_location_service)],
) -> HospitalDestinationSwitchResult:
    """Record one simulated destination switch when — and only when — READY.

    The backend re-evaluates every precondition itself; the request body carries
    no decision data. Repeated or concurrent requests for the same response
    window are idempotent.
    """

    incident = _load_incident(session, principal, incident_id)
    try:
        state, switched, duplicate = record_destination_switch(
            session,
            incident_id=incident.incident_id,
            location_service=location_service,
            window_seconds=_window_seconds(),
            now=utc_now(),
        )
        if switched:
            session.commit()
        else:
            session.rollback()
    except HospitalSwitchingError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        session.rollback()
        raise
    return HospitalDestinationSwitchResult(state=state, switched=switched, duplicate=duplicate)
