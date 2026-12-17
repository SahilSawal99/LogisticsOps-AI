/**
 * Analytics tab, in its own module so the charting library can be code-split:
 * recharts is most of the bundle and only this view needs it.
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Bar,
  BarChart,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'

import { ApiError, api } from './api'
import type {
  BatchTriageResult,
  IssueCategory,
  MetricsResponse,
  TriageOverview,
} from './types'
import {
  BRUTAL,
  EmptyState,
  ErrorBanner,
  Panel,
  Spinner,
  StatTile,
  categoryOf,
} from './ui'

const errorText = (error: unknown) =>
  error instanceof ApiError || error instanceof Error
    ? error.message
    : 'An unexpected error occurred.'

export default function AnalyticsView() {
  const [overview, setOverview] = useState<TriageOverview | null>(null)
  const [batch, setBatch] = useState<BatchTriageResult | null>(null)
  const [metrics, setMetrics] = useState<MetricsResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [overviewBody, batchBody, metricsBody] = await Promise.all([
        api.overview(),
        api.lastBatch(),
        // Metrics are a nice-to-have on this view: a failure here must not
        // blank the whole page, so it resolves to null instead of throwing.
        api.metrics().catch(() => null),
      ])
      setOverview(overviewBody)
      setBatch(batchBody.result)
      setMetrics(metricsBody)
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

  const categoryData = useMemo(
    () =>
      Object.entries(overview?.category_breakdown ?? {}).map(([key, value]) => ({
        name: categoryOf(key as IssueCategory).label,
        value,
        fill: categoryOf(key as IssueCategory).hex,
      })),
    [overview],
  )

  const exposureData = useMemo(
    () =>
      Object.entries(batch?.exposure_by_category ?? {}).map(([key, value]) => ({
        name: categoryOf(key as IssueCategory).label,
        value: Math.round(value),
        fill: categoryOf(key as IssueCategory).hex,
      })),
    [batch],
  )

  if (loading) return <Spinner label="Loading the triage run…" />
  if (error) return <ErrorBanner error={error} onRetry={load} />
  if (!overview || !batch) return <EmptyState title="No triage run yet" />

  return (
    <div className="space-y-6">
      {metrics && <ModelOpsPanel metrics={metrics} />}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile
          label="Handled automatically"
          value={`${(batch.automation_rate * 100).toFixed(1)}%`}
          sub={`${batch.auto_resolved.toLocaleString()} of ${batch.total_tickets.toLocaleString()}`}
          tone="bg-emerald-200"
        />
        <StatTile
          label="Awaiting approval"
          value={batch.needs_approval.toLocaleString()}
          tone="bg-amber-200"
        />
        <StatTile
          label="Escalated"
          value={batch.escalated.toLocaleString()}
          sub="safety, legal, churn or unclear"
          tone="bg-red-200"
        />
        <StatTile
          label="Mean confidence"
          value={batch.mean_confidence.toFixed(2)}
          sub={`triaged in ${batch.duration_seconds.toFixed(2)}s`}
        />
      </div>

      <Panel className="p-4">
        <h3 className="font-display text-h3 font-bold tracking-tight">What the run found</h3>
        <ul className="mt-2 space-y-2">
          {batch.findings.map((finding) => (
            <li
              key={finding}
              className="border-2 border-black bg-yellow-100 p-2 text-sm font-medium text-black"
            >
              {finding}
            </li>
          ))}
        </ul>
      </Panel>

      <div className="grid gap-6 lg:grid-cols-2">
        <Panel className="p-4">
          <h3 className="font-display text-h3 font-bold tracking-tight">Complaints by category</h3>
          <div className="mt-2 h-72">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie
                  data={categoryData}
                  dataKey="value"
                  nameKey="name"
                  outerRadius={100}
                  label
                >
                  {categoryData.map((entry) => (
                    <Cell key={entry.name} fill={entry.fill} stroke="#000" strokeWidth={2} />
                  ))}
                </Pie>
                <Tooltip />
              </PieChart>
            </ResponsiveContainer>
          </div>
        </Panel>

        <Panel className="p-4">
          <h3 className="font-display text-h3 font-bold tracking-tight">Money at stake, by category</h3>
          <p className={`text-xs ${BRUTAL.muted}`}>
            Counting only the orders whose value could be read from the export.
          </p>
          <div className="mt-2 h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={exposureData} margin={{ left: 8, right: 8, bottom: 48 }}>
                <XAxis
                  dataKey="name"
                  angle={-35}
                  textAnchor="end"
                  interval={0}
                  tick={{ fontSize: 11 }}
                />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Bar dataKey="value" stroke="#000" strokeWidth={2}>
                  {exposureData.map((entry) => (
                    <Cell key={entry.name} fill={entry.fill} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Panel>
      </div>

      <Panel className="p-4">
        <h3 className="font-display text-h3 font-bold tracking-tight">Why people are still needed</h3>
        <ul className="mt-2 space-y-1">
          {batch.human_required.map((reason) => (
            <li key={reason} className="border-b border-black/20 py-1 text-sm font-medium">
              {reason}
            </li>
          ))}
        </ul>
      </Panel>
    </div>
  )
}

/**
 * What the model cost and whether it is healthy.
 *
 * This is the panel an operator looks at, not a customer: spend against the
 * ceiling, how often the provider failed, and whether the circuit is open. A
 * service answering every request from templates because the provider is down
 * looks identical to a healthy one from every other tab.
 */
