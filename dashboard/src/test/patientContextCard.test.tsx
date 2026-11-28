import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import App from '../App';
import { PatientContextCard } from '../components/PatientContextCard';
import type { HealthReading, IncidentSummary, LocationSnapshot } from '../api/types';
import {
  INCIDENT_ID,
  SECOND_SUBJECT_ID,
  SUBJECT_ID,
  incidentResponse,
  locationSnapshot,
  overviewResponse,
  timestamp,
} from './apiFixtures';
import { installDashboardMock } from './mockApi';

interface CardProps {
  subjectUserId?: string | null;
  monitoringStatus?: string | null;
  latestReading?: HealthReading | null;
  activeIncidentId?: string | null;
  incidentStatus?: string | null;
  incident?: IncidentSummary | null;
  location?: LocationSnapshot | null;
  locationLoading?: boolean;
  locationError?: Error | null;
}

function baseProps(overrides: CardProps = {}) {
  return {
    subjectUserId: SUBJECT_ID,
    monitoringStatus: 'NORMAL',
    latestReading: {
      reading_id: 'e4f5a6b7-5555-4555-8555-555555555555',
      heart_rate_bpm: 78,
      observed_at: timestamp(-30),
      source_kind: 'SIMULATED',
    } as HealthReading,
    incident: null as IncidentSummary | null,
    incidentStatus: null as string | null,
    activeIncidentId: null as string | null,
    location: null as LocationSnapshot | null,
    locationLoading: false,
    locationError: null as Error | null,
    ...overrides,
  };
}

function renderCard(overrides: CardProps = {}) {
  return render(<PatientContextCard {...baseProps(overrides)} />);
}

const authorized = (subjectId: string) => ({
  subject_user_id: subjectId,
  granted_at: timestamp(-1000),
  revoked_at: null,
});

beforeEach(() => {
  sessionStorage.setItem('sahyog_token', 'mock-jwt-token-for-testing');
});

