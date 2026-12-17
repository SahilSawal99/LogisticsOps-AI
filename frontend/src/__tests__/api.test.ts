/**
 * Tests for the API client's stream reader and error handling.
 *
 * The chunk-boundary case is the one that matters: the previous frontend split
 * each raw network chunk on newlines, which works on localhost (where a small
 * response usually arrives in one chunk) and fails intermittently anywhere else.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api, streamEvents } from '../api'
import type { StreamEvent } from '../types'

const encoder = new TextEncoder()

/** A fetch stub that delivers `wire` in fixed-size chunks. */
function stubStream(wire: string, chunkSize: number) {
  const chunks: string[] = []
  for (let i = 0; i < wire.length; i += chunkSize) {
    chunks.push(wire.slice(i, i + chunkSize))
  }
  vi.stubGlobal('fetch', async () => ({
    ok: true,
    status: 200,
    body: {
      getReader() {
        let index = 0
        return {
          read: async () =>
            index < chunks.length
              ? { done: false, value: encoder.encode(chunks[index++]) }
              : { done: true, value: undefined },
          releaseLock() {},
        }
      },
    },
  }))
  return chunks.length
}

const EVENTS: StreamEvent[] = [
  { type: 'status', status: 'analyzing', message: 'Reading the complaint…' },
  {
    type: 'thought',
    data: { step_id: 'a', thought: 'Classify it.', tool_calls: [], status: 'running' },
  },
  { type: 'route', data: { route: 'human_approval', reason: 'Above the limit.' } },
  {
    type: 'final',
    data: {
      thread_id: 't',
      ticket_id: 'T1',
      thoughts: [],
      classification: null,
      draft: null,
      route: 'human_approval',
      route_reason: 'Above the limit.',
      requires_approval: true,
      approval_request: null,
      evidence: {},
      actions_taken: [],
      next_actions: [],
      final_response: null,
    },
  },
]

const wireFor = (events: StreamEvent[]) =>
  events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join('')

async function collect(): Promise<StreamEvent[]> {
  const received: StreamEvent[] = []
  for await (const event of streamEvents('/api/triage/stream', {})) {
    received.push(event)
  }
  return received
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('streamEvents', () => {
  it('reads every event when the whole stream arrives at once', async () => {
    stubStream(wireFor(EVENTS), 1_000_000)
    expect(await collect()).toEqual(EVENTS)
  })

  it.each([1, 3, 7, 13, 64, 257])(
    'loses nothing when events are split across %i-byte chunks',
    async (size) => {
      const count = stubStream(wireFor(EVENTS), size)
      expect(count).toBeGreaterThan(1)
      expect(await collect()).toEqual(EVENTS)
    },
  )

  it('yields a final event that arrived without its trailing blank line', async () => {
    stubStream(`data: ${JSON.stringify(EVENTS[0])}`, 4)
    expect(await collect()).toEqual([EVENTS[0]])
  })

  it('skips a malformed event instead of failing the whole stream', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    stubStream(
      `data: {not json\n\n${wireFor([EVENTS[0]])}`,
      5,
    )
    expect(await collect()).toEqual([EVENTS[0]])
    expect(warn).toHaveBeenCalled()
    warn.mockRestore()
  })

  it('ignores blank padding between events', async () => {
    stubStream(`\n\n${wireFor([EVENTS[0]])}\n\n`, 6)
    expect(await collect()).toEqual([EVENTS[0]])
  })

  it('raises ApiError with the server detail on a failed response', async () => {
    vi.stubGlobal('fetch', async () => ({
      ok: false,
      status: 404,
      statusText: 'Not Found',
      text: async () => JSON.stringify({ detail: 'Ticket not found' }),
    }))
    await expect(collect()).rejects.toThrow('Ticket not found')
  })
})

describe('request error handling', () => {
  it('raises ApiError carrying the status and the server message', async () => {
    vi.stubGlobal('fetch', async () => ({
      ok: false,
      status: 409,
      statusText: 'Conflict',
      text: async () => JSON.stringify({ detail: 'Already approved by dana@support' }),
    }))
    await expect(api.overview()).rejects.toMatchObject({
      name: 'ApiError',
      status: 409,
      message: 'Already approved by dana@support',
    })
  })

  it('flattens a FastAPI validation error into something readable', async () => {
    vi.stubGlobal('fetch', async () => ({
      ok: false,
      status: 422,
      statusText: 'Unprocessable Entity',
      text: async () =>
        JSON.stringify({
          detail: [{ loc: ['body', 'text'], msg: 'String should have at least 1 character' }],
        }),
    }))
    await expect(api.overview()).rejects.toThrow(
      'text: String should have at least 1 character',
    )
  })

  it('explains a network failure rather than surfacing a bare TypeError', async () => {
    vi.stubGlobal('fetch', async () => {
      throw new TypeError('Failed to fetch')
    })
    await expect(api.overview()).rejects.toThrow(/Is the backend running/)
  })

  it('omits empty query parameters instead of sending them blank', async () => {
    const seen: string[] = []
    vi.stubGlobal('fetch', async (url: string) => {
      seen.push(url)
      return { ok: true, status: 200, json: async () => ({ tickets: [], total: 0 }) }
    })
    await api.tickets({ limit: 10, search: '', category: undefined })
    expect(seen[0]).toContain('limit=10')
    expect(seen[0]).not.toContain('search=')
    expect(seen[0]).not.toContain('category=')
  })
})
