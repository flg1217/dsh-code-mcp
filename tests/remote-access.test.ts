import { createServer, type Server } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'
import type { ResolvedConfig } from '../src/config.js'
import { RemoteAccessManager } from '../src/remote-access.js'

const servers: Server[] = []
const managers: RemoteAccessManager[] = []

function listen(server: Server, port = 0, host = '127.0.0.1'): Promise<number> {
  return new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(port, host, () => resolve((server.address() as { port: number }).port))
  })
}

function close(server: Server): Promise<void> {
  return new Promise(resolve => { server.close(() => resolve()); server.closeAllConnections?.() })
}

async function freePort(): Promise<number> {
  const server = createServer()
  const port = await listen(server)
  await close(server)
  return port
}

interface Received {
  method: string | undefined
  url: string | undefined
  headers: Record<string, string | string[] | undefined>
  body: string
}

async function startUpstream(): Promise<{ port: number; received: Received[]; server: Server }> {
  const received: Received[] = []
  const server = createServer((req, res) => {
    const chunks: Buffer[] = []
    req.on('data', chunk => chunks.push(Buffer.from(chunk)))
    req.on('end', () => {
      received.push({
        method: req.method,
        url: req.url,
        headers: req.headers,
        body: Buffer.concat(chunks).toString('utf8'),
      })
      if (req.url?.startsWith('/shots/')) {
        res.writeHead(200, { 'content-type': 'image/png' })
        res.end('PNGDATA')
        return
      }
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ ok: true }))
    })
  })
  const port = await listen(server)
  servers.push(server)
  return { port, received, server }
}

function makeConfig(upstreamPort: number, remotePort: number, overrides: Partial<ResolvedConfig> = {}): ResolvedConfig {
  return {
    enabled: true,
    autoStart: true,
    host: '127.0.0.1',
    port: upstreamPort,
    publicBase: '',
    pythonPath: '',
    stateDir: '',
    baseRoot: '',
    subagentProvider: '',
    subagentModel: '',
    subagentReasoningEffort: '',
    remoteLanEnabled: true,
    remotePort,
    remoteTunnelMode: 'off',
    remoteTunnelToken: '',
    cloudflaredPath: '',
    keys: [{ id: 'k1', name: 'smoke', token: 'secret-token', hint: 'oken', paths: [process.cwd()] }],
    ...overrides,
  }
}

function makeManager(readConfig: () => ResolvedConfig): { manager: RemoteAccessManager; warnings: string[] } {
  const warnings: string[] = []
  const manager = new RemoteAccessManager(
    { logger: { warn: (message: string) => warnings.push(message) } } as never,
    readConfig,
  )
  managers.push(manager)
  return { manager, warnings }
}

afterEach(async () => {
  while (managers.length > 0) await managers.pop()!.dispose()
  while (servers.length > 0) await close(servers.pop()!)
})

