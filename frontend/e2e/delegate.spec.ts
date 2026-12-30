import { expect, test, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import type { Detail, Item, Receipt } from '../src/api'
import { withInstance } from './instance.js'

const message = '请核对新版上线清单，今天 16 点前回复。'
const criterion = '已核对回滚项'
const reason = '请补充回滚项的核对结果。'
const firstDraft = '上线清单已核对。'
const secondDraft = '上线清单已核对，回滚项齐全。'
const finalText = '上线清单已核对，回滚项齐全。今天 16 点前可以发布。'

function button(page: Page, name: string) {
  return page.getByRole('button', { name, exact: true })
}

async function configure(page: Page, model: 'native' | 'json', probe: boolean) {
  await button(page, '设置').click()
  await button(page, '模型').click()
  await button(page, '新增端点').click()
  await page.getByLabel('名称', { exact: true }).fill('测试模型')
  await page.getByLabel('接口地址').fill('http://127.0.0.1:1/v1')
  await page.getByLabel('模型名').fill(model)
  await button(page, '保存端点').click()
  await expect(button(page, '测试连接')).toBeEnabled()
  if (probe) {
    await button(page, '测试连接').click()
    const capability = model === 'native' ? '支持工具调用' : '不支持工具调用'
    await expect(page.getByText('连接成功 · ' + capability, { exact: true })).toBeVisible()
  }
  const endpoint = { label: '测试模型 · 本机' }
  const [id] = await page.getByRole('combobox', { name: '分诊端点' }).selectOption(endpoint)
  await page.getByRole('combobox', { name: '委托端点' }).selectOption(endpoint)
  await button(page, '保存选择').click()
  await expect(page.getByText('端点选择已保存')).toBeVisible()
  const settings = await page.request.get(new URL('/api/settings', page.url()).href)
  expect(await settings.json()).toMatchObject({ triage_endpoint_id: id, delegate_endpoint_id: id })
  await button(page, '收件箱').click()
}

async function pasteTask(page: Page, content: string, sensitive: boolean) {
  await button(page, '粘贴').click()
  await page.getByLabel('消息原文').fill(content)
  if (sensitive) await page.getByRole('switch', { name: '标为涉密' }).check()
  const saved = page.waitForResponse('**/api/messages/manual')
  await button(page, '存入收件箱').click()
  const receipt: Receipt = await (await saved).json()
  expect(receipt).toMatchObject({ replayed: false, sensitive })
  if (sensitive) await button(page, '显示正文').click()
  await button(page, '转为任务').click()
  if (sensitive) await expect(page.getByText('涉密事项只能手写')).toBeVisible()
  else await expect(page.getByRole('heading', { name: content, exact: true })).toBeVisible()
  return receipt.id
}

async function review(page: Page, attempt: number, draft: string, model: string) {
  const status = page.getByRole('region', { name: '运行状态' })
  await expect(status).toContainText('第 ' + attempt + ' 次')
  await expect(status).toContainText('已交付')
  await expect(status).toContainText('内容发往 本机 · ' + model)
  await button(page, '去验收').click()
  const card = page.getByRole('article', { name: '验收卡' })
  await expect(card).toContainText(message)
  await expect(card.getByLabel('编辑交付物')).toHaveValue(draft)
  await expect(button(page, '通过并完成')).toBeDisabled()
}

async function linkedTask(page: Page, url: string, messageId: string) {
  const original: Detail = await (await page.request.get(url + '/api/messages/' + messageId)).json()
  if (original.item?.kind !== 'task') throw new Error('原文没有关联到任务')
  return original.item
}

async function verifyRecord(page: Page, url: string, messageId: string, native: boolean) {
  const task = await linkedTask(page, url, messageId)
  expect(task).toMatchObject({ status: 'in_progress', revision: 3, body: finalText })
  const item: Item = await (await page.request.get(url + '/api/items/' + task.id)).json()
  expect(item.messages).toMatchObject([{ id: messageId, content: message }])
  expect(item.brief).toMatchObject({
    version: 1, inputs: [{ kind: 'message', id: messageId }], permissions: ['model'],
    acceptance: [{ type: 'manual', text: criterion }],
  })
  expect(item.artifacts).toMatchObject([
    { version: 1, author: 'agent', body: firstDraft },
    { version: 2, author: 'agent', body: secondDraft },
    { version: 3, author: 'user', body: finalText },
  ])
  expect(item.final).toEqual(item.artifacts[2])
  expect(item.latest_run).toMatchObject({ state: 'succeeded', attempt: 2, feedback: reason })
  expect(item.verdicts).toMatchObject([
    { action: 'reject', reason, artifact_id: item.artifacts[0].id },
    { action: 'accept_with_edits', run_id: item.latest_run?.id, artifact_id: item.artifacts[2].id },
  ])
  const event = await page.request.get(url + '/api/runs/' + item.verdicts[1].run_id + '/events/1')
  const { request } = (await event.json()).detail
  expect(request.messages[1]).toEqual({ role: 'user', content: '打回理由\n<data>"' + reason + '"</data>' })
  expect(request.messages[2].content).toContain(messageId)
  if (native) expect(request.tools).toMatchObject([{ function: { name: 'submit' } }])
  else expect(request.tools).toBeUndefined()
  const queue = await page.request.get(url + '/api/review')
  expect((await queue.json()).total).toBe(0)
}

test('独立启用本地 Agent，切换执行方保留输入并按所选工具交付验收', async ({ page }, testInfo) => {
  const path = fileURLToPath(new URL('../../backend/tests/fake_local_agent.py', import.meta.url))
  const calls = await withInstance(page, testInfo.outputPath('instance'), async (url: string) => {
    for (const name of ['claude', 'opencode']) {
      const saved = await page.request.put(url + '/api/settings/agents/' + name, {
        data: { version: 1, path, enabled: true, acknowledge_risk: true },
      })
      expect(saved.ok()).toBeTruthy()
    }
    await page.goto(url)
    await button(page, '设置').click()
    await button(page, '本地 Agent').click()
    await page.getByRole('button', { name: /^WorkBuddy/ }).click()
    if (await button(page, '更改路径').isVisible()) await button(page, '更改路径').click()
    await page.getByLabel('命令行程序路径').fill(path)
    await page.getByLabel('我已了解').check()
    await page.getByRole('switch', { name: '启用本地 Agent' }).check()
    await button(page, '保存 Agent 设置').click()
    await expect(page.getByRole('button', { name: /^WorkBuddy.*已启用/ })).toBeVisible()
    await button(page, '测试连接').click()
    await expect(page.getByText('连接成功 · 2.5.1')).toBeVisible({ timeout: 20_000 })
    await expect(page.getByRole('button', { name: /^WorkBuddy/ })).toContainText('上次测试通过')

    await button(page, '收件箱').click()
    const messageId = await pasteTask(page, message, false)
    const original = page.getByRole('region', { name: '事项详情' }).getByRole('blockquote')
    await expect(original).toBeHidden()
    await button(page, '展开原文').click()
    await expect(original).toHaveText(message)
    await button(page, '收起原文').click()
    await button(page, '委托').click()
    const mode = page.getByRole('combobox', { name: '执行方式' })
    await expect(mode).toHaveValue('agent.workbuddy')
    await expect(mode.locator('option[value="agent.codex"]')).toBeDisabled()
    await mode.selectOption('agent.claude')
    await page.getByText('运行预算 · 不限').click()
    await page.getByLabel('文本输出').fill('15')
    await page.getByLabel('文件总量').fill('120')
    await button(page, '添加本机文件').click()
    await page.getByLabel('本机文件路径 1').fill(path)
    await button(page, '添加交付物').click()
    await page.getByLabel('交付物名称 2').fill('核对表.md')
    await page.getByLabel('交付物类型 2').selectOption('file')
    await mode.selectOption('agent.opencode')
    await expect(page.getByLabel('本机文件路径 1')).toHaveValue(path)
    await expect(page.getByLabel('交付物类型 2')).toHaveValue('file')
    await page.getByLabel('验收标准 1').fill(criterion)
    await button(page, '保存并委托').click()
    const status = page.getByRole('region', { name: '运行状态' })
    await expect(status).toContainText('已交付', { timeout: 20_000 })
    await expect(status).toContainText('OpenCode')
    await expect(status).toContainText('/ 15 字')
    await expect(status).toContainText('/ 120 字节')
    await status.getByRole('button', { name: /展开轨迹/ }).click()
    await status.getByText('echo test', { exact: true }).click()
    await expect(status.getByText('test', { exact: true })).toBeVisible()
    await button(page, '去验收').click()
    const card = page.getByRole('article', { name: '验收卡' })
    await expect(card).toContainText('第 1 版 · OpenCode')
    await expect(card.getByLabel('编辑交付物')).toHaveValue('清单核对完毕。')
    await button(page, '核对表.md').click()
    await expect(card.locator('pre')).toHaveText('回滚项已核对。')
    await expect(button(page, '通过并完成')).toBeDisabled()
    await page.getByRole('checkbox', { name: criterion }).check()
    await button(page, '通过并完成').click()
    await page.getByRole('dialog').getByRole('button', { name: '确认' }).click()
    await expect.poll(async () => (await linkedTask(page, url, messageId)).status).toBe('done')
    await expect(page.getByText('定稿 · 核对表.md · 第 1 版')).toBeVisible()
    await button(page, '回复草稿').click()
    await expect(page.getByLabel('定稿', { exact: true })).toHaveValue('清单核对完毕。')
  })
  expect(calls).toBe(0)
})

test('GitHub 议题预填委托，独立选择正文、评论和不同消息的附件', async ({ page }, testInfo) => {
  const directory = testInfo.outputPath('instance')
  const backend = fileURLToPath(new URL('../../backend/', import.meta.url))
  const python = join(backend, process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python')
  const seed = `
from pathlib import Path
import sys
from chengtai.db import initialize
from chengtai.inbox import Incoming, ingest
path = Path(sys.argv[1])
initialize(path)
params = dict(source="github", account_id="tester", sender="demo", chat_id="demo/app#12", chat_name="订单校验")
for key, content, name in [("issue:12", "订单校验发生错误", "one.txt"), ("comment:14", "补充步骤", "two.txt")]:
    message = Incoming(**params, external_id=key, content=content, reply_to=None if key == "issue:12" else "issue:12",
                       attachments=[{"filename": name, "data": name.encode()}])
    receipt = ingest(path, message, batch=True, threaded=True)
    if key == "issue:12":
        print(receipt["id"])
`
  const messageId = execFileSync(python, ['-X', 'utf8', '-c', seed, join(directory, 'e2e.db')], {
    cwd: backend, encoding: 'utf8', windowsHide: true,
  }).trim()
  await withInstance(page, directory, async (url: string) => {
    const path = join(backend, 'tests/fake_local_agent.py')
    const saved = await page.request.put(url + '/api/settings/agents/opencode', {
      data: { version: 1, path, enabled: true, acknowledge_risk: true },
    })
    expect(saved.ok()).toBeTruthy()
    await page.goto(url)
    await button(page, '收件箱').click()
    await page.locator('.entry').filter({ hasText: '发生错误' }).click()
    await button(page, '转为任务').click()
    await button(page, '委托').click()
    const brief = page.getByRole('region', { name: '委托单', exact: true })
    await expect(brief.getByLabel('目标')).toHaveValue(/demo\/app#12 · 订单校验/)
    await expect(brief.getByLabel('验收标准 2')).toHaveValue('修复后测试通过')
    await expect(brief.getByRole('checkbox', { name: /发生错误/ })).toBeChecked()
    await expect(brief.getByRole('checkbox', { name: /补充步骤/ })).not.toBeChecked()
    await expect(brief.getByLabel('修改项目代码')).not.toBeChecked()
    const first = brief.getByLabel(/附件 · one.txt/)
    const second = brief.getByLabel(/附件 · two.txt/)
    await first.check()
    await second.check()
    await first.uncheck()
    await expect(second).toBeChecked()
    const response = page.waitForResponse('**/api/items/*/brief')
    await button(page, '保存委托单').click()
    expect((await response).ok()).toBeTruthy()
    const task = await linkedTask(page, url, messageId)
    const item: Item = await (await page.request.get(url + '/api/items/' + task.id)).json()
    const attachment = item.messages.flatMap(message => message.attachments).find(file => file.filename === 'two.txt')
    expect(item.brief?.inputs).toEqual([{ kind: 'message', id: messageId }, { kind: 'attachment', id: attachment?.id }])
  })
})

test('选文件、查看项目差异，确认整批后写入独立分支', async ({ page }, testInfo) => {
  const repo = testInfo.outputPath('demo')
  mkdirSync(repo, { recursive: true })
  const git = (...args: string[]) => execFileSync('git', ['-C', repo, ...args], { encoding: 'utf8' }).trim()
  git('init', '-q', '-b', 'main')
  git('config', 'user.email', 'demo@example.invalid')
  git('config', 'user.name', 'Demo')
  git('remote', 'add', 'origin', 'https://github.com/example/demo.git')
  const file = join(repo, 'status.txt')
  writeFileSync(file, 'before\n')
  git('add', '.')
  git('commit', '-q', '-m', 'first')
  writeFileSync(file, 'local\n')
  await withInstance(page, testInfo.outputPath('instance'), async (url: string) => {
    const path = fileURLToPath(new URL('../../backend/tests/fake_local_agent.py', import.meta.url))
    const saved = await page.request.put(url + '/api/settings/agents/opencode', {
      data: { version: 1, path, enabled: true, acknowledge_risk: true },
    })
    expect(saved.ok()).toBeTruthy()
    const project = await page.request.post(url + '/api/settings/projects', { data: { path: repo } })
    expect(project.ok()).toBeTruthy()
    await page.goto(url)
    await button(page, '设置').click()
    await button(page, '运行预算').click()
    await page.getByLabel('执行步数').fill('7')
    await button(page, '保存默认预算').click()
    await expect(page.getByText('默认预算已保存')).toBeVisible()
    await button(page, '消息来源').click()
    await button(page, '添加来源').click()
    await button(page, 'GitHub Issues').click()
    await expect(page.getByRole('checkbox', { name: 'example/demo' })).toBeChecked()
    await page.getByLabel('收取范围').selectOption('label')
    await expect(page.getByLabel('标签', { exact: true })).toBeVisible()
    await button(page, '取消').click()
    await button(page, '收件箱').click()
    await pasteTask(page, message, false)
    const section = page.getByRole('region', { name: '所属项目' })
    await section.getByRole('button', { name: '选择项目' }).click()
    await section.getByLabel('选择项目').selectOption({ label: 'demo' })
    await section.getByRole('button', { name: '确认项目' }).click()
    await expect(section).toContainText('由你选定')
    await button(page, '委托').click()
    await expect(page.getByText('运行预算 · 7 步')).toBeVisible()
    await page.getByLabel('选择输入文件').setInputFiles({ name: 'status.txt', mimeType: 'text/plain', buffer: Buffer.from('after\n') })
    await expect(button(page, '移除 status.txt')).toBeVisible()
    await page.getByLabel('修改项目代码').check()
    await page.getByLabel('验收标准 1').fill(criterion)
    await button(page, '保存并委托').click()
    await expect(button(page, '去验收')).toBeVisible({ timeout: 25000 })
    await button(page, '去验收').click()
    const diff = page.getByRole('region', { name: '项目代码差异' })
    await expect(diff).toContainText('-before')
    await expect(diff).toContainText('+after')
    await page.getByLabel('本地分支名').fill('fix/browser')
    await page.getByRole('checkbox', { name: criterion }).check()
    await button(page, '通过并完成').click()
    const target = page.getByRole('dialog')
    await expect(target).toContainText('fix/browser')
    await expect(target).toContainText('代码补丁')
    expect(git('branch', '--list', 'fix/browser')).toEqual('')
    await target.getByRole('button', { name: '确认' }).click()
    await expect(page.getByText('全部定稿 · 2 份')).toBeVisible({ timeout: 15000 })
    expect(git('show', 'fix/browser:status.txt')).toEqual('after')
    expect(git('branch', '--show-current')).toEqual('main')
    expect(readFileSync(file, 'utf8')).toEqual('local\n')
  })
})

for (const model of ['native', 'json'] as const) {
  const mode = model === 'native' ? '原生工具调用' : 'JSON 回退'
  test(mode + '下从粘贴、委托、打回和重做到修改后通过，重启取回定稿', async ({ page }, testInfo) => {
    const directory = testInfo.outputPath('instance')
    const calls = await withInstance(page, directory, async (url: string) => {
      await page.goto(url)
      await configure(page, model, true)
      const messageId = await pasteTask(page, message, false)
      await button(page, '委托').click()
      await expect(button(page, '保存并委托')).toBeDisabled()
      await page.getByLabel('验收标准 1').fill(criterion)
      await button(page, '保存并委托').click()
      await review(page, 1, firstDraft, model)
      await button(page, '打回重做').click()
      await expect(button(page, '就这一次')).toHaveAttribute('aria-pressed', 'true')
      await expect(page.getByRole('dialog')).toHaveCount(0)
      await expect(button(page, '确认打回')).toBeDisabled()
      await page.getByLabel('打回理由').fill(reason)
      await button(page, '确认打回').click()
      const reject = page.getByRole('dialog', { name: '打回重做' })
      await expect(reject).toContainText(reason)
      await reject.getByRole('button', { name: '确认' }).click()
      await expect(page.getByRole('region', { name: '事项详情' })).toContainText(reason)
      await button(page, '重做').click()
      await review(page, 2, secondDraft, model)
      await page.getByRole('checkbox', { name: criterion }).check()
      await page.getByLabel('编辑交付物').fill(finalText)
      await expect(button(page, '就这一次')).toHaveAttribute('aria-pressed', 'true')
      await expect(page.getByRole('dialog')).toHaveCount(0)
      await button(page, '修改后通过').click()
      const accept = page.getByRole('dialog', { name: '修改后通过' })
      await expect(accept).toContainText('另存为第 3 版并定稿')
      await accept.getByRole('button', { name: '确认' }).click()
      await expect(page.getByLabel('定稿', { exact: true })).toHaveValue(finalText)
      await verifyRecord(page, url, messageId, model === 'native')
    })
    // 一次连通测试和两次委托。
    expect(calls).toBe(3)
    const afterRestart = await withInstance(page, directory, async (url: string) => {
      await page.goto(url)
      await button(page, '任务').click()
      const list = page.getByRole('region', { name: '任务列表' })
      await list.getByRole('button', { name: message }).click()
      await expect(page.getByText('定稿 · 回复草稿 · 第 3 版')).toBeVisible()
      await expect(page.getByLabel('定稿', { exact: true })).toHaveValue(finalText)
    })
    expect(afterRestart).toBe(0)
  })
}

test('确认前关联新原文，重新查看保留编辑稿并要求核对当前版本', async ({ page }, testInfo) => {
  const calls = await withInstance(page, testInfo.outputPath('instance'), async (url: string) => {
    await page.goto(url)
    await configure(page, 'native', true)
    const messageId = await pasteTask(page, message, false)
    await button(page, '委托').click()
    await page.getByLabel('验收标准 1').fill(criterion)
    await button(page, '保存并委托').click()
    await review(page, 1, firstDraft, 'native')
    await page.getByRole('checkbox', { name: criterion }).check()
    await page.getByLabel('编辑交付物').fill(finalText)
    await button(page, '修改后通过').click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    const task = await linkedTask(page, url, messageId)
    const update = '请确认，清单改到 15 点半回复'
    const receipt = await page.request.post(url + '/api/messages/manual', {
      data: { submission_id: crypto.randomUUID(), content: update, sender: '林岚' },
    })
    const link = await page.request.post(url + '/api/items/' + task.id + '/messages', {
      data: { version: task.version, message_id: (await receipt.json()).id },
    })
    expect(await link.json()).toMatchObject({ context_version: 2 })
    await dialog.getByRole('button', { name: '确认' }).click()
    await expect(dialog).toContainText('关联消息有更新')
    await button(page, '重新查看').click()
    await expect(page.getByRole('article').getByRole('blockquote')).toHaveText(update)
    await expect(page.getByLabel('编辑交付物')).toHaveValue(finalText)
    await expect(button(page, '修改后通过')).toBeDisabled()
    await page.getByLabel('已核对新来信').check()
    await button(page, '修改后通过').click()
    await dialog.getByRole('button', { name: '确认' }).click()
    await expect(page.getByLabel('定稿', { exact: true })).toHaveValue(finalText)
  })
  expect(calls).toBe(2)
})

test('分诊和委托都选用本机端点时，涉密消息转任务后禁止委托且模型零调用', async ({ page }, testInfo) => {
  const calls = await withInstance(page, testInfo.outputPath('instance'), async (url: string) => {
    await page.goto(url)
    await configure(page, 'native', false)
    const id = await pasteTask(page, '讨论下一版上线清单。', true)
    await expect(button(page, '委托')).toHaveCount(0)
    const task = await linkedTask(page, url, id)
    const refused = await page.request.put(url + '/api/items/' + task.id + '/brief', {
      data: {
        version: task.version, goal: '核对清单', inputs: [{ kind: 'message', id }],
        deliverables: [{ name: '回复草稿', kind: 'text' }], permissions: ['model'],
        acceptance: [{ id: 'check', type: 'manual', text: criterion }],
      },
    })
    expect(refused.status()).toBe(403)
    expect((await refused.json()).code).toBe('protected')
  })
  expect(calls).toBe(0)
})
