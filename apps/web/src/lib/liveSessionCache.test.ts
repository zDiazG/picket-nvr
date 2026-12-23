import { afterEach, describe, expect, it, vi } from 'vitest';
import { setCsrfToken } from '../api/client.ts';
import { json, liveSession, stubHub } from '../test/hub.ts';
import { acquireLiveSession, clearLiveSessionCache, LIVE_SESSION_GRACE_MS } from './liveSessionCache.ts';

afterEach(() => {
  clearLiveSessionCache();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  setCsrfToken(null);
});

function mockHub() {
  setCsrfToken('csrf-token-abcdefghijklmnopqrstuvwxyz0123');
  return stubHub({
    'POST /cameras/cam01/live': ({ body }) => json(201, liveSession('cam01', (body as { session_id: string }).session_id)),
    'DELETE /live-sessions/unused': () => new Response(null, { status: 204 }),
  });
}

describe('live session cache', () => {
  it('reuses an idle camera session during the grace period', async () => {
    vi.useFakeTimers();
    const hub = mockHub();
    const first = await acquireLiveSession('cam01');
    const id = first.session.session_id;
    first.release();

    await vi.advanceTimersByTimeAsync(LIVE_SESSION_GRACE_MS - 1);
    const second = await acquireLiveSession('cam01');
    expect(second.session.session_id).toBe(id);
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(1);
    expect(hub.find('DELETE', `/live-sessions/${id}`)).toHaveLength(0);
    second.release(false);
    expect(hub.find('DELETE', `/live-sessions/${id}`)).toHaveLength(1);
  });

  it('lets a replacement mount claim a cached session before the prior effect settles', async () => {
    const hub = mockHub();
    const first = await acquireLiveSession('cam01');
    const id = first.session.session_id;
    first.release();

    const oldMount = new AbortController();
    const abandoned = acquireLiveSession('cam01', oldMount.signal);
    oldMount.abort();
    const replacement = acquireLiveSession('cam01');
    await expect(abandoned).rejects.toMatchObject({ name: 'AbortError' });
    const lease = await replacement;
    expect(lease.session.session_id).toBe(id);
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(1);
    lease.release(false);
  });

  it('ends an idle session at the grace deadline and creates a fresh one later', async () => {
    const hub = mockHub();
    vi.useFakeTimers();
    const first = await acquireLiveSession('cam01');
    const firstId = first.session.session_id;
    first.release();
    await vi.advanceTimersByTimeAsync(LIVE_SESSION_GRACE_MS);
    expect(hub.find('DELETE', `/live-sessions/${firstId}`)).toHaveLength(1);

    const second = await acquireLiveSession('cam01');
    expect(second.session.session_id).not.toBe(firstId);
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(2);
    second.release(false);
  });

  it('keeps simultaneous tiles on distinct sessions and deletes the extra idle session', async () => {
    const hub = mockHub();
    const first = await acquireLiveSession('cam01');
    const second = await acquireLiveSession('cam01');
    expect(second.session.session_id).not.toBe(first.session.session_id);
    first.release();
    second.release();
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(2);
    expect(hub.find('DELETE', `/live-sessions/${second.session.session_id}`)).toHaveLength(1);
  });

  it('lets a replacement mount claim an in-flight session abandoned by the prior mount', async () => {
    setCsrfToken('csrf-token-abcdefghijklmnopqrstuvwxyz0123');
    let resolvePost!: (response: Response) => void;
    const response = new Promise<Response>((resolve) => { resolvePost = resolve; });
    const hub = stubHub({
      'POST /cameras/cam01/live': ({ body }) => {
        const id = (body as { session_id: string }).session_id;
        return response.then(() => json(201, liveSession('cam01', id)));
      },
      'DELETE /live-sessions/unused': () => new Response(null, { status: 204 }),
    });
    const oldMount = new AbortController();
    const abandoned = acquireLiveSession('cam01', oldMount.signal);
    await vi.waitFor(() => expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(1));
    oldMount.abort();
    const replacement = acquireLiveSession('cam01');
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(1);
    resolvePost(new Response());

    await expect(abandoned).rejects.toMatchObject({ name: 'AbortError' });
    const lease = await replacement;
    expect(lease.session.session_id).toBe((hub.find('POST', '/cameras/cam01/live')[0]?.body as { session_id: string }).session_id);
    lease.release(false);
  });

  it('keeps simultaneous pending tiles on separate live sessions', async () => {
    const hub = mockHub();
    const [first, second] = await Promise.all([acquireLiveSession('cam01'), acquireLiveSession('cam01')]);
    expect(first.session.session_id).not.toBe(second.session.session_id);
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(2);
    first.release();
    second.release(false);
  });

  it('keeps profile preferences in separate cached sessions', async () => {
    const hub = mockHub();
    const sd = await acquireLiveSession('cam01', undefined, 'sd');
    sd.release();
    const auto = await acquireLiveSession('cam01', undefined, 'auto');
    expect(auto.session.session_id).not.toBe(sd.session.session_id);
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(2);
    expect(hub.find('POST', '/cameras/cam01/live').map((call) => (call.body as { profile_preference: string }).profile_preference)).toEqual(['sd', 'auto']);
    auto.release(false);
    expect(hub.find('DELETE', `/live-sessions/${auto.session.session_id}`)).toHaveLength(1);
    expect(hub.find('DELETE', `/live-sessions/${sd.session.session_id}`)).toHaveLength(0);
  });

  it('clears idle sessions on sign-out and prevents active sessions from returning to the cache', async () => {
    const hub = mockHub();
    const active = await acquireLiveSession('cam01');
    const activeId = active.session.session_id;
    active.release();
    const next = await acquireLiveSession('cam01');
    const nextId = next.session.session_id;
    clearLiveSessionCache();
    expect(hub.find('DELETE', `/live-sessions/${activeId}`)).toHaveLength(0);
    expect(hub.find('DELETE', `/live-sessions/${nextId}`)).toHaveLength(0);
    next.release();
    expect(hub.find('DELETE', `/live-sessions/${nextId}`)).toHaveLength(1);
  });
});
