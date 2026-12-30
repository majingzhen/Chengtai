import { expect, test } from '@playwright/test'
import { withInstance } from './instance.js'

test('外观设置可关闭并记住运行轨迹', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('instance'), async (url: string) => {
    await page.goto(url)
    await page.getByRole('button', { name: '设置', exact: true }).click()
    await page.getByRole('button', { name: '外观', exact: true }).click()
    const toggle = page.getByRole('switch', { name: '显示运行轨迹' })
    await expect(toggle).toBeChecked()
    await toggle.uncheck()
    await expect(toggle).not.toBeChecked()
    await page.reload()
    await page.getByRole('button', { name: '设置', exact: true }).click()
    await page.getByRole('button', { name: '外观', exact: true }).click()
    await expect(page.getByRole('switch', { name: '显示运行轨迹' })).not.toBeChecked()
  })
})
