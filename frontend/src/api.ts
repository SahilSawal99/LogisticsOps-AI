/**
 * Typed client for the triage API.
 *
 * Two things this fixes from the previous frontend:
 *
 *  - It checked `res.ok` almost nowhere, so a 500 was parsed as JSON, threw, and
 *    was caught by a handler that only logged. The UI sat on a spinner with no
 *    indication anything had failed. Here every call goes through `request`,
 *    which raises `ApiError` carrying the server's own message.
 *  - It read SSE by splitting each raw chunk on newlines, which breaks whenever
 *    an event straddles a chunk boundary -- fine on localhost, intermittently
 *    broken anywhere else. `streamEvents` buffers until it sees the "\n\n"
 *    terminator before parsing.
 */

import type {
  AgentConfig,
  ApprovalRequest,
  BatchTriageResult,
  ComplaintTicket,
  DataQualityReport,
  DocumentMatch,
  IndexedDocument,
  IssueCategory,
  RouteDecision,
  StreamEvent,
  TicketStatus,
  TriageOverview,
  MetricsResponse,
} from './types'

/**
 * Where the API lives.
 *
 * `??` rather than `||`, which matters: the container build passes
 * `VITE_API_URL=""` to mean "same origin, nginx proxies /api for us", and an
 * empty string is falsy. With `||` that fell through to the development
 * default and the containerised dashboard tried to call localhost:8000 from
 * the user's browser, which is not where the API is.
 *
 * Unset at build time, the default depends on how it was built: a dev server
 * talks to the backend directly, a production bundle assumes same-origin.
 */
export const API_BASE =
  (import.meta.env.VITE_API_URL as string | undefined) ??
  (import.meta.env.DEV ? 'http://localhost:8000' : '')

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly url: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}


// --------------------------------------------------------------------------- //
// Credentials
// --------------------------------------------------------------------------- //
//
// The API needs an operator key, and the key identifies a person: it is what
// ends up in the audit trail against an approved refund. So it is treated as a
// credential, not a setting.
//
// sessionStorage rather than localStorage, deliberately. The key is cleared
// when the tab closes, which is the behaviour you want on a shared support
// desk; localStorage would leave it on the machine indefinitely. It is still
// readable by script in this origin, so this is the right level of care for an
// internal dashboard and not a substitute for a real session cookie.

const KEY_STORAGE = 'lta.apiKey'

/** Build-time key, for local development only. Never set this in a real build. */
const BUILD_TIME_KEY = (import.meta.env.VITE_API_KEY as string | undefined) || ''

export function getApiKey(): string {
  try {
    return sessionStorage.getItem(KEY_STORAGE) || BUILD_TIME_KEY
  } catch {
    // Private browsing modes can throw on storage access.
    return BUILD_TIME_KEY
  }
}

export function setApiKey(key: string): void {
  try {
    sessionStorage.setItem(KEY_STORAGE, key.trim())
  } catch {
    /* non-fatal: the key simply will not persist across a reload */
  }
}

export function clearApiKey(): void {
  try {
    sessionStorage.removeItem(KEY_STORAGE)
  } catch {
    /* non-fatal */
  }
}

function authHeaders(): Record<string, string> {
  const key = getApiKey()
  return key ? { 'X-API-Key': key } : {}
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: {
        ...(init?.body && !(init.body instanceof FormData)
          ? { 'Content-Type': 'application/json' }
          : {}),
        ...authHeaders(),
        ...init?.headers,
      },
    })
  } catch (cause) {
    // A network-level failure, which usually means the backend is not running.
    throw new ApiError(
      `Could not reach the API at ${API_BASE || window.location.origin}. ` +
        'Is the backend running?',
      0,
      path,
    )
  }

  if (!response.ok) {
    throw new ApiError(await readError(response), response.status, path)
  }
  if (response.status === 204) {
    return undefined as T
  }
  return (await response.json()) as T
}

/** Pull the most useful message out of an error response. */
async function readError(response: Response): Promise<string> {
  const text = await response.text().catch(() => '')
  if (!text) return `${response.status} ${response.statusText}`
  try {
    const body = JSON.parse(text)
    const detail = body.detail ?? body.message ?? body.error
    if (typeof detail === 'string') return detail
    // FastAPI validation errors arrive as an array of objects.
    if (Array.isArray(detail)) {
      return detail
        .map((d: any) => `${(d.loc ?? []).slice(1).join('.')}: ${d.msg}`)
        .join('; ')
    }
    return text.slice(0, 300)
  } catch {
    return text.slice(0, 300)
  }
}

const query = (params: Record<string, string | number | boolean | undefined>) => {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  const serialized = search.toString()
  return serialized ? `?${serialized}` : ''
}

