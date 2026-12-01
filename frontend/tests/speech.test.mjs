import assert from 'node:assert/strict'
import { createServer as createHttpServer } from 'node:http'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright-core'
import { createServer } from 'vite'

let server
let listener
let browser
let base
const profile = { preferences: {}, suggestions: {}, qualifications: {}, changes: [] }

before(async () => {
  server = await createServer({ server: { middlewareMode: true, hmr: false } })
  listener = createHttpServer(server.middlewares)
  await new Promise((resolve, reject) => listener.once('error', reject).listen(0, '127.0.0.1', resolve))
  base = `http://127.0.0.1:${listener.address().port}`
  browser = await chromium.launch(process.env.CHROME_PATH
    ? { executablePath: process.env.CHROME_PATH }
    : { channel: 'chrome' })
})

after(async () => {
  await browser?.close()
  await server?.close()
  if (listener?.listening) await new Promise((resolve) => listener.close(resolve))
})

async function openWorkbench(t, mode) {
  const page = await browser.newPage()
  t.after(() => page.close())
  let session = 0
  let markClosed
  let markConnected
  let releaseFailure
  const connected = new Promise((resolve) => { markConnected = resolve })
  const closed = new Promise((resolve) => { markClosed = resolve })
  const failureReady = new Promise((resolve) => { releaseFailure = resolve })
  const submissions = []
  let firstFailure = true
  let refreshes = 0

  await page.route('**/api/sessions**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/sessions') return route.fulfill({ status: 201, json: { session_id: `session-${++session}` } })
    if (path.endsWith('/preferences')) {
      refreshes++
      return route.fulfill({ json: profile })
    }
    if (path.endsWith('/matches')) return route.fulfill({ json: [] })
    if (path.endsWith('/turns')) {
      submissions.push(route.request().postDataJSON())
      if (firstFailure) {
        firstFailure = false
        await failureReady
        return route.fulfill({ status: 502, json: { detail: '测试提交失败' } })
      }
      return route.fulfill({ status: 201, json: { turn_no: 1, changes: [], pending_suggestions: [], qualifications: {} } })
    }
    return route.abort()
  })

  await page.routeWebSocket('**/api/ws/sessions/*/audio', (ws) => {
    ws.onClose(markClosed)
    const session_id = new URL(ws.url()).pathname.split('/').at(-2)
    const send = (payload) => ws.send(JSON.stringify({ session_id, ...payload }))
    markConnected({ ws, send })
    if (mode === 'unavailable') {
      send({ type: 'error', message: '语音识别服务不可用，请检查本地 ASR 服务' })
    } else {
      send({ type: 'ready', backend: mode })
    }
  })

  await page.goto(base)
  await page.getByRole('button', { name: '新建会话' }).click()
  return { page, submissions, connected, closed, releaseFailure, refreshes: () => refreshes }
}

test('字幕更新、最终结果去重和人工确认，失败保留修正文字并允许重试', async (t) => {
  const { page, submissions, connected, releaseFailure, refreshes } = await openWorkbench(t, 'mock')
  await page.getByRole('button', { name: '开始语音' }).click()
  const { send } = await connected
  const interim = (revision, text) => ({ type: 'interim', segment_id: 'seg-1', revision, text })
  send(interim(1, '重庆也'))
  await page.getByText(/临时字幕\s*重庆也$/).waitFor()
  send(interim(2, '重庆也可'))
  send(interim(1, '过期的临时结果'))
  send({ ...interim(3, '其他会话文字'), session_id: 'session-old' })
  await page.getByText('临时字幕 重庆也可').waitFor()
  assert.equal(await page.getByLabel(/待确认文字/).count(), 0)
  const final = { type: 'final', segment_id: 'seg-1', text: '重庆也可以考率。' }
  send(final)
  send(final)
  send(interim(3, '最终结果之后的临时文字'))
  const draft = page.getByLabel(/待确认文字/)
  await draft.waitFor()
  await page.getByText(/临时字幕/).waitFor({ state: 'hidden' })
  assert.equal(await draft.count(), 1)
  assert.equal(submissions.length, 0)
  const confirm = page.getByRole('button', { name: '确认提交' })
  assert.equal(await confirm.isDisabled(), true)
  await draft.fill('重庆也可以考虑。')
  await page.getByLabel('确认发言人').selectOption('家长')
  await confirm.evaluate((button) => { button.click(); button.click() })
  releaseFailure()
  await page.getByText(/测试提交失败/).waitFor()
  assert.equal(submissions.length, 1)
  assert.equal(await draft.inputValue(), '重庆也可以考虑。')
  await confirm.click()
  await draft.waitFor({ state: 'hidden' })
  assert.deepEqual(submissions, Array(2).fill({ speaker: '家长', text: '重庆也可以考虑。' }))
  assert.equal(refreshes(), 2)
})

test('切换会话关闭旧连接并清除草稿，手输和固定场景仍可用', async (t) => {
  const { page, connected, closed, submissions } = await openWorkbench(t, 'mock')
  await page.getByRole('button', { name: '开始语音' }).click()
  const { send } = await connected
  send({ type: 'final', segment_id: 'old', text: '旧草稿' })
  await page.getByLabel(/待确认文字/).waitFor()
  await page.getByRole('button', { name: '新建会话' }).click()
  await closed
  await page.getByLabel(/待确认文字/).waitFor({ state: 'hidden' })
  assert.deepEqual(submissions, [])
  await page.getByLabel('演示场景').selectOption('S-A')
  await page.getByRole('button', { name: '填入下一轮' }).click()
  assert.match(await page.getByLabel('发言内容').inputValue(), /你们希望孩子以后在哪个城市/)
})

test('拒绝麦克风权限时关闭连接并恢复开始按钮', async (t) => {
  const { page, closed } = await openWorkbench(t, 'sherpa')
  await page.evaluate(() => {
    navigator.mediaDevices.getUserMedia = async () => { throw new DOMException('', 'NotAllowedError') }
  })
  await page.getByRole('button', { name: '开始语音' }).click()
  await page.getByText(/麦克风权限被拒绝/).waitFor()
  await closed
  assert.equal(await page.getByRole('button', { name: '开始语音' }).isEnabled(), true)
})

test('上游不可用或连接断开时回到可重试状态', async (t) => {
  const unavailable = await openWorkbench(t, 'unavailable')
  await unavailable.page.getByRole('button', { name: '开始语音' }).click()
  await unavailable.page.getByText(/语音识别服务不可用/).waitFor()
  await unavailable.closed
  const { page, connected } = await openWorkbench(t, 'mock')
  await page.getByRole('button', { name: '开始语音' }).click()
  const { ws, send } = await connected
  send({ type: 'interim', segment_id: 'seg', revision: 1, text: '要清除的字幕' })
  await page.getByText(/要清除的字幕/).waitFor()
  ws.close({ code: 1011 })
  await page.getByText(/语音连接已断开/).waitFor()
  assert.equal(await page.getByText(/要清除的字幕/).count(), 0)
})
