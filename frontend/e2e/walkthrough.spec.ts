import { expect, test } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { withInstance } from './instance.js'

const button = (page: import('@playwright/test').Page, name: string) =>
  page.getByRole('button', { name, exact: true })

async function visiblePrimaries(page: import('@playwright/test').Page) {
  return page.evaluate(() => Array.from(document.querySelectorAll<HTMLElement>('button.primary')).filter((el) => {
    const rect = el.getBoundingClientRect()
    return rect.width > 0 && rect.height > 0 && getComputedStyle(el).visibility !== 'hidden'
  }).length)
}

test('两档桌面尺寸、深浅色、焦点环和减少动态效果下主流程可用', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('desktop'), async (url) => {
    const post = async (path: string, data: object) => {
      const response = await page.request.post(url + '/api/' + path, { data })
      expect(response.ok(), await response.text()).toBeTruthy()
      return response.json()
    }
    await post('messages/manual', { submission_id: randomUUID(), content: '清单有更新', sender: '陈默', chat_name: '评审会群' })
    await post('messages/manual', { submission_id: randomUUID(), content: '请确认新版上线清单，今天 16 点前回复', sender: '林岚', chat_name: '项目群' })
    await post('messages/manual', { submission_id: randomUUID(), content: '薪酬资料', sender: '王敏', chat_name: '财务群' })
    await post('items', { id: randomUUID(), kind: 'todo', title: '核对报销单',
      due_at: new Date(Date.now() - 86400000).toISOString() })

    for (const [width, height] of [[1440, 900], [1024, 768]] as const) {
      await page.setViewportSize({ width, height })
      await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'no-preference' })
      await page.goto(url)
      await expect(page.getByRole('heading', { name: /^简报/ })).toBeVisible()
      await expect(page.getByRole('heading', { name: /^要你决定/ })).toContainText('2')
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBeTruthy()
      expect(await visiblePrimaries(page)).toBeLessThanOrEqual(1)

      await page.keyboard.press('Control+K')
      const search = page.getByRole('searchbox', { name: '搜索' })
      await expect(search).toBeFocused()
      const ring = await search.evaluate((el) => {
        const style = getComputedStyle(el)
        return { width: style.outlineWidth, style: style.outlineStyle, offset: style.outlineOffset, color: style.outlineColor }
      })
      expect(ring).toEqual({ width: '2px', style: 'solid', offset: '2px', color: 'rgb(0, 113, 227)' })
      await search.fill('核对')
      await search.press('Enter')
      await expect(page.getByRole('heading', { name: '搜索结果' })).toBeVisible()
      await expect(page.getByRole('button', { name: /核对报销单/ })).toBeVisible()
      await expect(page.getByText(/「核对」· 1 条/)).toBeVisible()
      expect(await visiblePrimaries(page)).toBeLessThanOrEqual(1)

      await page.locator('main:visible').getByRole('button', { name: /核对报销单/ }).click()
      await expect(page.getByRole('heading', { name: '核对报销单' })).toBeVisible()
      expect(await visiblePrimaries(page)).toBeLessThanOrEqual(1)

      // 深色跟随系统，文字与背景切换且不出现水平溢出。
      await page.emulateMedia({ colorScheme: 'dark' })
      await expect.poll(() => page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor)).toBe('rgb(28, 28, 30)')
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBeTruthy()
      expect(await visiblePrimaries(page)).toBeLessThanOrEqual(1)
      await page.emulateMedia({ colorScheme: 'light' })
      await expect.poll(() => page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor)).toBe('rgb(255, 255, 255)')

      // 减少动态效果时过渡为 0，全局无动画。
      await page.emulateMedia({ reducedMotion: 'reduce' })
      const motion = await page.locator('main:visible button').first().evaluate((el) => {
        const style = getComputedStyle(el)
        return { duration: style.transitionDuration, animation: style.animationName }
      })
      expect(motion).toEqual({ duration: '0s', animation: 'none' })
      await page.emulateMedia({ reducedMotion: 'no-preference' })

      // 1024 下设置以覆盖层打开，能返回分组列表；1440 下分组与内容并排。
      await button(page, '设置').click()
      await button(page, '外观').click()
      await expect(page.getByRole('heading', { name: '外观', exact: true })).toBeVisible()
      if (width < 1200) {
        await expect(page.getByRole('button', { name: '返回设置' })).toBeVisible()
        await expect(page.locator('.settings .list-pane')).toBeHidden()
        await button(page, '返回设置').click()
        await expect(page.locator('.settings .list-pane')).toBeVisible()
        await expect(page.locator('.settings .detail')).toBeHidden()
        await button(page, '外观').click()
      } else {
        await expect(page.getByRole('button', { name: '返回设置' })).toBeHidden()
        await expect(page.locator('.settings .list-pane')).toBeVisible()
      }
      await expect(page.getByRole('group', { name: '主题' })).toBeVisible()
      expect(await visiblePrimaries(page)).toBeLessThanOrEqual(1)
    }
  })
})

