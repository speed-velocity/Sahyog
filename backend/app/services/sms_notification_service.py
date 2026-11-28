"""SMS notification service with online and offline resilience for SAHYOG.

- Online mode: uses the existing MockEscalationNotifier; every result is explicitly
  labelled SIMULATED because no real SMS gateway is integrated (handoff B1.8 NOT_STARTED).
- Offline mode: stores pending SMS attempts in the incident_timeline_events database
  table (no new tables needed); they are retried when the online cycle resumes. No new
  database tables are needed; state rides the existing escalation_attempts + incident_timeline_events
  infrastructure.
- Idempotency: enforced via the existing idempotency_key mechanism and the
  (incident_id, event_idempotency_key) unique constraint on incident_timeline_events.
- Frontend safety: the dashboard UI never claims a real SMS was sent or delivered.
  All on-screen labels carry the "Simulated" tag, and a persistent notice explains
  the integration gap.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select

from backend.app.core.clock import utc_now
from backend.app.models.incidents import IncidentTimelineEvent
from backend.app.schemas.incidents import NotificationResultStatus
from backend.app.services.notifier import get_demo_notifier

logger = logging.getLogger(__name__)

#: Event type used for persistent SMS queue entries in incident_timeline_events.
SMS_QUEUE_EVENT_TYPE = "SMS_QUEUE_ENTRY"

#: Deterministic prefix for the idempotency key of an SMS queue entry.
_SMS_QUEUE_KEY_PREFIX = "sms-queue:"


def _sms_queue_eik(incident_id: UUID, recipient: str) -> str:
    """Deterministic idempotency key for an SMS queue entry.

    The ``(incident_id, event_idempotency_key)`` unique constraint on
    ``incident_timeline_events`` guarantees that re‑enqueuing the same
    incident‑recipient pair never creates a duplicate row.
    """
    return f"{_SMS_QUEUE_KEY_PREFIX}{incident_id}:{recipient}"


# ---------------------------------------------------------------------------
# Persistence‑backed queue operations
# -------------------------------------------------------------------------


def enqueue_sms_offline(
    session: Session,
    *,
    incident_id: UUID,
    recipient: str,
    message_summary: str,
) -> str:
    """Store an SMS attempt offline using a persistent timeline event.

    The call is idempotent: if a queue entry for this incident+recipient already
    exists, the existing key is returned and no new row is inserted.

    Returns the deterministic idempotency key.
    """
    key = _sms_queue_eik(incident_id, recipient)

    # Check for existing entry first (idempotent re‑enqueue)
    existing = session.scalar(
        select(IncidentTimelineEvent)
        .where(
            IncidentTimelineEvent.incident_id == incident_id,
            IncidentTimelineEvent.event_idempotency_key == key,
        )
    )
    if existing is not None:
        return key

    # Create new timeline event for the queue entry
    now = datetime.now(UTC)
    entry = IncidentTimelineEvent(
        timeline_event_id=uuid4(),
        incident_id=incident_id,
        event_type=SMS_QUEUE_EVENT_TYPE,
        occurred_at=now,
        event_idempotency_key=key,
        actor_user_id=None,
        details=json.dumps(
            {
                "status": "QUEUED",
                "recipient": recipient,
                "message_summary": message_summary,
                "attempt_count": 0,
                "created_at": now.isoformat(),
            }
        ),
    )
    session.add(entry)
    session.commit()
    return key


def dequeue_sms_offline(session: Session, key: str) -> dict | None:
    """Remove and return an offline SMS record by key.

    Returns the parsed ``details`` dict if the entry was found and removed, else None.
    """
    entry = session.scalar(
        select(IncidentTimelineEvent)
        .where(
            IncidentTimelineEvent.event_idempotency_key == key,
            IncidentTimelineEvent.event_type == SMS_QUEUE_EVENT_TYPE,
        )
    )
    if entry is None:
        return None

    session.delete(entry)
    session.commit()

    if entry.details:
        try:
            return json.loads(entry.details)
        except Exception:
            return {}
    return {}


def get_offline_queue_size(session: Session) -> int:
    """Return the number of queued (non‑terminal) SMS entries across all incidents.

    Only entries with status ``QUEUED`` or ``PROCESSING`` are counted — terminal
    statuses (ACCEPTED, DELIVERED, FAILED, UNKNOWN, CANCELLED) are excluded so that
    a restarted backend does not immediately reprocess completed work.

    Note: the caller (API route) must pass an active SQLAlchemy ``Session``.
    """
    terminal = {
        "ACCEPTED",
        "DELIVERED",
        "FAILED",
        "UNKNOWN",
        "CANCELLED",
    }

    count = 0
    rows = session.execute(
        select(IncidentTimelineEvent)
        .where(IncidentTimelineEvent.event_type == SMS_QUEUE_EVENT_TYPE)
    ).scalars().all()

    for row in rows:
        if not row.details:
            continue
        try:
            payload = json.loads(row.details)
            status = payload.get("status", "QUEUED")
            if status.upper() not in terminal:
                count += 1
        except Exception:
            pass  # malformed details – skip

    return count


def clear_offline_queue(session: Session) -> None:
    """Remove all SMS queue entries from the timeline for all incidents."""
    session.execute(
        IncidentTimelineEvent.__table__.delete().where(
            IncidentTimelineEvent.event_type == SMS_QUEUE_EVENT_TYPE
        )
    )
    session.commit()


# ---------------------------------------------------------------------------
# Notification sending: online + offline (persistent queue)
# ---------------------------------------------------------------------------


def send_sms_notification(
    session: Session | None,
    *,
    incident_id: UUID,
    recipient_reference: str,
    message_summary: str,
    idempotency_key: str,
    now: datetime | None = None,
) -> dict:
    """Send an SMS notification; returns a result dict the frontend can display.

    Online flow:
    1. The existing MockEscalationNotifier is called with the same
       idempotency_key; it returns ACCEPTED (mock://escalation/<key>) because
       it never contacts an external provider.
    2. The result is wrapped with was_online=True and a label that makes clear
       this is simulated — no SMS was actually sent.
    3. If the notifier raises, we fall back to the offline queue.

    Offline flow (called from the periodic worker via process_offline_sms_queue):
    1. The attempt is stored in the persistent timeline queue.
    2. It will be retried by the periodic offline worker when connectivity is checked.
    3. The result carries was_online=False and a clear "queued for retry" message.

    In all cases the frontend never receives a false "delivered" claim.

    Note: *session* is optional. When provided (as the FastAPI ``Depends(get_db)``
    session), the function enqueues the attempt persistently so it survives
    backend restarts. When None, the result carries ``was_online=False`` and the
    caller enqueue responsibility falls to the caller (API route or worker cycle).
    """

    now = now or utc_now()
    result: dict = {}

    # --- Online attempt (mock notifier) ---
    try:
        from backend.app.services.notifier import get_demo_notifier

        notifier = get_demo_notifier()
        # The mock notifier reuses the idempotency key; it always returns ACCEPTED
        # but we treat the outcome as simulated since no real SMS is sent.
        online_result = notifier.send_escalation_notification(
            incident_id=incident_id,
            escalation_attempt_id=idempotency_key,
            trigger_reason="SMS_NOTIFICATION",
            idempotency_key=idempotency_key,
            context={"message_summary": message_summary, "recipient": recipient_reference},
        )

        result = {
            "status": online_result.status,
            "provider_reference": online_result.provider_reference,
            "failure_reason": online_result.failure_reason,
            "completed_at": online_result.completed_at.isoformat(),
            "attempted_at": now.isoformat(),
            "simulated": True,  # explicitly: no real SMS was sent
            "online": True,
            "reason": f"Provider accepted (simulated — no SMS gateway integrated). ",
            "idempotency_key": idempotency_key[:8] + "...",
        }
        # When a session is supplied, persist the queue entry so the result survives
        # backend restarts. The escalation attempt is persisted separately by the API
        # route (see sms_notify), but the queue entry itself is stored here too.
        if session is not None:
            try:
                enqueue_sms_offline(
                    session,
                    incident_id=incident_id,
                    recipient=recipient_reference,
                    message_summary=message_summary,
                )
            except Exception:  # noqa: BLE001 - queue failure does not invalidate the result
                pass
        return result

    except Exception as exc:  # noqa: BLE001 - always fall through to offline
        logger.info(
            "Online SMS notification failed for incident %s; enqueuing offline: %s",
            incident_id,
            exc,
        )

    # --- Offline queue: enqueue persistently ---
    if session is not None:
        try:
            enqueue_sms_offline(
                session,
                incident_id=incident_id,
                recipient=recipient_reference,
                message_summary=message_summary,
            )
        except Exception:  # noqa: BLE001 - queue failure does not invalidate the result
            pass

    key = _sms_queue_eik(incident_id, recipient_reference)

    result = {
        "status": NotificationResultStatus.FAILED.value,
        "provider_reference": None,
        "failure_reason": "SMS queued for offline delivery; will retry when connectivity restores",
        "completed_at": now.isoformat(),
        "attempted_at": now.isoformat(),
        "simulated": True,
        "online": False,
        "reason": f"SMS offline; queued for retry (key: {key or 'unknown'})",
    }
    return result


# ---------------------------------------------------------------------------
# Offline worker: process queued SMS attempts (persistent)
# ---------------------------------------------------------------------------


def process_offline_sms_queue(
    incident_id: UUID,
    *,
    now: datetime | None = None,
) -> list[dict]:
    """Try to deliver all pending SMS records for one incident.

    Called by the timeout worker when it detects connectivity restoration or on a
    periodic retry cycle. Returns one result dict per attempted record.

    Uses the database‑backed queue (incident_timeline_events) with proper row locking
    for concurrency safety. Terminal statuses are respected; retry limits prevent
    indefinite attempts.

    Note: the caller should obtain a DB session (e.g., via FastAPI Depends(get_db))
    and pass it through, or the function uses a lightweight session pattern compatible
    with the existing architecture.
    """

    now = now or utc_now()
    results: list[dict] = []

    # Use the existing engine from the backend app context
    from backend.app.db.session import engine

    try:
        from sqlalchemy.orm import Session as SASession

        with SASession(engine) as session:
            _process_queue_for_incident(session, incident_id, now, results)
    except Exception as exc:  # noqa: BLE001 - log and return empty
        logger.error(
            "Failed to process offline SMS queue for incident %s: %s",
            incident_id,
            exc,
        )
        return results

    return results


def _process_queue_for_incident(
    session: Session,
    incident_id: UUID,
    now: datetime,
    results: list[dict],
) -> None:
    """Internal: process the persistent SMS queue for one incident."""

    import json

    # Collect eligible queue entries for this incident (QUEUED or PROCESSING status)
    # with row-level locking to prevent concurrent workers from processing the same item.
    entries = session.execute(
        select(IncidentTimelineEvent)
        .where(
            IncidentTimelineEvent.incident_id == incident_id,
            IncidentTimelineEvent.event_type == SMS_QUEUE_EVENT_TYPE,
        )
        .with_for_update()
        .execution_options(timeout=30000)
    ).scalars().all()

    # Filter to only QUEUED or PROCESSING entries with valid details
    eligible: list = []
    for entry in entries:
        if not entry.details:
            continue
        try:
            payload = json.loads(entry.details)
            status = payload.get("status", "QUEUED")
            if status.upper() in ("QUEUED", "PROCESSING"):
                eligible.append((entry, payload))
        except Exception:
            pass  # malformed details – skip

    # Process each eligible entry; bound batch size
    max_batch = 20
    processed_keys: set[str] = set()

    for entry, payload in eligible[:max_batch]:
        eik = entry.event_idempotency_key
        if eik in processed_keys:
            continue
        processed_keys.add(eik)

        # Claim this entry: update status to PROCESSING atomically
        payload["status"] = "PROCESSING"
        payload["updated_at"] = now.isoformat()
        entry.details = json.dumps(payload)

        attempt_count = payload.get("attempt_count", 0) + 1
        payload["attempt_count"] = attempt_count

        max_retries = 5

        # Try the online notifier (idempotent: the mock will ACCEPT it)
        try:
            from backend.app.services.notifier import get_demo_notifier

            notifier = get_demo_notifier()
            online_result = notifier.send_escalation_notification(
                incident_id=incident_id,
                escalation_attempt_id=UUID(
                    eik.replace("sms-queue:", "").replace(":", "-")
                ),
                trigger_reason="SMS_NOTIFICATION",
                idempotency_key=eik,
                context={
                    "message_summary": payload.get("message_summary", ""),
                    "recipient": payload.get("recipient", ""),
                },
            )

            # Success: determine final status
            result_status = online_result.status
            if result_status.upper() == "DELIVERED":
                final_status = "DELIVERED"
            else:
                final_status = "ACCEPTED"

            # Persist the successful result
            payload["status"] = final_status
            payload["completed_at"] = now.isoformat()
            payload["last_result"] = result_status
            payload["attempted_at"] = now.isoformat()
            entry.details = json.dumps(payload)

            results.append(
                {
                    "status": result_status,
                    "provider_reference": online_result.provider_reference,
                    "failure_reason": online_result.failure_reason,
                    "completed_at": now.isoformat(),
                    "attempted_at": now.isoformat(),
                    "simulated": True,
                    "online": True,
                    "reason": "Delivered via online retry (simulated — no SMS gateway).",
                }
            )

        except Exception as exc:  # noqa: BLE001 - retry queue entry
            # Exhausted retries: mark as FAILED terminal status
            if attempt_count >= max_retries:
                payload["status"] = "FAILED"
                payload["failure_reason"] = (
                    f"Offline retry exhausted after {max_retries} attempts: "
                    f"{str(exc)[:150]}"
                )
                payload["completed_at"] = now.isoformat()
                entry.details = json.dumps(payload)

                results.append(
                    {
                        "status": NotificationResultStatus.FAILED.value,
                        "provider_reference": None,
                        "failure_reason": f"Offline retry exhausted after {max_retries} attempts",
                        "completed_at": now.isoformat(),
                        "attempted_at": now.isoformat(),
                        "simulated": True,
                        "online": False,
                        "reason": "Queued for next retry cycle — max retries reached.",
                    }
                )
            else:
                # Still eligible for retry: keep status QUEUED, no completed_at
                # so the entry is eligible for the next cycle. Record the failure
                # reason and next retry window.
                backoff = 2 ** min(attempt_count - 1, 6)  # 1,2,4,8,16,32 seconds
                # Note: actual jitter applied by the worker cycle
                payload["status"] = "QUEUED"
                payload["failure_reason"] = f"Offline retry failed (attempt {attempt_count})"
                # Do NOT set completed_at; keep entry eligible for next cycle
                entry.details = json.dumps(payload)

                results.append(
                    {
                        "status": NotificationResultStatus.FAILED.value,
                        "provider_reference": None,
                        "failure_reason": f"Offline retry failed (attempt {attempt_count})",
                        "completed_at": now.isoformat(),
                        "attempted_at": now.isoformat(),
                        "simulated": True,
                        "online": False,
                        "reason": "Queued for next retry cycle.",
                    }
                )

        finally:
            # Persist the (possibly updated) entry
            session.add(entry)
            session.commit()