describe('Patient context card', () => {
  it('shows the subject identifier instead of an invented name', () => {
    renderCard();

    expect(screen.getByText('a1b2c3d4…')).toBeInTheDocument();
    expect(screen.getByText(/does not provide a display name/i)).toBeInTheDocument();
    expect(screen.queryByText(/Meera Sharma/i)).not.toBeInTheDocument();
  });

  it('shows the latest heart rate with its timestamp and reported source', () => {
    renderCard();

    expect(screen.getByText('78 bpm')).toBeInTheDocument();
    expect(screen.getByText('Simulated reading')).toBeInTheDocument();
    // Relative age and absolute timestamp of the reading.
    expect(screen.getByText('Just now')).toBeInTheDocument();
    expect(screen.getByText(/·/)).toBeInTheDocument();
  });

  it('shows the monitoring status reported by the backend', () => {
    renderCard({ monitoringStatus: 'NORMAL' });

    expect(screen.getByText('Normal')).toBeInTheDocument();
    expect(
      screen.getByText(/no anomaly is currently indicated by the backend/i),
    ).toBeInTheDocument();
  });

  it('shows the active incident status and its creation time when available', () => {
    const incident = incidentResponse('ESCALATED');
    renderCard({
      monitoringStatus: 'INCIDENT_ACTIVE',
      incident,
      incidentStatus: 'ESCALATED',
      activeIncidentId: incident.incident_id,
    });

    expect(screen.getByText('Escalated')).toBeInTheDocument();
    expect(screen.getByText('b2c3d4e5…')).toBeInTheDocument();
    expect(screen.getByText(/^Created/)).toBeInTheDocument();
  });

  it('reports no active incident when the backend reports none', () => {
    renderCard();

    expect(screen.getByText('No active incident')).toBeInTheDocument();
    expect(screen.getByText(/did not report an active incident/i)).toBeInTheDocument();
  });

  it('shows Unavailable instead of zero when the backend returns no reading', () => {
    renderCard({ latestReading: null });

    expect(screen.getAllByText('Unavailable').length).toBeGreaterThan(0);
    expect(screen.queryByText('0 bpm')).not.toBeInTheDocument();
    expect(screen.queryByText(/\d+\s*bpm/i)).not.toBeInTheDocument();
    expect(screen.getByText(/No value is substituted/i)).toBeInTheDocument();
  });

  it('shows an unavailable location without fabricating coordinates', () => {
    renderCard({ location: null });

    expect(screen.getByText('Unavailable')).toBeInTheDocument();
    expect(screen.queryByText(/\d+\.\d+,\s*\d+\.\d+/)).not.toBeInTheDocument();
    expect(screen.getByText(/No authorised location snapshot/i)).toBeInTheDocument();
  });

  it('reports a loading location state without data', () => {
    renderCard({ location: null, locationLoading: true });

    expect(screen.getByText(/Loading authorised location/i)).toBeInTheDocument();
    expect(screen.queryByText(/\d+\.\d+,\s*\d+\.\d+/)).not.toBeInTheDocument();
  });

  it('labels a stale location as the last known location', () => {
    renderCard({ location: { ...locationSnapshot(SUBJECT_ID), is_stale: true } });

    expect(screen.getByText('Stale location')).toBeInTheDocument();
    expect(screen.getByText(/Last known location only/i)).toBeInTheDocument();
    expect(screen.getByText('18.52040, 73.85670')).toBeInTheDocument();
  });

  it('labels a fresh location as fresh', () => {
    renderCard({ location: locationSnapshot(SUBJECT_ID) });

    expect(screen.getByText('Fresh location')).toBeInTheDocument();
    expect(screen.queryByText('Stale location')).not.toBeInTheDocument();
  });

  it('applies the dashboard-side freshness threshold to the reading', () => {
    const { rerender } = renderCard({
      latestReading: {
        reading_id: 'e4f5a6b7-5555-4555-8555-555555555555',
        heart_rate_bpm: 78,
        observed_at: timestamp(-300),
        source_kind: 'SIMULATED',
      },
    });

    // 300 s is beyond the dashboard's 120 s local threshold.
    expect(screen.getByText('Stale')).toBeInTheDocument();
    expect(
      screen.getByText(/dashboard's local threshold, not by backend-reported freshness/i),
    ).toBeInTheDocument();

    rerender(
      <PatientContextCard
        {...baseProps({
          latestReading: {
            reading_id: 'e4f5a6b7-5555-4555-8555-555555555555',
            heart_rate_bpm: 78,
            observed_at: timestamp(-30),
            source_kind: 'SIMULATED',
          },
        })}
      />,
    );

    // 30 s is within the same local threshold.
    expect(screen.getByText('Fresh')).toBeInTheDocument();
    expect(screen.queryByText('Stale')).not.toBeInTheDocument();
  });

  it('never renders fabricated contact, allergy or medical-note content', () => {
    renderCard({ location: locationSnapshot(SUBJECT_ID) });

    expect(screen.queryByText(/emergency contact/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/allerg/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/medical (note|history|condition)/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/\+\d+/)).not.toBeInTheDocument();
  });

  it('shows an unavailable subject state when no subject is selected', () => {
    renderCard({ subjectUserId: null });

    expect(screen.getByText('No subject selected')).toBeInTheDocument();
  });
});

describe('Patient context card subject scoping', () => {
  it('does not retain the previous subject context after a subject switch', async () => {
    const user = userEvent.setup();
    const secondLocation = {
      ...locationSnapshot(SECOND_SUBJECT_ID),
      latitude: 19.076,
      longitude: 72.8777,
    };
    installDashboardMock({
      authorizedSubjects: [authorized(SUBJECT_ID), authorized(SECOND_SUBJECT_ID)],
      overviewBySubject: {
        [SUBJECT_ID]: overviewResponse(SUBJECT_ID),
        [SECOND_SUBJECT_ID]: overviewResponse(SECOND_SUBJECT_ID, { bpm: 91 }),
      },
      incidentsBySubject: { [SUBJECT_ID]: [], [SECOND_SUBJECT_ID]: [] },
      locationBySubject: {
        [SUBJECT_ID]: locationSnapshot(SUBJECT_ID),
        [SECOND_SUBJECT_ID]: secondLocation,
      },
    });
    render(<App />);

    const selector = await screen.findByRole('combobox', { name: 'Select monitored subject' });
    await user.selectOptions(selector, SUBJECT_ID);
    expect((await screen.findAllByText('78 bpm')).length).toBeGreaterThan(0);
    expect(
      (await screen.findAllByText('18.52040, 73.85670')).length,
    ).toBeGreaterThan(0);

    await user.selectOptions(selector, SECOND_SUBJECT_ID);
    expect((await screen.findAllByText('91 bpm')).length).toBeGreaterThan(0);
    expect(
      (await screen.findAllByText('19.07600, 72.87770')).length,
    ).toBeGreaterThan(0);
    expect(screen.queryByText('78 bpm')).not.toBeInTheDocument();
    expect(screen.queryByText('18.52040, 73.85670')).not.toBeInTheDocument();
    expect(screen.queryByText(INCIDENT_ID)).not.toBeInTheDocument();
  });
});
