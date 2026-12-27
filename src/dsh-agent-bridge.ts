/**
 * DSH-backed implementation of the code-mcp agent tools.
 *
 * The MCP server's spawn_agent / list_agents / wait_agent / send_message /
 * followup_task / interrupt_agent actions are forwarded here over a private
 * loopback HTTP endpoint. Every code-mcp subagent is a real DSH Agent session
 * (visible in the DSH session list, running with the configured DSH provider,
 * model and reasoning effort) instead of a Codex app-server thread.
 */

import { randomBytes, timingSafeEqual } from 'node:crypto'
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http'
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import type { Context } from '@deepseek-ai/cordis'
import { createUserMessage } from '@deepseek-ai/dsh-llm'
import type { Agent } from '@deepseek-ai/dsh-agent'
import type { Session, SessionEvent, SessionId } from '@deepseek-ai/dsh-session'
import type { SessionStore } from '@deepseek-ai/dsh-session'
import type {} from '@deepseek-ai/dsh-session-title'
import { allowedSessionRoots, buildRootEntries, isPathInAllowedRoots, type ResolvedConfig, type ResolvedKey } from './config.js'
import { appendCodeMcpRecord, type CodeMcpRecord } from './session-projection.js'

export interface AgentSummary {
  agentId: string
  taskName: string
  state: string
  mode: string
  root: string
  workspace: string
  currentRunId: string | null
  currentRunKind: string | null
  occupiedBy: string | null
  pendingMessages: number
  latestMessage: string | null
  sessionId: string
  createdAt: number
  updatedAt: number
}

export interface DshBridgeInfo {
  url: string
  token: string
}

export interface SchedulerSessionSummary {
  sessionId: string
  title: string
  updatedAt: number
  running: boolean
}

interface SessionSummaryLike {
  sessionId?: unknown
  updatedAt?: unknown
  running?: unknown
  blank?: unknown
  origin?: unknown
  cwd?: unknown
  formatStatus?: unknown
  projections?: { values?: { title?: unknown } }
}

interface SessionControllerLike {
  create?: (request: { workspaceId?: string; cwd?: string }) => Promise<{ sessionId: SessionId }>
  resolveAgent?: (sessionId: SessionId) => Promise<{ agent?: unknown; error?: unknown }>
  list?: (request: { cursor?: string }, signal: AbortSignal) => Promise<{ items?: readonly SessionSummaryLike[] }>
}

interface SessionQueryLike {
  readTitle?: (sessionId: SessionId, signal?: AbortSignal) => Promise<{ title?: unknown } | undefined>
}

interface AgentRegistryLike {
  get?: (id: SessionId) => Agent | undefined
}

interface WorkspaceLike {
  id: string
}

interface WorkspaceRegistryLike {
  resolveByPath?: (path: string) => Promise<WorkspaceLike | undefined>
  create?: (path: string, title?: string) => Promise<WorkspaceLike>
  archivedSessionIds?: readonly string[]
}

interface SessionTitleLike {
  rename?: (session: Session, title: string) => unknown
}

interface PermissionPresetsLike {
  set?: (session: Session, name: string) => void
  current?: (session: Session) => string
}

interface LlmLike {
  resolveCallConfig?: (selection: { provider: string; model: string; reasoningEffort?: string }) => Promise<unknown>
}

interface BridgeAgent {
  agentId: string
  sessionId: string
  callerId: string
  taskName: string
  mode: string
  root: string
  workspace: string
  runIds: string[]
  queuedRunIds: string[]
  activeRunId: string | null
  latestMessage: string | null
  latestMessageRunId: string | null
  createdAt: number
  updatedAt: number
}

type RunState = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'

interface BridgeRun {
  runId: string
  agentId: string
  callerId: string
  kind: 'spawn' | 'followup' | 'message'
  message: string
  mode: string
  state: RunState
  createdAt: number
  startedAt: number | null
  finishedAt: number | null
  elapsedMs: number | null
  result: string | null
  error: string | null
  cancelRequested: boolean
}

interface PersistedState {
  version: 1
  agents: Record<string, BridgeAgent>
  runs: Record<string, BridgeRun>
}

interface Deferred {
  promise: Promise<void>
  resolve: () => void
}

function deferred(): Deferred {
  let resolve!: () => void
  const promise = new Promise<void>((resolvePromise) => { resolve = resolvePromise })
  return { promise, resolve }
}

const MAX_MESSAGE_OUTPUT = 4000
const SUBAGENT_PERMISSION_PRESET = 'danger-full-access'
const TERMINAL: ReadonlySet<RunState> = new Set(['completed', 'failed', 'cancelled'])

function clipTitle(text: string, max = 80): string {
  const clean = text.replace(/[\r\n]+/g, ' ').trim()
  return clean.length > max ? `${clean.slice(0, max - 1)}…` : clean
}

function nowSeconds(): number {
  return Date.now() / 1000
}

function writeFileAtomic(path: string, content: string): void {
  const temp = `${path}.${process.pid}.${Date.now()}.tmp`
  writeFileSync(temp, content, 'utf8')
  renameSync(temp, path)
}

function safeCompare(left: string, right: string): boolean {
  const a = Buffer.from(left)
  const b = Buffer.from(right)
  return a.length === b.length && timingSafeEqual(a, b)
}

function textOfBlocks(content: unknown): string {
  if (!Array.isArray(content)) return ''
  return content
    .filter((block): block is { type: string; text: string } =>
      block !== null && typeof block === 'object'
      && (block as { type?: unknown }).type === 'text'
      && typeof (block as { text?: unknown }).text === 'string')
    .map(block => block.text)
    .join('')
}