// --------------------------------------------------------------------------- //
// Endpoints
// --------------------------------------------------------------------------- //

export const api = {
  health: () =>
    request<{
      status: string
      tickets_loaded: number
      llm_enabled: boolean
      order_system: string
    }>('/api/health'),

  config: () => request<AgentConfig>('/api/config'),

  /** What the model did this run: calls, spend, latency, circuit state. */
  metrics: () => request<MetricsResponse>('/api/metrics'),

  overview: () => request<TriageOverview>('/api/triage/overview'),

  dataQuality: () =>
    request<{ report: DataQualityReport; interpretation: string[] }>(
      '/api/triage/data-quality',
    ),

  lastBatch: () => request<{ result: BatchTriageResult }>('/api/triage/batch'),

  runBatch: (limit?: number) =>
    request<{ result: BatchTriageResult }>(`/api/triage/batch${query({ limit })}`, {
      method: 'POST',
    }),

  tickets: (params: {
    status?: TicketStatus
    category?: IssueCategory
    route?: RouteDecision
    search?: string
    include_duplicates?: boolean
    min_severity?: number
    limit?: number
    offset?: number
  }) =>
    request<{
      tickets: ComplaintTicket[]
      total: number
      limit: number
      offset: number
    }>(`/api/tickets${query(params)}`),

  ticket: (id: string) => request<ComplaintTicket>(`/api/tickets/${encodeURIComponent(id)}`),

  recordReply: (id: string, body: string) =>
    request<{ recorded: boolean; delivered: boolean; detail: string }>(
      `/api/tickets/${encodeURIComponent(id)}/reply`,
      { method: 'POST', body: JSON.stringify({ body }) },
    ),

  approvals: (params: { pending_only?: boolean; limit?: number; offset?: number }) =>
    request<{ approvals: ApprovalRequest[]; total: number }>(
      `/api/approvals${query(params)}`,
    ),

  decideApproval: (
    requestId: string,
    decision: {
      approved: boolean
      decided_by: string
      notes?: string
      edited_reply?: string
    },
  ) =>
    request<{ approval: ApprovalRequest; ticket: ComplaintTicket; detail: string }>(
      `/api/approvals/${encodeURIComponent(requestId)}/decide`,
      { method: 'POST', body: JSON.stringify(decision) },
    ),

  documents: () =>
    request<{ documents: IndexedDocument[]; total_count: number }>('/api/rag/documents'),

  uploadDocument: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return request<{ success: boolean; message: string; document_id?: string }>(
      '/api/rag/upload',
      { method: 'POST', body: form },
    )
  },

  queryDocuments: (q: string, nResults = 5) =>
    request<{
      success: boolean
      matches: DocumentMatch[]
      total_matches: number
      summary: string
      message?: string
    }>('/api/rag/query', {
      method: 'POST',
      body: JSON.stringify({ query: q, n_results: nResults }),
    }),

  deleteDocument: (id: string) =>
    request<{ success: boolean; message: string }>(
      `/api/rag/documents/${encodeURIComponent(id)}`,
      { method: 'DELETE' },
    ),
}

// --------------------------------------------------------------------------- //
// Streaming
// --------------------------------------------------------------------------- //

/**
 * Read an SSE response as typed events.
 *
 * Buffers until a full "\n\n"-terminated event is in hand, so an event split
 * across two network chunks is not dropped or half-parsed. `signal` lets the UI
 * abandon a stream when the user navigates away mid-run.
 */
export async function* streamEvents(
  path: string,
  body: unknown,
  signal?: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const response = await fetch(`${API_BASE}${path}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...authHeaders(),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  })

  if (!response.ok) {
    throw new ApiError(await readError(response), response.status, path)
  }
  if (!response.body) {
    throw new ApiError('The server returned no stream body.', 0, path)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })

      let boundary = buffer.indexOf('\n\n')
      while (boundary !== -1) {
        const block = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        const parsed = parseBlock(block)
        if (parsed) yield parsed
        boundary = buffer.indexOf('\n\n')
      }
    }
    // Flush a final event that arrived without its trailing blank line.
    const parsed = parseBlock(buffer)
    if (parsed) yield parsed
  } finally {
    reader.releaseLock()
  }
}

function parseBlock(block: string): StreamEvent | null {
  const payload = block
    .split('\n')
    .filter((line) => line.startsWith('data:'))
    .map((line) => line.slice(5).trim())
    .join('')
  if (!payload) return null
  try {
    return JSON.parse(payload) as StreamEvent
  } catch {
    // A malformed event must not kill the whole stream.
    console.warn('Discarded an unparseable stream event', payload.slice(0, 200))
    return null
  }
}
