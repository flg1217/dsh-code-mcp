/** Standalone smoke test for the built service manager (no DSH required). */
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { CodeMcpServiceManager } from '../lib/service-manager.js'

const temp = mkdtempSync(join(tmpdir(), 'dsh-code-mcp-smoke-'))
const stateDir = join(temp, 'state')
const dirA = join(temp, 'proj-a')
const dirB = join(temp, 'proj-b')
for (const dir of [stateDir, dirA, dirB]) mkdirSync(dir, { recursive: true })
writeFileSync(join(dirA, 'hello.txt'), 'hello-a')
writeFileSync(join(dirB, 'other.txt'), 'hello-b')

const config = {
  enabled: true,
  autoStart: true,
  subagentEnabled: false,
  host: '127.0.0.1',
  port: 18949,
  publicBase: '',
  pythonPath: '',
  stateDir,
  baseRoot: dirA,
  subagentProvider: '',
  subagentModel: '',
  subagentReasoningEffort: '',
  remoteTestServices: [],
  remoteTestProxyPort: 8935,
  keys: [
    { id: 'k1', name: 'only-a', token: 'smoke-token-a', hint: 'en-a', paths: [dirA], schedulerSessionId: 'session-smoke-scheduler' },
    { id: 'k2', name: 'a-b', token: 'smoke-token-ab', hint: 'n-ab', paths: [dirA, dirB], schedulerSessionId: '' },
  ],
}

const fakeCtx = {
  logger: { warn: (...args) => console.warn('[warn]', ...args) },
  get: () => undefined,
}

const manager = new CodeMcpServiceManager(fakeCtx, () => config)
try {
  await manager.sync()
  let status = await manager.refreshStatus()
  assert.equal(status.running, true, 'runtime should be running')
  assert.equal(status.server.healthy, true, 'server health')
  assert.equal(status.runner.online, true, 'runner online')
  assert.equal(status.endpoint, 'http://127.0.0.1:18949/mcp')
  const runtimeConfig = JSON.parse(readFileSync(join(stateDir, 'code-mcp-config.json'), 'utf8'))
  assert.equal(runtimeConfig.subagentEnabled, false)
  assert.equal(runtimeConfig.keys[0].schedulerSessionId, 'session-smoke-scheduler')
  assert.equal('subagentEnabled' in runtimeConfig.keys[0], false)
  assert.equal('subagentEnabled' in runtimeConfig.keys[1], false)

  const call = async (token, name, args = {}) => {
    const res = await fetch(status.endpoint, {
      method: 'POST',
      headers: { 'content-type': 'application/json', authorization: `Bearer ${token}` },
      body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name, arguments: args } }),
    })
    assert.equal(res.status, 200)
    const json = await res.json()
    return { isError: json.result.isError === true, text: json.result.content[0].text }
  }

  let result = await call('smoke-token-a', 'list_roots')
  assert.equal(result.isError, false, result.text)
  assert.deepEqual(JSON.parse(result.text).roots.map(item => item.name), ['proj-a'])
  result = await call('smoke-token-a', 'read_file', { path: 'hello.txt' })
  assert.equal(result.isError, false, result.text)
  assert.match(result.text, /hello-a/)
  result = await call('smoke-token-a', 'read_file', { path: 'other.txt', root: 'proj-b' })
  assert.equal(result.isError, true, 'key1 must not read proj-b')
  result = await call('smoke-token-ab', 'read_file', { path: 'other.txt', root: 'proj-b' })
  assert.equal(result.isError, false, result.text)
  assert.match(result.text, /hello-b/)
  result = await call('smoke-token-a', 'spawn_agent', { task_name: 'x', message: 'y', request_id: 'smoke-disabled' })
  assert.equal(result.isError, true, 'globally disabled subagents must reject spawn_agent')
  assert.match(result.text, /已全局禁用子代理功能/)
  result = await call('smoke-token-a', 'tool_call_feedback', { message: 'still available' })
  assert.equal(result.isError, true, 'feedback must pass the subagent gate but has no DSH bridge in this smoke test')
  assert.match(result.text, /DSH 子代理桥/)
  result = await call('smoke-token-ab', 'tool_call_feedback', { message: 'no receiver' })
  assert.equal(result.isError, true, 'key without scheduler must reject feedback even when subagents are disabled')
  assert.match(result.text, /没有主代理在接收/)

  await manager.action('restart')
  status = await manager.refreshStatus()
  assert.equal(status.running, true, JSON.stringify({ error: status.error, logs: status.logs }, null, 2))
  assert.equal(status.server.healthy, true)
  await manager.action('stop')
  status = await manager.refreshStatus()
  assert.equal(status.running, false)
  console.log('service-manager smoke test passed')
} finally {
  await manager.dispose()
  rmSync(temp, { recursive: true, force: true })
}
