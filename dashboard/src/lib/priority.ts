import type { IncidentSummary } from '../api/types';

/**
 * Deterministic, presentation-free alert-queue rules.
 *
 * Grounded only in the verified backend incident lifecycle
 * (`backend/app/schemas/incidents.py` -> IncidentStatus):
 *
 *   PENDING_VERIFICATION -> RESOLVED_FALSE_ALARM   (person confirmed okay)
 *   PENDING_VERIFICATION -> ESCALATION_IN_PROGRESS (verification timeout)
 *   ESCALATION_IN_PROGRESS -> ESCALATED
 *   ESCALATED -> RESOLVED
 *
 * The backend dashboard route treats exactly
 * PENDING_VERIFICATION, ESCALATION_IN_PROGRESS and ESCALATED as active.
 * No severity or priority field exists on the incident contract, so none is
 * derived here: ordering comes from lifecycle status plus timestamps only.
 * Ranking never mutates incident state and never calls the backend.
 */

/** Verified terminal states: these incidents are no longer actionable. */
const RESOLVED_STATUSES: ReadonlySet<string> = new Set([
  'RESOLVED',
  'RESOLVED_FALSE_ALARM',
]);

/** Verified urgency tiers, lower is more urgent. */
const URGENCY_RANKS: Readonly<Record<string, number>> = {
  ESCALATED: 1,
  ESCALATION_IN_PROGRESS: 2,
  PENDING_VERIFICATION: 3,
};

/**
 * Any non-resolved status that is not part of the verified contract is kept
 * actionable at the lowest tier so an unknown open state is never hidden.
 */
const UNCLASSIFIED_ACTIONABLE_RANK = 4;

export interface RankedIncident {
  incident: IncidentSummary;
  /** Urgency tier: 1 = most urgent. */
  rank: number;
  /** 1-based position inside the actionable queue. */
  position: number;
}

export interface AlertQueuePartition {
  actionable: RankedIncident[];
  resolved: IncidentSummary[];
}

/** True for the verified terminal lifecycle states. */
export function isResolvedIncidentStatus(status: string | null | undefined): boolean {
  return typeof status === 'string' && RESOLVED_STATUSES.has(status.trim().toUpperCase());
}

/**
 * Urgency tier for an incident status, or null when the incident is resolved
 * and therefore excluded from the actionable queue.
 */
export function getActionableRank(status: string | null | undefined): number | null {
  if (typeof status !== 'string' || status.trim().length === 0) {
    return null;
  }
  const normalized = status.trim().toUpperCase();
  if (RESOLVED_STATUSES.has(normalized)) {
    return null;
  }
  return URGENCY_RANKS[normalized] ?? UNCLASSIFIED_ACTIONABLE_RANK;
}

function parseTime(value: string): number {
  const parsed = Date.parse(value);
  // Invalid timestamps sort last instead of producing an unstable comparator.
  return Number.isFinite(parsed) ? parsed : Number.POSITIVE_INFINITY;
}

/** Older unresolved alerts lead; remaining ties break on the incident id. */
function compareActionable(left: RankedIncident, right: RankedIncident): number {
  if (left.rank !== right.rank) {
    return left.rank - right.rank;
  }
  const leftTime = parseTime(left.incident.created_at);
  const rightTime = parseTime(right.incident.created_at);
  if (leftTime !== rightTime) {
    return leftTime - rightTime;
  }
  return left.incident.incident_id.localeCompare(right.incident.incident_id);
}

/** Resolved incidents stay newest-first, matching the backend list order. */
function compareResolved(left: IncidentSummary, right: IncidentSummary): number {
  const leftTime = parseTime(left.created_at);
  const rightTime = parseTime(right.created_at);
  if (leftTime !== rightTime) {
    return rightTime - leftTime;
  }
  return left.incident_id.localeCompare(right.incident_id);
}

/**
 * Partitions a subject-scoped incident list into a ranked actionable queue
 * and a separate resolved group.
 *
 * - Duplicate incident ids (defensive) keep only the first occurrence.
 * - Resolved incidents never enter the actionable queue.
 * - Ordering is a pure function of status and timestamps.
 */
export function buildAlertQueue(incidents: IncidentSummary[]): AlertQueuePartition {
  const unique = new Map<string, IncidentSummary>();
  for (const incident of incidents) {
    if (incident && typeof incident.incident_id === 'string' && !unique.has(incident.incident_id)) {
      unique.set(incident.incident_id, incident);
    }
  }

  const actionable: RankedIncident[] = [];
  const resolved: IncidentSummary[] = [];

  for (const incident of unique.values()) {
    const rank = getActionableRank(incident.status);
    if (rank === null) {
      resolved.push(incident);
    } else {
      actionable.push({ incident, rank, position: 0 });
    }
  }

  actionable.sort(compareActionable);
  actionable.forEach((entry, index) => {
    entry.position = index + 1;
  });
  resolved.sort(compareResolved);

  return { actionable, resolved };
}
