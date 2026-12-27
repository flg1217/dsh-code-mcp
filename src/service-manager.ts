/**
 * Owns the bundled Python runtime (server.py + host_runner.py) for the plugin.
 *
 * The manager writes one runtime config JSON, starts both processes with a
 * private state directory and callback port, and watches their health. Agent
 * tools are handled by DshAgentBridge inside the DSH host process.
 */

import { spawn, type ChildProcess, type SpawnOptions } from 'node:child_process'
import { appendFileSync, closeSync, existsSync, mkdirSync, openSync, readdirSync, renameSync, statSync, writeFileSync } from 'node:fs'
import { get as httpGet } from 'node:http'
import { createServer } from 'node:net'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import type { Context } from '@deepseek-ai/cordis'
import { buildRootEntries, expandPath, type ResolvedConfig, type ResolvedKey } from './config.js'
import type { AgentSummary, DshBridgeInfo } from './dsh-agent-bridge.js'
import type { RemoteStatus } from './remote-access.js'

export type { AgentSummary } from './dsh-agent-bridge.js'

const HERE = dirname(fileURLToPath(import.meta.url))
export const RUNTIME_DIR = resolve(HERE, '..', 'runtime')

export interface RuntimeStatus {
  enabled: boolean
  desiredRunning: boolean
  running: boolean
  starting: boolean
  endpoint: string
  host: string
  port: number
  stateDir: string
  python: string
  server: { running: boolean; pid: number | null; healthy: boolean }
  runner: { running: boolean; pid: number | null; online: boolean }
  agents: AgentSummary[]
  agentCount: number
  keys: number
  warnings: string[]
  error: string | null
  logs: { server: string[]; runner: string[] }
  remote: RemoteStatus | null
  updatedAt: number
}

interface HealthPayload {
  ok?: boolean
  runner_online?: boolean
  auth?: string
  keys?: number
  tools?: number
}

function sleep(ms: number): Promise<void> {
  return new Promise(resolvePromise => setTimeout(resolvePromise, ms))
}

function tailLines(lines: string[], count: number): string[] {
  return lines.slice(Math.max(0, lines.length - count))
}

function isPidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0)
    return true
  } catch {
    return false
  }
}

function killTree(pid: number): void {
  if (process.platform === 'win32') {
    try {
      const killer = spawn('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' })
      killer.unref()
    } catch { /* best effort */ }
    return
  }
  try { process.kill(pid, 'SIGKILL') } catch { /* best effort */ }
}

async function waitForPort(port: number, timeoutMs = 3000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const free = await new Promise<boolean>((resolvePromise) => {
      const server = createServer()
      server.once('error', () => resolvePromise(false))
      server.once('listening', () => server.close(() => resolvePromise(true)))
      server.listen(port, '127.0.0.1')
    })
    if (free) return true
    await sleep(100)
  }
  return false
}

async function pickCallbackPort(basePort: number): Promise<number> {
  const candidate = basePort + 1000
  if (candidate <= 65535 && await waitForPort(candidate)) return candidate
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const port = await new Promise<number>((resolvePromise, reject) => {
      const server = createServer()
      server.once('error', reject)
      server.listen(0, '127.0.0.1', () => {
        const address = server.address()
        const value = typeof address === 'object' && address !== null ? address.port : 0
        server.close(() => resolvePromise(value))
      })
    })
    if (port > 0) return port
  }
  return basePort + 1001
}

export function resolvePython(preferred: string): string {
  if (preferred.trim() !== '') return expandPath(preferred)
  const envPython = process.env.CODE_MCP_PYTHON
  if (envPython !== undefined && envPython.trim() !== '') return expandPath(envPython)
  if (process.platform === 'win32') {
    const candidates: string[] = []
    const local = process.env.LOCALAPPDATA
    if (local !== undefined) {
      const programs = join(local, 'Programs', 'Python')
      try {
        for (const entry of readdirSync(programs).filter(name => name.startsWith('Python3')).sort().reverse()) {
          candidates.push(join(programs, entry, 'python.exe'))
        }
      } catch { /* ignore */ }
    }
    for (const root of ['C:\\Python312', 'C:\\Python311', 'C:\\Python310', 'C:\\Python39']) {
      candidates.push(join(root, 'python.exe'))
    }
    for (const candidate of candidates) {
      if (existsSync(candidate)) return candidate
    }
    return 'python'
  }
  return 'python3'
}

