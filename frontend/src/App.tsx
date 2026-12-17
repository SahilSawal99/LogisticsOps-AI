/**
 * AI Customer Agent workspace.
 *
 * Five views, each backed by an endpoint that exists. The previous version had
 * seven tabs, three of which called chat endpoints that no longer exist (and
 * whose backends did not import), and read fields the API never returned.
 */

import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Check,
  ChevronDown,
  ChevronRight,
  Database,
  FileSearch,
  Inbox,
  ListTodo,
  LogOut,
  Moon,
  Play,
  RefreshCw,
  Search,
  Sun,
  Trash2,
  Upload,
  X,
} from 'lucide-react'
import { ApiError, api, clearApiKey, getApiKey, setApiKey, streamEvents } from './api'
import type {
  AgentConfig,
  AgentResponseData,
  AgentThought,
  ApprovalRequest,
  BatchTriageResult,
  ComplaintTicket,
  DataQualityReport,
  DocumentMatch,
  IndexedDocument,
  IssueCategory,
  DraftProvenance,
  ReplyDraft,
  RouteDecision,
  StreamEvent,
  TriageOverview,
} from './types'
import {
  channelLabel,
  BRUTAL,
  CATEGORY,
  Chip,
  DATA_ISSUE_LABEL,
  EmptyState,
  ErrorBanner,
  Panel,
  ROUTE,
  STEP_TONE,
  Spinner,
  StatTile,
  categoryOf,
  formatMoney,
  formatWhen,
  routeOf,
  severityTone,
} from './ui'

// Recharts is ~400 KB of the bundle and only the analytics tab needs it, so it
// loads when that tab is first opened rather than on first paint.
const AnalyticsView = lazy(() => import('./AnalyticsView'))

type TabKey = 'inbox' | 'quality' | 'queue' | 'analytics' | 'reference'

const TABS: { key: TabKey; label: string; icon: React.ComponentType<{ className?: string }> }[] = [
  { key: 'inbox', label: 'Inbox', icon: Inbox },
  { key: 'quality', label: 'Data quality', icon: AlertTriangle },
  { key: 'queue', label: 'Review queue', icon: ListTodo },
  { key: 'analytics', label: 'Analytics', icon: BarChart3 },
  { key: 'reference', label: 'Reference data', icon: Database },
]

const errorText = (error: unknown) =>
  error instanceof ApiError || error instanceof Error
    ? error.message
    : 'An unexpected error occurred.'

// --------------------------------------------------------------------------- //
// Root
// --------------------------------------------------------------------------- //

export default function App() {
  const [tab, setTab] = useState<TabKey>('inbox')
  const [dark, setDark] = useState(false)
  const [config, setConfig] = useState<AgentConfig | null>(null)
  const [bootError, setBootError] = useState<string | null>(null)

  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
  }, [dark])

  const [needsKey, setNeedsKey] = useState(false)

  const loadConfig = useCallback(async () => {
    try {
      setConfig(await api.config())
      setBootError(null)
      setNeedsKey(false)
    } catch (error) {
      // 401 is not a fault to report, it is a credential to collect.
      if (error instanceof ApiError && error.status === 401) {
        setNeedsKey(true)
        setBootError(null)
        return
      }
      setBootError(errorText(error))
    }
  }, [])

  useEffect(() => {
    void loadConfig()
  }, [loadConfig])

  if (needsKey) {
    return (
      <div className={`min-h-screen ${dark ? 'dark' : ''}`}>
        {/* The same text and surface colours as the signed-in app. Rendering
            SignIn outside this wrapper left it inheriting the browser default
            against the cream background, which read as washed out. */}
        <div className="min-h-screen bg-paper text-ink dark:bg-gray-900 dark:text-gray-100">
          <SignIn onSubmit={loadConfig} />
        </div>
      </div>
    )
  }

  return (
    <div className={`min-h-screen ${dark ? 'dark' : ''}`}>
      <div className="min-h-screen bg-paper text-ink dark:bg-gray-900 dark:text-gray-100">
        <header className={`${BRUTAL.border} border-x-0 border-t-0 bg-[#9dc3f7]`}>
          <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-4 px-4 py-4">
            <div className="flex items-center gap-3">
              <div className="border-4 border-black bg-white p-2">
                <Activity className="h-6 w-6 text-black" />
              </div>
              <div>
                <h1 className="font-display text-h1 font-extrabold leading-none tracking-tight text-ink">
                  AI Customer Agent
                </h1>
                <p className="text-label font-medium text-ink/75">
                  2,000 delivery complaints, sorted and routed
                </p>
              </div>
            </div>

            <div className="ml-auto flex items-center gap-2">
              {config && <PolicyBadge config={config} />}
              <button
                onClick={() => setDark((value) => !value)}
                aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'}
                className="border-4 border-black bg-white p-2 text-black hover:bg-gray-100"
              >
                {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
              </button>
              {/* Shown only when a key is actually in use, so the development
                  deployment (no API_KEYS set) does not offer a meaningless
                  sign-out. */}
              {getApiKey() && (
                <button
                  onClick={() => {
                    clearApiKey()
                    setNeedsKey(true)
                  }}
                  aria-label="Sign out"
                  title="Forget this operator key"
                  className="border-4 border-black bg-white p-2 text-black hover:bg-gray-100"
                >
                  <LogOut className="h-4 w-4" />
                </button>
              )}
            </div>
          </div>

          <nav className="mx-auto flex max-w-7xl flex-wrap gap-2 px-4 pb-3">
            {TABS.map(({ key, label, icon: Icon }) => (
              <button
                key={key}
                onClick={() => setTab(key)}
                aria-current={tab === key ? 'page' : undefined}
                className={`flex items-center gap-2 border-4 border-black px-3 py-2 font-display text-h3 font-bold tracking-tight ${
                  tab === key
                    ? 'bg-white text-black shadow-[3px_3px_0px_0px_rgba(0,0,0,1)]'
                    : 'bg-blue-200 text-ink hover:bg-white'
                }`}
              >
                <Icon className="h-4 w-4" />
                {label}
              </button>
            ))}
          </nav>
        </header>

        <main className="mx-auto max-w-7xl space-y-6 px-4 py-6">
          {bootError && <ErrorBanner error={bootError} onRetry={loadConfig} />}
          {tab === 'inbox' && <InboxView config={config} />}
          {tab === 'quality' && <DataQualityView />}
          {tab === 'queue' && <ReviewQueueView />}
          {tab === 'analytics' && (
            <Suspense fallback={<Spinner label="Loading charts…" />}>
              <AnalyticsView />
            </Suspense>
          )}
          {tab === 'reference' && <ReferenceDataView />}
        </main>
      </div>
    </div>
  )
}

