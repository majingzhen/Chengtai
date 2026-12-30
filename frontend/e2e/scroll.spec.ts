import { expect, test } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { withInstance } from './instance.js'

test('内容很多时页面不下滑，在卡片内滚动，操作始终可见', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('scroll'), async (url) => {
    const paste = async (content: string) => {
      const saved = await page.request.post(url + '/api/messages/manual', { data: { submission_id: randomUUID(), content, sender: '林岚' } })
      expect(saved.ok(), await saved.text()).toBeTruthy()
    }
    for (let i = 1; i <= 24; i += 1) await paste('第 ' + i + ' 条更新')
    await paste('长消息' + '\n\n导出报错的复现步骤和日志。'.repeat(60))
    for (let i = 0; i < 9; i += 1) {
      const saved = await page.request.post(url + '/api/items', { data: { id: randomUUID(), kind: 'todo', title: '待办 ' + i,
        due_at: new Date(Date.now() + (i % 3 - 1) * 2 * 86400000).toISOString() } })
      expect(saved.ok(), await saved.text()).toBeTruthy()
    }
    const fixed = (selector: string) => expect.poll(() => page.locator(selector).evaluate((el) =>
      el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1)
    const scrolls = (selector: string) => expect.poll(() => page.locator(selector).evaluate((el) =>
      el.scrollHeight - el.clientHeight)).toBeGreaterThan(20)
    for (const [width, height] of [[1920, 1080], [1600, 900], [1280, 800]] as const) {
      await page.setViewportSize({ width, height })
      await page.goto(url)
      await expect(page.getByRole('region', { name: '要你决定' }).getByRole('button')).toHaveCount(25)
      await fixed('.detail.today')
      await scrolls('section[aria-label="要你决定"]')
      await expect(page.getByRole('region', { name: '有回音了' })).toBeInViewport({ ratio: 0.9 })
      await expect(page.getByRole('region', { name: '项目概况' })).toBeInViewport({ ratio: 0.9 })
      if (width < 1572) continue
      await page.getByRole('button', { name: /^收件箱/ }).first().click()
      await page.locator('.entry:visible').filter({ hasText: '长消息' }).click()
      await fixed('section[aria-label="消息详情"]')
      await scrolls('section[aria-label="消息详情"] .split-main > section')
      await expect(page.getByRole('button', { name: '转为任务', exact: true })).toBeInViewport()
    }
  })
})
