import {
  Badge, Button, EmptyState, host, PALETTE_AREA, ROUTES_AREA, ScrollArea, SegmentedControl,
  SIDEBAR_NAV_AREA, Skeleton, STATUSBAR_AREAS, Tip, useQuery
} from '@hermes/plugin-sdk'
import { useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const PAGE = '/copilot-bridge'
const QUERY_ROOT = ['copilot-bridge-usage']
const RANGES = [
  { id: 'today', label: 'Today' },
  { id: '7d', label: '7 days' },
  { id: '30d', label: '30 days' },
  { id: 'all', label: 'All' }
]

const number = value => new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 }).format(Number(value) || 0)
const percent = value => `${((Number(value) || 0) * 100).toFixed(1)}%`
const usd = value => {
  const amount = Number(value) || 0
  return `$${amount.toFixed(amount > 0 && amount < 0.01 ? 4 : 2)}`
}
const duration = value => {
  const ms = Number(value) || 0
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${number(ms)} ms`
}
const time = value => {
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? '—' : parsed.toLocaleString()
}
const emptySummary = {
  totals: {
    requests: 0, errors: 0, ai_units: 0, usd: 0, prompt_tokens: 0, completion_tokens: 0,
    cached_tokens: 0, cache_hit_ratio: 0, p50_ms: 0, p95_ms: 0, session_breaks: 0,
    compactions: 0, content_filters: 0
  },
  by_model: [], by_day: [], break_reasons: [], errors: []
}

function StatusChip({ ctx }) {
  const summaryQuery = useQuery({
    queryKey: [...QUERY_ROOT, 'summary', 'today'],
    queryFn: () => ctx.rest('/summary?range=today'),
    refetchInterval: 15000
  })
  const statusQuery = useQuery({
    queryKey: [...QUERY_ROOT, 'status'],
    queryFn: () => ctx.rest('/status'),
    refetchInterval: 15000
  })
  const summary = summaryQuery.data ?? emptySummary
  const status = statusQuery.data
  const totals = summary.totals ?? emptySummary.totals
  const label = status?.running === false ? 'bridge off' : `Copilot ${usd(totals.usd)}`
  const tooltip = `${number(totals.requests)} requests · ${Number(totals.ai_units || 0).toFixed(4)} AIU · bridge ${status?.running ? 'running' : 'offline'}`
  return jsx(Tip, {
    label: tooltip,
    children: jsx('button', {
      type: 'button',
      className: 'inline-flex h-full items-center px-2 text-[0.6875rem] text-(--ui-accent) hover:text-(--ui-text-primary)',
      onClick: () => host.navigate(PAGE),
      children: label
    })
  })
}

function Kpi({ label, value, detail, loading }) {
  return jsxs('section', {
    className: 'rounded-md border border-(--ui-stroke-secondary) p-3',
    children: [
      jsx('div', { className: 'text-xs text-(--ui-text-tertiary)', children: label }),
      loading
        ? jsx(Skeleton, { className: 'mt-2 h-6 w-24' })
        : jsx('div', { className: 'mt-1 text-lg font-semibold tabular-nums text-(--ui-text-primary)', children: value }),
      detail ? jsx('div', { className: 'mt-1 text-xs text-(--ui-text-secondary)', children: detail }) : null
    ]
  })
}

function DailyChart({ days }) {
  const width = 760
  const height = 190
  const left = 42
  const right = 8
  const top = 12
  const bottom = 28
  const chartWidth = width - left - right
  const chartHeight = height - top - bottom
  const max = Math.max(0, ...days.map(day => Number(day.usd) || 0))
  const slot = days.length ? chartWidth / days.length : chartWidth
  const barWidth = Math.max(2, slot * 0.62)
  const ticks = [0, 0.5, 1]
  return jsx('svg', {
    className: 'block h-auto w-full',
    viewBox: `0 0 ${width} ${height}`,
    role: 'img',
    'aria-label': 'Daily Copilot usage cost',
    children: jsxs('g', {
      children: [
        ...ticks.map(tick => {
          const y = top + chartHeight * (1 - tick)
          return jsxs('g', {
            children: [
              jsx('line', { x1: left, y1: y, x2: width - right, y2: y, stroke: 'var(--ui-stroke-secondary)', strokeWidth: 1 }),
              jsx('text', {
                x: left - 6, y: y + 4, textAnchor: 'end', fill: 'var(--ui-text-tertiary)', fontSize: 10,
                children: usd(max * tick)
              })
            ]
          }, `tick-${tick}`)
        }),
        ...days.map((day, index) => {
          const value = Number(day.usd) || 0
          const barHeight = max > 0 ? Math.max(value ? 1 : 0, value / max * chartHeight) : 0
          const x = left + index * slot + (slot - barWidth) / 2
          const y = top + chartHeight - barHeight
          const dateLabel = day.date?.slice(5) ?? ''
          return jsxs('g', {
            children: [
              jsx('rect', {
                x, y, width: barWidth, height: barHeight, fill: 'var(--ui-accent)',
                children: jsx('title', { children: `${day.date}: ${usd(value)} · ${number(day.requests)} requests` })
              }),
              index === 0 || index === days.length - 1 || index % 7 === 0
                ? jsx('text', {
                    x: left + index * slot + slot / 2, y: height - 8, textAnchor: 'middle',
                    fill: 'var(--ui-text-tertiary)', fontSize: 10, children: dateLabel
                  })
                : null
            ]
          }, `${day.date}-${index}`)
        })
      ]
    })
  })
}

function DataTable({ headers, rows, renderRow, empty }) {
  return jsx(ScrollArea, {
    className: 'max-w-full',
    children: jsxs('table', {
      className: 'w-full min-w-[620px] border-collapse text-left text-xs',
      children: [
        jsx('thead', {
          children: jsx('tr', {
            className: 'border-b border-(--ui-stroke-secondary) text-(--ui-text-tertiary)',
            children: headers.map(header => jsx('th', { className: 'px-2 py-2 font-medium', children: header }, header))
          })
        }),
        jsxs('tbody', {
          children: [
            ...(rows ?? []).map((row, index) => jsx('tr', {
              className: 'border-b border-(--ui-stroke-secondary)/60 last:border-0',
              children: renderRow(row)
            }, `${row.model ?? row.date ?? row.ts ?? 'row'}-${index}`)),
            rows?.length ? null : jsx('tr', {
              children: jsx('td', { className: 'px-2 py-4 text-(--ui-text-tertiary)', colSpan: headers.length, children: empty ?? 'No data' })
            })
          ]
        })
      ]
    })
  })
}

function Section({ title, children, detail }) {
  return jsxs('section', {
    className: 'mb-3 rounded-md border border-(--ui-stroke-secondary) p-3',
    children: [
      jsxs('div', {
        className: 'mb-3 flex items-baseline justify-between gap-3',
        children: [
          jsx('h2', { className: 'text-sm font-semibold text-(--ui-text-primary)', children: title }),
          detail ? jsx('span', { className: 'text-xs text-(--ui-text-tertiary)', children: detail }) : null
        ]
      }),
      children
    ]
  })
}

function DashboardPage({ ctx }) {
  const [range, setRange] = useState('7d')
  const summaryQuery = useQuery({
    queryKey: [...QUERY_ROOT, 'summary', range],
    queryFn: () => ctx.rest(`/summary?range=${range}`),
    refetchInterval: 15000
  })
  const statusQuery = useQuery({
    queryKey: [...QUERY_ROOT, 'status'],
    queryFn: () => ctx.rest('/status'),
    refetchInterval: 15000
  })
  const recentQuery = useQuery({
    queryKey: [...QUERY_ROOT, 'recent'],
    queryFn: () => ctx.rest('/recent?limit=50'),
    refetchInterval: 15000
  })
  const data = summaryQuery.data ?? emptySummary
  const totals = data.totals ?? emptySummary.totals
  const status = statusQuery.data
  const refresh = () => void Promise.all([summaryQuery.refetch(), statusQuery.refetch(), recentQuery.refetch()])
  const loading = summaryQuery.isLoading
  const queryError = summaryQuery.error || statusQuery.error || recentQuery.error

  if (status && !status.usage_file_exists && !loading) {
    return jsxs('div', {
      className: 'h-full overflow-auto p-4 text-sm text-(--ui-text-primary)',
      children: [
        jsxs('header', {
          className: 'mb-4 flex flex-col items-start gap-3',
          children: [
            jsx('h1', { className: 'text-lg font-semibold', children: 'Copilot usage' }),
            jsxs('div', {
              className: 'flex items-center gap-2',
              children: [
                jsx(SegmentedControl, { options: RANGES, value: range, onChange: setRange }),
                jsx(Button, { size: 'xs', variant: 'secondary', onClick: refresh, children: 'Refresh' })
              ]
            })
          ]
        }),
        jsx(HealthStrip, { status }),
        jsx(EmptyState, {
          title: 'No usage data yet',
          description: 'Data starts after bridge v1.7.0 is running and a request is made.'
        }),
        jsx('footer', { className: 'mt-4 text-xs text-(--ui-text-tertiary)', children: '1 AIU = US$0.01 (Copilot-billed units)' })
      ]
    })
  }

  const models = data.by_model ?? []
  const totalModelCost = models.reduce((sum, model) => sum + (Number(model.usd) || 0), 0)
  return jsxs('div', {
    className: 'h-full overflow-auto p-4 text-sm text-(--ui-text-primary)',
    children: [
      jsxs('header', {
        className: 'mb-4 flex flex-col items-start gap-3',
        children: [
          jsx('h1', { className: 'text-lg font-semibold', children: 'Copilot usage' }),
          jsxs('div', {
            className: 'flex flex-wrap items-center gap-2',
            children: [
              jsx(SegmentedControl, { options: RANGES, value: range, onChange: setRange }),
              jsx(Button, { size: 'xs', variant: 'secondary', onClick: refresh, children: 'Refresh' })
            ]
          })
        ]
      }),
      queryError ? jsx('p', { className: 'mb-3 text-xs text-(--ui-text-secondary)', children: `Unable to refresh dashboard data: ${String(queryError.message ?? queryError)}` }) : null,
      jsxs('div', {
        className: 'mb-4 grid grid-cols-2 gap-2 lg:grid-cols-3',
        children: [
          jsx(Kpi, { label: 'Cost', value: usd(totals.usd), detail: `${Number(totals.ai_units || 0).toFixed(4)} AIU`, loading }),
          jsx(Kpi, { label: 'Requests', value: number(totals.requests), loading }),
          jsx(Kpi, { label: 'Cache hit', value: percent(totals.cache_hit_ratio), detail: `${number(totals.cached_tokens)} cached tokens`, loading }),
          jsx(Kpi, { label: 'Latency', value: `${duration(totals.p50_ms)} / ${duration(totals.p95_ms)}`, detail: 'p50 / p95', loading }),
          jsx(Kpi, { label: 'Tokens in / out', value: `${number(totals.prompt_tokens)} / ${number(totals.completion_tokens)}`, loading }),
          jsx(Kpi, { label: 'Errors', value: number(totals.errors), loading })
        ]
      }),
      jsx(HealthStrip, { status }),
      jsx(Section, {
        title: 'Daily cost',
        children: loading ? jsx(Skeleton, { className: 'h-48 w-full' }) : jsx(DailyChart, { days: data.by_day ?? [] })
      }),
      jsx(Section, {
        title: 'By model',
        children: jsx(DataTable, {
          headers: ['Model', 'Requests', 'Cost', 'Share', 'Cache hit', 'p95'],
          rows: models,
          empty: 'No model usage in this range',
          renderRow: model => [
            jsx('td', { className: 'px-2 py-2 font-medium text-(--ui-text-primary)', children: model.model }),
            jsx('td', { className: 'px-2 py-2 tabular-nums', children: number(model.requests) }),
            jsx('td', { className: 'px-2 py-2 tabular-nums', children: usd(model.usd) }),
            jsx('td', {
              className: 'px-2 py-2',
              children: jsx('div', {
                className: 'h-1.5 min-w-8 rounded-sm bg-(--ui-bg-tertiary)',
                title: percent(totalModelCost ? model.usd / totalModelCost : 0),
                children: jsx('div', {
                  className: 'h-full rounded-sm bg-(--ui-accent)',
                  style: { width: `${totalModelCost ? Math.max(0, Math.min(100, model.usd / totalModelCost * 100)) : 0}%` }
                })
              })
            }),
            jsx('td', { className: 'px-2 py-2 tabular-nums', children: percent(model.cache_hit_ratio) }),
            jsx('td', { className: 'px-2 py-2 tabular-nums', children: duration(model.p95_ms) })
          ]
        })
      }),
      jsx(Section, {
        title: 'Reliability',
        children: jsxs('div', {
          className: 'grid gap-4 md:grid-cols-2',
          children: [
            jsx('div', {
              children: jsxs('div', {
                children: [
                  jsx('h3', { className: 'mb-2 text-xs font-medium text-(--ui-text-secondary)', children: 'Session breaks' }),
                  jsx(CountList, { rows: data.break_reasons ?? [], labelKey: 'reason' })
                ]
              })
            }),
            jsx('div', {
              children: jsxs('div', {
                children: [
                  jsx('h3', { className: 'mb-2 text-xs font-medium text-(--ui-text-secondary)', children: 'Errors by code' }),
                  jsx(CountList, { rows: data.errors ?? [], labelKey: 'code' })
                ]
              })
            }),
            jsx('div', { className: 'text-xs text-(--ui-text-secondary)', children: `Compactions: ${number(totals.compactions)}` }),
            jsx('div', { className: 'text-xs text-(--ui-text-secondary)', children: `Content filters: ${number(totals.content_filters)}` })
          ]
        })
      }),
      jsx(Section, {
        title: 'Active sessions',
        children: jsx(DataTable, {
          headers: ['Model', 'Session key', 'Requests', 'AIU', 'Idle', 'Context'],
          rows: status?.sessions ?? [],
          empty: 'No active bridge sessions',
          renderRow: session => [
            jsx('td', { className: 'px-2 py-2 font-medium', children: session.model ?? '—' }),
            jsx('td', { className: 'px-2 py-2 text-(--ui-text-tertiary)', children: session.session_key ?? '—' }),
            jsx('td', { className: 'px-2 py-2 tabular-nums', children: number(session.requests) }),
            jsx('td', { className: 'px-2 py-2 tabular-nums', children: Number(session.ai_units || 0).toFixed(4) }),
            jsx('td', { className: 'px-2 py-2 tabular-nums', children: `${number(session.idle_s)} s` }),
            jsx('td', { className: 'px-2 py-2 tabular-nums', children: `${Number(session.context_percent || 0).toFixed(1)}%` })
          ]
        })
      }),
      jsx(Section, {
        title: 'Recent requests',
        children: jsx(DataTable, {
          headers: ['Time', 'Model', 'Finish / error', 'Duration', 'Tokens in / out', 'AIU'],
          rows: recentQuery.data ?? [],
          empty: 'No recent requests or errors',
          renderRow: event => {
            const cells = event.type === 'error'
              ? [time(event.ts), event.model ?? '—', `Error: ${event.code ?? event.message ?? 'unknown'}`, duration(event.duration_ms), '—', '—']
              : [time(event.ts), event.model ?? '—', event.finish_reason ?? '—', duration(event.duration_ms), `${number(event.prompt_tokens)} / ${number(event.completion_tokens)}`, Number(event.ai_units || 0).toFixed(4)]
            return cells.map((cell, index) => jsx('td', {
              className: 'px-2 py-2 align-middle text-(--ui-text-secondary)',
              children: cell
            }, `recent-${index}`))
          }
        })
      }),
      jsx('footer', { className: 'mt-4 text-xs text-(--ui-text-tertiary)', children: '1 AIU = US$0.01 (Copilot-billed units)' })
    ]
  })
}

function CountList({ rows, labelKey }) {
  if (!rows.length) return jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children: 'None' })
  return jsx('ul', {
    className: 'space-y-1',
    children: rows.map(row => jsxs('li', {
      className: 'flex justify-between gap-3 text-xs',
      children: [
        jsx('span', { className: 'truncate text-(--ui-text-secondary)', children: row[labelKey] }),
        jsx(Badge, { variant: 'muted', children: number(row.count) })
      ]
    }, row[labelKey]))
  })
}

function HealthStrip({ status }) {
  return jsxs('section', {
    className: 'mb-4 flex flex-wrap items-center gap-2 rounded-md border border-(--ui-stroke-secondary) p-2 text-xs',
    children: [
      jsx(Badge, {
        className: status?.running ? 'text-(--ui-accent)' : 'text-(--ui-text-tertiary)',
        variant: 'muted',
        children: status?.running ? 'Bridge running' : 'Bridge offline'
      }),
      jsx('span', { className: 'text-(--ui-text-secondary)', children: `Bridge ${status?.bridge_version ?? '—'} · plugin ${status?.plugin_version ?? '—'}` }),
      jsx('span', { className: 'break-all text-(--ui-text-tertiary)', children: `${number(status?.usage_file_bytes)} bytes · ${status?.usage_files?.length ? status.usage_files.join(' + ') : status?.usage_file ?? 'usage file unavailable'}` })
    ]
  })
}

export default {
  id: 'copilot-bridge',
  name: 'Copilot Bridge',
  defaultEnabled: true,
  register(ctx) {
    ctx.registerMany([
      {
        id: 'usage-page',
        area: ROUTES_AREA,
        data: { path: PAGE },
        render: () => jsx(DashboardPage, { ctx })
      },
      {
        id: 'usage-nav',
        area: SIDEBAR_NAV_AREA,
        data: { path: PAGE, label: 'Copilot', codicon: 'graph' }
      },
      {
        id: 'usage-palette',
        area: PALETTE_AREA,
        data: {
          id: 'copilot-bridge.open-usage',
          label: 'Open Copilot usage',
          keywords: ['copilot', 'usage', 'cost', 'dashboard'],
          run: () => host.navigate(PAGE)
        }
      },
      {
        id: 'usage-chip',
        area: STATUSBAR_AREAS.right,
        order: 120,
        render: () => jsx(StatusChip, { ctx })
      }
    ])
  }
}