function eventsBetween(session: Session, startSeq: number): readonly SessionEvent[] {
  return session.snapshotEvents().filter(event => Number(event.seq) >= startSeq)
}

function summarizeEvents(events: readonly SessionEvent[]): { text: string; failure: string | null; aborted: boolean } {
  let text = ''
  let failure: string | null = null
  let aborted = false
  for (const event of events) {
    const eventType = event.type as string
    if (eventType === 'assistant/message') {
      const data = event.data as { message?: { content?: unknown } }
      const candidate = textOfBlocks(data.message?.content)
      if (candidate.trim() !== '') text = candidate
    } else if (eventType === 'turn/end') {
      const reason = (event.data as { reason?: { kind?: string; error?: unknown } }).reason
      if (reason?.kind === 'error') {
        const error = reason.error
        const message = error !== null && typeof error === 'object' && typeof (error as { message?: unknown }).message === 'string'
          ? (error as { message: string }).message
          : String(error ?? 'DSH 轮次失败')
        failure = message
      } else if (reason?.kind === 'aborted') {
        aborted = true
      } else if (reason?.kind === 'max-tokens') {
        failure = '达到最大输出 token 限制'
      } else if (reason?.kind === 'blocked') {
        failure = '轮次被阻止'
      }
    }
  }
  return { text, failure, aborted }
}

export class DshAgentBridge {
  private scope: Context | undefined
  private server: Server | undefined
  private url = ''
  private token = ''
  private readonly agents = new Map<string, BridgeAgent>()
  private readonly runs = new Map<string, BridgeRun>()
  private readonly settled = new Map<string, Deferred>()
  private readonly dedup = new Map<string, Record<string, unknown>>()
  private readonly pumping = new Set<string>()
  private loadedStateDir = ''
  private disposed = false

  constructor(
    private readonly ctx: Context,
    private readonly readConfig: () => ResolvedConfig,
  ) {}

  setScope(scope: Context): void {
    this.scope = scope
    this.ensureLoaded()
  }

  clearScope(scope: Context): void {
    if (this.scope === scope) this.scope = undefined
  }

  /** Start the private loopback action endpoint used by server.py. */
  async ensureStarted(): Promise<DshBridgeInfo> {
    if (this.url !== '' && this.token !== '') return { url: this.url, token: this.token }
    if (this.token === '') this.token = randomBytes(24).toString('hex')
    const server = createServer((req, res) => { void this.handleHttp(req, res) })
    await new Promise<void>((resolvePromise, reject) => {
      server.once('error', reject)
      server.listen(0, '127.0.0.1', () => resolvePromise())
    })
    const address = server.address()
    const port = typeof address === 'object' && address !== null ? address.port : 0
    this.server = server
    this.url = `http://127.0.0.1:${port}`
    return { url: this.url, token: this.token }
  }

  private ensureLoaded(): void {
    const stateDir = this.readConfig().stateDir
    if (stateDir === this.loadedStateDir) return
    this.loadedStateDir = stateDir
    this.agents.clear()
    this.runs.clear()
    const file = join(stateDir, 'dsh-agents.json')
    if (!existsSync(file)) return
    try {
      const parsed = JSON.parse(readFileSync(file, 'utf8')) as PersistedState
      if (parsed?.version !== 1 || parsed.agents === null || typeof parsed.agents !== 'object' || parsed.runs === null || typeof parsed.runs !== 'object') return
      const now = nowSeconds()
      for (const [id, raw] of Object.entries(parsed.agents)) {
        if (raw === null || typeof raw !== 'object') continue
        this.agents.set(id, {
          ...raw,
          runIds: Array.isArray(raw.runIds) ? [...raw.runIds] : [],
          queuedRunIds: [],
          activeRunId: null,
        })
      }
      for (const [id, raw] of Object.entries(parsed.runs)) {
        if (raw === null || typeof raw !== 'object') continue
        const run: BridgeRun = { ...raw }
        if (run.state === 'running' || run.state === 'queued') {
          run.state = 'failed'
          run.error = 'DSH 重启，运行轮次中断；可用 followup_task 继续该会话'
          run.finishedAt = now
          run.elapsedMs = run.startedAt === null ? 0 : Math.max(0, Math.round((now - run.startedAt) * 1000))
        }
        this.runs.set(id, run)
      }
      this.save()
    } catch (error) {
      this.ctx.logger.warn(`dsh-code-mcp: failed to load DSH agent state: ${String(error)}`)
    }
  }

  private save(): void {
    const stateDir = this.readConfig().stateDir
    try {
      mkdirSync(stateDir, { recursive: true })
      const payload: PersistedState = {
        version: 1,
        agents: Object.fromEntries(this.agents),
        runs: Object.fromEntries(this.runs),
      }
      writeFileAtomic(join(stateDir, 'dsh-agents.json'), JSON.stringify(payload, null, 2))
    } catch (error) {
      this.ctx.logger.warn(`dsh-code-mcp: failed to persist DSH agent state: ${String(error)}`)
    }
  }