function sanitizedEnv(configPath: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env }
  for (const key of Object.keys(env)) {
    if (key.startsWith('CODE_MCP_') && key !== 'CODE_MCP_CONFIG') delete env[key]
  }
  delete env.SERVER__PORT
  env.CODE_MCP_CONFIG = configPath
  env.PYTHONIOENCODING = 'utf-8'
  env.PYTHONUNBUFFERED = '1'
  return env
}

function writeFileAtomic(path: string, content: string): void {
  const temp = `${path}.${process.pid}.${Date.now()}.tmp`
  writeFileSync(temp, content, 'utf8')
  renameSync(temp, path)
}

export class CodeMcpServiceManager {
  private serverProc: ChildProcess | undefined
  private runnerProc: ChildProcess | undefined
  private testProxyProc: ChildProcess | undefined
  private desiredRunning: boolean
  private starting = false
  private disposed = false
  private stopping = false
  private lastError: string | null = null
  private lastConfigJson = ''
  private lastStateDir = ''
  private health: HealthPayload | null = null
  private readonly logBuffers = { server: [] as string[], runner: [] as string[] }
  private readonly logPaths = { server: '', runner: '' }
  private pollTimer: NodeJS.Timeout | undefined
  private queue: Promise<void> = Promise.resolve()
  private callbackPortCache: { basePort: number; port: number } | undefined

  constructor(
    private readonly ctx: Context,
    private readonly readConfig: () => ResolvedConfig,
    private readonly bridge?: {
      ensureStarted: () => Promise<DshBridgeInfo>
      summaries: () => AgentSummary[]
      validateKeySchedulerSession?: (key: Pick<ResolvedKey, 'schedulerSessionId' | 'paths' | 'allowWorktrees'>) => Promise<{ ok: boolean; error?: string }>
    },
    private readonly remote?: () => RemoteStatus,
  ) {
    const initial = readConfig()
    this.desiredRunning = initial.enabled && initial.autoStart
  }

  /** Serialize config syncs so rapid settings writes restart the runtime once. */
  sync(): Promise<void> {
    this.queue = this.queue.then(() => this.syncNow()).catch((error: unknown) => {
      this.lastError = error instanceof Error ? error.message : String(error)
      this.ctx.logger.warn(`dsh-code-mcp: sync failed: ${this.lastError}`)
    })
    return this.queue
  }

  private async syncNow(): Promise<void> {
    if (this.disposed) return
    const config = this.readConfig()
    const stateDir = config.stateDir
    this.ensureLogPaths(stateDir)
    const runtimeConfig = await this.runtimeConfigOf(config)
    const json = JSON.stringify(runtimeConfig, null, 2)
    const configPath = join(stateDir, 'code-mcp-config.json')
    const configChanged = json !== this.lastConfigJson || stateDir !== this.lastStateDir
    if (configChanged) {
      mkdirSync(stateDir, { recursive: true })
      writeFileAtomic(configPath, json)
      this.lastConfigJson = json
      this.lastStateDir = stateDir
    }
    if (!config.enabled) {
      this.desiredRunning = false
      await this.stopNow()
      return
    }
    const anyRunning = this.isAlive(this.serverProc) || this.isAlive(this.runnerProc)
    if (!anyRunning) {
      if (this.desiredRunning) await this.startNow()
    } else if (configChanged) {
      await this.restartNow()
    }
    this.startPolling()
  }

  async action(action: 'start' | 'stop' | 'restart'): Promise<void> {
    const config = this.readConfig()
    if (action === 'stop') {
      this.desiredRunning = false
      await this.enqueue(() => this.stopNow())
      return
    }
    if (!config.enabled) throw new Error('code-mcp 插件当前已禁用，请先启用并保存')
    this.desiredRunning = true
    if (action === 'start') {
      await this.enqueue(async () => {
        if (!this.isAlive(this.serverProc) || !this.isAlive(this.runnerProc)) await this.startNow()
      })
    } else {
      await this.enqueue(() => this.restartNow())
    }
    this.startPolling()
  }

  private enqueue(task: () => Promise<void>): Promise<void> {
    this.queue = this.queue.then(task).catch((error: unknown) => {
      this.lastError = error instanceof Error ? error.message : String(error)
      this.ctx.logger.warn(`dsh-code-mcp: action failed: ${this.lastError}`)
    })
    return this.queue
  }

