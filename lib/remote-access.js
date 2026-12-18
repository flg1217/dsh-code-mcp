/**
 * Remote access for the code-mcp MCP endpoint.
 *
 * Mirrors dsh-bridge's remote-access approach (physical-network LAN URL
 * discovery, loopback reverse proxy, Cloudflare quick/named tunnel) while the
 * upstream code-mcp server stays bound to 127.0.0.1. The proxy exposes /mcp,
 * /shots/*.png, a minimal /healthz and the OAuth 2.1 discovery/authorization
 * endpoints (the authorize page requires a bound code-mcp key); the root page
 * and internal APIs stay local.
 */
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { appendFileSync, existsSync, mkdirSync, statSync, writeFileSync } from 'node:fs';
import { request as httpRequest, createServer } from 'node:http';
import { networkInterfaces, homedir } from 'node:os';
import { join } from 'node:path';
import { isDirectory } from './config.js';
const VIRTUAL_KEYWORDS = [
    'vethernet', 'wsl', 'hyper-v', 'virtual', 'vmware', 'vbox', 'docker',
    'tailscale', 'zerotier', 'tap', 'tun', 'utun', 'wireguard', 'loopback', 'bridge',
];
function sleep(ms) {
    return new Promise(resolvePromise => setTimeout(resolvePromise, ms));
}
function tokenDigest(value) {
    return createHash('sha256').update(value, 'utf8').digest();
}
function bearerValue(req) {
    const header = req.headers.authorization;
    if (typeof header !== 'string')
        return null;
    const match = /^Bearer\s+(.+)$/i.exec(header.trim());
    return match === null ? null : match[1].trim();
}
function isAuthorized(req, keys) {
    const value = bearerValue(req);
    if (value === null || value === '')
        return false;
    const presented = tokenDigest(value);
    let ok = false;
    for (const key of keys) {
        if (key === '')
            continue;
        if (tokenDigest(key).equals(presented))
            ok = true;
    }
    return ok;
}
const OAUTH_METADATA_PATHS = new Set([
    '/.well-known/oauth-protected-resource',
    '/.well-known/oauth-protected-resource/mcp',
    '/.well-known/oauth-authorization-server',
    '/.well-known/oauth-authorization-server/mcp',
]);
/** List IPv4 LAN addresses with physical adapters and private ranges ranked first. */
export function listLanAddresses(port) {
    const candidates = [];
    for (const [name, addresses] of Object.entries(networkInterfaces())) {
        if (addresses === undefined)
            continue;
        const lower = name.toLowerCase();
        const isVirtual = VIRTUAL_KEYWORDS.some(keyword => lower.includes(keyword));
        for (const address of addresses) {
            if (address.family !== 'IPv4' || address.internal)
                continue;
            let score = 0;
            if (address.address.startsWith('192.168.'))
                score += 100;
            else if (address.address.startsWith('10.'))
                score += 90;
            else if (/^172\.(1[6-9]|2\d|3[0-1])\./.test(address.address))
                score += 70;
            else
                score += 10;
            let label = name;
            if (isVirtual) {
                score -= 200;
                label += '（虚拟网卡）';
            }
            else {
                score += 100;
                if (lower.includes('wi-fi') || lower.includes('wlan') || lower.includes('wireless')) {
                    score += 50;
                    label += '（Wi-Fi）';
                }
                else if (lower.includes('ethernet') || lower.includes('以太网') || lower.includes('eth')) {
                    score += 40;
                    label += '（有线网卡）';
                }
            }
            candidates.push({
                name, label, address: address.address, isVirtual,
                endpoint: `http://${address.address}:${port}/mcp`,
                _score: score,
            });
        }
    }
    const deduped = new Map();
    for (const candidate of candidates) {
        const existing = deduped.get(candidate.address);
        if (existing === undefined || (existing._score ?? -999) < (candidate._score ?? -999))
            deduped.set(candidate.address, candidate);
    }
    const sorted = [...deduped.values()].sort((left, right) => (right._score ?? 0) - (left._score ?? 0));
    return sorted.map((item, index) => {
        const { _score: _ignored, ...rest } = item;
        return { ...rest, recommended: index === 0 };
    });
}
class RemoteProxy {
    readKeys;
    logger;
    server;
    bindHost = '';
    port = 0;
    upstreamPort = 0;
    failures = new Map();
    logBuffer = [];
    constructor(readKeys, logger) {
        this.readKeys = readKeys;
        this.logger = logger;
    }
    isRunning() {
        return this.server !== undefined && this.server.listening;
    }
    getLogs() {
        return this.logBuffer.slice(-30);
    }
    async ensureStarted(bindHost, port, upstreamPort) {
        if (this.server !== undefined && this.bindHost === bindHost && this.port === port && this.upstreamPort === upstreamPort)
            return;
        await this.stop();
        const server = createServer((req, res) => { void this.handle(req, res); });
        server.requestTimeout = 0;
        server.headersTimeout = 0;
        server.keepAliveTimeout = 65_000;
        await new Promise((resolvePromise, reject) => {
            server.once('error', reject);
            server.listen(port, bindHost, () => resolvePromise());
        });
        this.server = server;
        this.bindHost = bindHost;
        this.port = port;
        this.upstreamPort = upstreamPort;
        this.logBuffer.push(`${new Date().toISOString()} remote proxy listening on ${bindHost}:${port} -> 127.0.0.1:${upstreamPort}`);
    }
    async stop() {
        const server = this.server;
        this.server = undefined;
        this.bindHost = '';
        this.port = 0;
        this.upstreamPort = 0;
        if (server === undefined)
            return;
        await new Promise((resolvePromise) => {
            server.close(() => resolvePromise());
            server.closeAllConnections?.();
        });
    }
    sendJson(res, status, payload, extra = {}) {
        if (res.headersSent) {
            res.end();
            return;
        }
        const body = JSON.stringify(payload);
        res.writeHead(status, {
            'content-type': 'application/json; charset=utf-8',
            'cache-control': 'no-store',
            'x-content-type-options': 'nosniff',
            ...extra,
        });
        res.end(body);
    }
    unauthorized(req, res) {
        const host = (typeof req.headers.host === 'string' ? req.headers.host : '').replace(/["\\\r\n]/g, '');
        const proto = typeof req.headers['x-forwarded-proto'] === 'string' && req.headers['x-forwarded-proto'] !== ''
            ? req.headers['x-forwarded-proto']
            : 'http';
        const metadata = host === '' ? '' : `${proto}://${host}/.well-known/oauth-protected-resource`;
        this.sendJson(res, 401, { error: 'invalid_token' }, {
            'www-authenticate': metadata === '' ? 'Bearer' : `Bearer resource_metadata="${metadata}"`,
        });
    }
    rateLimited(req) {
        const ip = req.socket.remoteAddress ?? 'unknown';
        const now = Date.now();
        const entry = this.failures.get(ip);
        if (entry === undefined || entry.resetAt <= now)
            return false;
        return entry.count >= 20;
    }
    recordFailure(req) {
        const ip = req.socket.remoteAddress ?? 'unknown';
        const now = Date.now();
        const entry = this.failures.get(ip);
        if (entry === undefined || entry.resetAt <= now)
            this.failures.set(ip, { count: 1, resetAt: now + 60_000 });
        else
            entry.count += 1;
    }
    async handle(req, res) {
        try {
            const parsed = new URL(req.url ?? '/', 'http://remote.invalid');
            const path = parsed.pathname;
            const method = (req.method ?? 'GET').toUpperCase();
            if (method === 'OPTIONS' && (path === '/mcp' || path === '/authorize' || path === '/register' || path === '/token' || OAUTH_METADATA_PATHS.has(path))) {
                res.writeHead(204, {
                    'access-control-allow-origin': '*',
                    'access-control-allow-methods': path === '/mcp' ? 'GET, POST, DELETE, OPTIONS' : 'GET, POST, OPTIONS',
                    'access-control-allow-headers': 'authorization, content-type, mcp-protocol-version, mcp-session-id',
                    'access-control-max-age': '600',
                });
                res.end();
                return;
            }
            if (path === '/healthz') {
                if (method !== 'GET')
                    return this.sendJson(res, 405, { ok: false, error: 'GET only' });
                return this.sendJson(res, 200, { ok: true, remote: true, auth: 'keys' });
            }
            if (OAUTH_METADATA_PATHS.has(path)) {
                if (method !== 'GET' && method !== 'HEAD')
                    return this.sendJson(res, 405, { ok: false, error: 'GET only' });
                return await this.forward(req, res, parsed, true);
            }
            if (path === '/authorize') {
                if (method !== 'GET' && method !== 'POST')
                    return this.sendJson(res, 405, { ok: false, error: 'GET or POST only' });
                return await this.forward(req, res, parsed);
            }
            if (path === '/register' || path === '/token') {
                if (method !== 'POST')
                    return this.sendJson(res, 405, { ok: false, error: 'POST only' });
                return await this.forward(req, res, parsed, true);
            }
            const bearer = bearerValue(req);
            const oauthToken = bearer !== null && bearer.startsWith('cmc_');
            if (path.startsWith('/shots/')) {
                if ((method !== 'GET' && method !== 'HEAD') || !/^\/shots\/[\w.-]+\.png$/.test(path)) {
                    return this.sendJson(res, 404, { ok: false, error: 'not found' });
                }
                if (this.rateLimited(req))
                    return this.sendJson(res, 429, { ok: false, error: 'too many failed attempts' });
                if (!isAuthorized(req, this.readKeys()) && !oauthToken) {
                    this.recordFailure(req);
                    return this.unauthorized(req, res);
                }
                return await this.forward(req, res, parsed);
            }
            if (path !== '/mcp')
                return this.sendJson(res, 404, { ok: false, error: 'not found' });
            if (method !== 'POST' && method !== 'GET' && method !== 'DELETE')
                return this.sendJson(res, 405, { ok: false, error: 'method not allowed' });
            if (this.rateLimited(req))
                return this.sendJson(res, 429, { ok: false, error: 'too many failed attempts' });
            if (!isAuthorized(req, this.readKeys()) && !oauthToken) {
                this.recordFailure(req);
                return this.unauthorized(req, res);
            }
            await this.forward(req, res, parsed);
        }
        catch (error) {
            this.logger.warn(`dsh-code-mcp: remote proxy error: ${String(error)}`);
            this.sendJson(res, 502, { ok: false, error: 'bad gateway' });
        }
    }
    forward(req, res, parsed, cors = false) {
        const headers = { ...req.headers };
        for (const name of ['host', 'connection', 'keep-alive', 'transfer-encoding', 'upgrade', 'proxy-authorization', 'proxy-authenticate', 'origin', 'referer', 'x-forwarded-host']) {
            delete headers[name];
        }
        headers.host = `127.0.0.1:${this.upstreamPort}`;
        headers['x-forwarded-host'] = typeof req.headers.host === 'string' ? req.headers.host : '';
        const forwardedFor = typeof req.headers['x-forwarded-for'] === 'string' && req.headers['x-forwarded-for'] !== ''
            ? `${req.headers['x-forwarded-for']}, ${req.socket.remoteAddress ?? ''}`
            : (req.socket.remoteAddress ?? '');
        headers['x-forwarded-for'] = forwardedFor;
        headers['x-forwarded-proto'] = typeof req.headers['x-forwarded-proto'] === 'string' && req.headers['x-forwarded-proto'] !== ''
            ? req.headers['x-forwarded-proto']
            : 'http';
        return new Promise((resolvePromise) => {
            const proxyReq = httpRequest({
                host: '127.0.0.1',
                port: this.upstreamPort,
                method: req.method,
                path: `${parsed.pathname}${parsed.search}`,
                headers,
            }, (proxyRes) => {
                const responseHeaders = { ...proxyRes.headers };
                for (const name of ['connection', 'keep-alive', 'transfer-encoding', 'upgrade'])
                    delete responseHeaders[name];
                responseHeaders['x-content-type-options'] = 'nosniff';
                responseHeaders['cache-control'] = 'no-store';
                if (cors) {
                    responseHeaders['access-control-allow-origin'] = '*';
                    responseHeaders['access-control-allow-headers'] = 'authorization, content-type, mcp-protocol-version, mcp-session-id';
                    responseHeaders['access-control-expose-headers'] = 'www-authenticate, mcp-session-id';
                }
                res.writeHead(proxyRes.statusCode ?? 502, responseHeaders);
                proxyRes.pipe(res);
                proxyRes.on('end', () => resolvePromise());
                proxyRes.on('error', () => { res.destroy(); resolvePromise(); });
            });
            proxyReq.on('error', () => {
                if (!res.headersSent)
                    this.sendJson(res, 502, { ok: false, error: 'code-mcp upstream unavailable' });
                else
                    res.destroy();
                resolvePromise();
            });
            req.on('aborted', () => { proxyReq.destroy(); });
            req.pipe(proxyReq);
        });
    }
}
function binarySize(path) {
    try {
        return statSync(path).size;
    }
    catch {
        return 0;
    }
}
function probeCloudflared(candidate) {
    if (!existsSync(candidate))
        return false;
    try {
        const result = spawnSync(candidate, ['--version'], { encoding: 'utf8', timeout: 5000, windowsHide: true });
        if (result.error !== undefined || result.status !== 0)
            return false;
        return /cloudflared/i.test(`${result.stdout ?? ''}\n${result.stderr ?? ''}`);
    }
    catch {
        return false;
    }
}
function findOnPath() {
    const isWindows = process.platform === 'win32';
    const finder = isWindows ? 'where' : 'which';
    try {
        const output = spawnSync(finder, ['cloudflared'], { encoding: 'utf8', timeout: 4000, windowsHide: true });
        for (const line of String(output.stdout ?? '').split(/\r?\n/)) {
            const candidate = line.trim();
            if (candidate !== '' && probeCloudflared(candidate))
                return candidate;
        }
    }
    catch { /* ignore */ }
    const homeBin = join(homedir(), '.local', 'bin');
    const candidates = isWindows
        ? [join(homeBin, 'cloudflared.exe'), 'C:\\Program Files (x86)\\cloudflared\\cloudflared.exe', 'C:\\Program Files\\cloudflared\\cloudflared.exe']
        : [join(homeBin, 'cloudflared'), '/opt/homebrew/bin/cloudflared', '/usr/local/bin/cloudflared', '/usr/bin/cloudflared', '/bin/cloudflared'];
    for (const candidate of candidates) {
        if (probeCloudflared(candidate))
            return candidate;
    }
    return null;
}
function resolveCloudflared(configuredPath) {
    if (configuredPath.trim() !== '') {
        if (!existsSync(configuredPath))
            throw new Error(`cloudflared 路径不存在：${configuredPath}`);
        if (!probeCloudflared(configuredPath))
            throw new Error(`cloudflared 无法执行或版本探测失败：${configuredPath}`);
        return configuredPath;
    }
    const system = findOnPath();
    if (system !== null)
        return system;
    throw new Error('未找到 cloudflared。插件不负责下载，请复制远程访问面板里的引导提示词，让 Agent 用 Windows 安装包或 Docker 容器完成配置，然后填写 cloudflared 路径');
}
class CloudflaredTunnel {
    logger;
    proc;
    state = 'idle';
    url = null;
    error = null;
    binary = null;
    mode = 'off';
    signature = '';
    stopped = true;
    launching = false;
    launchSeq = 0;
    retries = 0;
    restartTimer;
    logs = [];
    endpointPort = 0;
    token = '';
    hostname = '';
    stateDir = '';
    configuredPath = '';
    constructor(logger) {
        this.logger = logger;
    }
    isRunning() {
        return this.proc !== undefined && this.proc.exitCode === null && !this.proc.killed;
    }
    log(line) {
        let safe = line;
        if (this.token !== '')
            safe = safe.split(this.token).join('***');
        const stamped = `${new Date().toISOString()} ${safe}`;
        this.logs.push(stamped);
        if (this.logs.length > 80)
            this.logs.splice(0, this.logs.length - 80);
        if (this.stateDir !== '') {
            try {
                mkdirSync(this.stateDir, { recursive: true });
                const file = join(this.stateDir, 'cloudflared.log');
                if (existsSync(file) && binarySize(file) > 2 * 1024 * 1024)
                    writeFileSync(file, '');
                appendFileSync(file, `${stamped}\n`, 'utf8');
            }
            catch { /* ignore */ }
        }
    }
    async ensureStarted(options) {
        const signature = `${options.mode}|${options.token}|${options.hostname}|${options.targetPort}|${options.configuredPath}`;
        if (this.signature === signature && (this.isRunning() || this.launching))
            return;
        this.stop();
        this.signature = signature;
        this.mode = options.mode;
        this.token = options.token;
        this.hostname = options.hostname;
        this.endpointPort = options.targetPort;
        this.stateDir = options.stateDir;
        this.configuredPath = options.configuredPath;
        this.stopped = false;
        this.retries = 0;
        void this.launch();
    }
    async launch() {
        if (this.stopped)
            return;
        const seq = ++this.launchSeq;
        this.launching = true;
        this.state = 'starting';
        this.error = null;
        this.url = null;
        try {
            const binary = resolveCloudflared(this.configuredPath);
            if (this.stopped || seq !== this.launchSeq)
                return;
            this.binary = binary;
            const args = this.mode === 'token'
                ? ['tunnel', '--no-autoupdate', 'run', '--token', this.token]
                : ['tunnel', '--no-autoupdate', '--url', `http://127.0.0.1:${this.endpointPort}`];
            this.log(`启动 cloudflared（${this.mode}）-> 127.0.0.1:${this.endpointPort}`);
            const proc = spawn(binary, args, { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
            this.proc = proc;
            const consume = (chunk) => {
                const text = typeof chunk === 'string' ? chunk : chunk.toString('utf8');
                for (const line of text.split(/\r?\n/)) {
                    if (line.trim() === '')
                        continue;
                    this.log(line);
                    if (this.mode === 'quick') {
                        const match = line.match(/https:\/\/[a-z0-9-]+\.trycloudflare\.com/);
                        if (match !== null && this.url === null) {
                            this.url = match[0];
                            this.state = 'ready';
                            this.retries = 0;
                        }
                    }
                }
            };
            proc.stdout?.on('data', consume);
            proc.stderr?.on('data', consume);
            proc.once('error', (error) => {
                this.error = error.message;
                this.state = 'error';
                if (this.proc === proc)
                    this.proc = undefined;
            });
            proc.once('exit', (code, signal) => {
                if (this.proc === proc)
                    this.proc = undefined;
                if (this.stopped)
                    return;
                this.log(`cloudflared 退出（code=${String(code)} signal=${String(signal)}）`);
                if (this.mode === 'token' && this.state !== 'error' && code === 0) {
                    this.state = 'idle';
                    return;
                }
                this.error = `cloudflared 意外退出（code=${String(code)}）`;
                this.state = 'reconnecting';
                this.scheduleRestart();
            });
            if (this.mode === 'token') {
                await sleep(1200);
                if (this.stopped)
                    return;
                if (this.isRunning()) {
                    this.state = 'ready';
                    this.url = this.hostname !== '' ? (/^https?:\/\//i.test(this.hostname) ? this.hostname : `https://${this.hostname}`) : null;
                }
            }
        }
        catch (error) {
            if (this.stopped || seq !== this.launchSeq)
                return;
            this.error = error instanceof Error ? error.message : String(error);
            this.state = 'error';
            this.log(`cloudflared 启动失败：${this.error}`);
        }
        finally {
            if (this.launchSeq === seq)
                this.launching = false;
        }
    }
    scheduleRestart() {
        if (this.stopped || this.restartTimer !== undefined || this.retries >= 5)
            return;
        const delays = [5_000, 10_000, 20_000, 30_000, 60_000];
        const delay = delays[Math.min(this.retries, delays.length - 1)];
        this.retries += 1;
        this.restartTimer = setTimeout(() => {
            this.restartTimer = undefined;
            void this.launch();
        }, delay);
        this.restartTimer.unref?.();
    }
    stop() {
        this.stopped = true;
        this.signature = '';
        this.mode = 'off';
        this.state = 'idle';
        this.url = null;
        this.error = null;
        this.launching = false;
        this.launchSeq += 1;
        if (this.restartTimer !== undefined) {
            clearTimeout(this.restartTimer);
            this.restartTimer = undefined;
        }
        const proc = this.proc;
        this.proc = undefined;
        if (proc !== undefined && proc.exitCode === null && !proc.killed) {
            try {
                proc.kill();
            }
            catch { /* ignore */ }
        }
    }
    status(tokenConfigured) {
        const endpoint = this.url === null ? null : `${this.url.replace(/\/+$/, '')}/mcp`;
        return {
            mode: this.mode,
            running: this.isRunning(),
            state: this.state,
            url: this.url,
            endpoint,
            error: this.error,
            binary: this.binary,
            tokenConfigured,
            logs: this.logs.slice(-20),
        };
    }
}
export class RemoteAccessManager {
    ctx;
    readConfig;
    proxy;
    tunnel;
    error = null;
    stopped = false;
    queue = Promise.resolve();
    constructor(ctx, readConfig) {
        this.ctx = ctx;
        this.readConfig = readConfig;
        const logger = { warn: (message) => this.ctx.logger.warn(message) };
        this.proxy = new RemoteProxy(() => this.readConfig().keys
            .filter(key => key.token.trim() !== '' && key.paths.some(isDirectory))
            .map(key => key.token.trim()), logger);
        this.tunnel = new CloudflaredTunnel(logger);
    }
    sync() {
        this.queue = this.queue.then(() => this.syncNow()).catch((error) => {
            this.error = error instanceof Error ? error.message : String(error);
            this.ctx.logger.warn(`dsh-code-mcp: remote access sync failed: ${this.error}`);
        });
        return this.queue;
    }
    async syncNow() {
        if (this.stopped)
            return;
        const config = this.readConfig();
        const keys = config.keys.filter(key => key.token.trim() !== '');
        const usableKeys = keys.filter(key => key.paths.some(isDirectory));
        const wanted = config.enabled && (config.remoteLanEnabled || config.remoteTunnelMode !== 'off');
        if (!wanted) {
            await this.proxy.stop();
            this.tunnel.stop();
            this.error = null;
            return;
        }
        if (keys.length === 0) {
            await this.proxy.stop();
            this.tunnel.stop();
            this.error = '请先配置至少一个访问密钥，再开启远程访问';
            return;
        }
        if (usableKeys.length === 0) {
            await this.proxy.stop();
            this.tunnel.stop();
            this.error = '访问密钥尚未绑定可访问的文件夹，请先为密钥绑定至少一个文件夹并保存';
            return;
        }
        if (config.remotePort === config.port) {
            await this.proxy.stop();
            this.tunnel.stop();
            this.error = '远程访问端口不能与本地 code-mcp 端口相同';
            return;
        }
        try {
            await this.proxy.ensureStarted(config.remoteLanEnabled ? '0.0.0.0' : '127.0.0.1', config.remotePort, config.port);
        }
        catch (error) {
            this.tunnel.stop();
            this.error = `远程访问端口 ${config.remotePort} 启动失败：${error instanceof Error ? error.message : String(error)}`;
            return;
        }
        this.error = null;
        if (config.remoteTunnelMode === 'off') {
            this.tunnel.stop();
            return;
        }
        if (config.remoteTunnelMode === 'token' && config.remoteTunnelToken === '') {
            this.tunnel.stop();
            this.error = 'Cloudflare 固定隧道模式需要填写 Tunnel Token';
            return;
        }
        await this.tunnel.ensureStarted({
            mode: config.remoteTunnelMode,
            token: config.remoteTunnelToken,
            hostname: '',
            targetPort: config.remotePort,
            stateDir: config.stateDir,
            configuredPath: config.cloudflaredPath,
        });
    }
    getStatus() {
        const config = this.readConfig();
        const warnings = [];
        if (config.remoteLanEnabled || config.remoteTunnelMode !== 'off') {
            if (config.keys.every(key => key.token.trim() === ''))
                warnings.push('尚未配置访问密钥，远程访问未启动');
            else if (config.keys.every(key => key.token.trim() === '' || !key.paths.some(isDirectory)))
                warnings.push('访问密钥尚未绑定可访问的文件夹，远程访问无法使用');
            if (config.remotePort === config.port)
                warnings.push('远程访问端口不能与本地 code-mcp 端口相同');
            if (config.remoteTunnelMode === 'token' && config.remoteTunnelToken === '')
                warnings.push('固定隧道需要 Tunnel Token');
        }
        const lanUrls = config.remoteLanEnabled && this.proxy.isRunning() ? listLanAddresses(config.remotePort) : [];
        const tunnel = this.tunnel.status(config.remoteTunnelToken !== '');
        return {
            enabled: config.enabled && (config.remoteLanEnabled || config.remoteTunnelMode !== 'off'),
            lanEnabled: config.remoteLanEnabled,
            proxyRunning: this.proxy.isRunning(),
            bindHost: this.proxy.isRunning() ? (config.remoteLanEnabled ? '0.0.0.0' : '127.0.0.1') : null,
            proxyPort: config.remotePort,
            upstreamPort: config.port,
            error: this.error,
            warnings,
            lanUrls,
            recommendedLanEndpoint: lanUrls.find(item => item.recommended)?.endpoint ?? null,
            tunnel,
        };
    }
    async dispose() {
        this.stopped = true;
        await this.queue.catch(() => { });
        this.tunnel.stop();
        await this.proxy.stop();
    }
}
