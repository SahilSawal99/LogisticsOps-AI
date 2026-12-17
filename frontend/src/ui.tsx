/**
 * Shared presentation pieces and the vocabulary for rendering backend values.
 *
 * Kept in one module so a category colour or a route label is defined once. The
 * previous App.tsx carried four parallel colour maps keyed by category, none of
 * which knew about `unclassified` or `not_a_complaint`, so those rendered as
 * undefined classes and came out unstyled.
 */

import React from 'react'
import { AlertTriangle, Loader2 } from 'lucide-react'
import type { DataIssue, IssueCategory, RouteDecision, StepStatus } from './types'

export const BRUTAL = {
  border: 'border-4 border-black dark:border-gray-500',
  shadow: 'shadow-[4px_4px_0px_0px_rgba(0,0,0,1)] dark:shadow-[4px_4px_0px_0px_rgba(0,0,0,0.6)]',
  shadowSm: 'shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] dark:shadow-[2px_2px_0px_0px_rgba(0,0,0,0.6)]',
  card: 'bg-white dark:bg-gray-800',
  text: 'text-gray-900 dark:text-gray-100',
  muted: 'text-gray-600 dark:text-gray-400',
}

// One definition per category, covering every value the backend can return.
export const CATEGORY: Record<IssueCategory, { label: string; chip: string; hex: string }> = {
  tracking_delay: { label: 'Tracking delay', chip: 'bg-blue-400 text-black', hex: '#3b82f6' },
  missing_delivery: { label: 'Missing delivery', chip: 'bg-amber-400 text-black', hex: '#f59e0b' },
  damaged_goods: { label: 'Damaged goods', chip: 'bg-red-400 text-black', hex: '#ef4444' },
  address_issue: { label: 'Address issue', chip: 'bg-purple-400 text-black', hex: '#a855f7' },
  billing: { label: 'Billing', chip: 'bg-emerald-400 text-black', hex: '#10b981' },
  not_a_complaint: { label: 'Not a complaint', chip: 'bg-gray-300 text-black', hex: '#9ca3af' },
  unclassified: { label: 'Needs a human', chip: 'bg-orange-300 text-black', hex: '#fb923c' },
}

export const ROUTE: Record<RouteDecision, { label: string; chip: string; hex: string }> = {
  auto_reply: { label: 'Auto-reply', chip: 'bg-emerald-400 text-black', hex: '#10b981' },
  human_approval: { label: 'Needs approval', chip: 'bg-amber-400 text-black', hex: '#f59e0b' },
  human_escalation: { label: 'Escalated', chip: 'bg-red-400 text-black', hex: '#ef4444' },
  no_action: { label: 'No action', chip: 'bg-gray-300 text-black', hex: '#9ca3af' },
}

/** Plain-English labels for the export's defects. */
export const DATA_ISSUE_LABEL: Record<DataIssue, string> = {
  empty_body: 'Empty message',
  unparseable_timestamp: 'Unreadable date',
  missing_customer_name: 'No customer name',
  missing_email: 'No email address',
  malformed_email: 'Malformed email',
  no_order_reference: 'No order reference',
  no_order_value: 'No order value',
  mixed_currencies: 'More than one currency',
  non_english: 'Not in English',
  autoreply: 'Automatic reply',
  duplicate_submission: 'Repeat contact',
}

export const categoryOf = (value: IssueCategory | null) =>
  CATEGORY[value ?? 'unclassified'] ?? CATEGORY.unclassified

export const routeOf = (value: RouteDecision | null) =>
  value ? ROUTE[value] ?? ROUTE.no_action : ROUTE.no_action

/** Money, or an explicit "unknown" — never a zero standing in for missing. */
export function formatMoney(value: number | null, currency = 'USD'): string {
  if (value === null || value === undefined) return 'unknown'
  try {
    return new Intl.NumberFormat(undefined, {
      style: 'currency',
      currency,
      maximumFractionDigits: 2,
    }).format(value)
  } catch {
    return `${value.toFixed(2)} ${currency}`
  }
}

export function formatWhen(iso: string | null): string {
  if (!iso) return 'date unknown'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return 'date unknown'
  return date.toLocaleString(undefined, {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export const severityTone = (severity: number) =>
  severity >= 0.8
    ? 'bg-red-500 text-white'
    : severity >= 0.5
      ? 'bg-amber-400 text-black'
      : 'bg-emerald-400 text-black'

// --------------------------------------------------------------------------- //
// Components
// --------------------------------------------------------------------------- //

export function Chip({
  children,
  className = '',
  title,
}: {
  children: React.ReactNode
  className?: string
  title?: string
}) {
  return (
    <span
      title={title}
      className={`inline-block border-2 border-black px-2 py-0.5 text-xs font-black uppercase tracking-tight ${className}`}
    >
      {children}
    </span>
  )
}

export function Panel({
  children,
  className = '',
}: {
  children: React.ReactNode
  className?: string
}) {
  return (
    <div className={`${BRUTAL.card} ${BRUTAL.border} ${BRUTAL.shadow} ${className}`}>
      {children}
    </div>
  )
}

export function StatTile({
  label,
  value,
  sub,
  tone = 'bg-white dark:bg-gray-800',
}: {
  label: string
  value: React.ReactNode
  sub?: string
  tone?: string
}) {
  return (
    <div className={`${tone} ${BRUTAL.border} ${BRUTAL.shadow} p-4`}>
      <div className="text-xs font-black uppercase tracking-wide opacity-70">{label}</div>
      <div className="mt-1 text-3xl font-black tabular-nums leading-none">{value}</div>
      {sub && <div className="mt-1 text-xs font-bold opacity-70">{sub}</div>}
    </div>
  )
}

export function Spinner({ label }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 text-sm font-bold">
      <Loader2 className="h-4 w-4 animate-spin" />
      {label ?? 'Loading…'}
    </div>
  )
}

/** A visible, actionable error. Never a silent console log. */
export function ErrorBanner({
  error,
  onRetry,
}: {
  error: string
  onRetry?: () => void
}) {
  return (
    <div className={`${BRUTAL.border} ${BRUTAL.shadow} bg-red-200 p-4 text-black`}>
      <div className="flex items-start gap-3">
        <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0" />
        <div className="flex-1">
          <div className="text-sm font-black uppercase">Something went wrong</div>
          <div className="mt-1 break-words text-sm font-medium">{error}</div>
        </div>
        {onRetry && (
          <button
            onClick={onRetry}
            className="border-2 border-black bg-white px-3 py-1 text-xs font-black uppercase hover:bg-gray-100"
          >
            Retry
          </button>
        )}
      </div>
    </div>
  )
}

export function EmptyState({ title, detail }: { title: string; detail?: string }) {
  return (
    <div className={`${BRUTAL.border} border-dashed p-8 text-center ${BRUTAL.muted}`}>
      <div className="text-sm font-black uppercase">{title}</div>
      {detail && <div className="mt-1 text-sm">{detail}</div>}
    </div>
  )
}

export const STEP_TONE: Record<StepStatus, string> = {
  pending: 'bg-gray-200 text-black',
  running: 'bg-blue-300 text-black',
  completed: 'bg-emerald-300 text-black',
  failed: 'bg-red-400 text-black',
  needs_approval: 'bg-amber-300 text-black',
}
