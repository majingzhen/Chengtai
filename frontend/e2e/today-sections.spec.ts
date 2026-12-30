import { expect, test } from '@playwright/test'
import { createHmac, randomUUID } from 'node:crypto'
import { withInstance } from './instance.js'

test('今日三个分区计数与跳转一致，要处理的事在主栏，简报在侧栏', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('sections'), async (url) => {
    const post = async (path: string, data: object) => {
      const response = await page.request.post(url + '/api/' + path, { data })
      expect(response.ok(), await response.text()).toBeTruthy()
      return response.json()
    }
    const put = async (path: string, data: object) => {
      const response = await page.request.put(url + '/api/' + path, { data })
      expect(response.ok(), await response.text()).toBeTruthy()
      return response.json()
    }
    const get = async (path: string) => (await page.request.get(url + '/api/' + path)).json()
    await post('messages/manual', { submission_id: randomUUID(), content: '清单有更新', sender: '陈默', chat_name: '评审会群' })
    await post('messages/manual', { submission_id: randomUUID(), content: '薪酬资料', sender: '王敏', chat_name: '财务群' })
    await post('items', { id: randomUUID(), kind: 'todo', title: '核对报销单',
      due_at: new Date(Date.now() - 2 * 86400000).toISOString() })
    const request = await post('messages/manual', { submission_id: randomUUID(), content: '请核对排期', sender: '我', chat_name: '项目群' })
    let detail = await get('messages/' + request.id)
    await post('messages/' + request.id + '/classify', { version: detail.version, category: 'action', as_todo: true })
    detail = await get('messages/' + request.id)
    const itemId = detail.item.id
    let item = await get('items/' + itemId)
    await post('items/' + itemId + '/actions', { version: item.version, action: 'edit', title: '等林岚回复排期' })
    item = await get('items/' + itemId)
    await post('items/' + itemId + '/actions', { version: item.version, action: 'wait', waiting_who: '林岚', waiting_what: '排期' })
    const reply = await post('messages/manual', { submission_id: randomUUID(), content: '排期改到周一', sender: '林岚', chat_name: '项目群' })
    item = await get('items/' + itemId)
    await post('items/' + itemId + '/messages', { version: item.version, message_id: reply.id })
    expect((await get('items/' + itemId)).woke_message_id).toBe(reply.id)

    await page.goto(url)
    await expect(page.getByRole('heading', { name: /^简报/ })).toBeVisible()
    const brief = await page.getByRole('heading', { name: /^简报/ }).boundingBox()
    const decide = await page.getByRole('heading', { name: /^要你决定/ }).boundingBox()
    const due = await page.getByRole('heading', { name: /^今天到期/ }).boundingBox()
    const woke = await page.getByRole('heading', { name: /^有回音了/ }).boundingBox()
    expect(brief && decide && due && woke && brief.x > decide.x && decide.y < due.y && due.y < woke.y).toBeTruthy()
    await expect(page.getByRole('heading', { name: /^要你决定/ })).toContainText('3')
    await expect(page.getByRole('heading', { name: /^今天到期/ })).toContainText('1')
    await expect(page.getByRole('heading', { name: /^有回音了/ })).toContainText('1')
    const shown = page.locator('main:visible')
    await expect(shown.getByText('清单有更新')).toBeVisible()
    await expect(shown.getByText('薪酬资料')).toHaveCount(0)
    await expect(shown.getByText('王敏')).toHaveCount(0)
    await expect(shown.getByText('已逾期 2 天 · 待办')).toBeVisible()
    await expect(shown.getByText(/林岚 .* 回复了/)).toBeVisible()

    await shown.getByRole('button', { name: /清单有更新/ }).click()
    await expect(page.locator('main:visible')).toContainText('清单有更新')
    await page.getByRole('button', { name: '今日', exact: true }).click()
    await shown.getByRole('button', { name: /核对报销单/ }).click()
    await expect(page.getByRole('heading', { name: '核对报销单' })).toBeVisible()
    await page.getByRole('button', { name: '今日', exact: true }).click()
    await shown.getByRole('button', { name: /等林岚回复排期/ }).click()
    await expect(page.getByRole('heading', { name: '等林岚回复排期' })).toBeVisible()
    await expect(shown.getByText(/林岚 .* 回复了/)).toBeVisible()

    const source = await post('settings/sources', { plugin: 'push', account_id: '客户反馈', config: {} })
    const push = async (data: object) => {
      const body = JSON.stringify({ chat_id: 'bug', ...data })
      const timestamp = String(Math.floor(Date.now() / 1000))
      const response = await page.request.post(url + '/api/inbound/push/' + source.id, {
        data: body,
        headers: {
          'Content-Type': 'application/json',
          'X-Chengtai-Timestamp': timestamp,
          'X-Chengtai-Signature': createHmac('sha256', source.secret).update(timestamp + '.' + body).digest('hex'),
        },
      })
      expect(response.ok(), await response.text()).toBeTruthy()
      return response.json()
    }
    const first = await push({ external_id: 'first', content: '请核对导出报错', sender: '陈默' })
    let bug = first.item_id
    if (!bug) {
      detail = await get('messages/' + first.id)
      await post('messages/' + first.id + '/classify', { version: detail.version, category: 'action', as_todo: true })
      bug = (await get('messages/' + first.id)).item.id
    }
    item = await get('items/' + bug)
    await post('items/' + bug + '/actions', { version: item.version, action: 'complete' })
    await push({ external_id: 'again', content: '问题又出现了，请再核对', sender: '陈默', reply_to: 'first' })
    await page.reload()
    await page.getByRole('button', { name: '今日', exact: true }).click()
    await expect(shown.getByText(/陈默 .* 回复了 · 事项已完成/)).toBeVisible()
    await shown.getByRole('button', { name: /陈默 .* 回复了 · 事项已完成/ }).click()
    await expect(shown.getByText(/陈默 .* 回复了/)).toBeVisible()
    await page.getByRole('button', { name: '重新打开', exact: true }).click()
    await expect(page.getByRole('button', { name: '重新打开', exact: true })).toHaveCount(0)
    expect((await get('items/' + bug)).status).toBe('in_progress')
  })
})

