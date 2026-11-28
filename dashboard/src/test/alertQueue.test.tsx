import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';
import { IncidentsView } from '../views/IncidentsView';
import type { IncidentSummary } from '../api/types';
import { buildAlertQueue, getActionableRank, isResolvedIncidentStatus } from '../lib/priority';
import {
  SECOND_SUBJECT_ID,
  SUBJECT_ID,
  incidentResponse,
  overviewResponse,
  timestamp,
} from './apiFixtures';
import { installDashboardMock } from './mockApi';

const ESCALATED_ID = 'a0000001-0000-4000-8000-000000000001';
const IN_PROGRESS_ID = 'a0000002-0000-4000-8000-000000000002';
const PENDING_ID = 'a0000003-0000-4000-8000-000000000003';
const PENDING_B_ID = 'a0000004-0000-4000-8000-000000000004';
const RESOLVED_ID = 'a0000005-0000-4000-8000-000000000005';
const FALSE_ALARM_ID = 'a0000006-0000-4000-8000-000000000006';
const SECOND_INCIDENT_ID = 'b1000009-0000-4000-8000-000000000009';

const shortId = (id: string) => `${id.slice(0, 8)}…`;

interface IncidentOptions {
  subjectId?: string;
  createdAt?: string;
  updatedAt?: string;
  deadline?: string | null;
}

function incident(
  status: string,
  id: string,
  options: IncidentOptions = {},
): IncidentSummary {
  const base = incidentResponse(status, options.subjectId ?? SUBJECT_ID, id);
  return {
    ...base,
    created_at: options.createdAt ?? base.created_at,
    updated_at: options.updatedAt ?? base.updated_at,
    verification_deadline_at:
      options.deadline === undefined ? base.verification_deadline_at : options.deadline,
  };
}

type IncidentsViewProps = Parameters<typeof IncidentsView>[0];

function renderView(overrides: Partial<IncidentsViewProps> = {}) {
  const props: IncidentsViewProps = {
    incidents: [],
    incidentsError: null,
    incidentsLoading: false,
    selectedIncidentId: null,
    selectedIncident: null,
    detailError: null,
    detailLoading: false,
    onSelectIncident: vi.fn(),
    onRetry: vi.fn(),
    onRetryDetail: vi.fn(),
    ...overrides,
  };
  const view = render(<IncidentsView {...props} />);
  return { ...view, props };
}

function queueItems(): HTMLElement[] {
  const queue = screen.getByRole('list', { name: 'Priority alert queue' });
  return within(queue).getAllByRole('listitem');
}

async function navigateToIncidents(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: /^Incidents/ }));
}

const authorized = (subjectId: string) => ({
  subject_user_id: subjectId,
  granted_at: timestamp(-1000),
  revoked_at: null,
});

beforeEach(() => {
  sessionStorage.setItem('sahyog_token', 'mock-jwt-token-for-testing');
});