  private ensureLogPaths(stateDir: string): void {
    if (this.logPaths.server !== '' && this.logPaths.server.startsWith(stateDir)) return
    this.logPaths.server = join(stateDir, 'plugin-server.log')
    this.logPaths.runner = join(stateDir, 'plugin-runner.log')
  }

  private async runtimeConfigOf(config: ResolvedConfig): Promise<Record<string, unknown>> {
    const { baseRoot, roots, missing } = buildRootEntries(config)
    if (missing.length > 0) {
      this.ctx.logger.warn(`dsh-code-mcp: ignoring missing bound folders: ${missing.join(', ')}`)
    }
    let callbackPort = this.callbackPortCache?.basePort === config.port ? this.callbackPortCache.port : undefined
    if (callbackPort === undefined) {
      callbackPort = await pickCallbackPort(config.port)
      this.callbackPortCache = { basePort: config.port, port: callbackPort }
    }
    const keys = []
    for (const key of config.keys.filter(item => item.token.trim() !== '')) {
      let schedulerSessionId = key.schedulerSessionId
      if (schedulerSessionId !== '' && this.bridge?.validateKeySchedulerSession !== undefined) {
        try {
          const check = await this.bridge.validateKeySchedulerSession(key)
          if (!check.ok) {
            this.ctx.logger.warn(`dsh-code-mcp: key "${key.name}" 的 DSH 调度主代理会话无效，已忽略：${check.error ?? '不在允许的目录范围内'}`)
            schedulerSessionId = ''
          }
        } catch (error) {
          // 早期启动时 DSH 会话列表可能尚未就绪；保留配置，投递时还会再次校验目录范围。
          this.ctx.logger.warn(`dsh-code-mcp: 暂时无法校验 key "${key.name}" 的 DSH 调度主代理会话：${error instanceof Error ? error.message : String(error)}`)
        }
      }
      keys.push({
        id: key.id,
        name: key.name,
        token: key.token,
        paths: key.paths.filter(path => roots.some(root => root.path === path)),
        allowWorktrees: key.allowWorktrees,
        schedulerSessionId,
      })
    }
    const bridgeInfo = this.bridge === undefined ? undefined : await this.bridge.ensureStarted()
    let commandConfigStamp = ''
    try {
      const stat = statSync(config.commandConfigPath)
      commandConfigStamp = `${stat.mtimeMs}:${stat.size}`
    } catch { /* missing commands file means an empty registry */ }
    return {
      version: 1,
      host: config.host,
      port: config.port,
      publicBase: config.publicBase,
      stateDir: config.stateDir,
      commandConfigPath: config.commandConfigPath,
      commandConfigStamp,
      callbackPort,
      baseRoot,
      roots,
      keys,
      subagentEnabled: config.subagentEnabled,
      remoteTestServices: config.remoteTestServices,
      remoteTestProxyPort: config.remoteTestProxyPort,
      ...bridgeInfo === undefined ? {} : { dshBridgeUrl: bridgeInfo.url, dshBridgeToken: bridgeInfo.token },
    }
  }

  private appendLog(which: 'server' | 'runner', chunk: Buffer | string): void {
    const text = typeof chunk === 'string' ? chunk : chunk.toString('utf8')
    for (const line of text.split(/\r?\n/)) {
      if (line === '') continue
      this.logBuffers[which].push(line)
      if (this.logBuffers[which].length > 120) this.logBuffers[which].splice(0, this.logBuffers[which].length - 120)
      const path = this.logPaths[which]
      if (path !== '') {
        try { appendFileSync(path, `${line}\n`, 'utf8') } catch { /* ignore log write failure */ }
      }
    }
  }

  private attachLogs(proc: ChildProcess, which: 'server' | 'runner'): void {
    proc.stdout?.on('data', (chunk: Buffer) => this.appendLog(which, chunk))
    proc.stderr?.on('data', (chunk: Buffer) => this.appendLog(which, chunk))
  }

  private isAlive(proc: ChildProcess | undefined): boolean {
    return proc !== undefined && proc.exitCode === null && !proc.killed
  }

