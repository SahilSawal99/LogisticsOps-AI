/**
 * Waking the backend: the cases that matter, with fetch and time supplied.
 *
 * The most important test here is the one where waiting cannot help. With no
 * backend configured, the static host answers `/api/*` itself, and a page
 * that sat on "starting up" for ninety seconds before admitting that would be
 * worse than the instant failure it replaced.
 */

import { describe, expect, it, vi } from 'vitest';
import { busyMessage, isProxyUnavailable, waitUntilAwake } from './backend';

/** A fake clock that advances only when the code under test sleeps. */
function clock() {
  let t = 0;
  return {
    now: () => t,
    sleep: async (ms: number) => {
      t += ms;
    },
  };
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });

const html = (status: number) =>
  new Response('<!DOCTYPE html><html></html>', {
    status,
    headers: { 'content-type': 'text/html; charset=utf-8' },
  });

/** A fetch that returns each response in turn, then repeats the last. */
function sequence(...responses: Array<Response | Error>) {
  let i = 0;
  return vi.fn(async () => {
    const next = responses[Math.min(i++, responses.length - 1)];
    if (next instanceof Error) throw next;
    return next.clone();
  });
}

describe('waitUntilAwake', () => {
  it('returns at once when the backend is already up', async () => {
    const fetchImpl = sequence(json({ status: 'alive' }));
    const onWaiting = vi.fn();

    const result = await waitUntilAwake('', { fetchImpl, onWaiting, ...clock() });

    expect(result).toBe('awake');
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(onWaiting).not.toHaveBeenCalled();
  });

  it('waits through a cold start: proxy errors, then alive', async () => {
    const fetchImpl = sequence(
      new TypeError('network'),
      json({}, 502),
      json({}, 503),
      html(504),
      json({ status: 'alive' }),
    );
    const onWaiting = vi.fn();

    const result = await waitUntilAwake('', { fetchImpl, onWaiting, ...clock() });

    expect(result).toBe('awake');
    expect(fetchImpl).toHaveBeenCalledTimes(5);
    // Announced once, not once per attempt.
    expect(onWaiting).toHaveBeenCalledTimes(1);
  });

  it('gives up at the deadline rather than waiting forever', async () => {
    const fetchImpl = sequence(json({}, 502));
    const time = clock();

    const result = await waitUntilAwake('', {
      fetchImpl,
      deadlineMs: 30_000,
      intervalMs: 2_000,
      ...time,
    });

    expect(result).toBe('unreachable');
    expect(time.now()).toBeLessThanOrEqual(30_000);
    expect(fetchImpl.mock.calls.length).toBeGreaterThan(5);
  });

  it('does not wait at all when no backend is configured (404 page)', async () => {
    // What the live site answered when LOG-002 was audited.
    const fetchImpl = sequence(html(404));
    const onWaiting = vi.fn();
    const time = clock();

    const result = await waitUntilAwake('', { fetchImpl, onWaiting, ...time });

    expect(result).toBe('not_configured');
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(onWaiting).not.toHaveBeenCalled();
    expect(time.now()).toBe(0);
  });

  it('does not mistake the SPA fallback (200 + index.html) for a live backend', async () => {
    // With no proxy rule, `/*  /index.html  200` answers /api/health/live with
    // the page itself. A 200 is not proof of a backend.
    const fetchImpl = sequence(html(200));

    expect(await waitUntilAwake('', { fetchImpl, ...clock() })).toBe('not_configured');
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('does not accept a JSON 200 that is not the liveness answer', async () => {
    const fetchImpl = sequence(json({ status: 'starting' }), json({ status: 'alive' }));
    expect(await waitUntilAwake('', { fetchImpl, ...clock() })).toBe('awake');
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it('checks the liveness endpoint with GET, never the chat endpoint', async () => {
    const fetchImpl = sequence(json({ status: 'alive' }));
    await waitUntilAwake('https://api.example', { fetchImpl, ...clock() });

    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('https://api.example/api/health/live');
    expect(init.method).toBe('GET');
  });
});

describe('isProxyUnavailable', () => {
  it.each([502, 503, 504])('treats %i as "the request never arrived"', (status) => {
    expect(isProxyUnavailable(status)).toBe(true);
  });

  it.each([200, 400, 404, 422, 429, 500])('does not treat %i as safe to resend', (status) => {
    // 500 in particular: the backend received the message and failed on it,
    // so sending it again could record it twice.
    expect(isProxyUnavailable(status)).toBe(false);
  });
});

describe('busyMessage', () => {
  it.each([
    [null, 'in a minute'],
    [30, 'in a minute'],
    [60, 'in a minute'],
    [600, 'in about 10 minutes'],
    [3600, 'later today'],
  ])('Retry-After %s says "%s"', (seconds, when) => {
    expect(busyMessage(seconds as number | null)).toContain(when);
  });

  it('never says the service could not be reached', () => {
    // It was reached, and it said no.
    expect(busyMessage(60)).not.toContain('could not be reached');
  });

  it('treats 429 as "do not resend blind"', () => {
    // A 429 is an answer from the backend, not a proxy failure: the message
    // was received and refused, so it must not be retried automatically.
    expect(isProxyUnavailable(429)).toBe(false);
  });
});
