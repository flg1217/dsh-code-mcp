/**
 * Same-origin status/control routes for the code-mcp settings card.
 * GET  /api/code-mcp/status   -> runtime health, key/agent counts, log tails
 * POST /api/code-mcp/action   -> { action: 'start' | 'stop' | 'restart' }
 * GET  /api/code-mcp/key      -> copy one saved key token (same-origin only)
 * POST /api/code-mcp/sessions -> list DSH sessions inside the candidate key's allowed directories
 *
 * Trust fencing mirrors the official /api gateway (Host allow-list + same-origin
 * browser markers); these routes are not an authentication boundary.
 */

import type { IncomingMessage, ServerResponse } from 'node:http'
import type { Context } from '@deepseek-ai/cordis'
import type { ModelCatalog } from './model-catalog.js'
import type { CodeMcpServiceManager } from './service-manager.js'
import type { ResolvedConfig } from './config.js'
import type { SchedulerSessionSummary } from './dsh-agent-bridge.js'

export interface SchedulerSessionLister {
  listSchedulerSessions(paths: readonly string[], allowWorktrees: boolean): Promise<SchedulerSessionSummary[]>
}

interface WebStartupFace {
  trustedHosts?: readonly string[]
  port?: number
}

interface WebServerFace {
  register?: (route: {
    kind: 'exact' | 'prefix'
    path: string
    handler: (req: IncomingMessage, res: ServerResponse) => void | Promise<void>
  }) => () => void
}

function header(headers: IncomingMessage['headers'], name: string): string | undefined {
  const value = headers[name]
  return typeof value === 'string' ? value : undefined
}

function parseAuthority(authority: string): URL | undefined {
  try { return new URL(`http://${authority}`) } catch { return undefined }
}

function isLoopbackHostname(hostname: string): boolean {
  if (hostname === 'localhost' || hostname === '[::1]') return true
  const parts = hostname.split('.')
  return parts.length === 4 && parts[0] === '127'
    && parts.every(part => /^\d{1,3}$/.test(part) && Number(part) <= 255)
}

function canonicalAuthority(entry: string, entryUrl: URL): string {
  const port = entryUrl.port !== '' ? entryUrl.port : new URL(`https://${entry}`).port
  return port === '' ? entryUrl.hostname : `${entryUrl.hostname}:${port}`
}

function isTrustedAuthority(hostUrl: URL, trustedHosts: readonly string[]): boolean {
  return trustedHosts.some((entry) => {
    const entryUrl = parseAuthority(entry)
    if (entryUrl === undefined) return false
    return canonicalAuthority(entry, entryUrl) === entryUrl.hostname
      ? entryUrl.hostname === hostUrl.hostname
      : entryUrl.host === hostUrl.host
  })
}

function isTrustedApiRequest(req: IncomingMessage, trustedHosts: readonly string[]): boolean {
  const host = header(req.headers, 'host')
  if (host === undefined) return false
  const hostUrl = parseAuthority(host)
  if (hostUrl === undefined) return false
  if (!isLoopbackHostname(hostUrl.hostname) && !isTrustedAuthority(hostUrl, trustedHosts)) return false
  if (header(req.headers, 'sec-fetch-site') === 'cross-site') return false
  const origin = header(req.headers, 'origin')
  if (origin === undefined) return true
  try { return new URL(origin).host === hostUrl.host } catch { return false }
}

async function readJsonBody(req: IncomingMessage, limit = 65_536): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of req) {
    const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)
    size += buffer.length
    if (size > limit) throw new Error('request body too large')
    chunks.push(buffer)
  }
  if (size === 0) return {}
  const parsed = JSON.parse(Buffer.concat(chunks).toString('utf8')) as unknown
  return parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)
    ? parsed as Record<string, unknown>
    : {}
}

