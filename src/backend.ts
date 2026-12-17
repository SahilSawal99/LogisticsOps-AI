/**
 * Waking the backend before the customer's message is sent.
 *
 * The backend runs on a free tier that sleeps after 15 minutes idle, and
 * waking it takes far longer than the 15 seconds a chat request is allowed.
 * Without this, the first message after a quiet spell always failed with
 * "The service could not be reached" — the error a visitor would see first,
 * on a service that was in fact fine.
 *
 * The fix is to wait on the *health* endpoint, not on the chat request:
 *
 * - `GET /api/health/live` is cheap and idempotent, so it can be retried as
 *   often as needed. A chat `POST` cannot: a request that timed out may still
 *   have reached the backend, and retrying it would record the customer's
 *   message twice.
 * - So the page waits until the backend answers `{"status":"alive"}`, and
 *   only then sends the message, once, to a backend known to be awake.
 *
 * One case must not wait at all. With no backend configured, Netlify answers
 * `/api/*` itself — a 404 page, or `index.html` from the SPA fallback — and
 * that will never change however long anyone waits. `not_configured` is
 * returned at once rather than after a minute of "waking up".
 */

export type WakeResult = 'awake' | 'not_configured' | 'unreachable';

export interface WakeOptions {
  /** Give up after this long in total. */
  deadlineMs?: number;
  /** Each health check may take this long. */
  attemptTimeoutMs?: number;
  /** Pause between checks. */
  intervalMs?: number;
  /** Called once, the first time a check fails, so the page can say why it is waiting. */
  onWaiting?: () => void;
  /** Injected in tests. */
  fetchImpl?: typeof fetch;
  /** Injected in tests. */
  sleep?: (ms: number) => Promise<void>;
  /** Injected in tests. */
  now?: () => number;
}

/** Long enough for a free-tier container to wake, short enough that a visitor is not left guessing. */
export const WAKE_DEADLINE_MS = 90_000;

const defaultSleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

type Probe = 'alive' | 'never' | 'retry';

/**
 * One health check, classified.
 *
 * `never` — the answer came from the static host, not a backend, so waiting
 * cannot help. Recognised by status 404, or by any response that is not JSON:
 * the SPA fallback answers 200 with `index.html`, which must not be mistaken
 * for a live backend.
 */
async function probe(base: string, timeoutMs: number, fetchImpl: typeof fetch): Promise<Probe> {
  let res: Response;
  try {
    res = await fetchImpl(`${base}/api/health/live`, {
      method: 'GET',
      cache: 'no-store',
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch {
    // Network failure or timeout: the proxy is there, the backend is not up yet.
    return 'retry';
  }

  const type = res.headers.get('content-type') ?? '';
  if (res.status === 404 || (res.ok && !type.includes('application/json'))) {
    return 'never';
  }
  if (!res.ok) {
    // 502/503/504 from the proxy while the container starts.
    return 'retry';
  }

  try {
    const body = (await res.json()) as { status?: unknown };
    return body.status === 'alive' ? 'alive' : 'retry';
  } catch {
    return 'retry';
  }
}

export async function waitUntilAwake(base: string, options: WakeOptions = {}): Promise<WakeResult> {
  const {
    deadlineMs = WAKE_DEADLINE_MS,
    attemptTimeoutMs = 10_000,
    intervalMs = 2_000,
    onWaiting,
    fetchImpl = fetch,
    sleep = defaultSleep,
    now = Date.now,
  } = options;

  const started = now();
  let announced = false;

  for (;;) {
    const result = await probe(base, attemptTimeoutMs, fetchImpl);
    if (result === 'alive') return 'awake';
    if (result === 'never') return 'not_configured';

    if (!announced) {
      announced = true;
      onWaiting?.();
    }
    if (now() - started + intervalMs >= deadlineMs) return 'unreachable';
    await sleep(intervalMs);
  }
}

/**
 * Whether the backend can be assumed awake without checking again.
 *
 * Kept shorter than the 15-minute idle sleep, so a tab left open longer than
 * that checks again rather than sending into a sleeping service.
 */
export const AWAKE_FOR_MS = 10 * 60_000;

/** Statuses meaning the proxy could not reach the backend, so the request never arrived. */
export function isProxyUnavailable(status: number): boolean {
  return status === 502 || status === 503 || status === 504;
}

/**
 * What to tell a visitor the chat refused for being busy (HTTP 429).
 *
 * The backend rate-limits the public chat so a script cannot spend the model
 * allowance. A refused visitor used to read "The service could not be
 * reached", which is false -- it was reached, and it said no -- and gives
 * them no idea when to come back.
 */
export function busyMessage(retryAfterSeconds: number | null): string {
  const seconds = retryAfterSeconds && retryAfterSeconds > 0 ? retryAfterSeconds : 60;
  const when =
    seconds < 90
      ? 'in a minute'
      : seconds < 3600
        ? `in about ${Math.ceil(seconds / 60)} minutes`
        : 'later today';
  return `We're receiving more messages than we can handle right now. Please try again ${when}.`;
}

/** The chat was refused for being busy; carries when to retry. */
export class BusyError extends Error {
  constructor(readonly retryAfterSeconds: number | null) {
    super('busy');
  }
}
