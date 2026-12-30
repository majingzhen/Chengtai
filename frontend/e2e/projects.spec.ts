import { expect, test } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { withInstance } from './instance.js'

test('登记项目后按名称推荐，记住发件人后自动归属，并可按项目筛选', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('instance'), async (url: string) => {
    const root = testInfo.outputPath('repositories')
    for (const name of ['order', 'billing']) {
      const path = join(root, name)
      mkdirSync(path, { recursive: true })
      execFileSync('git', ['-C', path, 'init', '-q', '-b', 'main'])
      execFileSync('git', ['-C', path, 'remote', 'add', 'origin', 'git@github.com:acme/' + name + '.git'])
    }
    const button = (name: string) => page.locator('main:visible').getByRole('button', { name, exact: true })
    const todo = async (content: string) => {
      const saved = await page.request.post(url + '/api/messages/manual',
        { data: { submission_id: randomUUID(), content, sender: '林岚' } })
      expect(saved.ok(), await saved.text()).toBeTruthy()
      const { id } = await saved.json()
      const { version } = await (await page.request.get(url + '/api/messages/' + id)).json()
      const converted = await page.request.post(url + '/api/messages/' + id + '/classify',
        { data: { version, category: 'action', as_todo: true } })
      expect(converted.ok(), await converted.text()).toBeTruthy()
    }
    await todo('订单导出报错，请处理')

    await page.goto(url)
    await page.getByRole('button', { name: '设置', exact: true }).click()
    await page.getByRole('button', { name: '项目', exact: true }).click()
    await page.getByLabel('本机文件夹').fill(root)
    await button('查找仓库').click()
    await page.getByRole('checkbox', { name: /order.*github\.com\/acme\/order/ }).check()
    await page.getByRole('checkbox', { name: /billing/ }).check()
    await button('登记选中的 2 个').click()
    const order = page.getByRole('group', { name: 'order' })
    await expect(order).toContainText('github.com/acme/order')
    await expect(order).toContainText('使用中')
    await order.getByRole('button', { name: '编辑' }).click()
    await expect(page.getByLabel('默认分支')).toHaveValue('main')
    await page.getByLabel('名称', { exact: true }).fill('订单系统')
    await page.getByLabel('别名').fill('订单，导出')
    await button('保存项目').click()
    await expect(page.getByRole('group', { name: '订单系统' })).toContainText('订单，导出')

    await page.getByRole('button', { name: /^待办/ }).first().click()
    await page.getByRole('button', { name: /订单导出报错/ }).last().click()
    const project = page.getByRole('region', { name: '所属项目' })
    await expect(project).toContainText('待确认，可能是')
    await expect(project).toContainText('命中名称：订单')
    await project.getByRole('button', { name: '选择项目' }).click()
    await expect(project.getByLabel('选择项目')).toHaveValue(/.+/)
    await project.getByRole('checkbox', { name: /「林岚」/ }).check()
    await project.getByRole('button', { name: '确认项目' }).click()
    await expect(project).toContainText('由你选定')
    await expect(project).toContainText(join(root, 'order'))

    await todo('首页打不开，请处理')
    await page.reload()
    await page.getByRole('button', { name: /^待办/ }).first().click()
    await page.getByRole('button', { name: /首页打不开/ }).last().click()
    await expect(project).toContainText('已记住发件人：林岚')
    const filter = page.getByLabel('按项目筛选')
    await filter.selectOption('待确认项目')
    await expect(page.getByRole('heading', { name: '暂无符合条件的待办' })).toBeVisible()
    await filter.selectOption('订单系统')
    await expect(page.locator('.entries:visible li')).toHaveCount(2)

    const side = page.getByRole('group', { name: '项目导航' })
    await expect(side.getByRole('button', { name: '打开项目 billing' })).toHaveCount(0)
    await side.getByRole('button', { name: '全部项目' }).click()
    await expect(side.getByRole('button', { name: '打开项目 billing' })).toBeVisible()
    await expect(side.getByRole('button', { name: '打开待确认项目' })).toHaveCount(0)
    const entry = side.getByRole('button', { name: '打开项目 订单系统' })
    await expect(entry).toContainText('2')
    await entry.click()
    await expect(entry).toHaveAttribute('aria-current', 'page')
    await expect(page.getByRole('heading', { name: '订单系统', exact: true })).toBeVisible()
    await expect(page.getByRole('region', { name: '项目信息' })).toContainText(join(root, 'order'))
    await page.getByRole('region', { name: '最近来信' }).getByRole('button', { name: /首页打不开/ }).click()
    await page.setViewportSize({ width: 1920, height: 1080 })
    const aside = page.getByRole('complementary', { name: '消息信息' })
    await expect(aside.getByRole('group', { name: '改判' })).toBeVisible()
    const text = await page.locator('main:visible .message-body').or(page.locator('main:visible blockquote')).first().boundingBox()
    const info = await aside.boundingBox()
    expect(text && info && info.x > text.x + text.width).toBeTruthy()
    await entry.click()
    await page.getByRole('region', { name: '未结束的事项' }).getByRole('button', { name: /首页打不开/ }).click()
    await expect(page.getByRole('heading', { name: /首页打不开/ })).toBeVisible()
    await page.getByRole('button', { name: '今日', exact: true }).click()
    await page.getByRole('region', { name: '项目概况' }).getByRole('button', { name: /订单系统/ }).click()
    await expect(page.getByRole('heading', { name: '订单系统', exact: true })).toBeVisible()
  })
})
