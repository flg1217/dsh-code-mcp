import { mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { DshAgentBridge } from '../src/dsh-agent-bridge.js'
import type { ResolvedConfig } from '../src/config.js'

interface UserMessageLike {
  content: Array<{ type: string; text?: string }>
}

function createHarness() {
  const stateDir = mkdtempSync(join(tmpdir(), 'dsh-code-mcp-agent-'))
  const projectDir = join(stateDir, 'project')
  mkdirSync(projectDir, { recursive: true })
  const sessionId = 'session-test'
  const session = {
    seq: 1,
    events: [] as Array<Record<string, unknown>>,
    snapshotEvents() { return session.events },
    append() {},
  }
  const followups: UserMessageLike[] = []
  const steers: UserMessageLike[] = []
  let idleResolve: (() => void) | null = null
  let idlePromise: Promise<void> = Promise.resolve()
  const liveAgent = {
    id: sessionId,
    session,
    status: 'idle' as 'idle' | 'running',
    model: { select() {} },
    followup(message: UserMessageLike) {
      followups.push(message)
      liveAgent.status = 'running'
      idlePromise = new Promise<void>((resolve) => { idleResolve = resolve })
    },
    steer(message: UserMessageLike) {
      steers.push(message)
      liveAgent.status = 'running'
    },
    whenIdle() { return idlePromise },
    cancel() {
      liveAgent.status = 'idle'
      idleResolve?.()
      idleResolve = null
    },
    complete(text: string) {
      session.events.push({
        seq: session.seq++,
        type: 'assistant/message',
        data: { message: { content: [{ type: 'text', text }] } },
      })
      session.events.push({ seq: session.seq++, type: 'turn/end', data: { reason: { kind: 'completed' } } })
      liveAgent.status = 'idle'
      idleResolve?.()
      idleResolve = null
    },
  }
  const scope = {
    get(name: string) {
      if (name === 'sessionController') return { create: async () => ({ sessionId }) }
      if (name === 'agents') return { get: (id: string) => id === sessionId ? liveAgent : undefined }
      if (name === 'sessions') return { get: (id: string) => id === sessionId ? session : undefined, flush: async () => {} }
      return undefined
    },
  }
  const config = {
    stateDir,
    baseRoot: projectDir,
    subagentProvider: '',
    subagentModel: '',
    subagentReasoningEffort: '',
    keys: [{ id: 'k', name: 'project', token: 't', hint: '', paths: [projectDir], allowWorktrees: false }],
  } as unknown as ResolvedConfig
  const bridge = new DshAgentBridge({ logger: { warn() {} } } as never, () => config)
  bridge.setScope(scope as never)
  return { stateDir, liveAgent, followups, steers, bridge }
}

type BridgeResponse = { ok: boolean; data?: Record<string, any>; error?: string }

async function callBridge(bridge: DshAgentBridge, action: string, args: Record<string, unknown>): Promise<BridgeResponse> {
  const info = await bridge.ensureStarted()
  const response = await fetch(`${info.url}/action`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', 'x-code-mcp-bridge': info.token },
    body: JSON.stringify({ action, caller_id: 'caller-1', args }),
  })
  return await response.json() as BridgeResponse
}

async function waitFor(check: () => boolean | Promise<boolean>, timeoutMs = 1000): Promise<void> {
  const deadline = Date.now() + timeoutMs
  while (!await check()) {
    if (Date.now() > deadline) throw new Error('waitFor timed out')
    await new Promise(resolve => setTimeout(resolve, 10))
  }
}

describe('DshAgentBridge real-time insertion', () => {
  it('delivers send_message to a running agent with steer and keeps followup_task queued', async () => {
    const harness = createHarness()
    try {
      const spawned = await callBridge(harness.bridge, 'spawn_agent', {
        task_name: 'test', message: 'start', request_id: 'spawn-1',
      })
      expect(spawned.ok).toBe(true)
      const agentId = spawned.data!.agent_id as string
      const runId = spawned.data!.run_id as string
      expect(harness.followups).toHaveLength(1)
      expect(harness.liveAgent.status).toBe('running')

      const steered = await callBridge(harness.bridge, 'send_message', {
        agent_id: agentId, message: 'focus on tests', request_id: 'steer-1',
      })
      expect(steered.ok).toBe(true)
      expect(steered.data).toMatchObject({
        agent_id: agentId,
        run_id: runId,
        state: 'running',
        queued: false,
        delivered: true,
        delivery: 'steer',
      })
      expect(harness.steers).toHaveLength(1)
      expect(harness.steers[0]!.content[0]!.text).toBe('focus on tests')
      expect(harness.followups).toHaveLength(1)

      const retried = await callBridge(harness.bridge, 'send_message', {
        agent_id: agentId, message: 'focus on tests', request_id: 'steer-1',
      })
      expect(retried.data).toEqual(steered.data)
      expect(harness.steers).toHaveLength(1)

      const queued = await callBridge(harness.bridge, 'followup_task', {
        agent_id: agentId, message: 'next turn', request_id: 'followup-1',
      })
      expect(queued.ok).toBe(true)
      expect(queued.data).toMatchObject({ queued: true, pending_messages: 1 })
      expect(harness.followups).toHaveLength(1)

      harness.liveAgent.complete('done after steer')
      await waitFor(async () => {
        const result = await callBridge(harness.bridge, 'get_runs', { run_ids: [runId] })
        return result.data?.runs?.[runId]?.state === 'completed'
      })
      const firstRun = await callBridge(harness.bridge, 'get_runs', { run_ids: [runId] })
      expect(firstRun.data?.runs?.[runId]?.result).toBe('done after steer')

      await waitFor(() => harness.followups.length === 2)
      expect(harness.followups[1]!.content[0]!.text).toBe('next turn')
      harness.liveAgent.complete('second done')
      const secondRunId = queued.data!.run_id as string
      await waitFor(async () => {
        const result = await callBridge(harness.bridge, 'get_runs', { run_ids: [secondRunId] })
        return result.data?.runs?.[secondRunId]?.state === 'completed'
      })

      const idleSteer = await callBridge(harness.bridge, 'send_message', {
        agent_id: agentId, message: 'too late', request_id: 'steer-2',
      })
      expect(idleSteer.ok).toBe(false)
      expect(idleSteer.error).toContain('followup_task')
      expect(harness.steers).toHaveLength(1)
    } finally {
      await harness.bridge.dispose()
      rmSync(harness.stateDir, { recursive: true, force: true })
    }
  })
})
