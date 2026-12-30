import { expect, test } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { withInstance } from './instance.js'

const paragraph = '<p style="margin:0 0 20px">您的账号在新设备上登录。如非本人操作，请尽快修改密码。</p>'
const html = '<div style="width:300px;margin:24px auto"><h2 style="text-align:center">登录安全</h2>' + paragraph.repeat(6) + '</div>'

test('富文本来信完整展开，没有内层滚动条，主题不重复标注', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('body'), async (url) => {
    const saved = await page.request.post(url + '/api/messages/manual',
      { data: { submission_id: randomUUID(), content: '主题：登录提醒\n\n您的账号在新设备上登录', sender: '安全中心' } })
    expect(saved.ok(), await saved.text()).toBeTruthy()
    const { id } = await saved.json()
    let body = html
    await page.route('**/api/messages/' + id, async (route) => {
      const response = await route.fetch()
      await route.fulfill({ response, json: { ...await response.json(), html: body } })
    })
    const metrics = () => page.locator('iframe[title="正文"]').evaluate((el) => {
      const frame = el as HTMLIFrameElement
      const root = frame.contentDocument!.documentElement
      return { hidden: root.scrollHeight - root.clientHeight, spare: root.clientHeight - root.getBoundingClientRect().height,
        bar: frame.clientWidth - root.clientWidth }
    })
    await page.setViewportSize({ width: 1920, height: 1080 })
    for (body of [html, '<p>收到</p>', '<div style="width:1600px">' + paragraph + '</div>']) {
      await page.goto(url)
      await page.getByRole('button', { name: /^收件箱/ }).first().click()
      const entry = page.locator('.entry:visible').first()
      await expect(entry).not.toContainText('主题：')
      await entry.click()
      await expect(page.locator('.rich-subject')).toHaveText('登录提醒')
      await expect.poll(async () => {
        const { hidden, spare, bar } = await metrics()
        return hidden <= 0 && spare < 2 && bar === 0
      }).toBeTruthy()
    }
  })
})