/**
 * Collect the operator key.
 *
 * Deliberately plain: this is an internal dashboard, and the key identifies
 * the person whose name will appear in the audit trail against anything they
 * approve. The copy says so, because an operator who shares a key has silently
 * given away their signature on a refund.
 */
function SignIn({ onSubmit }: { onSubmit: () => void }) {
  const [value, setValue] = useState(getApiKey())
  const [busy, setBusy] = useState(false)

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!value.trim()) return
    setBusy(true)
    setApiKey(value)
    await onSubmit()
    setBusy(false)
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-paper p-4 dark:bg-gray-900">
      <form
        onSubmit={submit}
        className={`w-full max-w-md ${BRUTAL.card} ${BRUTAL.border} ${BRUTAL.shadow} p-6`}
      >
        <h1 className="font-display text-h2 font-bold tracking-tight">AI Customer Agent</h1>
        <p className="mt-2 text-sm">
          This dashboard shows customer complaints and can approve replies that
          commit money, so it needs your operator key.
        </p>
        <label className="mt-4 block text-micro font-semibold uppercase tracking-wider" htmlFor="api-key">
          Operator key
        </label>
        <input
          id="api-key"
          type="password"
          autoComplete="off"
          autoFocus
          value={value}
          onChange={(event) => setValue(event.target.value)}
          placeholder="lta_…"
          className={`mt-1 w-full ${BRUTAL.border} bg-white p-2 font-mono text-sm dark:bg-gray-800`}
        />
        <button
          type="submit"
          disabled={busy || !value.trim()}
          className={`mt-4 w-full ${BRUTAL.border} bg-blue-400 p-2 font-display text-h3 font-bold tracking-tight text-black disabled:opacity-50`}
        >
          {busy ? 'Checking…' : 'Sign in'}
        </button>
        <p className="mt-4 text-xs opacity-70">
          Your key names you in the record of every approval you make. Do not
          share it. An administrator mints one with{' '}
          <code className="font-mono">python -m scripts.mint_api_key</code>.
        </p>
      </form>
    </div>
  )
}

/** "anthropic/claude-haiku-5.5" -> "claude-haiku-5.5"; the vendor prefix is noise here. */
function shortModelName(model: string | null | undefined): string | null {
  if (!model) return null
  return model.split('/').pop()?.replace(/:free$/, ' (free)') ?? model
}

function PolicyBadge({ config }: { config: AgentConfig }) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-black">
      <Chip className="bg-white">
        auto-approve ≤ {formatMoney(config.max_auto_approval_value)}
      </Chip>
      {/* Name the model rather than saying "LLM on": which model wrote a
          customer's reply is the first thing anyone asks. */}
      <Chip
        className={config.llm_enabled ? 'bg-emerald-300' : 'bg-gray-200'}
        title={
          config.llm_enabled
            ? `classify: ${config.classifier_model ?? '—'} · draft: ${config.drafting_model ?? '—'}`
            : 'No API key configured; rules classify and templates reply'
        }
      >
        {config.llm_enabled
          ? shortModelName(config.drafting_model) ?? 'LLM on'
          : 'rules only'}
      </Chip>
      {/* Stated plainly rather than implied: no order system is connected. */}
      <Chip className="bg-orange-300" title="Order lookups return stub data">
        orders: stub
      </Chip>
    </div>
  )
}

// --------------------------------------------------------------------------- //
// Inbox
// --------------------------------------------------------------------------- //

interface Filters {
  category?: IssueCategory
  route?: RouteDecision
  search: string
  include_duplicates: boolean
  min_severity: number
}

