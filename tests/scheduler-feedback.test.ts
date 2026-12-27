import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { request } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { DshAgentBridge } from '../src/dsh-agent-bridge.js'
import type { ResolvedConfig } from '../src/config.js'

interface UserMessageLike {
  content: Array<{ type: string; text?: string }>
}

function createHarness() {
  const stateDir = mkdtempSync(join(tmpdir(), 'dsh-code-mcp-scheduler-'))
  const projectDir = join(stateDir, 'project')
  mkdirSync(projectDir, { recursive: true })
  const worktreeDir = join(stateDir, 'project_wt')
  mkdirSync(worktreeDir, { recursive: true })
  const worktreeAdmin = join(stateDir, '.git', 'worktrees', 'project-wt')
  mkdirSync(worktreeAdmin, { recursive: true })
  writeFileSync(join(worktreeDir, '.git'), `gitdir: ${worktreeAdmin}\n`)
  writeFileSync(join(worktreeAdmin, 'gitdir'), `${join(worktreeDir, '.git')}\n`)
  const otherDir = join(stateDir, 'other')
  mkdirSync(otherDir, { recursive: true })
  const schedulerSessionId = 'session-scheduler'
  const listItems = [
    {
      sessionId: schedulerSessionId, cwd: projectDir, updatedAt: 30, running: true, blank: false,
      projections: { kind: 'sequenced', asOfSeq: 1, values: { title: '调度主代理' } },
    },
    {
      sessionId: 'session-nested', cwd: join(projectDir, 'src'), updatedAt: 20, running: false, blank: false,
      projections: { kind: 'cached', asOfSeq: 1, values: { title: '子目录会话' } },
    },
    {
      sessionId: 'session-worktree', cwd: worktreeDir, updatedAt: 10, running: false, blank: false,
      projections: { kind: 'cached', asOfSeq: 1, values: { title: 'Worktree 会话' } },
    },
    { sessionId: 'session-untitled', cwd: projectDir, updatedAt: 5, running: false, blank: false, projections: { values: { title: null } } },
    { sessionId: 'session-cold', cwd: projectDir, updatedAt: 4, running: false, blank: false },
    { sessionId: 'session-outside', cwd: otherDir, updatedAt: 99, running: true, blank: false, projections: { values: { title: '越权会话' } } },
    { sessionId: 'session-subagent', cwd: projectDir, updatedAt: 98, origin: 'subagent', projections: { values: { title: '子代理会话' } } },
    { sessionId: 'session-side', cwd: projectDir, updatedAt: 97, origin: 'side', projections: { values: { title: '旁支会话' } } },
    { sessionId: 'session-blank', cwd: projectDir, updatedAt: 96, blank: true, projections: { values: { title: '草稿会话' } } },
    { sessionId: 'session-archived', cwd: projectDir, updatedAt: 95, projections: { values: { title: '已归档会话' } } },
    { sessionId: 'session-no-cwd', updatedAt: 94, projections: { values: { title: '无目录会话' } } },
  ]
  const schedulerSteers: UserMessageLike[] = []
  const schedulerAgent = {
    id: schedulerSessionId,
    status: 'idle',
    steer(message: UserMessageLike) { schedulerSteers.push(message) },
  }
  const titleReads: string[] = []
  const scope = {
    get(name: string) {
      if (name === 'sessionController') return {
        create: async () => ({ sessionId: 'session-test' }),
        resolveAgent: async (id: string) => {
          const agent = id === schedulerSessionId || id === 'session-worktree' ? schedulerAgent : undefined
          return agent === undefined
            ? { error: { code: 'session/not-found', message: `session "${id}" not found` } }
            : { agent }
        },
        list: async () => ({ items: listItems }),
      }
      if (name === 'workspaceRegistry') return { archivedSessionIds: ['session-archived'] }
      if (name === 'sessionQuery') return {
        readTitle: async (id: string) => {
          titleReads.push(id)
          return id === 'session-cold' ? { title: '冷会话标题' } : undefined
        },
      }
      return undefined
    },
  }
  const config = {
    stateDir,
    baseRoot: projectDir,
    subagentProvider: '',
    subagentModel: '',
    subagentReasoningEffort: '',
    keys: [{ id: 'k', name: 'project', token: 't', hint: '', paths: [projectDir], allowWorktrees: false, schedulerSessionId }],
  } as unknown as ResolvedConfig
  const bridge = new DshAgentBridge({ logger: { warn() {} } } as never, () => config)
  bridge.setScope(scope as never)
  return { stateDir, projectDir, worktreeDir, otherDir, schedulerSteers, titleReads, bridge, config }
}

type BridgeResponse = { ok: boolean; data?: Record<string, any>; error?: string }

async function callBridge(bridge: DshAgentBridge, action: string, args: Record<string, unknown>, callerId = 'caller-1'): Promise<BridgeResponse> {
  const info = await bridge.ensureStarted()
  const body = JSON.stringify({ action, caller_id: callerId, args })
  return await new Promise<BridgeResponse>((resolve, reject) => {
    const req = request(`${info.url}/action`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'content-length': Buffer.byteLength(body), 'x-code-mcp-bridge': info.token },
    }, (res) => {
      const chunks: Buffer[] = []
      res.on('data', (chunk: Buffer) => chunks.push(chunk))
      res.on('end', () => {
        try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')) as BridgeResponse) }
        catch (error) { reject(error) }
      })
    })
    req.on('error', reject)
    req.end(body)
  })
}

