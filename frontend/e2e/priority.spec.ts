import { expect, test } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { withInstance } from './instance.js'

test('待办列表展示时间与优先级，可排序筛选，表单可设置和修改优先级', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('priority'), async (url: string) => {
    const now = Date.now()
    const create = (title: string, priority: string, due_at: string | null) =>
      page.request.post(url + '/api/items', {
        data: { id: randomUUID(), kind: 'todo', title, priority, due_at },
      })
    expect((await create('已逾期高优', 'high', new Date(now - 86_400_000).toISOString())).ok()).toBeTruthy()
    expect((await create('本周中优', 'medium', new Date(now + 3 * 86_400_000).toISOString())).ok()).toBeTruthy()
    expect((await create('无截止低优', 'low', null)).ok()).toBeTruthy()
    await page.goto(url)
    await page.getByRole('button', { name: '待办', exact: true }).click()
    const list = page.getByRole('region', { name: '待办列表' })
    await expect(list.locator('.entry')).toHaveCount(3)
    const overdue = list.locator('.entry').filter({ hasText: '已逾期高优' })
    const low = list.locator('.entry').filter({ hasText: '无截止低优' })
    await expect(overdue.getByText('高', { exact: true })).toBeVisible()
    await expect(overdue.getByText(/截止/)).toBeVisible()
    await expect(low.getByText(/创建/)).toBeVisible()
    await page.getByLabel('按优先级筛选').selectOption('high')
    await expect(list.locator('.entry')).toHaveCount(1)
    await expect(list.getByText('已逾期高优')).toBeVisible()
    await page.getByLabel('按优先级筛选').selectOption('all')
    await page.getByLabel('按时间筛选').selectOption('none')
    await expect(list.locator('.entry')).toHaveCount(1)
    await expect(list.getByText('无截止低优')).toBeVisible()
    await page.getByLabel('按时间筛选').selectOption('all')
    await page.getByLabel('排序方式').selectOption('priority')
    await expect(list.locator('.entry').first()).toContainText('已逾期高优')
    await page.getByLabel('排序方式').selectOption('due')
    await expect(list.locator('.entry').first()).toContainText('已逾期高优')
    await list.getByRole('button', { name: '新建待办', exact: true }).click()
    const form = page.getByLabel('事项详情').locator('form')
    await page.getByLabel('事项标题').fill('手动高优待办')
    await page.getByLabel('优先级', { exact: true }).selectOption('high')
    await form.getByRole('button', { name: '新建待办', exact: true }).click()
    await expect(page.getByRole('heading', { name: '手动高优待办' })).toBeVisible()
    await expect(page.getByText('优先级高', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: '编辑', exact: true }).click()
    await page.getByLabel('优先级', { exact: true }).selectOption('low')
    await page.getByRole('button', { name: '保存修改', exact: true }).click()
    await expect(page.getByText('优先级低', { exact: true })).toBeVisible()
  })
})
