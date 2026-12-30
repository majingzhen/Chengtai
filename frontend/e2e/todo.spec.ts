import { expect, test } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { withInstance } from './instance.js'

test('待办圆形勾选框：列表、详情与今日到期均可一键完成并划掉标题', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('todo-check'), async (url) => {
    const create = async (title: string, due_at: string | null = null) => {
      const response = await page.request.post(url + '/api/items', {
        data: { id: randomUUID(), kind: 'todo', title, due_at },
      })
      expect(response.ok(), await response.text()).toBeTruthy()
    }
    await create('到期待办', new Date(Date.now() - 86_400_000).toISOString())
    await create('列表勾选待办')
    await create('详情勾选待办')

    await page.goto(url)
    const sidebarTodoCount = page.getByRole('button', { name: '待办', exact: true }).locator('.muted')
    await expect(sidebarTodoCount).toHaveText('3')
    const shown = page.locator('main:visible')
    await expect(shown.getByText('到期待办')).toBeVisible()
    await page.getByRole('checkbox', { name: '完成待办：到期待办' }).click()
    await expect(shown.getByText('到期待办')).toHaveCount(0)
    await expect(sidebarTodoCount).toHaveText('2')

    await page.getByRole('button', { name: '待办', exact: true }).click()
    const list = page.getByRole('region', { name: '待办列表' })
    const row = list.locator('li').filter({ hasText: '列表勾选待办' })
    await expect(row.locator('.entry')).toBeVisible()
    await expect(list.locator('li').filter({ hasText: '到期待办' }).locator('.todo-check.done')).toBeVisible()
    await row.getByRole('checkbox', { name: '完成待办：列表勾选待办' }).click()
    await expect(row.locator('.todo-check.done')).toBeVisible()
    await expect(row.locator('.entry')).toHaveCSS('text-decoration-line', 'none')
    await expect(row.locator('.entry .summary .truncate')).toHaveCSS('text-decoration-line', 'line-through')
    await expect(list.locator('h1, [aria-label="事项详情"] h1')).toHaveCount(0)
    await expect(sidebarTodoCount).toHaveText('1')

    await list.locator('li').filter({ hasText: '详情勾选待办' }).locator('.entry').click()
    await expect(page.getByRole('heading', { name: '详情勾选待办' })).toBeVisible()
    await expect(page.getByRole('button', { name: '完成', exact: true })).toHaveCount(0)
    await page.getByRole('checkbox', { name: '完成待办', exact: true }).click()
    const title = page.getByRole('heading', { name: '详情勾选待办' })
    await expect(title).toHaveCSS('text-decoration-line', 'line-through')
    await expect(page.getByLabel('事项详情').locator('.status')).toContainText('已完成')
    await expect(page.getByRole('checkbox', { name: '完成待办', exact: true })).toHaveCount(0)
    await expect(sidebarTodoCount).toHaveCount(0)
  })
})