test('验收页 Ctrl+Enter 只打开确认面板，取消不写入，确认后才保存定稿', async ({ page }, testInfo) => {
  const message = '请核对新版上线清单，今天 16 点前回复。'
  const calls = await withInstance(page, testInfo.outputPath('shortcut'), async (url) => {
    await page.goto(url)
    await button(page, '设置').click()
    await button(page, '模型').click()
    await button(page, '新增端点').click()
    await page.getByLabel('名称', { exact: true }).fill('测试模型')
    await page.getByLabel('接口地址').fill('http://127.0.0.1:1/v1')
    await page.getByLabel('模型名').fill('native')
    await button(page, '保存端点').click()
    await expect(button(page, '测试连接')).toBeEnabled()
    await button(page, '测试连接').click()
    const endpoint = { label: '测试模型 · 本机' }
    await page.getByRole('combobox', { name: '委托端点' }).selectOption(endpoint)
    await button(page, '保存选择').click()
    await expect(page.getByText('端点选择已保存')).toBeVisible()
    await button(page, '收件箱').click()

    await button(page, '粘贴').click()
    await page.getByLabel('消息原文').fill(message)
    await button(page, '存入收件箱').click()
    await expect(button(page, '转为任务')).toBeVisible()
    await button(page, '转为任务').click()
    await expect(page.getByRole('heading', { name: message, exact: true })).toBeVisible()
    await button(page, '委托').click()
    await page.getByLabel('验收标准 1').fill('已核对回滚项')
    await button(page, '保存并委托').click()
    await expect(page.getByRole('region', { name: '运行状态' })).toContainText('已交付')
    await button(page, '去验收').click()
    const card = page.getByRole('article', { name: '验收卡' })
    await expect(card).toBeVisible()
    const listed = await (await page.request.get(url + '/api/items?kind=task')).json()
    expect(listed.total).toBe(1)
    const itemId = listed.items[0].id
    const item = async () => (await (await page.request.get(url + '/api/items/' + itemId)).json())
    await card.getByRole('checkbox', { name: '已核对回滚项' }).check()
    await expect(button(page, '通过并完成')).toBeEnabled()

    await page.keyboard.press('Control+Enter')
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('heading')).toHaveText('通过并完成')
    expect((await item()).verdicts).toHaveLength(0)
    expect((await item()).status).toBe('review')

    // 再次按快捷键也不直接提交。
    await page.keyboard.press('Control+Enter')
    await expect(dialog).toBeVisible()
    expect((await item()).verdicts).toHaveLength(0)

    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    expect((await item()).verdicts).toHaveLength(0)
    expect((await item()).status).toBe('review')

    await page.keyboard.press('Control+Enter')
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: '确认', exact: true }).click()
    await expect(dialog).toHaveCount(0)
    await expect(page.getByText('定稿已保存')).toBeVisible()
    await expect.poll(async () => (await item()).status).toBe('done')
    const done = await item()
    expect(done.verdicts).toHaveLength(1)
    expect(done.verdicts[0]).toMatchObject({ action: 'accept', closed: true })
    expect(done.final.body).toBe('上线清单已核对。')
  })
  expect(calls).toBe(2)
})

test('设置页备份组可执行备份并提示密钥风险', async ({ page }, testInfo) => {
  const target = testInfo.outputPath('backup-ui')
  await withInstance(page, testInfo.outputPath('backup-instance'), async (url) => {
    await page.goto(url)
    await button(page, '设置').click()
    await button(page, '备份').click()
    await expect(page.getByText(/来源授权码、模型密钥和推送密钥/)).toBeVisible()
    await page.getByLabel('备份文件夹').fill(target)
    expect(existsSync(target)).toBeFalsy()
    await button(page, '备份到该文件夹').click()
    await expect(page.getByText(/已备份到/)).toBeVisible()
    expect(existsSync(target + '/manifest.json')).toBeTruthy()
    const manifest = JSON.parse(readFileSync(target + '/manifest.json', 'utf8'))
    expect(existsSync(target + '/' + manifest.database)).toBeTruthy()
    expect(existsSync(target + '/' + manifest.preferences)).toBeTruthy()
    expect(manifest.database).toBe('e2e.db')
    expect(existsSync(target + '/备份说明.txt')).toBeTruthy()
    expect(readFileSync(target + '/备份说明.txt', 'utf8')).toContain('邮箱授权码')
  })
})
