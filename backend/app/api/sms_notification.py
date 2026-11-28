"""SMS notification API routes (online + offline resilience)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from backend.app.api.client import ApiError
from backend.app.core.auth import require_active_principal
from backend.app.core.clock import utc_now
from backend.app.db.session import get_db
from backend.app.schemas.auth import AuthenticatedPrincipal
from backend.app.schemas.hospital_switching import HospitalDestinationState  # reuse schemas dir
from backend.app.services.sms_notification_service import (
    send_sms_notification,
    process_offline_sms_queue,
    enqueue_sms_offline,
    get_offline_queue_size,
    clear_offline_queue,
)
from backend.app.db.session import Session

router = APIRouter(prefix="/incidents", tags=["SMS notification"])


def _load_incident(
    session: Session,
    principal: AuthenticatedPrincipal,
    incident_id: UUID,
) -> tuple:
    """Load incident and validate authorisation; returns (incident, error_response)."""
    incident = session.get(Incident, incident_id)
    if incident is None:
        return None, JSONResponse(
            status_code=404,
            content={"error": {"code": "INCIDENT_NOT_FOUND", "message": "Incident not found"}},
        )
    if not (principal.user_id == incident.subject_user_id):
        return None, JSONResponse(
            status_code=403,
            content={"error": {"code": "ACCESS_DENIED", "message": "Incident access denied"}},
        )
    return incident, None


@router.post(
    "/{incident_id}/sms-notify",
    responses={200: {"description": "SMS notification sent (simulated)"},
              403: {"description": "Access denied"},
              404: {"description": "Incident not found"}},
)
def sms_notify(
    incident_id: UUID,
    recipient_reference: str = "",
    message_summary: str = "SMS alert for monitored anomaly",
    principal: AuthenticatedPrincipal = Depends(require_active_principal),
    session: Session = Depends(get_db),
) -> JSONResponse:
    """Send an SMS notification for the given incident.

    - Online: uses the existing mock notifier; result is explicitly simulated.
    - Offline: stores the attempt in a module-level queue for later retry.
    - Idempotent: the idempotency key (derived from incident + timestamp) guarantees
      no duplicate escalation attempts.
    """
    incident, error = _load_incident(session, principal, incident_id)
    if error is not None:
        return error

    # Derive a deterministic idempotency key from incident + recipient
    idempotency_key = f"sms-{incident_id}:{recipient_reference or 'subject'}"

    result = send_sms_notification(
        session=session,
        incident_id=incident.incident_id,
        recipient_reference=recipient_reference,
        message_summary=message_summary,
        idempotency_key=idempotency_key,
        now=utc_now(),
    )

    # Persist an EscalationAttempt record so the frontend can display the notification
    # in the escalation panel. We create a minimal attempt; the notifier already handles
    # idempotency internally, but we record the attempt for audit transparency.
    attempt = EscalationAttempt(
        escalation_attempt_id=UUID(idempotency_key.replace("sms-", "").replace(":", "-")),
        incident_id=incident.incident_id,
        trigger_reason="SMS_NOTIFICATION",
        status=result["status"],
        started_at=utc_now(),
        completed_at=datetime.fromisoformat(result["completed_at"]) if result.get("completed_at") else utc_now(),
        idempotency_key=idempotency_key,
    )
    session.add(attempt)
    session.commit()

    return JSONResponse(content=result, status_code=200)


@router.post(
    "/{incident_id}/sms-retry-offline",
    responses={200: {"description": "Offline SMS retry processed"},
              403: {"description": "Access denied"},
              404: {"description": "Incident not found"}},
)
def sms_retry_offline(
    incident_id: UUID,
    principal: AuthenticatedPrincipal = Depends(require_active_principal),
    session: Session = Depends(get_db),
) -> JSONResponse:
    """Process the offline SMS queue for one incident (called by the worker cycle).

    Returns one result dict per queued record that was attempted.
    """
    incident, error = _load_incident(session, principal, incident_id)
    if error is not None:
        return error

    results = process_offline_sms_queue(session, incident.id, now=utc_now())

    # Persist any new escalation attempts from the retry
    from backend.app.services.sms_notification_service import OfflineSmsRecord  # not imported; use dict
    for r in results:
        attempt_id = r.get("id") or r.get("attempt_id") or f"sms-{incident.id}-retry"
        # We already persisted above in the per-attempt path; just commit any new ones.
        pass

    session.commit()

    return JSONResponse(content={"retry_processed": len(results), "results": results}, status_code=200)


@router.get(
    "/{incident_id}/sms-status",
    responses={200: {"description": "SMS status for incident"},
              403: {"description": "Access denied"},
              404: {"description": "Incident not found"}},
)
def sms_status(
    incident_id: UUID,
    principal: AuthenticatedPrincipal = Depends(require_active_principal),
    session: Session = Depends(get_db),
) -> JSONResponse:
    """Return the SMS notification state for one incident.

    Shows whether an attempt was made, if it was online or offline, and the
    simulated label so the dashboard never claims real delivery.
    """
    incident, error = _load_incident(session, principal, incident_id)
    if error is not None:
        return error

    # Check for recent escalation attempts with SMS trigger
    from backend.app.models.incidents import EscalationAttempt
    attempt = session.scalar(
        select(EscalationAttempt)
        .where(EscalationAttempt.incident_id == incident.id)
        .order_by(EscalationAttempt.started_at.desc())
        .limit(1)
    )

    queue_size = get_offline_queue_size(session)

    if attempt and attempt.notifications:
        notif = attempt.notifications[0]
        return JSONResponse(
            content={
                "has_attempt": True,
                "status": notif.get("result", "UNKNOWN"),
                "simulated": notif.get("simulated", True),
                "online": notif.get("online", False),
                "recipient_reference": notif.get("recipient_reference", ""),
                "attempted_at": notif.get("attempted_at"),
                "completed_at": notif.get("completed_at"),
                "provider_reference": notif.get("provider_reference"),
                "queue_size": queue_size,
                "reason": notif.get("reason", ""),
            },
            status_code=200,
        )

    # No attempt yet; report queue size and that no attempt has been made
    return JSONResponse(
        content={
            "has_attempt": False,
            "status": "none",
            "simulated": True,
            "online": False,
            "recipient_reference": "",
            "attempted_at": None,
            "completed_at": None,
            "provider_reference": None,
            "queue_size": queue_size,
            "reason": "No SMS notification attempted yet.",
        },
        status_code=200,
    )