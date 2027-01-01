import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RecentClips } from './components/RecentClips.tsx';
import { itemFromEvent } from './lib/clips.ts';
import type { HubEvent } from './api/types.ts';
import { EventsPage } from './pages/EventsPage.tsx';
import { setInstanceTimeZone } from './lib/time.ts';
import { apiError, camera, hubEvent, json, stubHub, type Handler } from './test/hub.ts';

const reviewer = (id: string, name: string) => ({ ...camera(id, name), actions: ['view_archive', 'review'] });
const manual = (id: string, over: Record<string, unknown> = {}) =>
  hubEvent(id, { source: 'manual', producer_node_id: null, footage: { state: 'unknown' }, ...over });

function open(events: () => unknown[], cameras: unknown[], routes: Record<string, Handler> = {}, at = '/events') {
  const hub = stubHub({
    'GET /events': () => json(200, { events: events(), next_cursor: null }),
    'GET /cameras': () => json(200, { cameras, next_cursor: null }),
    ...routes,
  });
  render(<MemoryRouter initialEntries={[at]}><EventsPage /></MemoryRouter>);
  return hub;
}

describe('events page', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-11-14T18:00:00Z'));
    setInstanceTimeZone('America/Sao_Paulo');
  });
  afterEach(() => {
    setInstanceTimeZone(null);
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('creates an event at the moment the camera page sent, to the second', async () => {
    let made: unknown[] = [];
    const hub = open(() => made, [reviewer('cam01', 'Front door'), reviewer('cam02', 'Garage')], {
      'POST /cameras/cam02/events': () => {
        made = [manual('1', { camera_id: 'cam02', description: 'Parcel' })];
        return json(201, made[0]);
      },
    }, '/events?camera=cam02&at=2026-11-14T17:40:12Z');
    const form = await screen.findByRole('form', { name: 'New event' });
    expect(within(form).getByLabelText('Camera')).toHaveValue('cam02');
    expect(within(form).getByLabelText('Start')).toHaveValue('2026-11-14T14:40:12');   // in the display zone
    await userEvent.selectOptions(within(form).getByLabelText('Severity'), 'alert');
    await userEvent.type(within(form).getByLabelText('Note'), ' Parcel ');
    await userEvent.click(within(form).getByRole('button', { name: 'Create event' }));
    expect(await screen.findByText('Parcel')).toBeInTheDocument();
    expect(hub.find('POST', '/cameras/cam02/events')[0]?.body).toEqual({
      event_id: expect.stringMatching(/^[0-9a-f-]{36}$/) as string,
      label: 'person', severity: 'alert', start_utc: '2026-11-14T17:40:12.000Z', description: 'Parcel',
    });
    expect(within(form).getByLabelText('Note')).toHaveValue('');
    expect(screen.getByRole('link', { name: 'Open recordings' })).toHaveAttribute('href', '/camera/cam02?at=2026-11-14T10%3A00%3A00Z');
  });

  it('keeps the form filled when the hub refuses', async () => {
    open(() => [], [reviewer('cam01', 'Front door')], { 'POST /cameras/cam01/events': () => apiError(400, 'window_too_large') });
    await userEvent.type(await screen.findByLabelText('Note'), 'Gate');
    await userEvent.click(screen.getByRole('button', { name: 'Create event' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The time window is too long.');
    expect(screen.getByLabelText('Note')).toHaveValue('Gate');
  });

  it('marks an event reviewed, and asks the hub for the others only', async () => {
    let reviewed = false;
    let asked: string | null = null;
    open(() => [], [reviewer('cam01', 'Front door')], {
      'GET /events': ({ url }) => {
        asked = url.searchParams.get('reviewed');
        return json(200, { events: [manual('1', { reviewed })], next_cursor: null });
      },
      'PUT /events/*/review': (req) => {
        reviewed = (req.body as { reviewed: boolean }).reviewed;
        return json(200, manual('1', { reviewed }));
      },
    });
    await userEvent.click(await screen.findByRole('button', { name: 'Mark reviewed' }));
    expect(await screen.findByRole('button', { name: 'Mark not reviewed' })).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText('Not reviewed only'));
    await waitFor(() => expect(asked).toBe('false'));
  });

  it('deletes a manual event only after a confirmation', async () => {
    let events = [manual('1')];
    const hub = open(() => events, [reviewer('cam01', 'Front door')], {
      'DELETE /events/*': () => {
        events = [];
        return new Response(null, { status: 204 });
      },
    });
    await userEvent.click(await screen.findByRole('button', { name: /^Delete the event of/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await userEvent.click(screen.getByRole('button', { name: /^Delete the event of/ }));
    expect(hub.calls.some((c) => c.method === 'DELETE')).toBe(false);
    await userEvent.click(screen.getByRole('button', { name: 'Delete for good' }));
    expect(await screen.findByText('No events match.')).toBeInTheDocument();
  });

  it('offers no form, review or delete without the grant, and no delete for a detector event', async () => {
    open(() => [manual('1', { camera_id: 'cam02' }), hubEvent('2')], [reviewer('cam01', 'Front door'), camera('cam02', 'Garage')]);
    expect(await screen.findAllByRole('button', { name: 'Mark reviewed' })).toHaveLength(1);
    expect(screen.queryByRole('button', { name: /^Delete/ })).toBeNull();
    expect([...(await screen.findByRole('form')).querySelectorAll('option')].map((o) => o.textContent)).not.toContain('Garage');
  });

  it('shows no form to a viewer', async () => {
    open(() => [], [camera('cam01', 'Front door')]);
    expect(await screen.findByText('No events match.')).toBeInTheDocument();
    expect(screen.queryByRole('form')).toBeNull();
  });
});

describe('recent clips on the camera page', () => {
  it('calls the footage of an event expired only when it is', () => {
    const at = (id: string, state: string) =>
      itemFromEvent(manual(id, { description: `Event ${id}`, footage: { state } }) as unknown as HubEvent);
    const show = (state: string) => render(
      <MemoryRouter>
        <RecentClips cameraId="cam01" clips={{ status: 'ready', data: [at('1', state)] }} cameraName="Front door" timeZone="UTC" onPlay={() => {}} />
      </MemoryRouter>,
    );
    const unknown = show('unknown');
    expect(screen.queryByText('Footage expired')).toBeNull();
    expect(screen.getByRole('button', { name: /^Play/ })).toBeInTheDocument();
    unknown.unmount();
    show('expired');
    expect(screen.getByText('Footage expired')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Play/ })).toBeNull();
  });
});
