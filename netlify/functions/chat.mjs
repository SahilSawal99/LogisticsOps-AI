/**
 * The demo's model call, kept on the server.
 *
 * The page has a field for an API key, and that field still works: a visitor
 * can paste their own key and it stays in their browser. What this function
 * adds is a key the *site owner* supplies, so the demo answers live for
 * everyone without that key ever reaching a browser.
 *
 * That distinction is the whole reason this file exists. A key compiled into
 * the frontend bundle is published: the bundle is a public URL, anyone can
 * read it, and scrapers find keys in hours. Here the key lives in a Netlify
 * environment variable, the browser calls this function, and the function
 * calls OpenRouter.
 *
 * A proxy on a public URL is still someone else's budget to spend, so:
 *
 *   - the model and token ceiling are fixed here, not chosen by the caller;
 *   - prompts are length-capped;
 *   - there is a per-IP rate limit;
 *   - a daily ceiling stops the whole thing after a set number of calls.
 *
 * None of that is airtight. It is the difference between a demo that costs
 * pennies and one that empties an account overnight.
 */

const MODEL = 'anthropic/claude-haiku-5.5';
const MAX_TOKENS = 700;
const MAX_PROMPT_CHARS = 4000;

// Per-IP, per-window. In-memory, so it resets when the function cold-starts
// and is not shared between instances. A determined caller gets more than
// this; a casual one does not, which is what it is for.
const WINDOW_MS = 60_000;
const MAX_PER_WINDOW = 6;
const MAX_PER_DAY = 400;

const hits = new Map();
let dayCount = 0;
let dayStamp = new Date().toISOString().slice(0, 10);

function allowed(ip) {
  const today = new Date().toISOString().slice(0, 10);
  if (today !== dayStamp) {
    dayStamp = today;
    dayCount = 0;
  }
  if (dayCount >= MAX_PER_DAY) {
    return { ok: false, reason: 'daily' };
  }

  const now = Date.now();
  const seen = (hits.get(ip) || []).filter((t) => now - t < WINDOW_MS);
  if (seen.length >= MAX_PER_WINDOW) {
    return { ok: false, reason: 'rate' };
  }

  seen.push(now);
  hits.set(ip, seen);
  // Keep the map from growing without bound on a long-lived instance.
  if (hits.size > 5000) hits.clear();

  dayCount += 1;
  return { ok: true };
}

export default async (request) => {
  if (request.method !== 'POST') {
    return new Response(JSON.stringify({ error: 'POST only' }), {
      status: 405,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  // Trimmed, because an environment variable set to whitespace is set as far
  // as `!key` is concerned. On the first deploy that produced an Authorization
  // header of "Bearer " and OpenRouter's own "Missing Authentication header"
  // came back to the page, which is a true message about the wrong thing: the
  // key is not malformed, it is absent.
  const key = (process.env.OPENROUTER_API_KEY || '').trim();
  if (!key) {
    // Not an error: the page falls back to its built-in sample answers, and
    // says so rather than looking broken.
    return new Response(
      JSON.stringify({
        unavailable: true,
        detail: 'No model key is configured for this demo.',
      }),
      { status: 503, headers: { 'Content-Type': 'application/json' } },
    );
  }

  const ip =
    request.headers.get('x-nf-client-connection-ip') ||
    request.headers.get('x-forwarded-for')?.split(',')[0]?.trim() ||
    'unknown';

  const verdict = allowed(ip);
  if (!verdict.ok) {
    return new Response(
      JSON.stringify({
        unavailable: true,
        detail:
          verdict.reason === 'daily'
            ? 'This demo has answered as many questions as it can today.'
            : 'That was a lot of questions at once — try again in a minute.',
      }),
      { status: 429, headers: { 'Content-Type': 'application/json' } },
    );
  }

  let body;
  try {
    body = await request.json();
  } catch {
    return new Response(JSON.stringify({ error: 'Body is not JSON' }), {
      status: 400,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  const system = String(body.system || '').slice(0, MAX_PROMPT_CHARS);
  const prompt = String(body.prompt || '').slice(0, MAX_PROMPT_CHARS);
  if (!prompt.trim()) {
    return new Response(JSON.stringify({ error: 'Nothing to answer' }), {
      status: 400,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  try {
    const upstream = await fetch('https://openrouter.ai/api/v1/chat/completions', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${key}`,
        'Content-Type': 'application/json',
        'X-Title': 'AI Customer Agent demo',
      },
      body: JSON.stringify({
        // Fixed here, never taken from the caller: otherwise anyone could
        // ask this endpoint to run the most expensive model available.
        model: MODEL,
        max_tokens: MAX_TOKENS,
        temperature: 0.4,
        reasoning: { enabled: false },
        messages: [
          ...(system ? [{ role: 'system', content: system }] : []),
          { role: 'user', content: prompt },
        ],
      }),
      signal: AbortSignal.timeout(25_000),
    });

    const data = await upstream.json();

    if (!upstream.ok || data.error) {
      const detail = String(data?.error?.message || `HTTP ${upstream.status}`);
      // 402 means the account is out of credit, which is a fact about the
      // demo rather than a fault of the visitor's.
      return new Response(
        JSON.stringify({
          unavailable: true,
          detail:
            upstream.status === 402
              ? 'The demo key is out of credit.'
              : detail.slice(0, 200),
        }),
        { status: 503, headers: { 'Content-Type': 'application/json' } },
      );
    }

    const text = data?.choices?.[0]?.message?.content;
    if (!text) {
      return new Response(
        JSON.stringify({ unavailable: true, detail: 'The model returned nothing.' }),
        { status: 503, headers: { 'Content-Type': 'application/json' } },
      );
    }

    return new Response(
      JSON.stringify({ text, model: MODEL, usage: data.usage ?? null }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
  } catch (error) {
    return new Response(
      JSON.stringify({
        unavailable: true,
        detail: `Could not reach the model: ${String(error).slice(0, 120)}`,
      }),
      { status: 503, headers: { 'Content-Type': 'application/json' } },
    );
  }
};

export const config = { path: '/api/demo-chat' };