  private async startNow(): Promise<void> {
    const config = this.readConfig()
    if (this.disposed || !config.enabled) return
    if (this.isAlive(this.serverProc) || this.isAlive(this.runnerProc)) return
    this.starting = true
    this.lastError = null
    this.health = null
    const stateDir = config.stateDir
    mkdirSync(stateDir, { recursive: true })
    this.ensureLogPaths(stateDir)
    const runtimeConfig = await this.runtimeConfigOf(config)
    const json = JSON.stringify(runtimeConfig, null, 2)
    const configPath = join(stateDir, 'code-mcp-config.json')
    writeFileAtomic(configPath, json)
    this.lastConfigJson = json
    this.lastStateDir = stateDir
    const python = resolvePython(config.pythonPath)
    const env = sanitizedEnv(configPath)
    const common: SpawnOptions = { cwd: RUNTIME_DIR, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] }
    try {
      const runnerProc = spawn(python, [join(RUNTIME_DIR, 'host_runner.py'), '--config', configPath, '--serve'], common)
      this.runnerProc = runnerProc
      this.attachLogs(runnerProc, 'runner')
      runnerProc.once('exit', (code, signal) => {
        this.appendLog('runner', `[exit] code=${String(code)} signal=${String(signal)}`)
        if (this.runnerProc === runnerProc && !this.stopping && !this.disposed && code !== 0 && code !== null) {
          this.lastError = `host_runner 退出（code=${code}），请查看 runner 日志`
        }
        if (this.runnerProc === runnerProc) this.runnerProc = undefined
      })
      runnerProc.once('error', (error) => {
        this.lastError = `host_runner 启动失败：${error.message}`
      })
      const serverProc = spawn(python, [join(RUNTIME_DIR, 'server.py'), '--config', configPath], common)
      this.serverProc = serverProc
      this.attachLogs(serverProc, 'server')
      serverProc.once('exit', (code, signal) => {
        this.appendLog('server', `[exit] code=${String(code)} signal=${String(signal)}`)
        if (this.serverProc === serverProc && !this.stopping && !this.disposed && code !== 0 && code !== null) {
          this.lastError = `server 退出（code=${code}），请检查端口 ${config.port} 是否被占用`
        }
        if (this.serverProc === serverProc) this.serverProc = undefined
      })
      serverProc.once('error', (error) => {
        this.lastError = `server 启动失败：${error.message}`
      })
      await this.waitHealthy(config.host, config.port, 12_000)
      this.startTestProxy(config, python, env, configPath)
    } catch (error) {
      this.lastError = error instanceof Error ? error.message : String(error)
      await this.stopNow()
    } finally {
      this.starting = false
    }
  }

  private async waitHealthy(host: string, port: number, timeoutMs: number): Promise<void> {
    const deadline = Date.now() + timeoutMs
    while (Date.now() < deadline && !this.disposed) {
      if (!this.isAlive(this.serverProc)) {
        throw new Error(this.lastError ?? 'server 进程已退出')
      }
      if (!this.isAlive(this.runnerProc)) {
        throw new Error(this.lastError ?? 'host_runner 进程已退出')
      }
      const health = await this.fetchHealth(host, port)
      if (health !== null && health.ok === true) {
        this.health = health
        if (health.runner_online === true) return
      }
      await sleep(300)
    }
    throw new Error(this.lastError ?? '服务启动超时：请检查状态目录日志')
  }

  private startTestProxy(config: ResolvedConfig, python: string, env: Record<string, string | undefined>, configPath: string): void {
    if (this.testProxyProc && this.isAlive(this.testProxyProc)) return
    if (config.remoteTestServices.length === 0 || this.disposed) return
    const logFd = openSync(join(config.stateDir, 'plugin-test-proxy.log'), 'a')
    try {
      const proc = spawn(python, [join(RUNTIME_DIR, 'remote_test_proxy.py'), '--config', configPath, '--port', String(config.remoteTestProxyPort || 8935)], { cwd: RUNTIME_DIR, env, windowsHide: true, stdio: ['ignore', logFd, logFd] })
      this.testProxyProc = proc
      proc.once('exit', () => { if (this.testProxyProc === proc) this.testProxyProc = undefined })
      proc.once('error', () => {})
    } finally {
      closeSync(logFd)
    }
  }

  private async stopNow(): Promise<void> {
    this.stopping = true
    const procs = [this.serverProc, this.runnerProc, this.testProxyProc].filter((proc): proc is ChildProcess => proc !== undefined)
    this.serverProc = undefined
    this.runnerProc = undefined
    this.testProxyProc = undefined
    this.health = null
    for (const proc of procs) {
      if (proc.exitCode !== null || proc.pid === undefined) continue
      try { proc.kill() } catch { /* ignore */ }
    }
    const deadline = Date.now() + 2500
    while (Date.now() < deadline && procs.some(proc => proc.exitCode === null && proc.pid !== undefined && isPidAlive(proc.pid))) {
      await sleep(100)
    }
    for (const proc of procs) {
      if (proc.pid !== undefined && proc.exitCode === null && isPidAlive(proc.pid)) killTree(proc.pid)
    }
    this.stopping = false
  }

  private async restartNow(): Promise<void> {
    await this.stopNow()
    if (this.desiredRunning && this.readConfig().enabled && !this.disposed) await this.startNow()
  }

  private startPolling(): void {
    if (this.pollTimer !== undefined || this.disposed) return
    this.pollTimer = setInterval(() => { void this.pollOnce() }, 1500)
    this.pollTimer.unref?.()
    void this.pollOnce()
  }

  private stopPolling(): void {
    if (this.pollTimer !== undefined) {
      clearInterval(this.pollTimer)
      this.pollTimer = undefined
    }
  }

  private async pollOnce(): Promise<void> {
    if (this.disposed) return
    const config = this.readConfig()
    this.ensureLogPaths(config.stateDir)
    if (this.isAlive(this.serverProc)) {
      this.health = await this.fetchHealth(config.host, config.port)
    } else {
      this.health = null
    }
  }

  private fetchHealth(host: string, port: number): Promise<HealthPayload | null> {
    const targetHost = host === '0.0.0.0' || host === '::' || host === '' ? '127.0.0.1' : host
    return new Promise((resolvePromise) => {
      const request = httpGet({ host: targetHost, port, path: '/healthz', timeout: 900 }, (response) => {
        const chunks: Buffer[] = []
        response.on('data', (chunk: Buffer) => chunks.push(chunk))
        response.on('end', () => {
          try {
            const parsed = JSON.parse(Buffer.concat(chunks).toString('utf8')) as HealthPayload
            resolvePromise(parsed)
          } catch { resolvePromise(null) }
        })
      })
      request.on('timeout', () => { request.destroy(); resolvePromise(null) })
      request.on('error', () => resolvePromise(null))
    })
  }

  async refreshStatus(): Promise<RuntimeStatus> {
    const config = this.readConfig()
    this.ensureLogPaths(config.stateDir)
    await this.pollOnce()
    return this.statusOf(config)
  }

  getStatus(): RuntimeStatus {
    return this.statusOf(this.readConfig())
  }

  private statusOf(config: ResolvedConfig): RuntimeStatus {
    const { missing, roots } = buildRootEntries(config)
    const warnings: string[] = []
    if (missing.length > 0) warnings.push(`以下绑定目录不存在，已忽略：${missing.join('、')}`)
    if (config.keys.every(key => key.token === '')) warnings.push('尚未配置任何访问密钥')
    for (const key of config.keys) {
      if (key.token !== '' && key.paths.length === 0) warnings.push(`密钥「${key.name}」尚未绑定文件夹`)
      if (key.token === '' && key.paths.length > 0) warnings.push(`密钥「${key.name}」缺少密钥值`)
    }
    if (roots.length === 0) warnings.push('没有可用的绑定目录')
    const host = config.host === '0.0.0.0' || config.host === '::' ? '127.0.0.1' : config.host
    const endpoint = `http://${host}:${config.port}/mcp`
    const agents = this.agentSummaries()
    const serverAlive = this.isAlive(this.serverProc)
    const runnerAlive = this.isAlive(this.runnerProc)
    return {
      enabled: config.enabled,
      desiredRunning: this.desiredRunning,
      running: serverAlive || runnerAlive,
      starting: this.starting,
      endpoint,
      host: config.host,
      port: config.port,
      stateDir: config.stateDir,
      python: resolvePython(config.pythonPath),
      server: { running: serverAlive, pid: this.serverProc?.pid ?? null, healthy: this.health?.ok === true },
      runner: { running: runnerAlive, pid: this.runnerProc?.pid ?? null, online: this.health?.runner_online === true },
      agents,
      agentCount: agents.length,
      keys: config.keys.filter(key => key.token !== '').length,
      warnings,
      error: this.lastError,
      logs: { server: tailLines(this.logBuffers.server, 30), runner: tailLines(this.logBuffers.runner, 30) },
      remote: this.remote?.() ?? null,
      updatedAt: Date.now(),
    }
  }

  agentSummaries(): AgentSummary[] {
    return this.bridge?.summaries() ?? []
  }

  async dispose(): Promise<void> {
    this.disposed = true
    this.stopPolling()
    this.desiredRunning = false
    await this.stopNow().catch(() => {})
  }
}