function ModelOpsPanel({ metrics }: { metrics: MetricsResponse }) {
  const llm = metrics.llm

  if (!llm.enabled) {
    return (
      <Panel className="p-4">
        <h3 className="font-display text-h3 font-bold tracking-tight">Model</h3>
        <p className="mt-2 text-sm">
          No API key is configured. Rules classify every complaint and templates
          write every reply, so the figures below were produced without a model.
        </p>
      </Panel>
    )
  }

  const degraded =
    llm.circuit.state === 'open' ||
    llm.budget_exhausted ||
    llm.provider_credit_exhausted
  const spentPct =
    llm.budget_usd > 0 ? (llm.total_cost_usd / llm.budget_usd) * 100 : 0

  return (
    <Panel className="p-4">
      <h3 className="font-display text-h3 font-bold tracking-tight">Model</h3>
      {degraded && (
        <div className="mb-3 border-4 border-black bg-red-300 p-2 text-sm font-bold text-black">
          Running without the model: replies are coming from templates.
          {llm.provider_credit_exhausted &&
            ' The provider account is out of credit.'}
          {llm.budget_exhausted &&
            ' The configured spend ceiling has been reached.'}
          {llm.circuit.state === 'open' &&
            ` The circuit is open after ${llm.circuit.consecutive_failures} consecutive failures.`}
        </div>
      )}

      <div className="mt-2 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile
          label="spent this run"
          value={`$${llm.total_cost_usd.toFixed(4)}`}
          sub={
            llm.budget_usd > 0
              ? `${spentPct.toFixed(1)}% of the $${llm.budget_usd.toFixed(2)} ceiling`
              : 'no ceiling configured'
          }
        />
        <StatTile
          label="model calls"
          value={llm.calls.toLocaleString()}
          sub={`${llm.failed_calls} failed, ${llm.cache_hits} from cache`}
        />
        <StatTile
          label="tokens"
          value={(llm.prompt_tokens + llm.completion_tokens).toLocaleString()}
          sub={`${llm.prompt_tokens.toLocaleString()} in, ${llm.completion_tokens.toLocaleString()} out`}
        />
        <StatTile
          label="latency p95"
          value={`${llm.latency_ms.p95} ms`}
          sub={`p50 ${llm.latency_ms.p50} ms`}
        />
      </div>

      <dl className="mt-3 grid gap-x-6 gap-y-1 text-xs sm:grid-cols-2">
        <div className="flex justify-between border-b border-dashed border-gray-400 py-1">
          <dt className="font-semibold">classifier</dt>
          <dd className="font-mono">{llm.classifier_model}</dd>
        </div>
        <div className="flex justify-between border-b border-dashed border-gray-400 py-1">
          <dt className="font-semibold">drafting</dt>
          <dd className="font-mono">
            {llm.drafting_enabled ? llm.drafting_model : 'templates only'}
          </dd>
        </div>
        <div className="flex justify-between border-b border-dashed border-gray-400 py-1">
          <dt className="font-semibold">circuit</dt>
          <dd className="font-mono">{llm.circuit.state}</dd>
        </div>
        <div className="flex justify-between border-b border-dashed border-gray-400 py-1">
          <dt className="font-semibold">cache hit rate</dt>
          <dd className="font-mono">{(llm.cache_hit_rate * 100).toFixed(1)}%</dd>
        </div>
      </dl>

      {llm.models_out_of_credit.length > 0 && (
        <p className="mt-2 text-xs">
          Out of credit, not retried this run:{' '}
          <span className="font-mono">{llm.models_out_of_credit.join(', ')}</span>
        </p>
      )}
    </Panel>
  )
}
