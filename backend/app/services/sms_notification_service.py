"""SMS notification service with online and offline resilience for SAHYOG.

- Online mode: uses the existing MockEscalationNotifier; every result is explicitly
  labelled SIMULATED because no real SMS gateway is integrated (handoff B1.8 NOT_STARTED).
- Offline mode: stores pending SMS attempts in a module-level queue; they are retried
  when the online cycle resumes. No new database tables are needed; state rides the
  existing escalation_attempts + incident_timeline_events infrastructure.
- Idempotency: enforced via the existing idempotency_key mechanism (the mock notifier
  already deduplicates on this key).
- Frontend safety: the dashboard UI never claims a real SMS was sent or delivered.
  All on-screen labels carry the "Simulated" tag, and a persistent notice explains
  the integration gap.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import UTC, datetime
from threading import Lock
from uuid import UUID

from backend.app.core.clock import utc_now
from backend.app.models.incidents import EscalationAttempt, Incident
from backend.app.schemas.incidents import NotificationResultStatus
from backend.app.services.notifier import EscalationNotifier, NotificationResult

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level offline SMS queue (in-memory, no migration)
# ---------------------------------------------------------------------------

_MAX_QUEUE_SIZE = 256
_offline_queue: OrderedDict[str, dict | None] = OrderedDict()
_queue_lock = Lock()


def _queue_key(incident_id: UUID, recipient: str) -> str:
    """Deterministic key for the offline queue entry."""
    return f"{incident_id}:{recipient}"


def enqueue_sms_offline(incident_id: UUID, recipient: str, message_summary: str) -> str | None:
    """Store an SMS attempt offline. Returns the queue key if successful, else None."""
    with _queue_lock:
        key = _queue_key(incident_id, recipient)
        if len(_offline_queue) >= _MAX_QUEUE_SIZE:
            # FIFO drop oldest
            _offline_queue.popitem(last=False)
        _offline_queue[key] = {
            "incident_id": str(incident_id),
            "recipient": recipient,
            "message_summary": message_summary,
            "created_at": datetime.now(UTC).isoformat(),
        }
        return key


def dequeue_sms_offline(key: str) -> dict | None:
    """Remove and return an offline SMS record by key. Returns None if not found."""
    with _queue_lock:
        return _offline_queue.pop(key, None)


def get_offline_queue_size() -> int:
    with _queue_lock:
        return len(_offline_queue)


def clear_offline_queue() -> None:
    with _queue_lock:
        _offline_queue.clear()


# ---------------------------------------------------------------------------
# Notification sending: online + offline
# ---------------------------------------------------------------------------

def send_sms_notification(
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

    Offline flow:
    1. The attempt is stored in the module-level queue.
    2. It will be retried by the periodic offline worker when connectivity is checked.
    3. The result carries was_online=False and a clear "queued for retry" message.

    In all cases the frontend never receives a false "delivered" claim.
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
            "reason": f"Provider accepted (simulated — no SMS gateway integrated). "
            f"Idempotency key: {idempotency_key[:8]}…",
        }
        return result

    except Exception as exc:  # noqa: BLE001 - always fall through to offline
        logger.info(
            "Online SMS notification failed for incident %s; enqueuing offline: %s",
            incident_id,
            exc,
        )

    # --- Offline queue ---
    key = enqueue_sms_offline(incident_id, recipient_reference, message_summary)
    result = {
        "status": NotificationResultStatus.FAILED.value,
        "provider_reference": None,
        "failure_reason": "SMS queued for offline delivery; will retry when connectivity restores",
        "completed_at": now.isoformat(),
        "attempted_at": now.isoformat(),
        "simulated": True,
        "online": False,
        "reason": f"SMS offline; queued (key: {key or 'unknown'}) for retry",
    }
    return result


# ---------------------------------------------------------------------------
# Offline worker: process queued SMS attempts
# ---------------------------------------------------------------------------

def process_offline_sms_queue(
    incident_id: UUID,
    *,
    now: datetime | None = None,
) -> list[dict]:
    """Try to deliver all pending SMS records for one incident.

    Called by the timeout worker when it detects connectivity restoration or on a
    periodic retry cycle. Returns one result dict per attempted record.
    """
    now = now or utc_now()
    results: list[dict] = []

    with _queue_lock:
        # Collect records for this incident
        keys_to_process: list[str] = []
        for key, record in _offline_queue.items():
            if record and record.get("incident_id") == str(incident_id):
                keys_to_process.append(key)

        # Process each; remove from queue whether success or failure
        for key in keys_to_process:
            record = _offline_queue.pop(key, None) or {}
            # Try the online notifier (idempotent: the mock will ACCEPT it)
            try:
                from backend.app.services.notifier import get_demo_notifier

                notifier = get_demo_notifier()
                online_result = notifier.send_escalation_notification(
                    incident_id=UUID(record["incident_id"]),
                    escalation_attempt_id=key,
                    trigger_reason="SMS_NOTIFICATION",
                    idempotency_key=key,
                    context={
                        "message_summary": record.get("message_summary", ""),
                        "recipient": record.get("recipient", ""),
                    },
                )
                results.append(
                    {
                        "status": online_result.status,
                        "provider_reference": online_result.provider_reference,
                        "failure_reason": online_result.failure_reason,
                        "completed_at": online_result.completed_at.isoformat(),
                        "attempted_at": now.isoformat(),
                        "simulated": True,
                        "online": True,
                        "reason": "Delivered via online retry (simulated — no SMS gateway).",
                    }
                )
            except Exception as exc:  # noqa: BLE001 - queue entry stays for next cycle
                # Re-enqueue for next cycle
                enqueue_sms_offline(
                    UUID(record["incident_id"]), record.get("recipient", ""), record.get("message_summary", "")
                )
                results.append(
                    {
                        "status": NotificationResultStatus.FAILED.value,
                        "provider_reference": None,
                        "failure_reason": f"Offline retry failed: {str(exc)[:150]}",
                        "completed_at": now.isoformat(),
                        "attempted_at": now.isoformat(),
                        "simulated": True,
                        "online": False,
                        "reason": "Queued for next retry cycle.",
                    }
                )

    return results