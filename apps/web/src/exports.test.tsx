import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ExportsPage } from './pages/ExportsPage.tsx';
import { setInstanceTimeZone } from './lib/time.ts';
import { apiError, camera, exportJob, json, stubHub, type Handler } from './test/hub.ts';

const QUOTA = { used_bytes: 0, max_bytes: 10_000_000_000 };
const withExport = (id: string, name: string) => ({ ...camera(id, name), actions: ['view_archive', 'export'] });

function open(jobs: () => unknown[], cameras: unknown[], routes: Record<string, Handler> = {}) {
  const hub = stubHub({
    'GET /exports': () => json(200, { jobs: jobs(), quota: QUOTA }),
    'GET /cameras': () => json(200, { cameras, next_cursor: null }),
    ...routes,
  });
  render(<ExportsPage />);
  return hub;
}

describe('exports page', () => {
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

  it('orders the range typed in the display zone and follows the job until it is ready', async () => {
    let state: string | null = null;
    const hub = open(() => (state ? [exportJob('1', { state, byte_length: state === 'ready' ? 5_000_000 : null })] : []),
      [camera('cam02', 'Garage'), withExport('cam01', 'Front door')], {
        'POST /exports': () => {
          state = 'running';
          return json(202, exportJob('1', { state, byte_length: null }));
        },
      });
    const start = await screen.findByLabelText('Start');
    expect(start).toHaveValue('2026-11-14T14:40');   // 17:40 UTC in the display zone
    expect([...screen.getByLabelText<HTMLSelectElement>('Camera').options].map((o) => o.text)).toEqual(['Front door']);
    await userEvent.click(screen.getByRole('button', { name: 'Export' }));
    expect(await screen.findByText('Running')).toBeInTheDocument();
    expect(hub.find('POST', '/exports')[0]?.body).toEqual({
      export_id: expect.stringMatching(/^[0-9a-f-]{36}$/) as string,
      camera_id: 'cam01', from_utc: '2026-11-14T17:40:00.000Z', to_utc: '2026-11-14T17:50:00.000Z',
    });
    state = 'ready';
    const link = await screen.findByRole('link', { name: 'Download' }, { timeout: 4000 });
    expect(link).toHaveAttribute('href', expect.stringMatching(/\/exports\/[^/]+\/download$/));
  });

  it('shows why the hub refused a new export', async () => {
    open(() => [], [withExport('cam01', 'Front door')], { 'POST /exports': () => apiError(409, 'export_no_space') });
    await userEvent.click(await screen.findByRole('button', { name: 'Export' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The hub disk has no room for this export.');
  });

  it('offers no form without the export permission', async () => {
    open(() => [], [camera('cam01', 'Front door')]);
    expect(await screen.findByText('No exports yet.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Export' })).toBeNull();
  });

  it('names the reason of a failed job and deletes it', async () => {
    let jobs = [exportJob('1', { state: 'failed', failure_code: 'interrupted', byte_length: null })];
    const hub = open(() => jobs, [withExport('cam01', 'Front door')], {
      'DELETE /exports/*': () => {
        jobs = [];
        return new Response(null, { status: 204 });
      },
    });
    expect(await screen.findByText('Failed (the hub restarted)')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /^Delete the export of Front door/ }));
    await waitFor(() => expect(screen.getByText('No exports yet.')).toBeInTheDocument());
    expect(hub.calls.filter((c) => c.method === 'DELETE')).toHaveLength(1);
  });
});
