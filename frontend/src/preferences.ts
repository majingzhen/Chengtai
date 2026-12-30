import { writable } from 'svelte/store'

const TRACE_KEY = 'chengtai.show_trace'

function readTrace() {
  try {
    const stored = localStorage.getItem(TRACE_KEY)
    return stored === null ? true : stored === '1'
  } catch {
    return true
  }
}

export const showTrace = writable(readTrace())

export function setShowTrace(value: boolean) {
  showTrace.set(value)
  try {
    localStorage.setItem(TRACE_KEY, value ? '1' : '0')
  } catch {
    /* 存储不可用时只在本次会话生效 */
  }
}