describe('DshAgentBridge scheduler session catalog', () => {
  it('lists only selectable main sessions inside the key directories and allowed worktrees', async () => {
    const harness = createHarness()
    try {
      const withWorktrees = await harness.bridge.listSchedulerSessions([harness.projectDir], true)
      expect(withWorktrees.map(item => item.sessionId)).toEqual([
        'session-scheduler', 'session-nested', 'session-worktree', 'session-untitled', 'session-cold',
      ])
      expect(withWorktrees[0]).toEqual({
        sessionId: 'session-scheduler', title: '调度主代理', updatedAt: 30, running: true,
      })
      expect(withWorktrees[3]?.title).toBe('未命名会话')
      expect(withWorktrees[4]?.title).toBe('冷会话标题')
      expect(harness.titleReads).toEqual(['session-untitled', 'session-cold'])
      const serialized = JSON.stringify(withWorktrees)
      for (const hidden of ['session-outside', '越权会话', 'session-subagent', 'session-side', 'session-blank', 'session-archived', 'session-no-cwd', harness.otherDir]) {
        expect(serialized).not.toContain(hidden)
      }
      expect(withWorktrees.every(item => !('cwd' in item))).toBe(true)

      const withoutWorktrees = await harness.bridge.listSchedulerSessions([harness.projectDir], false)
      expect(withoutWorktrees.map(item => item.sessionId)).toEqual([
        'session-scheduler', 'session-nested', 'session-untitled', 'session-cold',
      ])
      expect(await harness.bridge.listSchedulerSessions([], true)).toEqual([])
      expect((await harness.bridge.listSchedulerSessions([harness.stateDir], false)).map(item => item.sessionId)).toEqual([
        'session-outside', 'session-scheduler', 'session-nested', 'session-worktree', 'session-untitled', 'session-cold',
      ])
    } finally {
      await harness.bridge.dispose()
      rmSync(harness.stateDir, { recursive: true, force: true })
    }
  })
})

describe('DshAgentBridge tool-call feedback', () => {
  it('validates the target against the key scope on every delivery', async () => {
    const harness = createHarness()
    try {
      const delivered = await callBridge(harness.bridge, 'tool_call_feedback', {
        scheduler_session_id: 'session-scheduler',
        message: 'read_file 已完成：hello.txt',
        key_id: 'k',
        key_name: 'project',
      })
      expect(delivered.ok).toBe(true)
      expect(delivered.data).toMatchObject({
        delivered: true, scheduler_session_id: 'session-scheduler', delivery: 'steer',
      })
      expect(harness.schedulerSteers).toHaveLength(1)
      const text = harness.schedulerSteers[0]?.content[0]?.text ?? ''
      expect(text).toContain('[Code MCP 工具调用反馈]')
      expect(text).toContain('project')
      expect(text).toContain('read_file 已完成：hello.txt')

      harness.config.keys[0]!.schedulerSessionId = 'session-outside'
      const outside = await callBridge(harness.bridge, 'tool_call_feedback', {
        scheduler_session_id: 'session-outside', message: 'should not deliver', key_id: 'k', key_name: 'project',
      })
      expect(outside.ok).toBe(false)
      expect(outside.error).toContain('不在当前密钥允许的目录范围内')
      expect(harness.schedulerSteers).toHaveLength(1)

      harness.config.keys[0]!.schedulerSessionId = 'session-missing'
      const missing = await callBridge(harness.bridge, 'tool_call_feedback', {
        scheduler_session_id: 'session-missing', message: 'should not deliver', key_id: 'k', key_name: 'project',
      })
      expect(missing.ok).toBe(false)
      expect(missing.error).toContain('DSH 调度主代理会话不可用')
      expect(harness.schedulerSteers).toHaveLength(1)

      // A previously valid choice becomes invalid once the key paths change.
      harness.config.keys[0]!.schedulerSessionId = 'session-scheduler'
      harness.config.keys[0]!.paths = [harness.otherDir]
      const moved = await callBridge(harness.bridge, 'tool_call_feedback', {
        scheduler_session_id: 'session-scheduler', message: 'should not deliver', key_id: 'k', key_name: 'project',
      })
      expect(moved.ok).toBe(false)
      expect(moved.error).toContain('不在当前密钥允许的目录范围内')
      expect(harness.schedulerSteers).toHaveLength(1)

      // Worktree sessions follow the same allowWorktrees switch as file access.
      harness.config.keys[0]!.paths = [harness.projectDir]
      harness.config.keys[0]!.allowWorktrees = true
      harness.config.keys[0]!.schedulerSessionId = 'session-worktree'
      const worktree = await callBridge(harness.bridge, 'tool_call_feedback', {
        scheduler_session_id: 'session-worktree', message: 'from worktree', key_id: 'k', key_name: 'project',
      })
      expect(worktree.ok).toBe(true)
      expect(harness.schedulerSteers).toHaveLength(2)
      harness.config.keys[0]!.allowWorktrees = false
      const worktreeDenied = await callBridge(harness.bridge, 'tool_call_feedback', {
        scheduler_session_id: 'session-worktree', message: 'should not deliver', key_id: 'k', key_name: 'project',
      })
      expect(worktreeDenied.ok).toBe(false)
      expect(worktreeDenied.error).toContain('不在当前密钥允许的目录范围内')
      expect(harness.schedulerSteers).toHaveLength(2)
    } finally {
      await harness.bridge.dispose()
      rmSync(harness.stateDir, { recursive: true, force: true })
    }
  })
})