export function registerCodeMcpRoutes(
  ctx: Context,
  manager: CodeMcpServiceManager,
  modelCatalog?: ModelCatalog,
  readConfig?: () => ResolvedConfig,
  schedulerSessions?: SchedulerSessionLister,
): () => void {
  const injectable = ctx as unknown as {
    inject?: (deps: string[], fn: (injected: Context) => void) => () => void
  }
  if (injectable.inject === undefined) return () => {}
  const disposeInject = injectable.inject(['webServer', 'webStartup'], (injected) => {
    const web = injected.get('webServer') as WebServerFace | undefined
    if (web?.register === undefined) return
    const register = web.register.bind(web)
    const startup = injected.get('webStartup') as WebStartupFace | undefined
    const trustedHosts = startup?.trustedHosts ?? []

    const sendJson = (res: ServerResponse, status: number, payload: unknown): void => {
      const body = JSON.stringify(payload)
      res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' })
      res.end(body)
    }

    const handleStatus = async (req: IncomingMessage, res: ServerResponse): Promise<void> => {
      if ((req.method ?? 'GET') !== 'GET') return sendJson(res, 405, { ok: false, error: 'GET only' })
      if (!isTrustedApiRequest(req, trustedHosts)) return sendJson(res, 403, { ok: false, error: 'untrusted request' })
      try {
        const status = await manager.refreshStatus()
        sendJson(res, 200, { ok: true, status })
      } catch (error) {
        sendJson(res, 200, { ok: false, error: error instanceof Error ? error.message : String(error) })
      }
    }

    const handleAction = async (req: IncomingMessage, res: ServerResponse): Promise<void> => {
      if ((req.method ?? 'GET') !== 'POST') return sendJson(res, 405, { ok: false, error: 'POST only' })
      if (!isTrustedApiRequest(req, trustedHosts)) return sendJson(res, 403, { ok: false, error: 'untrusted request' })
      try {
        const body = await readJsonBody(req)
        const action = String(body.action ?? '')
        if (action !== 'start' && action !== 'stop' && action !== 'restart') {
          return sendJson(res, 400, { ok: false, error: 'action must be start, stop, or restart' })
        }
        await manager.action(action)
        const status = await manager.refreshStatus()
        sendJson(res, 200, { ok: status.error === null || action === 'stop', status })
      } catch (error) {
        sendJson(res, 200, { ok: false, error: error instanceof Error ? error.message : String(error), status: manager.getStatus() })
      }
    }

    const handleModels = async (req: IncomingMessage, res: ServerResponse): Promise<void> => {
      if ((req.method ?? 'GET') !== 'GET') return sendJson(res, 405, { ok: false, error: 'GET only' })
      if (!isTrustedApiRequest(req, trustedHosts)) return sendJson(res, 403, { ok: false, error: 'untrusted request' })
      if (modelCatalog === undefined) return sendJson(res, 200, { ok: false, error: '模型目录尚未就绪' })
      try {
        const url = new URL(req.url ?? '/', 'http://127.0.0.1')
        const provider = url.searchParams.get('provider') ?? ''
        const model = url.searchParams.get('model') ?? ''
        if (provider === '') {
          const result = await modelCatalog.providers()
          return sendJson(res, 200, { ok: !result.error, ...result })
        }
        if (model === '') {
          const result = await modelCatalog.models(provider)
          return sendJson(res, 200, { ok: !result.error, ...result })
        }
        const result = await modelCatalog.reasoning(provider, model)
        return sendJson(res, 200, { ok: !result.error, ...result })
      } catch (error) {
        sendJson(res, 200, { ok: false, error: error instanceof Error ? error.message : String(error) })
      }
    }

    const handleKey = (req: IncomingMessage, res: ServerResponse): void => {
      if ((req.method ?? 'GET') !== 'GET') return sendJson(res, 405, { ok: false, error: 'GET only' })
      if (!isTrustedApiRequest(req, trustedHosts)) return sendJson(res, 403, { ok: false, error: 'untrusted request' })
      if (readConfig === undefined) return sendJson(res, 404, { ok: false, error: '配置不可用' })
      const url = new URL(req.url ?? '/', 'http://127.0.0.1')
      const id = url.searchParams.get('id') ?? ''
      const indexRaw = url.searchParams.get('index') ?? ''
      const keys = readConfig().keys
      let key = id === '' ? undefined : keys.find(item => item.id === id)
      if (key === undefined && /^\d+$/.test(indexRaw)) key = keys[Number(indexRaw)]
      if (key === undefined || key.token.trim() === '') return sendJson(res, 404, { ok: false, error: '密钥不存在' })
      sendJson(res, 200, { ok: true, token: key.token })
    }

    const handleSessions = async (req: IncomingMessage, res: ServerResponse): Promise<void> => {
      if ((req.method ?? 'GET') !== 'POST') return sendJson(res, 405, { ok: false, error: 'POST only' })
      if (!isTrustedApiRequest(req, trustedHosts)) return sendJson(res, 403, { ok: false, error: 'untrusted request' })
      if (schedulerSessions === undefined) return sendJson(res, 200, { ok: false, error: 'DSH 会话列表服务尚未就绪' })
      try {
        const body = await readJsonBody(req)
        if (!Array.isArray(body.paths) || !body.paths.every((item): item is string => typeof item === 'string')) {
          return sendJson(res, 400, { ok: false, error: 'paths 必须是字符串数组' })
        }
        const sessions = await schedulerSessions.listSchedulerSessions(body.paths, body.allowWorktrees !== false)
        sendJson(res, 200, { ok: true, sessions })
      } catch (error) {
        sendJson(res, 200, { ok: false, error: error instanceof Error ? error.message : String(error) })
      }
    }

    injected.effect(() => {
      const disposeStatus = register({ kind: 'exact', path: '/api/code-mcp/status', handler: (req, res) => { void handleStatus(req, res) } })
      const disposeAction = register({ kind: 'exact', path: '/api/code-mcp/action', handler: (req, res) => { void handleAction(req, res) } })
      const disposeModels = register({ kind: 'exact', path: '/api/code-mcp/models', handler: (req, res) => { void handleModels(req, res) } })
      const disposeKey = register({ kind: 'exact', path: '/api/code-mcp/key', handler: (req, res) => { handleKey(req, res) } })
      const disposeSessions = register({ kind: 'exact', path: '/api/code-mcp/sessions', handler: (req, res) => { void handleSessions(req, res) } })
      return () => {
        disposeStatus()
        disposeAction()
        disposeModels()
        disposeKey()
        disposeSessions()
      }
    }, 'dsh-code-mcp: web routes')
  })
  return () => { disposeInject?.() }
}