function InboxView({ config }: { config: AgentConfig | null }) {
  const [filters, setFilters] = useState<Filters>({
    search: '',
    include_duplicates: true,
    min_severity: 0,
  })
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const [tickets, setTickets] = useState<ComplaintTicket[]>([])
  const [total, setTotal] = useState(0)
  const [offset, setOffset] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [selected, setSelected] = useState<ComplaintTicket | null>(null)

  const limit = 25

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(filters.search), 300)
    return () => clearTimeout(timer)
  }, [filters.search])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const body = await api.tickets({
        category: filters.category,
        route: filters.route,
        search: debouncedSearch || undefined,
        include_duplicates: filters.include_duplicates,
        min_severity: filters.min_severity || undefined,
        limit,
        offset,
      })
      setTickets(body.tickets)
      setTotal(body.total)
      setError(null)
    } catch (caught) {
      setError(errorText(caught))
      setTickets([])
    } finally {
      setLoading(false)
    }
  }, [filters.category, filters.route, filters.include_duplicates, filters.min_severity, debouncedSearch, offset])

  useEffect(() => {
    void load()
  }, [load])

  // Any filter change returns to the first page, so the view cannot sit on an
  // offset past the end of a newly narrowed result set.
  const update = (patch: Partial<Filters>) => {
    setFilters((current) => ({ ...current, ...patch }))
    setOffset(0)
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
      <div className="space-y-4">
        <Panel className="space-y-3 p-4">
          <div className="flex items-center gap-2">
            <Search className="h-4 w-4 shrink-0" />
            <input
              value={filters.search}
              onChange={(event) => update({ search: event.target.value })}
              placeholder="Search text, name, order reference…"
              className={`w-full border-2 border-black bg-white px-2 py-1 text-sm font-medium dark:bg-gray-700 ${BRUTAL.text}`}
            />
          </div>

          <div className="flex flex-wrap gap-2">
            <select
              value={filters.category ?? ''}
              onChange={(event) =>
                update({ category: (event.target.value || undefined) as IssueCategory | undefined })
              }
              className="border-2 border-ink dark:border-gray-600 bg-white px-2.5 py-1.5 text-meta font-medium dark:bg-gray-700"
            >
              <option value="">All categories</option>
              {(Object.keys(CATEGORY) as IssueCategory[]).map((key) => (
                <option key={key} value={key}>
                  {CATEGORY[key].label}
                </option>
              ))}
            </select>

            <select
              value={filters.route ?? ''}
              onChange={(event) =>
                update({ route: (event.target.value || undefined) as RouteDecision | undefined })
              }
              className="border-2 border-ink dark:border-gray-600 bg-white px-2.5 py-1.5 text-meta font-medium dark:bg-gray-700"
            >
              <option value="">All routes</option>
              {(Object.keys(ROUTE) as RouteDecision[]).map((key) => (
                <option key={key} value={key}>
                  {ROUTE[key].label}
                </option>
              ))}
            </select>

            <label className="flex items-center gap-2 border-2 border-ink dark:border-gray-600 bg-white px-2.5 py-1.5 text-meta font-medium dark:bg-gray-700">
              <input
                type="checkbox"
                checked={!filters.include_duplicates}
                onChange={(event) => update({ include_duplicates: !event.target.checked })}
              />
              Hide repeats
            </label>

            <label className="flex items-center gap-2 border-2 border-ink dark:border-gray-600 bg-white px-2.5 py-1.5 text-meta font-medium tabular-nums dark:bg-gray-700">
              Severity ≥ {filters.min_severity.toFixed(1)}
              <input
                type="range"
                min={0}
                max={1}
                step={0.1}
                value={filters.min_severity}
                onChange={(event) => update({ min_severity: Number(event.target.value) })}
              />
            </label>
          </div>

          <div className="flex items-center justify-between text-xs font-bold">
            <span>
              {loading ? 'Loading…' : `${total.toLocaleString()} matching`}
              {total > 0 && !loading && (
                <> · showing {offset + 1}–{Math.min(offset + limit, total)}</>
              )}
            </span>
            <span className="flex gap-1">
              <button
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - limit))}
                className="border-2 border-black px-2 py-0.5 disabled:opacity-30"
              >
                Prev
              </button>
              <button
                disabled={offset + limit >= total}
                onClick={() => setOffset(offset + limit)}
                className="border-2 border-black px-2 py-0.5 disabled:opacity-30"
              >
                Next
              </button>
            </span>
          </div>
        </Panel>

        {error && <ErrorBanner error={error} onRetry={load} />}

        {!error && !loading && tickets.length === 0 && (
          <EmptyState
            title="Nothing matches"
            detail="Widen the filters, or clear the search box."
          />
        )}

        <div className="space-y-2">
          {tickets.map((ticket) => (
            <TicketRow
              key={ticket.id}
              ticket={ticket}
              active={selected?.id === ticket.id}
              onSelect={() => setSelected(ticket)}
            />
          ))}
        </div>
      </div>

      <div className="space-y-4 lg:sticky lg:top-4 lg:self-start">
        <AdHocTriage config={config} />
        {selected ? (
          <TicketDetail ticket={selected} onClose={() => setSelected(null)} />
        ) : (
          <EmptyState
            title="No complaint selected"
            detail="Pick one from the list to see the agent's reasoning, or paste a new complaint above."
          />
        )}
      </div>
    </div>
  )
}

