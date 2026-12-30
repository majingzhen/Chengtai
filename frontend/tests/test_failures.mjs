import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ApiError, listMessages, retryLabel, savePreferences } from '../src/api.ts'

for (const [status, failure] of [
  [405, {
    code: 'method_not_allowed', message: '服务端返回的方法提示。',
    retryable: false, fix: null, detail: {},
  }],
  [422, {
    code: 'invalid_preferences', message: '第 3 行的偏好规则需要修改。',
    retryable: false, fix: { label: '查看第 3 行', action: 'edit_preferences' }, detail: { line: 3 },
  }],
  [503, {
    code: 'storage_busy', message: '服务端返回的重试提示。',
    retryable: true, fix: { label: '重试', action: 'retry' }, detail: {},
  }],
]) {
  test('保留后端返回的 ' + failure.code + ' 失败对象', async (t) => {
    t.mock.method(globalThis, 'fetch', async () => Response.json(failure, { status }))
    const request = status === 422 ? savePreferences('规则', 'revision') : listMessages('all', null)
    await assert.rejects(request, (error) => {
      assert.ok(error instanceof ApiError)
      assert.equal(error.code, failure.code)
      assert.equal(error.message, failure.message)
      assert.equal(error.retryable, failure.retryable)
      assert.deepEqual(error.fix, failure.fix)
      assert.deepEqual(error.detail, failure.detail)
      assert.equal(retryLabel(error, '重试连接'), status === 503 ? failure.fix.label : null)
      return true
    })
  })
}