test('首次进入可直接粘贴或填入示例，存入后窄屏收起空分组并可跳到简报', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('blank'), async (url) => {
    const button = (name: string) => page.getByRole('button', { name, exact: true })
    await page.setViewportSize({ width: 1920, height: 1080 })
    await page.goto(url)
    for (const [width, height] of [[1920, 1080], [1024, 768]]) {
      await page.setViewportSize({ width, height })
      await expect(page.getByRole('heading', { name: '从第一条消息开始' })).toBeInViewport()
      for (const action of ['粘贴消息', '填入示例', '添加邮箱', '新建事项']) {
        await expect(button(action)).toBeInViewport()
      }
      await expect(page.getByRole('region', { name: '要你决定' })).toHaveCount(0)
    }
    await button('粘贴消息').click()
    await expect(page.getByLabel('消息原文')).toBeFocused()
    await expect(page.getByLabel('消息原文')).toHaveValue('')
    await button('今日').click()
    await button('填入示例').click()
    await expect(page.getByLabel('消息原文')).toHaveValue(/请确认新版上线清单/)
    await button('存入收件箱').click()
    await expect(button('转为任务')).toBeVisible()
    await button('今日').click()
    await button('查看简报').click()
    await expect(page.getByRole('region', { name: '简报' })).toBeInViewport()
    await expect(page.getByRole('heading', { name: '从第一条消息开始' })).toHaveCount(0)
    await expect(page.getByRole('region', { name: '有回音了' })).toHaveCount(0)
    await expect(page.getByRole('region', { name: '项目概况' })).toHaveCount(0)
    await page.setViewportSize({ width: 1920, height: 1080 })
    await expect(button('查看简报')).toHaveCount(0)
    const left = await page.getByRole('region', { name: '有回音了' }).boundingBox()
    const right = await page.getByRole('region', { name: '项目概况' }).boundingBox()
    expect(left && right && right.x > left.x + left.width && left.y + left.height > 900 &&
      Math.abs(left.y + left.height - right.y - right.height) < 2).toBeTruthy()
    await page.getByRole('button', { name: '验收', exact: true }).click()
    await expect(page.getByRole('heading', { name: '暂无待验收任务' })).toBeVisible()
    await expect(page.getByRole('region', { name: '最近完成' })).toBeVisible()
  })
})

test('侧栏搜索支持快捷键，结果脱敏并且可以打开记录', async ({ page }, testInfo) => {
  await withInstance(page, testInfo.outputPath('search'), async (url) => {
    const post = async (path: string, data: object) => {
      const response = await page.request.post(url + '/api/' + path, { data })
      expect(response.ok(), await response.text()).toBeTruthy()
      return response.json()
    }
    await post('messages/manual', { submission_id: randomUUID(), content: '苹果采购清单，周五确认', sender: '林岚', chat_name: '项目群' })
    await post('messages/manual', { submission_id: randomUUID(), content: '苹果薪酬明细', sender: '王敏', chat_name: '财务群' })
    await post('messages/manual', { submission_id: randomUUID(), content: '已归档的记录'.repeat(40) + '核查 AB+[2] 的费用' })
    await post('items', { id: randomUUID(), kind: 'todo', title: '苹果事项' })
    await page.goto(url)
    const search = page.getByRole('searchbox', { name: '搜索' })
    await page.keyboard.press('Control+K')
    await expect(search).toBeFocused()
    await search.fill('苹果')
    await search.press('Enter')
    await expect(page.getByRole('heading', { name: '搜索结果' })).toBeVisible()
    await expect(page.getByText('「苹果」· 3 条')).toBeVisible()
    await expect(page.getByRole('button', { name: /苹果事项/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /苹果采购清单/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /涉密内容/ })).toHaveCount(1)
    await expect(page.getByText('苹果薪酬明细')).toHaveCount(0)
    await expect(page.getByText('王敏')).toHaveCount(0)
    await expect(page.locator('.search-results mark')).toHaveText(['苹果', '苹果'])
    await search.fill('ab+[2]')
    await search.press('Enter')
    await expect(page.locator('.search-results mark')).toHaveText('AB+[2]')
    await expect(page.locator('.search-title')).toContainText('核查 AB+[2] 的费用')
    await search.fill('苹果')
    await search.press('Enter')
    await page.getByRole('button', { name: /苹果事项/ }).click()
    await expect(page.getByRole('heading', { name: '苹果事项' })).toBeVisible()
    await page.keyboard.press('Control+K')
    await expect(search).toBeFocused()
    await search.fill('苹果采购')
    await search.press('Enter')
    await expect(page.getByRole('heading', { name: '搜索结果' })).toBeVisible()
    await page.getByRole('button', { name: /苹果采购清单，周五确认/ }).click()
    await expect(page.locator('main:visible')).toContainText('苹果采购清单，周五确认')
  })
})