function TicketRow({
  ticket,
  active,
  onSelect,
}: {
  ticket: ComplaintTicket
  active: boolean
  onSelect: () => void
}) {
  const category = categoryOf(ticket.category)
  const route = routeOf(ticket.route)

  return (
    <button
      onClick={onSelect}
      className={`block w-full border-4 border-black p-3 text-left ${
        active
          ? 'bg-blue-200 shadow-[4px_4px_0px_0px_rgba(0,0,0,1)]'
          : `${BRUTAL.card} ${BRUTAL.shadowSm} hover:bg-blue-50 dark:hover:bg-gray-700`
      }`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Chip className={category.chip}>{category.label}</Chip>
        <Chip className={route.chip}>{route.label}</Chip>
        <Chip className={severityTone(ticket.severity)}>sev {ticket.severity.toFixed(2)}</Chip>
        {ticket.duplicate_of && <Chip className="bg-gray-300 text-ink">Repeat contact</Chip>}
        <span className="ml-auto text-xs font-bold opacity-60">
          {ticket.order_ref ?? 'no order ref'}
        </span>
      </div>

      <p className="mt-2 line-clamp-2 text-body">
        {ticket.text || <span className="italic opacity-60">(empty message)</span>}
      </p>

      <div className="mt-2 flex flex-wrap items-center gap-3 text-meta text-ink-soft dark:text-gray-400">
        <span>{ticket.customer_name ?? 'name unknown'}</span>
        <span>{formatWhen(ticket.received_at)}</span>
        <span>{formatMoney(ticket.order_value, ticket.currency)}</span>
        <span>{channelLabel(ticket.channel)}</span>
      </div>
    </button>
  )
}

/** The agent's reasoning over one existing ticket, streamed on demand. */
function TicketDetail({
  ticket,
  onClose,
}: {
  ticket: ComplaintTicket
  onClose: () => void
}) {
  const stream = useAgentStream()

  useEffect(() => {
    stream.reset()
  }, [ticket.id])

  return (
    <Panel className="p-4">
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="text-micro font-semibold uppercase tracking-wider text-ink-soft dark:text-gray-400">{ticket.id}</div>
          <h2 className="font-display text-h2 font-bold leading-tight tracking-tight">
            {ticket.subject || 'No subject'}
          </h2>
        </div>
        <button
          onClick={onClose}
          aria-label="Close"
          className="border-2 border-black p-1 hover:bg-gray-100 dark:hover:bg-gray-700"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className={`mt-3 border-2 border-black p-3 text-sm ${BRUTAL.card}`}>
        {ticket.text || <span className="italic opacity-60">(empty message)</span>}
      </div>

      <dl className="mt-3 grid grid-cols-2 gap-2 text-xs font-bold">
        <Field label="Customer" value={ticket.customer_name ?? 'unknown'} />
        <Field label="Email" value={ticket.customer_email ?? 'none on record'} />
        <Field label="Order" value={ticket.order_ref ?? 'not identified'} />
        <Field
          label="Value"
          value={`${formatMoney(ticket.order_value, ticket.currency)} (${ticket.value_source.replace(/_/g, ' ')})`}
        />
        <Field label="Received" value={formatWhen(ticket.received_at)} />
        <Field label="Language" value={ticket.language} />
      </dl>

      {ticket.data_issues.length > 0 && (
        <div className="mt-3">
          <div className="text-micro font-semibold uppercase tracking-wider text-ink-soft dark:text-gray-400">Problems in this row</div>
          <div className="mt-1 flex flex-wrap gap-1">
            {ticket.data_issues.map((issue) => (
              <Chip key={issue} className="bg-orange-200">
                {DATA_ISSUE_LABEL[issue] ?? issue}
              </Chip>
            ))}
          </div>
        </div>
      )}

      {ticket.route_reason && (
        <div className="mt-3 border-2 border-black bg-yellow-100 p-3 text-sm font-medium text-black">
          <div className="text-micro font-semibold uppercase tracking-wider">Why it was routed this way</div>
          <p className="mt-1">{ticket.route_reason}</p>
        </div>
      )}

      <button
        onClick={() => stream.run(`/api/triage/ticket/${encodeURIComponent(ticket.id)}/stream`)}
        disabled={stream.running}
        className="mt-4 flex w-full items-center justify-center gap-2 border-4 border-black bg-emerald-400 px-4 py-2 font-display text-h3 font-bold tracking-tight text-black shadow-[4px_4px_0px_0px_rgba(0,0,0,1)] hover:bg-emerald-300 disabled:opacity-50"
      >
        {stream.running ? <Spinner label="Running…" /> : <><Play className="h-4 w-4" /> Re-run the agent</>}
      </button>

      <AgentTrace stream={stream} />
    </Panel>
  )
}

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div className="border-2 border-black p-2">
      <dt className="text-micro uppercase tracking-wider text-ink-soft dark:text-gray-400">{label}</dt>
      <dd className="truncate" title={value}>
        {value}
      </dd>
    </div>
  )
}

/** Paste a complaint that is not in the export and watch it triaged. */
function AdHocTriage({ config }: { config: AgentConfig | null }) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const [subject, setSubject] = useState('')
  const [name, setName] = useState('')
  const [value, setValue] = useState('')
  const stream = useAgentStream()

  const submit = () => {
    if (!text.trim()) return
    void stream.run('/api/triage/stream', {
      text,
      subject: subject || undefined,
      customer_name: name || undefined,
      order_value: value.trim() === '' ? undefined : Number(value),
    })
  }

  return (
    <Panel className="p-4">
      <button
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-2 text-left font-display text-h3 font-bold tracking-tight"
      >
        {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
        Triage a new complaint
      </button>

      {open && (
        <div className="mt-3 space-y-2">
          <input
            value={subject}
            onChange={(event) => setSubject(event.target.value)}
            placeholder="Subject (optional)"
            className="w-full border-2 border-black px-2 py-1 text-sm dark:bg-gray-700"
          />
          <textarea
            value={text}
            onChange={(event) => setText(event.target.value)}
            rows={4}
            placeholder="Paste the customer's message…"
            className="w-full border-2 border-black px-2 py-1 text-sm dark:bg-gray-700"
          />
          <div className="flex gap-2">
            <input
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Customer name"
              className="min-w-0 flex-1 border-2 border-black px-2 py-1 text-sm dark:bg-gray-700"
            />
            <input
              value={value}
              onChange={(event) => setValue(event.target.value)}
              inputMode="decimal"
              placeholder="Order value"
              className="w-28 border-2 border-black px-2 py-1 text-sm dark:bg-gray-700"
            />
          </div>
          <p className="text-xs font-bold opacity-60">
            Leave the value blank to see how the agent handles an unknown amount: it
            routes to a human rather than assuming the order was cheap.
            {config && ` Auto-approval limit is ${formatMoney(config.max_auto_approval_value)}.`}
          </p>
          <button
            onClick={submit}
            disabled={stream.running || !text.trim()}
            className="flex w-full items-center justify-center gap-2 border-4 border-black bg-blue-400 px-4 py-2 font-display text-h3 font-bold tracking-tight text-black shadow-[4px_4px_0px_0px_rgba(0,0,0,1)] hover:bg-blue-300 disabled:opacity-50"
          >
            {stream.running ? <Spinner label="Triaging…" /> : <><Play className="h-4 w-4" /> Triage it</>}
          </button>
          <AgentTrace stream={stream} />
        </div>
      )}
    </Panel>
  )
}

