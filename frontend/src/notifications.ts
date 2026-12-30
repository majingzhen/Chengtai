import { writable } from 'svelte/store'
import { getNotifications, hasPanelToken } from './api'

type Reminder = Awaited<ReturnType<typeof getNotifications>>['items'][number]
const key = 'chengtai.notifications'
const bodies = {
  review: '委托已交付，请到验收页核对。',
  checkpoint: 'Agent 正在等你回答问题。',
  source: '消息来源连接失败，请到设置中检查。',
}

function permission() {
  return typeof Notification === 'undefined' ? 'unsupported' : Notification.permission
}

export const notificationPermission = writable(permission())
export const notificationsEnabled = writable(false)
export const notificationError = writable('')
export const requestingPermission = writable(false)

function syncPreference() {
  const access = permission()
  notificationPermission.set(access)
  try {
    if (access !== 'granted') localStorage.removeItem(key)
    notificationsEnabled.set(access === 'granted' && localStorage.getItem(key) !== null)
  } catch {
    notificationsEnabled.set(false)
    notificationError.set('请允许澄台使用浏览器的本地存储，再开启通知。')
  }
}

export function watchNotificationSettings() {
  syncPreference()
  const sync = (event: StorageEvent) => {
    if (event.key === key || event.key === null) syncPreference()
  }
  window.addEventListener('storage', sync)
  window.addEventListener('focus', syncPreference)
  return () => {
    window.removeEventListener('storage', sync)
    window.removeEventListener('focus', syncPreference)
  }
}

export async function setNotifications(enable: boolean) {
  notificationError.set('')
  requestingPermission.set(true)
  try {
    if (!enable) {
      localStorage.removeItem(key)
      return
    }
    const access = permission() === 'default' ? await Notification.requestPermission() : permission()
    if (access === 'default') notificationError.set('请在浏览器提示中选择允许，才能开启通知。')
    if (access !== 'granted') return
    // 在用户明确开启时记录当前待处理项，避免一次弹出积压的提醒。
    const { items } = await getNotifications()
    if (hasPanelToken()) localStorage.setItem(key, JSON.stringify(items.map(row => row.id)))
  } catch {
    notificationError.set('无法保存通知设置，请检查浏览器权限和本地服务后重试。')
  } finally {
    requestingPermission.set(false)
    syncPreference()
  }
}

export function watchNotifications(open: (row: Reminder) => void) {
  let stopped = false
  let timer: ReturnType<typeof setTimeout>
  const active = new Map<string, Notification>()

  async function check() {
    if (stopped || !hasPanelToken()) return
    if (permission() !== 'granted') return syncPreference()
    const snapshot = localStorage.getItem(key)
    if (snapshot === null) return syncPreference()
    const { items } = await getNotifications()
    if (stopped || !hasPanelToken() || localStorage.getItem(key) !== snapshot) return
    if (permission() !== 'granted') return syncPreference()
    const seen = new Set<string>(JSON.parse(snapshot))
    const pending = new Set(items.map(row => row.id))
    const next = JSON.stringify([...pending])
    // 先保存去重记录，存储失败时保留旧进度，待下轮重试。
    if (next !== snapshot) localStorage.setItem(key, next)
    notificationError.set('')
    for (const [id, notice] of active) {
      if (!pending.has(id)) notice.close()
    }
    for (const row of items) {
      if (seen.has(row.id)) continue
      const body = row.sensitive ? '有一条新提醒' : bodies[row.kind]
      let notice: Notification
      try {
        notice = new Notification('澄台', { body, tag: 'chengtai:' + row.id })
      } catch {
        localStorage.removeItem(key)
        syncPreference()
        notificationError.set('浏览器无法显示系统通知，请检查通知权限后重新开启。')
        return
      }
      active.set(row.id, notice)
      notice.onclose = () => active.delete(row.id)
      notice.onclick = () => {
        notice.close()
        if (stopped || !hasPanelToken()) return
        window.focus()
        open(row)
      }
    }
  }

  async function poll() {
    try {
      // 同一浏览器的多个面板共用一份已提醒记录，串行检查以免重复弹窗。
      if (navigator.locks) await navigator.locks.request(key, { ifAvailable: true }, lock => lock && check())
      else await check()
    } catch {
      if (!stopped) notificationError.set('通知暂时不可用，澄台会自动重试。')
    } finally {
      if (!stopped) timer = setTimeout(poll, 5000)
    }
  }

  void poll()
  return () => {
    stopped = true
    clearTimeout(timer)
    for (const notice of active.values()) notice.close()
  }
}
