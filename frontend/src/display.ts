import { createSubscriber } from 'svelte/reactivity'
import { categories, priorities, statuses, type Category, type Destination, type ItemStatus, type ItemSummary, type Origin, type Plugin } from './api'

const categoryTones = { action: 'active', wait: 'wait', info: 'idle' } as const
const itemTones = {
  pending: 'attn', in_progress: 'active', review: 'attn', rejected: 'bad', done: 'ok', skipped: 'idle',
  cancelled: 'idle',
} as const

export function triageState(category: Category | null) {
  if (category === null) return { label: '待确认', tone: 'attn' }
  return { label: categories[category], tone: categoryTones[category] }
}

export function messageState(category: Category | null, itemStatus: ItemStatus | null) {
  if (itemStatus === 'done' || itemStatus === 'skipped' || itemStatus === 'cancelled') {
    return { label: statuses[itemStatus], tone: itemTones[itemStatus] }
  }
  return triageState(category)
}

function pastDeadline(due: string) {
  const remaining = Date.parse(due) - Date.now()
  if (remaining < 0) return true
  const watch = createSubscriber((update) => {
    // 超出浏览器单次定时上限的截止时间，唤醒后重新计算剩余时间。
    const timer = setTimeout(update, Math.min(remaining + 1, 2_147_483_647))
    return () => clearTimeout(timer)
  })
  watch()
  return false
}

export function itemState({ kind, status, due_at }: Pick<ItemSummary, 'kind' | 'status' | 'due_at'>) {
  const label = kind === 'task' && status === 'pending' ? '待委托' : statuses[status]
  const overdue = status !== 'done' && status !== 'skipped' && status !== 'cancelled' && due_at !== null && pastDeadline(due_at)
  return { label, tone: overdue ? 'bad' : itemTones[status], overdue }
}

export function priorityState(priority: ItemSummary['priority']) {
  return { label: '优先级' + priorities[priority], tone: priority }
}

// 标题行已在界面上单独呈现，不重复写「主题：」。
export function withoutLabel(text: string) {
  return text.replace(/^主题：/, '')
}

export function sourceName(source: string | null) {
  if (source === null) return '手建'
  return source === 'manual' ? '手动' : source
}

export function channelName(source: string | null, plugins: Plugin[] = []) {
  if (source === null) return '手建'
  if (source === 'manual') return '手动'
  return plugins.find((plugin) => plugin.id === source)?.name ?? source
}

export function destination(endpoint: Destination) {
  return endpoint.external ? '外部 · ' + new URL(endpoint.base_url).hostname : '本机 · ' + endpoint.model
}

export function duration(seconds: number) {
  return [Math.floor(seconds / 60), Math.floor(seconds % 60)].map((value) => String(value).padStart(2, '0')).join(':')
}

export function senderName(message: Origin) {
  const names = [message.sender, message.chat_name].filter(Boolean)
  if (names.length < 2) names.push(sourceName(message.source))
  return names.join(' · ')
}

export function shortTime(timestamp: string, deadline = false) {
  const date = new Date(timestamp)
  const now = new Date()
  const time = date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
  if (date.toDateString() === now.toDateString()) return deadline ? '今天 ' + time : time
  const day = date.toLocaleDateString('zh-CN', {
    year: date.getFullYear() === now.getFullYear() ? undefined : 'numeric', month: 'short', day: 'numeric',
  })
  return deadline ? day + ' ' + time : day
}

export function localTime(iso: string | null) {
  if (!iso) return ''
  const date = new Date(iso)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}

export function listKeys(event: KeyboardEvent) {
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  const list = (event.currentTarget as HTMLButtonElement).closest('ul')
  if (!list) return
  const rows = Array.from(list.querySelectorAll<HTMLButtonElement>('li button'))
  const index = rows.indexOf(event.target as HTMLButtonElement)
  if (index < 0) return
  event.preventDefault()
  const next = Math.min(rows.length - 1, Math.max(0, index + (event.key === 'ArrowDown' ? 1 : -1)))
  rows[next].focus()
}

export async function collapseRow(list: HTMLElement, id: string | null) {
  if (!id || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
  const row = list.querySelector<HTMLElement>('li[data-id="' + CSS.escape(id) + '"]')
  if (!row) return
  row.classList.add('leaving')
  const animations = row.getAnimations()
  await Promise.allSettled(animations.map((animation) => animation.finished))
  row.classList.remove('leaving')
}

export function asError(cause: unknown) {
  return cause instanceof Error ? cause : new Error('本地服务未返回有效响应，请稍后重试。')
}

export function toast() {
  let timer: ReturnType<typeof setTimeout>
  return (message: string, update: (next: string) => void) => {
    clearTimeout(timer)
    update(message)
    timer = setTimeout(() => update(''), 3000)
  }
}