// --------------------------------------------------------------------------- //
// Agent stream
// --------------------------------------------------------------------------- //

interface StreamState {
  running: boolean
  status: string | null
  thoughts: AgentThought[]
  route: { route: RouteDecision; reason: string } | null
  draft: ReplyDraft | null
  approval: ApprovalRequest | null
  final: AgentResponseData | null
  error: string | null
  run: (path: string, body?: unknown) => Promise<void>
  reset: () => void
}

function useAgentStream(): StreamState {
  const [running, setRunning] = useState(false)
  const [status, setStatus] = useState<string | null>(null)
  const [thoughts, setThoughts] = useState<AgentThought[]>([])
  const [route, setRoute] = useState<StreamState['route']>(null)
  const [draft, setDraft] = useState<ReplyDraft | null>(null)
  const [approval, setApproval] = useState<ApprovalRequest | null>(null)
  const [final, setFinal] = useState<AgentResponseData | null>(null)
  const [error, setError] = useState<string | null>(null)
  const abort = useRef<AbortController | null>(null)

  const reset = useCallback(() => {
    abort.current?.abort()
    abort.current = null
    setRunning(false)
    setStatus(null)
    setThoughts([])
    setRoute(null)
    setDraft(null)
    setApproval(null)
    setFinal(null)
    setError(null)
  }, [])

  // Abandon an in-flight stream when the component goes away, so its state
  // updates do not land on an unmounted tree.
  useEffect(() => () => abort.current?.abort(), [])

  const run = useCallback(async (path: string, body?: unknown) => {
    abort.current?.abort()
    const controller = new AbortController()
    abort.current = controller

    setRunning(true)
    setStatus(null)
    setThoughts([])
    setRoute(null)
    setDraft(null)
    setApproval(null)
    setFinal(null)
    setError(null)

    try {
      for await (const event of streamEvents(path, body, controller.signal)) {
        applyEvent(event, {
          setStatus,
          setThoughts,
          setRoute,
          setDraft,
          setApproval,
          setFinal,
          setError,
        })
      }
    } catch (caught) {
      if (!controller.signal.aborted) setError(errorText(caught))
    } finally {
      if (!controller.signal.aborted) setRunning(false)
    }
  }, [])

  return { running, status, thoughts, route, draft, approval, final, error, run, reset }
}

function applyEvent(
  event: StreamEvent,
  setters: {
    setStatus: (value: string) => void
    setThoughts: React.Dispatch<React.SetStateAction<AgentThought[]>>
    setRoute: (value: StreamState['route']) => void
    setDraft: (value: ReplyDraft) => void
    setApproval: (value: ApprovalRequest) => void
    setFinal: (value: AgentResponseData) => void
    setError: (value: string) => void
  },
) {
  switch (event.type) {
    case 'status':
      setters.setStatus(event.message)
      break
    case 'thought':
      setters.setThoughts((current) => [...current, event.data])
      break
    case 'thought_update':
      // Replace by step_id: the backend re-sends a step once it has finished,
      // and appending would show each step twice.
      setters.setThoughts((current) =>
        current.some((item) => item.step_id === event.data.step_id)
          ? current.map((item) => (item.step_id === event.data.step_id ? event.data : item))
          : [...current, event.data],
      )
      break
    case 'tool_result':
      setters.setThoughts((current) =>
        current.map((item) =>
          item.step_id === event.data.thought_id
            ? {
                ...item,
                tool_calls: [
                  ...item.tool_calls.filter(
                    (call) => call.tool_name !== event.data.tool.tool_name,
                  ),
                  event.data.tool,
                ],
              }
            : item,
        ),
      )
      break
    case 'route':
      setters.setRoute(event.data)
      break
    case 'draft':
      setters.setDraft(event.data)
      break
    case 'approval_required':
      setters.setApproval(event.data)
      break
    case 'final':
      setters.setFinal(event.data)
      break
    case 'error':
      setters.setError(event.message)
      break
  }
}

