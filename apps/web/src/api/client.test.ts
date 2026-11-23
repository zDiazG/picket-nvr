import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError, buildUrl, getCoverage, request, setCsrfToken } from './client.ts';

const fetchMock = vi.fn<typeof fetch>();

function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } });
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal('fetch', fetchMock);
  setCsrfToken('tok-123');
});
afterEach(() => vi.unstubAllGlobals());

function headersOf(call: number): Headers {
  return new Headers(fetchMock.mock.calls[call]?.[1]?.headers as HeadersInit);
}

describe('request', () => {
  it('sends the CSRF header on unsafe methods only', async () => {
    fetchMock.mockImplementation(() => Promise.resolve(json(200, {})));
    await request('/x');
    await request('/x', { method: 'POST', body: {} });
    await request('/x', { method: 'DELETE' });
    expect(headersOf(0).get('X-CSRF-Token')).toBeNull();
    expect(headersOf(1).get('X-CSRF-Token')).toBe('tok-123');
    expect(headersOf(2).get('X-CSRF-Token')).toBe('tok-123');
  });

  it('sends JSON bodies with a JSON content type and the cookie', async () => {
    fetchMock.mockResolvedValue(json(200, {}));
    await request('/session', { method: 'POST', body: { a: 1 } });
    const init = fetchMock.mock.calls[0]?.[1];
    expect(init?.body).toBe('{"a":1}');
    expect(init?.credentials).toBe('same-origin');
    expect(headersOf(0).get('Content-Type')).toBe('application/json');
  });

  it('returns undefined on 204', async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    await expect(request('/session', { method: 'DELETE' })).resolves.toBeUndefined();
  });

  it('turns an Error body into a HubError', async () => {
    fetchMock.mockResolvedValue(json(403, { code: 'csrf_failed', message: 'no', request_id: 'r1' }));
    const err = await request('/x', { method: 'POST' }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(HubError);
    expect(err).toMatchObject({ status: 403, code: 'csrf_failed', requestId: 'r1' });
  });

  it('reads Retry-After on 429 and copes with a non-JSON error', async () => {
    fetchMock.mockResolvedValue(new Response('slow down', { status: 429, headers: { 'Retry-After': '30' } }));
    const err = (await request('/session', { method: 'POST' }).catch((e: unknown) => e)) as HubError;
    expect(err.status).toBe(429);
    expect(err.retryAfter).toBe(30);
    expect(err.code).toBe('http_429');
  });
});

describe('urls and paging', () => {
  it('builds query strings and skips empty values', () => {
    expect(buildUrl('/cameras', { limit: 5, cursor: undefined, flag: false })).toBe('/api/v1/cameras?limit=5&flag=false');
    expect(buildUrl('/me')).toBe('/api/v1/me');
  });

  it('follows coverage cursors until the last page', async () => {
    const iv = (h: number) => ({ start_utc: `2026-11-14T0${h}:00:00Z`, end_utc: `2026-11-14T0${h + 1}:00:00Z`, state: 'recorded' });
    fetchMock
      .mockResolvedValueOnce(json(200, { camera_id: 'cam01', intervals: [iv(0)], next_cursor: 'c2' }))
      .mockResolvedValueOnce(json(200, { camera_id: 'cam01', intervals: [iv(1)], next_cursor: null }));
    const out = await getCoverage('cam01', '2026-11-14T00:00:00Z', '2026-11-15T00:00:00Z');
    expect(out).toHaveLength(2);
    const second = String(fetchMock.mock.calls[1]?.[0]);
    expect(second).toContain('cursor=c2');
    expect(second).toContain('from=2026-11-14T00%3A00%3A00Z');
  });
});
