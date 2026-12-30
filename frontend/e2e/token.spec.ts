import { expect, test } from '@playwright/test'
import { withInstance } from './instance.js'

const expired = {
  code: 'bad_token',
  message: '面板令牌已失效，请从启动窗口里的链接重新打开面板。',
  retryable: false,
  fix: { label: '从启动窗口重新打开', action: 'reopen_panel' },
  detail: {},
}

test('令牌失效时只显示令牌输入框和按钮，输入有效令牌后可进入面板', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('instance'), async (url: string, token: string) => {
    await page.route('**/api/**', (route) => route.fulfill({
      status: 401, contentType: 'application/json', body: JSON.stringify(expired),
    }))
    await page.goto(url)
    await expect(page.getByRole('navigation', { name: '主导航' })).toHaveCount(0)
    const gate = page.getByRole('main', { name: '输入面板令牌' })
    await expect(gate).toBeVisible()
    await expect(gate.getByLabel('面板令牌')).toBeVisible()
    await expect(page.getByRole('button')).toHaveCount(1)
    await expect(page.getByRole('button', { name: '打开面板' })).toBeDisabled()
    await expect(page.getByText(expired.message)).toHaveCount(0)
    await page.unroute('**/api/**')
    await gate.getByLabel('面板令牌').fill(token)
    await page.getByRole('button', { name: '打开面板' }).click()
    await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible()
  })
})

test('同一页打开带令牌的链接后自动重载，不需要手动刷新', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('instance'), async (url: string, token: string) => {
    await page.route('**/api/**', (route) => route.fulfill({
      status: 401, contentType: 'application/json', body: JSON.stringify(expired),
    }))
    await page.goto(url)
    await expect(page.getByRole('main', { name: '输入面板令牌' })).toBeVisible()
    await page.unroute('**/api/**')
    await page.evaluate((value) => { window.location.hash = '#k=' + encodeURIComponent(value) }, token)
    await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible()
    await expect.poll(() => new URL(page.url()).hash).toBe('')
  })
})