function AgentTrace({ stream }: { stream: StreamState }) {
  if (
    !stream.running &&
    !stream.error &&
    stream.thoughts.length === 0 &&
    !stream.final
  ) {
    return null
  }

  return (
    <div className="mt-4 space-y-3">
      {stream.error && <ErrorBanner error={stream.error} />}
      {stream.running && stream.status && (
        <div className="border-2 border-black bg-blue-100 p-2 text-sm font-bold text-black">
          {stream.status}
        </div>
      )}

      {stream.thoughts.map((thought, index) => (
        <div key={thought.step_id} className="border-2 border-black p-3">
          <div className="flex items-center gap-2">
            <Chip className={STEP_TONE[thought.status]}>step {index + 1}</Chip>
            <Chip className={STEP_TONE[thought.status]}>{thought.status}</Chip>
          </div>
          <p className="mt-2 text-sm font-medium">{thought.thought}</p>

          {thought.tool_calls.map((call) => (
            <details key={call.tool_name} className="mt-2 border-2 border-black bg-gray-50 p-2 dark:bg-gray-700">
              <summary className="cursor-pointer text-micro font-semibold uppercase tracking-wider">
                {call.tool_name}
                {call.status === 'failed' && <span className="ml-2 text-red-600">failed</span>}
              </summary>
              {call.error && (
                <p className="mt-1 text-xs font-bold text-red-600">{call.error}</p>
              )}
              <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words text-[11px] leading-snug">
                {JSON.stringify(call.tool_output ?? call.tool_input, null, 2)}
              </pre>
            </details>
          ))}
        </div>
      ))}

      {stream.route && (
        <div className={`border-4 border-black p-3 ${routeOf(stream.route.route).chip}`}>
          <div className="text-micro font-semibold uppercase tracking-wider">
            Decision: {routeOf(stream.route.route).label}
          </div>
          <p className="mt-1 text-sm font-medium">{stream.route.reason}</p>
        </div>
      )}

      {stream.draft && (
        <DraftCard draft={stream.draft} provenance={stream.final?.draft_provenance} />
      )}

      {stream.final && stream.final.next_actions.length > 0 && (
        <div className="border-2 border-black p-3">
          <div className="text-micro font-semibold uppercase tracking-wider text-ink-soft dark:text-gray-400">Next steps</div>
          <ul className="mt-1 list-inside list-disc text-sm font-medium">
            {stream.final.next_actions.map((action) => (
              <li key={action}>{action}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

function DraftCard({
  draft,
  provenance,
}: {
  draft: ReplyDraft
  provenance?: DraftProvenance
}) {
  const writtenByModel = (provenance?.generated_by ?? draft.generated_by) === 'llm'
  const violations = provenance?.guardrail_violations ?? []
  const wasOverruled = violations.length > 0

  return (
    <div className="border-4 border-black bg-white p-3 dark:bg-gray-800">
      <div className="flex flex-wrap items-center gap-2">
        <Chip className="bg-blue-300">draft reply</Chip>
        <Chip className={draft.auto_send_eligible ? 'bg-emerald-300' : 'bg-amber-300'}>
          {draft.auto_send_eligible ? 'may send automatically' : 'needs a human first'}
        </Chip>
        {/* Who actually wrote the words in front of you. */}
        <Chip className={writtenByModel ? 'bg-violet-300' : 'bg-gray-300'}>
          {writtenByModel ? 'written by the model' : 'written from a template'}
        </Chip>
        {draft.citations.map((citation) => (
          <Chip key={citation} className="bg-gray-200">
            {citation}
          </Chip>
        ))}
      </div>

      {/* The model tried and was refused: say which rule caught it, and show
          the text that was thrown away. A reviewer who cannot see the rejected
          draft has to take the guardrail on trust. */}
      {wasOverruled && (
        <details className="mt-2 border-2 border-red-500 bg-red-50 p-2 dark:bg-red-950">
          <summary className="cursor-pointer text-micro font-semibold uppercase tracking-wider text-red-700 dark:text-red-300">
            guardrails rejected the model&apos;s draft — using the template instead
          </summary>
          <ul className="mt-2 list-disc pl-5 text-xs">
            {violations.map((v) => (
              <li key={v}>{v}</li>
            ))}
          </ul>
          {provenance?.rejected_draft && (
            <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words border-2 border-red-300 bg-white p-2 font-sans text-xs leading-relaxed opacity-75 dark:bg-gray-900">
              {provenance.rejected_draft}
            </pre>
          )}
        </details>
      )}

      {!wasOverruled && provenance?.reason && !writtenByModel && (
        <div className="mt-2 text-xs italic opacity-70">{provenance.reason}</div>
      )}

      <div className="mt-2 font-display text-h3 font-bold tracking-tight">{draft.subject}</div>
      <pre className="mt-1 whitespace-pre-wrap break-words font-sans text-body">
        {draft.body}
      </pre>
    </div>
  )
}

// --------------------------------------------------------------------------- //
// Data quality
// --------------------------------------------------------------------------- //

function DataQualityView() {
  const [report, setReport] = useState<DataQualityReport | null>(null)
  const [interpretation, setInterpretation] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const body = await api.dataQuality()
      setReport(body.report)
      setInterpretation(body.interpretation)
      setError(null)
    } catch (caught) {
      setError(errorText(caught))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  if (loading) return <Spinner label="Reading the export…" />
  if (error) return <ErrorBanner error={error} onRetry={load} />
  if (!report) return <EmptyState title="No report available" />

  const rows = Object.entries(report.issue_counts).sort((a, b) => b[1] - a[1])

  return (
    <div className="space-y-6">
      <Panel className="p-4">
        <h2 className="font-display text-h2 font-bold tracking-tight">What is wrong with the export</h2>
        <p className={`mt-1 text-sm ${BRUTAL.muted}`}>
          Worth reading before any other number on this dashboard. Every figure
          below comes from the client's own file.
        </p>
        <ul className="mt-3 space-y-2">
          {interpretation.map((line) => (
            <li key={line} className="border-2 border-black bg-orange-100 p-2 text-sm font-medium text-black">
              {line}
            </li>
          ))}
        </ul>
      </Panel>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile label="Rows in the file" value={report.total_rows.toLocaleString()} />
        <StatTile
          label="Distinct issues"
          value={report.unique_issues_after_dedupe.toLocaleString()}
          sub={`${report.duplicate_submissions} are repeat contacts`}
          tone="bg-blue-200"
        />
        <StatTile
          label="No order reference"
          value={`${Math.round(report.pct_without_order_ref * 100)}%`}
          sub="cannot be matched to an order"
          tone="bg-red-200"
        />
        <StatTile
          label="No readable value"
          value={`${Math.round(report.pct_without_value * 100)}%`}
          sub="so the remedy cannot be auto-approved"
          tone="bg-amber-200"
        />
      </div>

      <Panel className="p-4">
        <h3 className="font-display text-h3 font-bold tracking-tight">Every defect found, by count</h3>
        <table className="mt-3 w-full text-sm">
          <thead>
            <tr className="border-b-2 border-black text-left text-xs uppercase">
              <th className="py-1">Problem</th>
              <th className="py-1 text-right">Rows</th>
              <th className="py-1 text-right">Share</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([issue, count]) => (
              <tr key={issue} className="border-b border-black/20">
                <td className="py-1 font-medium">
                  {DATA_ISSUE_LABEL[issue as keyof typeof DATA_ISSUE_LABEL] ?? issue}
                </td>
                <td className="py-1 text-right font-bold tabular-nums">
                  {count.toLocaleString()}
                </td>
                <td className="py-1 text-right tabular-nums opacity-70">
                  {report.total_rows
                    ? `${((count / report.total_rows) * 100).toFixed(1)}%`
                    : '—'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
    </div>
  )
}

// --------------------------------------------------------------------------- //
// Review queue
// --------------------------------------------------------------------------- //

function ReviewQueueView() {
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const body = await api.approvals({ pending_only: true, limit: 25 })
      setApprovals(body.approvals)
      setTotal(body.total)
      setError(null)
    } catch (caught) {
      setError(errorText(caught))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const decide = async (
    approval: ApprovalRequest,
    approved: boolean,
    editedReply?: string,
  ) => {
    try {
      const result = await api.decideApproval(approval.request_id, {
        approved,
        decided_by: 'dashboard-user',
        edited_reply: editedReply,
      })
      setNotice(result.detail)
      setApprovals((current) =>
        current.filter((item) => item.request_id !== approval.request_id),
      )
      setTotal((current) => Math.max(0, current - 1))
    } catch (caught) {
      setError(errorText(caught))
    }
  }

  return (
    <div className="space-y-4">
      <Panel className="flex flex-wrap items-center gap-3 p-4">
        <div>
          <h2 className="font-display text-h2 font-bold tracking-tight">Review queue</h2>
          <p className={`text-sm ${BRUTAL.muted}`}>
            {loading ? 'Loading…' : `${total.toLocaleString()} awaiting a decision`} ·
            highest value first
          </p>
        </div>
        <button
          onClick={load}
          className="ml-auto flex items-center gap-2 border-4 border-black bg-white px-3 py-2 text-micro font-semibold uppercase tracking-wider dark:bg-gray-700"
        >
          <RefreshCw className="h-4 w-4" /> Refresh
        </button>
      </Panel>

      {notice && (
        <div className="border-2 border-black bg-emerald-200 p-3 text-sm font-bold text-black">
          {notice}
        </div>
      )}
      {error && <ErrorBanner error={error} onRetry={load} />}

      {!loading && approvals.length === 0 && !error && (
        <EmptyState title="Queue is empty" detail="Nothing is waiting on a human." />
      )}

      {approvals.map((approval) => (
        <ApprovalCard key={approval.request_id} approval={approval} onDecide={decide} />
      ))}
    </div>
  )
}

function ApprovalCard({
  approval,
  onDecide,
}: {
  approval: ApprovalRequest
  onDecide: (approval: ApprovalRequest, approved: boolean, edited?: string) => Promise<void>
}) {
  const [editing, setEditing] = useState(false)
  const [body, setBody] = useState(approval.draft?.body ?? '')
  const [busy, setBusy] = useState(false)

  const act = async (approved: boolean) => {
    setBusy(true)
    await onDecide(approval, approved, editing ? body : undefined)
    setBusy(false)
  }

  return (
    <Panel className="p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Chip className="bg-amber-300">{approval.action_type.replace(/_/g, ' ')}</Chip>
        <Chip className="bg-white">{formatMoney(approval.value, approval.currency)}</Chip>
        <span className="ml-auto text-xs font-bold opacity-60">{approval.ticket_id}</span>
      </div>

      <p className="mt-2 text-sm font-medium">{approval.reason}</p>

      {approval.draft ? (
        <div className="mt-3">
          {editing ? (
            <textarea
              value={body}
              onChange={(event) => setBody(event.target.value)}
              rows={10}
              className="w-full border-2 border-black p-2 text-sm dark:bg-gray-700"
            />
          ) : (
            <DraftCard draft={{ ...approval.draft, body }} />
          )}
          <button
            onClick={() => setEditing((value) => !value)}
            className="mt-2 border-2 border-black px-2 py-1 text-micro font-semibold uppercase tracking-wider"
          >
            {editing ? 'Preview' : 'Edit the reply'}
          </button>
        </div>
      ) : (
        <p className={`mt-3 text-sm ${BRUTAL.muted}`}>
          No draft was produced for this one — it needs a person to write the reply.
        </p>
      )}

      <div className="mt-4 flex gap-2">
        <button
          onClick={() => act(true)}
          disabled={busy}
          className="flex flex-1 items-center justify-center gap-2 border-4 border-black bg-emerald-400 px-3 py-2 font-display text-h3 font-bold tracking-tight text-black shadow-[4px_4px_0px_0px_rgba(0,0,0,1)] disabled:opacity-50"
        >
          <Check className="h-4 w-4" /> Approve
        </button>
        <button
          onClick={() => act(false)}
          disabled={busy}
          className="flex flex-1 items-center justify-center gap-2 border-4 border-black bg-red-400 px-3 py-2 font-display text-h3 font-bold tracking-tight text-black shadow-[4px_4px_0px_0px_rgba(0,0,0,1)] disabled:opacity-50"
        >
          <X className="h-4 w-4" /> Reject
        </button>
      </div>
    </Panel>
  )
}

// --------------------------------------------------------------------------- //
// Reference data
// --------------------------------------------------------------------------- //

function ReferenceDataView() {
  const [documents, setDocuments] = useState<IndexedDocument[]>([])
  const [question, setQuestion] = useState('')
  const [matches, setMatches] = useState<DocumentMatch[]>([])
  const [summary, setSummary] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [searching, setSearching] = useState(false)

  const load = useCallback(async () => {
    try {
      setDocuments((await api.documents()).documents)
      setError(null)
    } catch (caught) {
      setError(errorText(caught))
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const upload = async (file: File) => {
    setBusy(true)
    try {
      const result = await api.uploadDocument(file)
      setSummary(result.message)
      await load()
      setError(null)
    } catch (caught) {
      setError(errorText(caught))
    } finally {
      setBusy(false)
    }
  }

  const search = async () => {
    if (!question.trim()) return
    setSearching(true)
    try {
      const result = await api.queryDocuments(question)
      setMatches(result.matches ?? [])
      setSummary(result.summary ?? result.message ?? null)
      setError(null)
    } catch (caught) {
      setError(errorText(caught))
    } finally {
      setSearching(false)
    }
  }

  const remove = async (id: string) => {
    try {
      await api.deleteDocument(id)
      await load()
    } catch (caught) {
      setError(errorText(caught))
    }
  }

  return (
    <div className="space-y-6">
      <Panel className="p-4">
        <h2 className="font-display text-h2 font-bold tracking-tight">Reference data</h2>
        <p className={`mt-1 text-sm ${BRUTAL.muted}`}>
          Upload the client's order exports or policy tables (.csv, .tsv, .xlsx,
          .xls, .sql) to search them. Search returns the matching rows and how close
          the match is — it does not write a summary of them.
        </p>

        <label className="mt-3 flex w-fit cursor-pointer items-center gap-2 border-4 border-black bg-blue-400 px-4 py-2 font-display text-h3 font-bold tracking-tight text-black shadow-[4px_4px_0px_0px_rgba(0,0,0,1)]">
          <Upload className="h-4 w-4" />
          {busy ? 'Indexing…' : 'Choose a file'}
          <input
            type="file"
            accept=".csv,.tsv,.xlsx,.xls,.xlsm,.sql"
            className="hidden"
            disabled={busy}
            onChange={(event) => {
              const file = event.target.files?.[0]
              if (file) void upload(file)
              event.target.value = ''
            }}
          />
        </label>
      </Panel>

      {error && <ErrorBanner error={error} />}

      <Panel className="p-4">
        <div className="flex gap-2">
          <input
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            onKeyDown={(event) => event.key === 'Enter' && void search()}
            placeholder="Search the indexed files…"
            className="min-w-0 flex-1 border-2 border-black px-2 py-1 text-sm dark:bg-gray-700"
          />
          <button
            onClick={search}
            disabled={searching || !question.trim()}
            className="flex items-center gap-2 border-4 border-black bg-white px-3 py-2 text-micro font-semibold uppercase tracking-wider disabled:opacity-50 dark:bg-gray-700"
          >
            <FileSearch className="h-4 w-4" /> Search
          </button>
        </div>

        {summary && (
          <p className="mt-3 border-2 border-black bg-blue-100 p-2 text-sm font-medium text-black">
            {summary}
          </p>
        )}

        <div className="mt-3 space-y-2">
          {matches.map((match, index) => (
            <div key={`${match.document_id}-${index}`} className="border-2 border-black p-2">
              <div className="flex items-center gap-2 text-micro font-semibold uppercase tracking-wider opacity-70">
                <span>{match.file_name ?? 'unknown file'}</span>
                {match.distance !== null && <span>distance {match.distance}</span>}
              </div>
              <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words text-xs">
                {match.content}
              </pre>
            </div>
          ))}
        </div>
      </Panel>

      <Panel className="p-4">
        <h3 className="font-display text-h3 font-bold tracking-tight">Indexed files</h3>
        {documents.length === 0 ? (
          <p className={`mt-2 text-sm ${BRUTAL.muted}`}>Nothing indexed yet.</p>
        ) : (
          <ul className="mt-2 space-y-2">
            {documents.map((document) => (
              <li
                key={document.document_id}
                className="flex flex-wrap items-center gap-2 border-2 border-black p-2 text-sm"
              >
                <span className="font-semibold">{document.file_name}</span>
                <span className="opacity-60">
                  {document.row_count ?? 0} rows · {document.chunk_total ?? 0} extracts
                </span>
                <button
                  onClick={() => remove(document.document_id)}
                  aria-label={`Remove ${document.file_name}`}
                  className="ml-auto border-2 border-black p-1 hover:bg-red-200"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </div>
  )
}
