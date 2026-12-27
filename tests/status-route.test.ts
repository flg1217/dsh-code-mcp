import { Readable } from 'node:stream'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { describe, expect, it } from 'vitest'
import { registerCodeMcpRoutes, type SchedulerSessionLister } from '../src/status-route.js'

type Handler = (req: IncomingMessage, res: ServerResponse) => void | Promise<void>

function setup(schedulerSessions?: SchedulerSessionLister): Map<string, Handler> {
  const routes = new Map<string, Handler>()
  const injected = {
    get(name: string) {
      if (name === 'webServer') {
        return {
          register(route: { path: string; handler: Handler }) {
            routes.set(route.path, route.handler)
            return () => { routes.delete(route.path) }
          },
        }
      }
      if (name === 'webStartup') return { trustedHosts: [] }
      return undefined
    },
    effect(fn: () => () => void) { fn() },
  }
  registerCodeMcpRoutes(
    { inject: (_deps: string[], fn: (context: typeof injected) => void) => { fn(injected) } } as never,
    {} as never,
    undefined,
    undefined,
    schedulerSessions,
  )
  return routes
}

async function post(handler: Handler, body: unknown, headers: Record<string, string> = {}): Promise<{ status: number; json: any }> {
  const req = Readable.from([Buffer.from(JSON.stringify(body))]) as unknown as IncomingMessage
  req.method = 'POST'
  req.headers = { host: '127.0.0.1:3080', 'content-type': 'application/json', ...headers }
  let finish!: () => void
  const done = new Promise<void>(resolve => { finish = resolve })
  let status = 0
  let text = ''
  const res = {
    writeHead(code: number) { status = code; return this },
    end(payload: string) { text = String(payload ?? ''); finish() },
  } as unknown as ServerResponse
  handler(req, res)
  await done
  return { status, json: JSON.parse(text) }
}

describe('code-mcp scheduler session route', () => {
  it('returns only the sessions supplied for the candidate key scope', async () => {
    const calls: Array<{ paths: readonly string[]; allowWorktrees: boolean }> = []
    const sessions = [
      { sessionId: 'session-allowed', title: '允许的调度会话', updatedAt: 10, running: true },
    ]
    const routes = setup({
      listSchedulerSessions: async (paths, allowWorktrees) => {
        calls.push({ paths, allowWorktrees })
        return sessions
      },
    })
    const handler = routes.get('/api/code-mcp/sessions')
    expect(handler).toBeDefined()
    const response = await post(handler!, { paths: ['/allowed'], allowWorktrees: true })
    expect(response).toEqual({ status: 200, json: { ok: true, sessions } })
    expect(calls).toEqual([{ paths: ['/allowed'], allowWorktrees: true }])

    const defaults = await post(handler!, { paths: ['/allowed'] })
    expect(defaults.status).toBe(200)
    expect(calls[1]).toEqual({ paths: ['/allowed'], allowWorktrees: true })
  })

  it('rejects untrusted or malformed requests without querying sessions', async () => {
    let called = 0
    const routes = setup({
      listSchedulerSessions: async () => { called += 1; return [] },
    })
    const handler = routes.get('/api/code-mcp/sessions')!
    const crossSite = await post(handler, { paths: ['/allowed'] }, { 'sec-fetch-site': 'cross-site' })
    expect(crossSite.status).toBe(403)
    const wrongHost = await post(handler, { paths: ['/allowed'] }, { host: 'evil.example' })
    expect(wrongHost.status).toBe(403)
    const malformed = await post(handler, { paths: '/allowed' })
    expect(malformed.status).toBe(400)
    expect(malformed.json).toEqual({ ok: false, error: 'paths 必须是字符串数组' })
    expect(called).toBe(0)
  })

  it('surfaces provider errors without inventing sessions', async () => {
    const routes = setup({
      listSchedulerSessions: async () => { throw new Error('DSH 会话列表服务尚未就绪') },
    })
    const response = await post(routes.get('/api/code-mcp/sessions')!, { paths: ['/allowed'], allowWorktrees: false })
    expect(response).toEqual({ status: 200, json: { ok: false, error: 'DSH 会话列表服务尚未就绪' } })
  })
})
