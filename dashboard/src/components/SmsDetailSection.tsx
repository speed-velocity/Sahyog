import React from 'react';
import type { IncidentDetail } from '../api/types';
import { getJson } from '../api/client';
import { getNotificationMeta } from '../lib/status';
import { humanizeToken } from '../lib/format';
import { Icon } from './Icon';

/** SMS notification section in the incident detail view. */
function SmsDetailSection({ incident }: { incident: IncidentDetail }) {
  const [smsStatus, setSmsStatus] = React.useState<any | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  // Load SMS status from backend once on mount
  React.useEffect(() => {
    async function loadSmsStatus() {
      try {
        // @ts-ignore - type assertion for prototype
        const result = await getJson<SmsStatus>(
          `/api/v1/incidents/${incident.incident_id}/sms-status`
        );
        setSmsStatus(result);
        setLoading(false);
      } catch (_e) {
        setError('Unable to fetch SMS status.');
        setLoading(false);
      }
    }

    loadSmsStatus();
  }, [incident.incident_id]);

  // Send SMS notification (simulated)
  const handleSendSms = () => {
    setLoading(true);
    setError(null);

    // @ts-ignore - type assertion for prototype
    getJson<void>(`/api/v1/incidents/${incident.incident_id}/sms-notify`)
      .then(() => {
        async function refreshStatus() {
          try {
            // @ts-ignore - type assertion for prototype
            const result = await getJson<SmsStatus>(
              `/api/v1/incidents/${incident.incident_id}/sms-status`
            );
            setSmsStatus(result);
            setLoading(false);
          } catch (_e) {
            setError('SMS notification failed.');
            setLoading(false);
          }
        }
        refreshStatus();
      })
      .catch((_e) => {
        setError('SMS notification failed.');
        setLoading(false);
      });
  };

  // If we have an error, still show the section with error state
  if (error && !smsStatus) {
    return (
      <section className="detail-section" aria-labelledby="sms-heading">
        <div className="detail-section__header">
          <div>
            <h3 id="sms-heading">SMS notification</h3>
            <p className="muted">Simulated — no real SMS gateway integrated (handoff B1.8: NOT_STARTED).</p>
          </div>
        </div>

        <div className="muted">
          <strong>Error:</strong> {error}
        </div>

        <button
          className="btn btn--secondary btn--sm"
          onClick={handleSendSms}
          disabled={loading}
          aria-label="Send SMS notification (simulated)"
        >
          {loading ? 'Sending...' : 'Send SMS notification (simulated)'}
        </button>
      </section>
    );
  }

  // If loading, show skeleton state
  if (loading) {
    return (
      <section className="detail-section" aria-labelledby="sms-heading">
        <div className="detail-section__header">
          <div>
            <h3 id="sms-heading">SMS notification</h3>
            <p className="muted">Simulated — no real SMS gateway integrated (handoff B1.8: NOT_STARTED).</p>
          </div>
        </div>

        <div className="muted">
          <strong>Loading SMS status...</strong>
        </div>
      </section>
    );
  }

  // No attempt yet - display option to send
  if (!smsStatus?.has_attempt) {
    return (
      <section className="detail-section" aria-labelledby="sms-heading">
        <div className="detail-section__header">
          <div>
            <h3 id="sms-heading">SMS notification</h3>
            <p className="muted">Simulated — no real SMS gateway integrated (handooff B1.8: NOT_STARTED).</p>
          </div>
        </div>

        {smsStatus.queue_size > 0 ? (
          <div>
            <p className="muted">
              {smsStatus.queue_size} queued SMS attempt{'s'} pending retry.
            </p>
            <button
              className="btn btn--secondary btn--sm"
              onClick={handleSendSms}
              disabled={true}
              aria-label="Send SMS notification (simulated)"
            >
              Send SMS notification (simulated)
            </button>
          </div>
        ) : (
          <div>
            <p className="muted">No SMS notification attempted yet.</p>
            <button
              className="btn btn--secondary btn--sm"
              onClick={handleSendSms}
              disabled={true}
              aria-label="Send SMS notification (simulated)"
            >
              Send SMS notification (simulated)
            </button>
          </div>
        )}
      </section>
    );
  }

  // Display full SMS status
  // @ts-ignore - smsStatus may be any but we know it has data here
  const resultMeta = getNotificationMeta(smsStatus.status);
  const isSimulated = smsStatus.simulated;

  return (
    <section className="detail-section" aria-labelledby="sms-heading">
      <div className="detail-section__header">
        <div>
          <h3 id="sms-heading">SMS notification</h3>
          <p className="muted">Simulated — no real SMS gateway integrated (handoff B1.8: NOT_STARTED).</p>
        </div>
      </div>

      {smsStatus.has_attempt ? (
        <div>
          <p className="muted">SMS status available.</p>
          <p className="muted">Type: {humanizeToken(smsStatus.recipient_reference)}</p>
          <p className="muted">Status: {smsStatus.status}</p>
          <p className="muted">Online: {smsStatus.online ? 'Online (simulated)' : 'Offline / queued'}</p>
          <p className="muted">Attempted at: {smsStatus.attempted_at || 'Not attempted'}</p>
          <p className="muted">Completed at: {smsStatus.completed_at || 'Pending'}</p>
          <p className="muted">Provider reference: {smsStatus.provider_reference || 'Not disclosed'}</p>
          <p className="muted">Queue size: {smsStatus.queue_size}</p>
          <p className="muted">Reason: {smsStatus.reason}</p>

          {/* Simulated disclaimer */}
          {isSimulated && (
            <p className="muted">
              <Icon name="alert" size={14} /> Simulated notification — no real message or call was delivered.
            </p>
          )}
        </div>
      ) : (
        <div>
          <p className="muted">No SMS notification attempted yet.</p>
          <button
            className="btn btn--secondary btn--sm"
            onClick={handleSendSms}
            disabled={true}
            aria-label="Send SMS notification (simulated)"
          >
            Send SMS notification (simulated)
          </button>
        </div>
      )}
    </section>
  );
}

export { SmsDetailSection };

interface SmsStatus {
  has_attempt: boolean;
  status: string;
  simulated: boolean;
  online: boolean;
  recipient_reference: string;
  attempted_at: string | null;
  completed_at: string | null;
  provider_reference: string | null;
  queue_size: number;
  reason: string;
}