describe('RemoteAccessManager', () => {
  it('exposes only healthz, keyed /mcp and /shots through the reverse proxy', async () => {
    const upstream = await startUpstream()
    const remotePort = await freePort()
    const { manager } = makeManager(() => makeConfig(upstream.port, remotePort))
    await manager.sync()
    const base = `http://127.0.0.1:${remotePort}`

    const health = await fetch(`${base}/healthz`)
    expect(health.status).toBe(200)
    expect(await health.json()).toEqual({ ok: true, remote: true, auth: 'keys' })

    const missing = await fetch(`${base}/mcp`, { method: 'POST', body: '{}' })
    expect(missing.status).toBe(401)
    expect(missing.headers.get('www-authenticate')).toContain('resource_metadata=')
    const wrong = await fetch(`${base}/mcp`, {
      method: 'POST', headers: { authorization: 'Bearer wrong' }, body: '{}',
    })
    expect(wrong.status).toBe(401)
    expect(upstream.received).toHaveLength(0)

    const good = await fetch(`${base}/mcp`, {
      method: 'POST',
      headers: { authorization: 'Bearer secret-token', origin: 'http://evil.invalid', referer: 'http://evil.invalid/' },
      body: '{"jsonrpc":"2.0","id":1,"method":"initialize"}',
    })
    expect(good.status).toBe(200)
    expect(upstream.received).toHaveLength(1)
    const forwarded = upstream.received[0]!
    expect(forwarded.url).toBe('/mcp')
    expect(forwarded.body).toContain('initialize')
    expect(forwarded.headers.host).toBe(`127.0.0.1:${upstream.port}`)
    expect(forwarded.headers.origin).toBeUndefined()
    expect(forwarded.headers.referer).toBeUndefined()
    expect(forwarded.headers.authorization).toBe('Bearer secret-token')

    const blockedShot = await fetch(`${base}/shots/demo.png`)
    expect(blockedShot.status).toBe(401)
    const shot = await fetch(`${base}/shots/demo.png`, { headers: { authorization: 'Bearer secret-token' } })
    expect(shot.status).toBe(200)
    expect(await shot.text()).toBe('PNGDATA')

    for (const path of ['/', '/api/code-mcp/status', '/shots/demo.txt', '/shots/a%2Fb.png', '/anything', '/unknown']) {
      const response = await fetch(`${base}${path}`)
      expect(response.status, path).toBe(404)
    }

    const status = manager.getStatus()
    expect(status.proxyRunning).toBe(true)
    expect(status.bindHost).toBe('0.0.0.0')
    expect(status.upstreamPort).toBe(upstream.port)
  })

  it('refuses to run without keys or with a conflicting remote port', async () => {
    const upstream = await startUpstream()
    const remotePort = await freePort()
    let current = makeConfig(upstream.port, remotePort, { keys: [] })
    const { manager } = makeManager(() => current)
    await manager.sync()
    expect(manager.getStatus().proxyRunning).toBe(false)
    expect(manager.getStatus().error).toContain('密钥')

    current = makeConfig(upstream.port, upstream.port)
    await manager.sync()
    expect(manager.getStatus().proxyRunning).toBe(false)
    expect(manager.getStatus().error).toContain('端口')

    current = makeConfig(upstream.port, remotePort, { remoteLanEnabled: false, remoteTunnelMode: 'off' })
    await manager.sync()
    expect(manager.getStatus().enabled).toBe(false)
    expect(manager.getStatus().proxyRunning).toBe(false)
    expect(manager.getStatus().error).toBeNull()

    current = makeConfig(upstream.port, remotePort, {
      keys: [{ id: 'k1', name: 'unbound', token: 'secret-token', hint: 'oken', paths: [] }],
    })
    await manager.sync()
    expect(manager.getStatus().proxyRunning).toBe(false)
    expect(manager.getStatus().error).toContain('文件夹')
  })

  it('forwards OAuth discovery, registration, authorization and OAuth access tokens', async () => {
    const upstream = await startUpstream()
    const remotePort = await freePort()
    const { manager } = makeManager(() => makeConfig(upstream.port, remotePort))
    await manager.sync()
    const base = `http://127.0.0.1:${remotePort}`

    const metadata = await fetch(`${base}/.well-known/oauth-authorization-server`)
    expect(metadata.status).toBe(200)
    expect(metadata.headers.get('access-control-allow-origin')).toBe('*')
    const resource = await fetch(`${base}/.well-known/oauth-protected-resource`)
    expect(resource.status).toBe(200)
    const authorize = await fetch(`${base}/authorize?client_id=test`)
    expect(authorize.status).toBe(200)
    const register = await fetch(`${base}/register`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' })
    expect(register.status).toBe(200)
    const token = await fetch(`${base}/token`, { method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded' }, body: 'grant_type=authorization_code' })
    expect(token.status).toBe(200)
    const oauthMcp = await fetch(`${base}/mcp`, {
      method: 'POST', headers: { authorization: 'Bearer cmc_test_token' }, body: '{}',
    })
    expect(oauthMcp.status).toBe(200)
    expect(upstream.received.map(item => item.url)).toEqual([
      '/.well-known/oauth-authorization-server',
      '/.well-known/oauth-protected-resource',
      '/authorize?client_id=test',
      '/register',
      '/token',
      '/mcp',
    ])
    const forwardedMetadata = upstream.received[0]!
    expect(forwardedMetadata.headers['x-forwarded-host']).toBe(`127.0.0.1:${remotePort}`)
    expect(upstream.received[5]!.headers.authorization).toBe('Bearer cmc_test_token')
  })

  it('rate limits repeated invalid key attempts', async () => {
    const upstream = await startUpstream()
    const remotePort = await freePort()
    const { manager } = makeManager(() => makeConfig(upstream.port, remotePort))
    await manager.sync()
    const base = `http://127.0.0.1:${remotePort}`
    for (let i = 0; i < 20; i += 1) {
      const response = await fetch(`${base}/mcp`, {
        method: 'POST', headers: { authorization: `Bearer wrong-${i}` }, body: '{}',
      })
      expect(response.status).toBe(401)
    }
    const limited = await fetch(`${base}/mcp`, {
      method: 'POST', headers: { authorization: 'Bearer secret-token' }, body: '{}',
    })
    expect(limited.status).toBe(429)
  })

  it('reports a missing cloudflared path immediately without attempting a download', async () => {
    const upstream = await startUpstream()
    const remotePort = await freePort()
    const missing = join(tmpdir(), `dsh-code-mcp-missing-cloudflared-${process.pid}.exe`)
    const { manager } = makeManager(() => makeConfig(upstream.port, remotePort, {
      remoteTunnelMode: 'quick',
      cloudflaredPath: missing,
    }))
    await manager.sync()
    await new Promise(resolve => setTimeout(resolve, 20))
    const status = manager.getStatus()
    expect(status.tunnel.state).toBe('error')
    expect(status.tunnel.error).toContain('cloudflared 路径不存在')
    expect(status.tunnel.running).toBe(false)
  })
})

