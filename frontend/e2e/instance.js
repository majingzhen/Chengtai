import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'

const backend = new URL('../../backend/', import.meta.url)
const python = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python'
const startup = /^(http:\/\/127\.0\.0\.1:\d+)#k=([A-Za-z0-9_-]+)$/

export async function withInstance(page, directory, run) {
  const server = spawn(fileURLToPath(new URL(python, backend)), ['-u', 'tests/e2e_server.py', directory], {
    cwd: backend, stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true,
  })
  const closed = once(server, 'close')
  const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]()
  try {
    const { value: line } = await lines.next()
    const match = startup.exec(line ?? '')
    if (!match) throw new Error('临时实例启动失败')
    const [, url, token] = match
    // 启动输出里的令牌相当于用户从启动窗口打开链接，注入页面与请求上下文。
    await page.addInitScript((value) => {
      try { sessionStorage.setItem('chengtai.panel_token', value) } catch { /* 无法写入时由请求头兜底 */ }
    }, token)
    await page.context().setExtraHTTPHeaders({ 'X-Chengtai-Token': token })
    await run(url, token)
  } finally {
    server.stdin.end()
    const [code] = await closed
    if (code !== 0) throw new Error('临时实例异常退出，退出码 ' + code)
  }
  const { value: count } = await lines.next()
  if (!/^\d+$/.test(count)) throw new Error('缺少测试模型调用次数')
  return Number(count)
}
