import type { RankedIncident } from '../lib/priority';
import { formatDateTime, formatRelativeTime, formatTimestampTitle, shortId } from '../lib/format';
import { getStatusMeta } from '../lib/status';
import { EmptyState } from './EmptyState';
import { Icon } from './Icon';
import { StatusBadge } from './StatusBadge';

interface AlertQueueProps {
  queued: RankedIncident[];
  selectedId: string | null;
  onSelect: (incidentId: string) => void;
}

/** Visual urgency tier for the rank marker; always paired with visible text. */
function rankModifier(rank: number): string {
  if (rank === 1) return 'alert-queue__rank--critical';
  if (rank === 2) return 'alert-queue__rank--high';
  if (rank === 3) return 'alert-queue__rank--standard';
  return 'alert-queue__rank--other';
}

/**
 * Renders the ranked, actionable alert queue.
 *
 * Ordering and classification come from the pure `priority` module; this
 * component only presents backend-reported status and timestamps and never
 * invents severity, ownership or response metadata.
 */
export function AlertQueue({ queued, selectedId, onSelect }: AlertQueueProps) {
  if (queued.length === 0) {
    return (
      <EmptyState
        compact
        description="The backend has no open incident for this monitored person. Resolved incidents remain listed below."
        icon="check"
        title="No actionable alerts"
      />
    );
  }

  const total = queued.length;

  return (
    <ol aria-label="Priority alert queue" className="alert-queue">
      {queued.map(({ incident, rank, position }) => {
        const status = getStatusMeta(incident.status);
        const awaitingVerification = incident.status.toUpperCase() === 'PENDING_VERIFICATION';
        const isSelected = incident.incident_id === selectedId;

        return (
          <li
            aria-current={isSelected ? 'true' : undefined}
            className={`alert-queue__item${isSelected ? ' alert-queue__item--selected' : ''}`}
            key={incident.incident_id}
          >
            <span
              aria-hidden="true"
              className={`alert-queue__rank ${rankModifier(rank)}`}
            >
              {position}
            </span>

            <div className="alert-queue__body">
              <div className="alert-queue__badges">
                <StatusBadge {...status} dot />
                <span className="alert-queue__position">
                  Priority {position} of {total}
                </span>
                {awaitingVerification ? (
                  <StatusBadge
                    description="The backend is waiting for the monitored person to confirm they are okay."
                    label="Awaiting verification"
                    tone="info"
                  />
                ) : null}
              </div>

              <p className="alert-queue__title">
                Incident <span className="mono">{shortId(incident.incident_id)}</span>
              </p>

              <p className="alert-queue__meta muted">
                <time
                  dateTime={incident.created_at}
                  title={formatTimestampTitle(incident.created_at)}
                >
                  Created {formatRelativeTime(incident.created_at)}
                </time>
                <span> · {formatDateTime(incident.created_at)}</span>
                <span> · Updated {formatRelativeTime(incident.updated_at)}</span>
              </p>

              {awaitingVerification && incident.verification_deadline_at ? (
                <p className="alert-queue__meta muted">
                  Verification window ends{' '}
                  <time
                    dateTime={incident.verification_deadline_at}
                    title={formatTimestampTitle(incident.verification_deadline_at)}
                  >
                    {formatRelativeTime(incident.verification_deadline_at)}
                  </time>
                </p>
              ) : null}
            </div>

            <button
              className="btn btn--secondary btn--sm"
              onClick={() => onSelect(incident.incident_id)}
              type="button"
            >
              Open incident
              <Icon name="chevronRight" size={15} />
            </button>
          </li>
        );
      })}
    </ol>
  );
}