describe('alert queue priority rules', () => {
  it('ranks verified lifecycle states from most to least urgent', () => {
    expect(getActionableRank('ESCALATED')).toBe(1);
    expect(getActionableRank('ESCALATION_IN_PROGRESS')).toBe(2);
    expect(getActionableRank('PENDING_VERIFICATION')).toBe(3);
    expect(getActionableRank('ESCALATED')).toBeLessThan(
      getActionableRank('ESCALATION_IN_PROGRESS') ?? 99,
    );
    expect(getActionableRank('ESCALATION_IN_PROGRESS')).toBeLessThan(
      getActionableRank('PENDING_VERIFICATION') ?? 99,
    );
  });

  it('keeps an unrecognised non-resolved status actionable at the lowest tier', () => {
    expect(getActionableRank('SOME_FUTURE_OPEN_STATE')).toBe(4);
    expect(isResolvedIncidentStatus('SOME_FUTURE_OPEN_STATE')).toBe(false);
  });

  it('excludes verified resolved states from ranking', () => {
    expect(getActionableRank('RESOLVED')).toBeNull();
    expect(getActionableRank('RESOLVED_FALSE_ALARM')).toBeNull();
    expect(isResolvedIncidentStatus('RESOLVED')).toBe(true);
    expect(isResolvedIncidentStatus('RESOLVED_FALSE_ALARM')).toBe(true);
    expect(isResolvedIncidentStatus('ESCALATED')).toBe(false);
  });

  it('orders mixed incidents by urgency regardless of their timestamps', () => {
    const { actionable, resolved } = buildAlertQueue([
      incident('PENDING_VERIFICATION', PENDING_ID, { createdAt: timestamp(-6000) }),
      incident('RESOLVED', RESOLVED_ID, { createdAt: timestamp(-100) }),
      incident('ESCALATION_IN_PROGRESS', IN_PROGRESS_ID, { createdAt: timestamp(-4000) }),
      incident('ESCALATED', ESCALATED_ID, { createdAt: timestamp(-1000) }),
    ]);

    expect(actionable.map((entry) => entry.incident.incident_id)).toEqual([
      ESCALATED_ID,
      IN_PROGRESS_ID,
      PENDING_ID,
    ]);
    expect(actionable.map((entry) => entry.position)).toEqual([1, 2, 3]);
    expect(resolved.map((entry) => entry.incident_id)).toEqual([RESOLVED_ID]);
  });

  it('places the older alert first when urgency ranks are equal', () => {
    const { actionable } = buildAlertQueue([
      incident('PENDING_VERIFICATION', PENDING_B_ID, { createdAt: timestamp(-100) }),
      incident('PENDING_VERIFICATION', PENDING_ID, { createdAt: timestamp(-5000) }),
    ]);

    expect(actionable.map((entry) => entry.incident.incident_id)).toEqual([
      PENDING_ID,
      PENDING_B_ID,
    ]);
  });

  it('falls back to the incident id when timestamps are identical', () => {
    const sameTime = timestamp(-300);
    const { actionable } = buildAlertQueue([
      incident('ESCALATION_IN_PROGRESS', IN_PROGRESS_ID, { createdAt: sameTime }),
      incident('ESCALATION_IN_PROGRESS', ESCALATED_ID, { createdAt: sameTime }),
    ]);

    expect(actionable.map((entry) => entry.incident.incident_id)).toEqual([
      ESCALATED_ID,
      IN_PROGRESS_ID,
    ]);
  });

  it('never places resolved incidents in the actionable queue', () => {
    const { actionable, resolved } = buildAlertQueue([
      incident('RESOLVED', RESOLVED_ID),
      incident('RESOLVED_FALSE_ALARM', FALSE_ALARM_ID),
    ]);

    expect(actionable).toHaveLength(0);
    expect(resolved.map((entry) => entry.incident_id)).toEqual([RESOLVED_ID, FALSE_ALARM_ID]);
  });

  it('keeps each incident id once even if the list contains duplicates', () => {
    const duplicated = incident('ESCALATED', ESCALATED_ID);
    const { actionable, resolved } = buildAlertQueue([duplicated, duplicated]);

    expect(actionable).toHaveLength(1);
    expect(resolved).toHaveLength(0);
    expect(actionable[0]?.position).toBe(1);
  });
});