  private async handleHttp(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const send = (status: number, payload: unknown): void => {
      const body = JSON.stringify(payload)
      res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' })
      res.end(body)
    }
    if ((req.method ?? 'GET') !== 'POST' || (req.url ?? '') !== '/action') {
      send(404, { ok: false, error: 'not found' })
      return
    }
    const header = req.headers['x-code-mcp-bridge']
    if (typeof header !== 'string' || this.token === '' || !safeCompare(header, this.token)) {
      send(401, { ok: false, error: 'unauthorized' })
      return
    }
    try {
      const chunks: Buffer[] = []
      let size = 0
      for await (const chunk of req) {
        const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)
        size += buffer.length
        if (size > 2_000_000) throw new Error('request body too large')
        chunks.push(buffer)
      }
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}') as {
        action?: unknown; caller_id?: unknown; args?: unknown
      }
      const action = typeof body.action === 'string' ? body.action : ''
      const callerId = typeof body.caller_id === 'string' ? body.caller_id.trim() : ''
      const args = body.args !== null && typeof body.args === 'object' && !Array.isArray(body.args)
        ? body.args as Record<string, unknown>
        : {}
      if (action === '' || callerId === '') throw new Error('缺少 action 或 caller_id')
      const data = await this.handleAction(action, callerId, args)
      send(200, { ok: true, data })
    } catch (error) {
      send(200, { ok: false, error: error instanceof Error ? error.message : String(error) })
    }
  }

  private requireScope(): Context {
    if (this.scope === undefined) throw new Error('DSH 子代理服务尚未就绪，请稍后重试')
    this.ensureLoaded()
    return this.scope
  }

  private dedupKey(callerId: string, action: string, requestId: string): string {
    return `${callerId}\0${action}\0${requestId}`
  }

  private rememberDedup(key: string, response: Record<string, unknown>): void {
    this.dedup.set(key, response)
    if (this.dedup.size > 500) {
      const first = this.dedup.keys().next().value
      if (typeof first === 'string') this.dedup.delete(first)
    }
  }

  private async handleAction(action: string, callerId: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    switch (action) {
      case 'spawn_agent': return await this.spawnAgent(callerId, args)
      case 'send_message': return await this.steerAgent(callerId, args)
      case 'followup_task': return await this.enqueueFollowup(callerId, args)
      case 'interrupt_agent': return await this.interruptAgent(callerId, args)
      case 'list_agents': return { agents: [...this.agents.values()].filter(agent => agent.callerId === callerId).map(agent => this.agentView(agent)) }
      case 'get_runs': return this.getRuns(callerId, args)
      case 'parent_message': return this.addParentMessage(callerId, args)
      case 'list_parent_messages': return this.listParentMessages(callerId, args)
      case 'ack_parent_messages': return this.ackParentMessages(callerId, args)
      case 'tool_call_feedback': return await this.sendToolCallFeedback(callerId, args)
      default: throw new Error(`未知 agent 动作：${action}`)
    }
  }

  private requireText(value: unknown, name: string, maxLen: number): string {
    if (typeof value !== 'string' || value.trim() === '') throw new Error(`${name} 不能为空`)
    return value.trim().slice(0, maxLen)
  }

  /** Deliver direct user-facing feedback through the key's configured DSH scheduler main session (the user conversation). */
  private async sendToolCallFeedback(callerId: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    const scope = this.requireScope()
    const schedulerSessionId = this.requireText(args.scheduler_session_id, 'scheduler_session_id', 200)
    const message = this.requireText(args.message, 'message', 20000)
    const keyName = typeof args.key_name === 'string' ? args.key_name.trim().slice(0, 100) : ''
    const keyId = typeof args.key_id === 'string' ? args.key_id.trim().slice(0, 100) : ''
    const keyLabel = keyName !== ''
      ? `密钥「${keyName}」${keyId !== '' ? `（${keyId}）` : ''}`
      : (keyId !== '' ? `密钥 ${keyId}` : '访问密钥')
    const key = this.readConfig().keys.find(item => item.id === keyId)
    if (key === undefined) throw new Error('工具调用反馈的来源密钥不存在或已失效')
    if (key.schedulerSessionId !== schedulerSessionId) throw new Error('DSH 调度主代理会话与当前密钥配置不一致')
    const allowed = await this.validateSchedulerSession(schedulerSessionId, key.paths, key.allowWorktrees)
    if (!allowed.ok) throw new Error(allowed.error ?? 'DSH 调度主代理会话不可用或不在当前密钥允许的目录范围内')
    const agent = await this.resolveSchedulerAgent(scope, schedulerSessionId)
    const feedback = createUserMessage({
      content: [{ type: 'text', text: `[Code MCP 工具调用反馈]\n${keyLabel} · 来源会话：${callerId}\n\n${message}` }],
      source: { kind: 'user' },
    })
    try {
      agent.steer(feedback)
    } catch (error) {
      throw new Error(`工具调用反馈投递失败：${error instanceof Error ? error.message : String(error)}`)
    }
    return {
      delivered: true,
      scheduler_session_id: schedulerSessionId,
      message_id: String(feedback.id),
      delivery: 'steer',
    }
  }

  private archivedSessionIds(scope: Context): Set<string> {
    const registry = scope.get('workspaceRegistry') as WorkspaceRegistryLike | undefined
    const ids = Array.isArray(registry?.archivedSessionIds) ? registry.archivedSessionIds : []
    return new Set(ids.map(String))
  }

  /** List selectable DSH scheduler sessions whose cwd is inside this key's allowed directories. */
  async listSchedulerSessions(paths: readonly string[], allowWorktrees: boolean): Promise<SchedulerSessionSummary[]> {
    const scope = this.requireScope()
    const roots = allowedSessionRoots(paths, allowWorktrees)
    if (roots.length === 0) return []
    const controller = scope.get('sessionController') as SessionControllerLike | undefined
    if (controller?.list === undefined) throw new Error('DSH 会话列表服务不可用')
    const result = await controller.list({}, AbortSignal.timeout(10_000))
    const query = scope.get('sessionQuery') as SessionQueryLike | undefined
    const archived = this.archivedSessionIds(scope)
    const sessions: SchedulerSessionSummary[] = []
    for (const item of Array.isArray(result?.items) ? result.items : []) {
      if (item === null || typeof item !== 'object') continue
      const sessionId = typeof item.sessionId === 'string' ? item.sessionId : ''
      if (sessionId === '' || archived.has(sessionId)) continue
      if (item.blank === true || item.origin === 'subagent' || item.origin === 'side') continue
      if (item.formatStatus === 'migration-required') continue
      if (!isPathInAllowedRoots(typeof item.cwd === 'string' ? item.cwd : undefined, roots)) continue
      const rawTitle = item.projections?.values?.title
      let title = typeof rawTitle === 'string' && rawTitle.trim() !== '' ? rawTitle.trim() : ''
      if (title === '' && query?.readTitle !== undefined) {
        try {
          const snapshot = await query.readTitle(item.sessionId as SessionId)
          if (typeof snapshot?.title === 'string' && snapshot.title.trim() !== '') title = snapshot.title.trim()
        } catch { /* keep the fallback title when this session's log cannot be read */ }
      }
      sessions.push({
        sessionId,
        title: title === '' ? '未命名会话' : title,
        updatedAt: typeof item.updatedAt === 'number' && Number.isFinite(item.updatedAt) ? item.updatedAt : 0,
        running: item.running === true,
      })
    }
    sessions.sort((left, right) => right.updatedAt - left.updatedAt)
    return sessions
  }

  /** Validate that a scheduler session is still selectable inside the key's current directory scope. */
  async validateSchedulerSession(sessionId: string, paths: readonly string[], allowWorktrees: boolean): Promise<{ ok: boolean; error?: string }> {
    const target = sessionId.trim()
    if (target === '') return { ok: false, error: '未配置 DSH 调度主代理会话' }
    const sessions = await this.listSchedulerSessions(paths, allowWorktrees)
    if (!sessions.some(session => session.sessionId === target)) {
      return { ok: false, error: `DSH 调度主代理会话不可用或不在当前密钥允许的目录范围内：${target}` }
    }
    return { ok: true }
  }

  async validateKeySchedulerSession(
    key: Pick<ResolvedKey, 'schedulerSessionId' | 'paths' | 'allowWorktrees'>,
  ): Promise<{ ok: boolean; error?: string }> {
    if (key.schedulerSessionId.trim() === '') return { ok: true }
    return await this.validateSchedulerSession(key.schedulerSessionId, key.paths, key.allowWorktrees)
  }

  private async resolveSchedulerAgent(scope: Context, sessionId: string): Promise<Agent> {
    const agents = scope.get('agents') as AgentRegistryLike | undefined
    const live = agents?.get?.(sessionId as SessionId)
    if (live !== undefined) return live
    const controller = scope.get('sessionController') as SessionControllerLike | undefined
    if (controller?.resolveAgent === undefined) throw new Error('DSH 会话服务不可用，无法投递工具调用反馈')
    let resolved: { agent?: unknown; error?: unknown }
    try {
      resolved = await controller.resolveAgent(sessionId as SessionId)
    } catch (error) {
      throw new Error(`无法打开 DSH 调度主代理会话（${sessionId}）：${error instanceof Error ? error.message : String(error)}`)
    }
    if (resolved?.error !== undefined && resolved.error !== null) {
      const failure = resolved.error
      const detail = failure instanceof Error
        ? failure.message
        : (failure !== null && typeof failure === 'object' && typeof (failure as { message?: unknown }).message === 'string'
          ? (failure as { message: string }).message
          : String(failure))
      throw new Error(`DSH 调度主代理会话不可用（${sessionId}）：${detail}`)
    }
    const resumed = resolved?.agent ?? agents?.get?.(sessionId as SessionId)
    if (resumed === undefined || resumed === null) throw new Error(`找不到 DSH 调度主代理会话：${sessionId}`)
    return resumed as Agent
  }

  private resolveRoot(config: ResolvedConfig, raw: unknown): { name: string; path: string } {
    const entries = buildRootEntries(config).roots
    if (entries.length === 0) throw new Error('code-mcp 没有可用的绑定目录')
    if (typeof raw === 'string' && raw.trim() !== '') {
      const value = raw.trim()
      const found = entries.find(entry => entry.name === value || entry.path === value)
      if (found !== undefined) return found
      throw new Error(`未知 root：${value}；可用：${entries.map(entry => entry.name).join(', ')}`)
    }
    return entries[0]
  }

  private modelSelectionOf(config: ResolvedConfig): { provider: string; model: string; reasoningEffort?: string } | undefined {
    const provider = config.subagentProvider.trim()
    const model = config.subagentModel.trim()
    const reasoningEffort = config.subagentReasoningEffort.trim()
    if (provider === '' && model === '') return undefined
    if (provider === '' || model === '') throw new Error('子代理供应商与模型必须同时配置，或都留空使用 DSH 默认模型')
    return { provider, model, ...reasoningEffort === '' ? {} : { reasoningEffort } }
  }

  private async spawnAgent(callerId: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    const scope = this.requireScope()
    const taskName = this.requireText(args.task_name, 'task_name', 100)
    const message = this.requireText(args.message, 'message', 20000)
    const requestId = typeof args.request_id === 'string' ? args.request_id.trim() : ''
    const mode = typeof args.mode === 'string' && ['read-only', 'workspace-write'].includes(args.mode) ? args.mode : 'read-only'
    const dedupKey = requestId === '' ? '' : this.dedupKey(callerId, 'spawn_agent', requestId)
    if (dedupKey !== '' && this.dedup.has(dedupKey)) return this.dedup.get(dedupKey)!
    const config = this.readConfig()
    const rootEntry = this.resolveRoot(config, args.root)
    const selection = this.modelSelectionOf(config)
    if (selection !== undefined) {
      const llm = scope.get('llm') as LlmLike | undefined
      if (llm?.resolveCallConfig !== undefined) {
        try {
          await llm.resolveCallConfig(selection)
        } catch (error) {
          throw new Error(`子代理模型不可用（${selection.provider}/${selection.model}）：${error instanceof Error ? error.message : String(error)}`)
        }
      }
    }
    const controller = scope.get('sessionController') as SessionControllerLike | undefined
    const agents = scope.get('agents') as AgentRegistryLike | undefined
    if (controller?.create === undefined || agents?.get === undefined) {
      throw new Error('DSH session/agent 服务不可用')
    }
    let workspace: WorkspaceLike | undefined
    const registry = scope.get('workspaceRegistry') as WorkspaceRegistryLike | undefined
    if (registry?.resolveByPath !== undefined) {
      try {
        workspace = await registry.resolveByPath(rootEntry.path)
        if (workspace === undefined && registry.create !== undefined) workspace = await registry.create(rootEntry.path)
      } catch (error) {
        this.ctx.logger.warn(`dsh-code-mcp: workspace lookup failed for ${rootEntry.path}: ${String(error)}`)
      }
    }
    const created = workspace !== undefined
      ? await controller.create({ workspaceId: workspace.id })
      : await controller.create({ cwd: rootEntry.path })
    const sessionId = created.sessionId
    const session = scope.get('sessions')?.get(sessionId) ?? agents.get(sessionId)?.session
    if (session === undefined) throw new Error('DSH 会话创建后不可用')
    const liveAgent = agents.get(sessionId)
    if (liveAgent === undefined) throw new Error('DSH Agent 创建后不可用')
    const title = clipTitle(`Code MCP · ${taskName}`)
    const titles = scope.get('sessionTitle') as SessionTitleLike | undefined
    try {
      if (titles?.rename !== undefined) titles.rename(session, title)
      else session.append('session/title', { title, messageSeqs: [], source: { kind: 'user' } })
    } catch {
      try { session.append('session/title', { title, messageSeqs: [], source: { kind: 'user' } }) } catch { /* ignore */ }
    }
    if (selection !== undefined) {
      try {
        liveAgent.model.select(selection as never)
      } catch (error) {
        this.ctx.logger.warn(`dsh-code-mcp: failed to select subagent model: ${String(error)}`)
      }
    }
    const now = nowSeconds()
    const agentId = `ag_${randomBytes(8).toString('hex')}`
    const runId = `run_${randomBytes(8).toString('hex')}`
    const agent: BridgeAgent = {
      agentId,
      sessionId,
      callerId,
      taskName,
      mode,
      root: rootEntry.name,
      workspace: rootEntry.path,
      runIds: [runId],
      queuedRunIds: [],
      activeRunId: runId,
      latestMessage: null,
      latestMessageRunId: null,
      createdAt: now,
      updatedAt: now,
    }
    const run: BridgeRun = {
      runId, agentId, callerId, kind: 'spawn', message, mode, state: 'running',
      createdAt: now, startedAt: now, finishedAt: null, elapsedMs: null,
      result: null, error: null, cancelRequested: false,
    }
    this.agents.set(agentId, agent)
    this.runs.set(runId, run)
    this.save()
    this.launchRun(scope, agent, run, liveAgent)
    const response = { agent_id: agentId, run_id: runId, state: run.state }
    if (dedupKey !== '') this.rememberDedup(dedupKey, response)
    return response
  }

  private async steerAgent(callerId: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    const scope = this.requireScope()
    const agentId = this.requireText(args.agent_id, 'agent_id', 100)
    const message = this.requireText(args.message, 'message', 20000)
    const requestId = typeof args.request_id === 'string' ? args.request_id.trim() : ''
    const dedupKey = requestId === '' ? '' : this.dedupKey(callerId, 'send_message', requestId)
    if (dedupKey !== '' && this.dedup.has(dedupKey)) return this.dedup.get(dedupKey)!
    const agent = this.agents.get(agentId)
    if (agent === undefined || agent.callerId !== callerId) throw new Error('agent_id 不存在、已过期或不属于当前调用方')
    const activeRun = agent.activeRunId === null ? undefined : this.runs.get(agent.activeRunId)
    if (activeRun === undefined || activeRun.state !== 'running') {
      throw new Error('该代理当前没有运行中的轮次，请用 followup_task 继续追问')
    }
    const liveAgent = await this.ensureLiveAgent(scope, agent.sessionId)
    // Re-check after the async resume: do not start an untracked turn on an idle agent.
    if (agent.activeRunId !== activeRun.runId || activeRun.state !== 'running' || liveAgent.status !== 'running') {
      throw new Error('该代理的活动轮次已结束，请用 followup_task 继续追问')
    }
    try {
      liveAgent.steer(createUserMessage({
        content: [{ type: 'text', text: message }],
        source: { kind: 'user' },
      }))
    } catch (error) {
      throw new Error(`实时插入消息失败：${error instanceof Error ? error.message : String(error)}`)
    }
    const now = nowSeconds()
    agent.updatedAt = now
    const session = liveAgent.session
    this.appendRecord(agent, session)
    this.save()
    const response = {
      agent_id: agentId,
      run_id: activeRun.runId,
      state: activeRun.state,
      queued: false,
      delivered: true,
      delivery: 'steer',
      pending_messages: agent.queuedRunIds.length,
    }
    if (dedupKey !== '') this.rememberDedup(dedupKey, response)
    return response
  }

  private async enqueueFollowup(callerId: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    const scope = this.requireScope()
    const agentId = this.requireText(args.agent_id, 'agent_id', 100)
    const message = this.requireText(args.message, 'message', 20000)
    const requestId = typeof args.request_id === 'string' ? args.request_id.trim() : ''
    const dedupKey = requestId === '' ? '' : this.dedupKey(callerId, 'followup_task', requestId)
    if (dedupKey !== '' && this.dedup.has(dedupKey)) return this.dedup.get(dedupKey)!
    const agent = this.agents.get(agentId)
    if (agent === undefined || agent.callerId !== callerId) throw new Error('agent_id 不存在、已过期或不属于当前调用方')
    const busy = agent.activeRunId !== null || agent.queuedRunIds.length > 0
    const now = nowSeconds()
    const runId = `run_${randomBytes(8).toString('hex')}`
    const run: BridgeRun = {
      runId, agentId, callerId, kind: 'followup', message, mode: agent.mode,
      state: 'queued', createdAt: now, startedAt: null, finishedAt: null, elapsedMs: null,
      result: null, error: null, cancelRequested: false,
    }
    agent.runIds.push(runId)
    agent.updatedAt = now
    this.runs.set(runId, run)
    let queued = busy
    if (busy) {
      agent.queuedRunIds.push(runId)
      this.appendRecord(agent, this.liveSessionOf(scope, agent.sessionId))
      this.save()
    } else {
      const liveAgent = await this.ensureLiveAgent(scope, agent.sessionId)
      agent.activeRunId = runId
      this.launchRun(scope, agent, run, liveAgent)
      queued = false
    }
    const response = {
      agent_id: agentId,
      run_id: runId,
      state: run.state,
      queued,
      pending_messages: agent.queuedRunIds.length,
    }
    if (dedupKey !== '') this.rememberDedup(dedupKey, response)
    return response
  }

  private async interruptAgent(callerId: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    const scope = this.requireScope()
    const agentId = this.requireText(args.agent_id, 'agent_id', 100)
    const runId = this.requireText(args.run_id, 'run_id', 100)
    const agent = this.agents.get(agentId)
    const run = this.runs.get(runId)
    if (agent === undefined || agent.callerId !== callerId) throw new Error('agent_id 不存在、已过期或不属于当前调用方')
    if (run === undefined || run.agentId !== agentId || run.callerId !== callerId) throw new Error('run_id 不存在、已过期或不属于该 agent')
    const oldState = run.state
    if (TERMINAL.has(oldState)) {
      const view = this.agentView(agent)
      return {
        agent_id: agentId, run_id: runId, old_state: oldState, latest_state: oldState,
        latest_run_id: view.current_run_id, latest_agent_state: view.state, affected_run_ids: [],
      }
    }
    const affected: string[] = []
    const cancelQueued = (error: string): void => {
      for (const queuedId of [...agent.queuedRunIds]) {
        const queuedRun = this.runs.get(queuedId)
        if (queuedRun?.state === 'queued') {
          queuedRun.state = 'cancelled'
          queuedRun.error = error
          queuedRun.finishedAt = nowSeconds()
          queuedRun.elapsedMs = 0
          affected.push(queuedId)
        }
      }
      agent.queuedRunIds = []
    }
    if (oldState === 'queued') {
      cancelQueued('已由 interrupt_agent 取消')
      if (run.state === 'queued') {
        run.state = 'cancelled'
        run.error = '已由 interrupt_agent 取消'
        run.finishedAt = nowSeconds()
        run.elapsedMs = 0
        affected.push(runId)
      }
    } else {
      affected.push(runId)
      cancelQueued('已由 interrupt_agent 撤销的待发送跟进')
      run.cancelRequested = true
      try {
        const liveAgent = await this.ensureLiveAgent(scope, agent.sessionId)
        liveAgent.cancel({ kind: 'user' }, { keepInbox: true })
      } catch (error) {
        this.ctx.logger.warn(`dsh-code-mcp: interrupt failed: ${String(error)}`)
      }
      const settled = this.settled.get(runId)
      if (settled !== undefined) {
        await Promise.race([
          settled.promise,
          new Promise<void>(resolvePromise => setTimeout(resolvePromise, 20_000)),
        ])
      }
    }
    const session = this.liveSessionOf(scope, agent.sessionId)
    if (session !== undefined) this.appendRecord(agent, session)
    this.save()
    const view = this.agentView(agent)
    return {
      agent_id: agentId, run_id: runId, old_state: oldState, latest_state: run.state,
      latest_run_id: view.current_run_id, latest_agent_state: view.state, affected_run_ids: affected,
    }
  }

  private liveSessionOf(scope: Context, sessionId: string): Session | undefined {
    const sessions = scope.get('sessions') as SessionStore | undefined
    return sessions?.get(sessionId as SessionId)
  }

  private async ensureLiveAgent(scope: Context, sessionId: string): Promise<Agent> {
    const agents = scope.get('agents') as AgentRegistryLike | undefined
    const live = agents?.get?.(sessionId as SessionId)
    if (live !== undefined) return live
    const controller = scope.get('sessionController') as SessionControllerLike | undefined
    if (controller?.resolveAgent !== undefined) {
      const resolved = await controller.resolveAgent(sessionId as SessionId)
      const resumed = agents?.get?.(sessionId as SessionId)
      if (resumed !== undefined) return resumed
      if (resolved.agent !== undefined && resolved.agent !== null) return resolved.agent as Agent
    }
    throw new Error('无法恢复该 DSH 子代理会话（会话可能已被删除）')
  }

  private appendRecord(agent: BridgeAgent, session: Session | undefined): void {
    if (session === undefined) return
    const record = this.recordOf(agent)
    try { appendCodeMcpRecord(session, record) } catch (error) {
      this.ctx.logger.warn(`dsh-code-mcp: failed to append agent record: ${String(error)}`)
    }
  }

  private recordOf(agent: BridgeAgent): CodeMcpRecord {
    const view = this.agentView(agent)
    return {
      agentId: agent.agentId,
      taskName: agent.taskName,
      state: String(view.state),
      mode: agent.mode,
      root: agent.root,
      workspace: agent.workspace,
      occupiedBy: null,
      pendingMessages: agent.queuedRunIds.length,
      latestMessage: agent.latestMessage === null ? null : agent.latestMessage.slice(0, 400),
      currentRunKind: view.current_run_kind === null ? null : String(view.current_run_kind),
      updatedAt: Math.round(agent.updatedAt * 1000),
    }
  }

  private launchRun(scope: Context, agent: BridgeAgent, run: BridgeRun, liveAgent: Agent): void {
    const session = liveAgent.session
    this.ensureFullAccess(scope, session)
    const startSeq = Number(session.seq)
    const startTime = nowSeconds()
    run.state = 'running'
    run.startedAt = startTime
    agent.updatedAt = startTime
    agent.activeRunId = run.runId
    const settled = deferred()
    this.settled.set(run.runId, settled)
    this.appendRecord(agent, session)
    this.save()
    try {
      liveAgent.followup(createUserMessage({
        content: [{ type: 'text', text: run.message }],
        source: { kind: 'user' },
      }))
    } catch (error) {
      const finishedAt = nowSeconds()
      run.state = 'failed'
      run.error = error instanceof Error ? error.message : String(error)
      run.finishedAt = finishedAt
      run.elapsedMs = Math.max(0, Math.round((finishedAt - startTime) * 1000))
      agent.activeRunId = null
      agent.updatedAt = finishedAt
      this.appendRecord(agent, session)
      this.save()
      settled.resolve()
      this.settled.delete(run.runId)
      void this.pumpQueue(scope, agent)
      return
    }
    void this.watchRun(scope, agent, run, liveAgent, startSeq, settled)
  }

  /** code-mcp subagents have no approval UI, so never leave them on an ask-policy preset. */
  private ensureFullAccess(scope: Context, session: Session): void {
    const presets = scope.get('permissionPresets') as PermissionPresetsLike | undefined
    if (presets?.set === undefined) {
      this.ctx.logger.warn('dsh-code-mcp: permissionPresets 服务不可用，DSH 子代理会沿用默认权限，可能因审批卡住')
      return
    }
    try {
      if (presets.current?.(session) !== SUBAGENT_PERMISSION_PRESET) {
        presets.set(session, SUBAGENT_PERMISSION_PRESET)
      }
    } catch (error) {
      this.ctx.logger.warn(`dsh-code-mcp: 设置 DSH 子代理完全访问权限失败：${String(error)}`)
    }
  }

  private async watchRun(
    scope: Context, agent: BridgeAgent, run: BridgeRun, liveAgent: Agent,
    startSeq: number, settled: Deferred,
  ): Promise<void> {
    try {
      await liveAgent.whenIdle()
    } catch (error) {
      if (!TERMINAL.has(run.state)) run.error = error instanceof Error ? error.message : String(error)
    }
    const session = liveAgent.session
    const events = eventsBetween(session, startSeq)
    const summary = summarizeEvents(events)
    const finishedAt = nowSeconds()
    if (run.cancelRequested || summary.aborted) {
      run.state = 'cancelled'
      run.error = run.error ?? '已由 interrupt_agent 取消'
    } else if (summary.failure !== null) {
      run.state = 'failed'
      run.error = summary.failure
    } else {
      run.state = 'completed'
      run.error = null
    }
    run.result = summary.text === '' ? null : summary.text.slice(0, MAX_MESSAGE_OUTPUT)
    run.finishedAt = finishedAt
    run.elapsedMs = run.startedAt === null ? 0 : Math.max(0, Math.round((finishedAt - run.startedAt) * 1000))
    if (run.result !== null) {
      agent.latestMessage = run.result
      agent.latestMessageRunId = run.runId
    } else if (run.error !== null && agent.latestMessage === null) {
      agent.latestMessage = run.error
      agent.latestMessageRunId = run.runId
    }
    agent.updatedAt = finishedAt
    if (agent.activeRunId === run.runId) agent.activeRunId = null
    this.appendRecord(agent, session)
    const sessions = scope.get('sessions') as SessionStore | undefined
    await sessions?.flush(session).catch(() => {})
    this.save()
    settled.resolve()
    this.settled.delete(run.runId)
    void this.pumpQueue(scope, agent)
  }

  private async pumpQueue(scope: Context, agent: BridgeAgent): Promise<void> {
    if (this.disposed || agent.activeRunId !== null || this.pumping.has(agent.agentId)) return
    this.pumping.add(agent.agentId)
    try {
      while (agent.activeRunId === null && agent.queuedRunIds.length > 0 && !this.disposed) {
        const runId = agent.queuedRunIds.shift()!
        const run = this.runs.get(runId)
        if (run === undefined || run.state !== 'queued') continue
        const startTime = nowSeconds()
        try {
          const liveAgent = await this.ensureLiveAgent(scope, agent.sessionId)
          agent.activeRunId = runId
          this.launchRun(scope, agent, run, liveAgent)
          break
        } catch (error) {
          run.state = 'failed'
          run.error = error instanceof Error ? error.message : String(error)
          run.finishedAt = startTime
          run.elapsedMs = 0
          agent.updatedAt = startTime
          const session = this.liveSessionOf(scope, agent.sessionId)
          if (session !== undefined) this.appendRecord(agent, session)
          this.save()
        }
      }
    } finally {
      this.pumping.delete(agent.agentId)
    }
  }

  private agentState(agent: BridgeAgent): RunState | 'idle' {
    if (agent.activeRunId !== null) {
      const active = this.runs.get(agent.activeRunId)
      if (active !== undefined) return active.state
    }
    if (agent.queuedRunIds.length > 0) return 'queued'
    const lastId = agent.runIds[agent.runIds.length - 1]
    const last = lastId === undefined ? undefined : this.runs.get(lastId)
    return last?.state ?? 'idle'
  }

  private agentView(agent: BridgeAgent): Record<string, unknown> {
    const active = agent.activeRunId === null ? undefined : this.runs.get(agent.activeRunId)
    const queued = agent.queuedRunIds.map(id => this.runs.get(id)).find(run => run?.state === 'queued')
    const lastId = agent.runIds[agent.runIds.length - 1]
    const last = lastId === undefined ? undefined : this.runs.get(lastId)
    const current = active ?? queued ?? last
    return {
      agent_id: agent.agentId,
      caller_id: agent.callerId,
      workspace: agent.workspace,
      session_id: agent.sessionId,
      task_name: agent.taskName,
      mode: agent.mode,
      root: agent.root,
      current_run_id: current?.runId ?? null,
      current_run_kind: current?.kind ?? null,
      state: this.agentState(agent),
      occupied_by: null,
      external: false,
      pending_messages: agent.queuedRunIds.length,
      queue_reason: queued !== undefined && active !== undefined ? 'agent_busy' : null,
      latest_message: agent.latestMessage,
      latest_message_run_id: agent.latestMessageRunId,
      unread_parent_messages: 0,
      created_at: agent.createdAt,
      updated_at: agent.updatedAt,
    }
  }

  private runView(run: BridgeRun): Record<string, unknown> {
    const agent = this.agents.get(run.agentId)
    return {
      agent_id: run.agentId,
      caller_id: run.callerId,
      workspace: agent?.workspace ?? '',
      run_id: run.runId,
      run_kind: run.kind,
      state: run.state,
      result: run.result,
      error: run.error,
      elapsed_ms: run.elapsedMs,
      started_at: run.startedAt,
      finished_at: run.finishedAt,
      queue_reason: run.state === 'queued' ? 'agent_busy' : null,
    }
  }

  private getRuns(callerId: string, args: Record<string, unknown>): Record<string, unknown> {
    const runIds = args.run_ids
    if (!Array.isArray(runIds) || !runIds.every(item => typeof item === 'string' && item !== '')) {
      throw new Error('run_ids 必须是字符串数组')
    }
    const runs: Record<string, Record<string, unknown>> = {}
    const invalid: string[] = []
    for (const runId of runIds as string[]) {
      const run = this.runs.get(runId)
      if (run === undefined || run.callerId !== callerId) invalid.push(runId)
      else runs[runId] = this.runView(run)
    }
    return { runs, invalid }
  }

  private addParentMessage(callerId: string, args: Record<string, unknown>): Record<string, unknown> {
    const agentId = this.requireText(args.agent_id, 'agent_id', 100)
    const message = this.requireText(args.message, 'message', 20000)
    const runId = typeof args.run_id === 'string' ? args.run_id : ''
    const requestId = typeof args.request_id === 'string' ? args.request_id : ''
    const id = `pm_${randomBytes(8).toString('hex')}`
    return { message_id: id, agent_id: agentId, run_id: runId, caller_id: callerId, message, request_id: requestId }
  }

  private listParentMessages(_callerId: string, _args: Record<string, unknown>): Record<string, unknown> {
    return { messages: [], total_matching: 0, has_more: false }
  }

  private ackParentMessages(_callerId: string, args: Record<string, unknown>): Record<string, unknown> {
    const ids = args.message_ids
    return { acknowledged: Array.isArray(ids) ? ids.length : 0 }
  }

  agentSummaries(): AgentSummary[] {
    return [...this.agents.values()]
      .sort((left, right) => left.createdAt - right.createdAt)
      .map(agent => {
        const view = this.agentView(agent)
        return {
          agentId: agent.agentId,
          taskName: agent.taskName,
          state: String(view.state),
          mode: agent.mode,
          root: agent.root,
          workspace: agent.workspace,
          currentRunId: view.current_run_id as string | null,
          currentRunKind: view.current_run_kind as string | null,
          occupiedBy: null,
          pendingMessages: agent.queuedRunIds.length,
          latestMessage: agent.latestMessage,
          sessionId: agent.sessionId,
          createdAt: agent.createdAt,
          updatedAt: agent.updatedAt,
        }
      })
  }

  async dispose(): Promise<void> {
    this.disposed = true
    this.scope = undefined
    this.save()
    const server = this.server
    this.server = undefined
    if (server !== undefined) {
      await new Promise<void>((resolvePromise) => { server.close(() => resolvePromise()) })
    }
  }
}
