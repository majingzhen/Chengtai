import { expect, test } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { withInstance } from './instance.js'

test('用户开启后才请求权限，交付、提问、来源故障跨标签页去重，关闭后停止提醒', async ({ page, context }, testInfo) => {
  type EventRow = { id: string; kind: string; item_id?: string; sensitive: boolean }
  const items: EventRow[] = [{ id: 'old', kind: 'source', sensitive: false }]
  let polls = 0
  let requests = 0
  const shown: string[] = []
  await context.exposeFunction('recordNotice', (body: string) => shown.push(body))
  await context.exposeFunction('recordRequest', () => requests++)
  await context.addInitScript(() => {
    const browser = window as typeof window & {
      recordNotice: (body: string) => void
      recordRequest: () => void
    }
    class FakeNotification {
      static get permission() { return localStorage.getItem('testPermission') || 'default' }
      static async requestPermission() {
        browser.recordRequest()
        localStorage.setItem('testPermission', 'granted')
        return 'granted'
      }

      onclick?: () => void
      onclose?: () => void
      constructor(title: string, options: { body: string }) {
        browser.recordNotice(title + ' ' + options.body)
        if (options.body.includes('来源')) window.addEventListener('click-source-notice', () => this.onclick?.(), { once: true })
      }
      close() { this.onclose?.() }
    }
    Object.defineProperty(window, 'Notification', { value: FakeNotification })
  })
  await context.route('**/api/notifications', async route => {
    polls++
    await route.fulfill({ json: { items } })
  })

  await withInstance(page, testInfo.outputPath('reminders'), async (url, token) => {
    const button = (name: string) => page.getByRole('button', { name, exact: true })
    const toggle = page.getByRole('switch', { name: '浏览器系统通知' })
    await page.clock.install()
    await page.goto(url)
    await button('设置').click()
    await button('通知').click()
    await expect(toggle).not.toBeChecked()
    expect([requests, polls]).toEqual([0, 0])
    await toggle.click()
    await expect(toggle).toBeChecked()
    await expect.poll(() => polls).toBeGreaterThanOrEqual(2)
    expect(requests).toBe(1)
    expect(shown).toEqual([])

    const other = await context.newPage()
    await other.goto(url + '#k=' + token)
    await expect(other.getByRole('heading', { name: '从第一条消息开始' })).toBeVisible()
    const item_id = randomUUID()
    items.push({ id: 'run:1', kind: 'checkpoint', item_id, sensitive: false })
    await page.clock.fastForward(6000)
    await expect.poll(() => shown).toEqual(['澄台 Agent 正在等你回答问题。'])
    items[1] = { id: 'run:2', kind: 'checkpoint', item_id, sensitive: true }
    await page.clock.fastForward(6000)
    await expect.poll(() => shown).toHaveLength(2)
    expect(shown[1]).toBe('澄台 有一条新提醒')
    items[1] = { id: 'run', kind: 'review', item_id, sensitive: false }
    items.push({ id: 'disconnected', kind: 'source', sensitive: false })
    await page.clock.fastForward(6000)
    await expect.poll(() => shown).toHaveLength(4)
    expect(shown.slice(2)).toEqual(['澄台 委托已交付，请到验收页核对。', '澄台 消息来源连接失败，请到设置中检查。'])
    for (const panel of [page, other]) {
      await panel.evaluate(() => window.dispatchEvent(new Event('click-source-notice')))
    }
    await expect.poll(async () => (await Promise.all([page, other].map(panel =>
      panel.getByRole('heading', { name: '消息来源', exact: true }).isVisible()))).some(Boolean)).toBe(true)
    await other.close()
    await page.reload()
    await button('设置').click()
    await button('通知').click()
    await expect(toggle).toBeChecked()
    await page.clock.fastForward(6000)
    expect(shown).toHaveLength(4)
    await toggle.click()
    await expect(toggle).not.toBeChecked()
    const before = polls
    items.push({ id: 'disabled', kind: 'source', sensitive: false })
    await page.clock.fastForward(10000)
    expect([polls, shown.length, requests]).toEqual([before, 4, 1])
    await page.reload()
    await button('设置').click()
    await button('通知').click()
    await expect(toggle).not.toBeChecked()
  })
})

test('浏览器拒绝通知后开关保持关闭并说明如何重新允许', async ({ page }, testInfo) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, 'Notification', {
      value: { permission: 'default', async requestPermission() { return this.permission = 'denied' } },
    })
  })
  await withInstance(page, testInfo.outputPath('denied'), async url => {
    await page.goto(url)
    await page.getByRole('button', { name: '设置', exact: true }).click()
    await page.getByRole('button', { name: '通知', exact: true }).click()
    const toggle = page.getByRole('switch', { name: '浏览器系统通知' })
    await toggle.click()
    await expect(toggle).toBeDisabled()
    await expect(toggle).not.toBeChecked()
    await expect(page.getByText(/浏览器已阻止通知/)).toBeVisible()
  })
})