describe('priority alert queue view states', () => {
  it('shows the loading state while incidents are loading', () => {
    renderView({ incidentsLoading: true });

    expect(screen.getByRole('status', { name: 'Loading data' })).toBeInTheDocument();
  });

  it('shows the error state when the incident request failed', () => {
    renderView({ incidentsError: new Error('Backend offline.'), incidentsLoading: false });

    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.getByText('Incident list unavailable')).toBeInTheDocument();
    expect(screen.getByText('Backend offline.')).toBeInTheDocument();
  });

  it('shows the empty state when the backend returned no incidents', () => {
    renderView({ incidents: [] });

    expect(screen.getByText('No incidents recorded')).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Priority alert queue' })).not.toBeInTheDocument();
  });

  it('shows an empty actionable queue when every incident is resolved', () => {
    renderView({
      incidents: [incident('RESOLVED', RESOLVED_ID), incident('RESOLVED_FALSE_ALARM', FALSE_ALARM_ID)],
    });

    expect(screen.getByText('No actionable alerts')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Resolved incidents' })).toBeInTheDocument();
    expect(screen.getAllByText(shortId(RESOLVED_ID)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(shortId(FALSE_ALARM_ID)).length).toBeGreaterThan(0);
  });

  it('renders every actionable incident exactly once with its priority position', () => {
    renderView({
      incidents: [
        incident('ESCALATED', ESCALATED_ID),
        incident('ESCALATION_IN_PROGRESS', IN_PROGRESS_ID),
        incident('PENDING_VERIFICATION', PENDING_ID, { deadline: timestamp(30) }),
      ],
    });

    const items = queueItems();
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent(shortId(ESCALATED_ID));
    expect(items[1]).toHaveTextContent(shortId(IN_PROGRESS_ID));
    expect(items[2]).toHaveTextContent(shortId(PENDING_ID));
    expect(items[0]).toHaveTextContent('Priority 1 of 3');
    expect(items[2]).toHaveTextContent('Priority 3 of 3');
    // Resolved section exists but holds no incident records.
    expect(screen.getByRole('heading', { name: 'Resolved incidents' })).toBeInTheDocument();
  });

  it('marks the selected incident for assistive technology', () => {
    renderView({
      incidents: [incident('ESCALATED', ESCALATED_ID), incident('PENDING_VERIFICATION', PENDING_ID)],
      selectedIncidentId: PENDING_ID,
    });

    const items = queueItems();
    expect(items[1]).toHaveAttribute('aria-current', 'true');
    expect(items[0]).not.toHaveAttribute('aria-current');
  });

  it('does not fabricate severity, ownership or response metadata', () => {
    renderView({
      incidents: [incident('ESCALATED', ESCALATED_ID), incident('RESOLVED', RESOLVED_ID)],
    });

    expect(screen.queryByText(/severity/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/^(Critical|High|Medium|Low)$/)).not.toBeInTheDocument();
    expect(screen.queryByText(/notified|acknowledged by|responded by/i)).not.toBeInTheDocument();
    // Only backend-reported status vocabulary appears as badges.
    expect(screen.getByText('Escalated')).toBeInTheDocument();
  });

  it('exposes accessible queue structure and action labels', () => {
    renderView({
      incidents: [incident('ESCALATED', ESCALATED_ID), incident('PENDING_VERIFICATION', PENDING_ID)],
    });

    const queue = screen.getByRole('list', { name: 'Priority alert queue' });
    expect(within(queue).getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getAllByRole('button', { name: /Open incident/ })).toHaveLength(2);
    expect(screen.getByText('Priority 1 of 2')).toBeInTheDocument();
    expect(screen.getByText('Awaiting verification')).toBeInTheDocument();
  });
});

describe('priority alert queue integration', () => {
  it('shows the highest-priority actionable incident first and opens details', async () => {
    const user = userEvent.setup();
    const escalated = incident('ESCALATED', ESCALATED_ID, { createdAt: timestamp(-100) });
    const pending = incident('PENDING_VERIFICATION', PENDING_ID, {
      createdAt: timestamp(-6000),
      deadline: timestamp(30),
    });
    installDashboardMock({
      overview: overviewResponse(SUBJECT_ID, { activeIncident: ESCALATED_ID }),
      incidents: [pending, escalated],
      detailById: { [ESCALATED_ID]: escalated, [PENDING_ID]: pending },
    });
    render(<App />);

    await navigateToIncidents(user);
    const items = queueItems();
    expect(items[0]).toHaveTextContent(shortId(ESCALATED_ID));
    expect(items[1]).toHaveTextContent(shortId(PENDING_ID));

    await user.click(within(items[1]).getByRole('button', { name: /Open incident/ }));
    expect(await screen.findByText(PENDING_ID)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Verification' })).toBeInTheDocument();
  });

  it('keeps resolved incidents out of the queue but visible in the resolved group', async () => {
    const user = userEvent.setup();
    const escalated = incident('ESCALATED', ESCALATED_ID);
    const falseAlarm = incident('RESOLVED_FALSE_ALARM', FALSE_ALARM_ID, {
      createdAt: timestamp(-5000),
    });
    installDashboardMock({
      overview: overviewResponse(SUBJECT_ID, { activeIncident: ESCALATED_ID }),
      incidents: [escalated, falseAlarm],
      detailById: { [ESCALATED_ID]: escalated, [FALSE_ALARM_ID]: falseAlarm },
    });
    render(<App />);

    await navigateToIncidents(user);
    const items = queueItems();
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent(shortId(ESCALATED_ID));

    const resolvedHeading = screen.getByRole('heading', { name: 'Resolved incidents' });
    const resolvedGroup = resolvedHeading.parentElement?.parentElement;
    expect(resolvedGroup).toBeTruthy();
    expect(screen.getAllByText(shortId(FALSE_ALARM_ID)).length).toBe(1);
    expect(
      within(screen.getByRole('list', { name: 'Priority alert queue' })).queryByText(
        shortId(FALSE_ALARM_ID),
      ),
    ).not.toBeInTheDocument();
  });

  it('updates the queue when the existing polling refresh delivers new backend state', async () => {
    const user = userEvent.setup();
    const escalated = incident('ESCALATED', ESCALATED_ID);
    const mock = installDashboardMock({
      overview: overviewResponse(SUBJECT_ID, { activeIncident: ESCALATED_ID }),
      incidents: [escalated],
      detailById: { [ESCALATED_ID]: escalated },
    });
    render(<App />);

    await navigateToIncidents(user);
    expect(queueItems()).toHaveLength(1);
    expect(screen.getByText('Priority 1 of 1')).toBeInTheDocument();

    const resolvedNow: IncidentSummary = { ...escalated, status: 'RESOLVED', resolved_at: timestamp() };
    mock.update({
      overview: overviewResponse(SUBJECT_ID),
      incidents: [resolvedNow],
      detailById: { [ESCALATED_ID]: resolvedNow },
    });
    await user.click(screen.getByRole('button', { name: /Reload/ }));

    expect(await screen.findByText('No actionable alerts')).toBeInTheDocument();
    expect(screen.getAllByText(shortId(ESCALATED_ID)).length).toBeGreaterThan(0);
    expect(screen.queryByText('Priority 1 of 1')).not.toBeInTheDocument();
  });

  it('clears the previous subject queue when the selected subject changes', async () => {
    const user = userEvent.setup();
    const firstIncident = incident('ESCALATED', ESCALATED_ID, { subjectId: SUBJECT_ID });
    const secondIncident = incident('PENDING_VERIFICATION', SECOND_INCIDENT_ID, {
      subjectId: SECOND_SUBJECT_ID,
    });
    installDashboardMock({
      authorizedSubjects: [authorized(SUBJECT_ID), authorized(SECOND_SUBJECT_ID)],
      overviewBySubject: {
        [SUBJECT_ID]: overviewResponse(SUBJECT_ID, { activeIncident: ESCALATED_ID }),
        [SECOND_SUBJECT_ID]: overviewResponse(SECOND_SUBJECT_ID),
      },
      incidentsBySubject: {
        [SUBJECT_ID]: [firstIncident],
        [SECOND_SUBJECT_ID]: [secondIncident],
      },
      detailById: { [ESCALATED_ID]: firstIncident, [SECOND_INCIDENT_ID]: secondIncident },
    });
    render(<App />);

    const selector = await screen.findByRole('combobox', { name: 'Select monitored subject' });
    await user.selectOptions(selector, SUBJECT_ID);
    await navigateToIncidents(user);
    expect(queueItems()[0]).toHaveTextContent(shortId(ESCALATED_ID));

    await user.selectOptions(selector, SECOND_SUBJECT_ID);
    const updated = await screen.findByRole('list', { name: 'Priority alert queue' });
    expect(within(updated).getAllByRole('listitem')[0]).toHaveTextContent(
      shortId(SECOND_INCIDENT_ID),
    );
    expect(screen.queryByText(shortId(ESCALATED_ID))).not.toBeInTheDocument();
    expect(screen.queryByText(shortId(RESOLVED_ID))).not.toBeInTheDocument();
  });
});
