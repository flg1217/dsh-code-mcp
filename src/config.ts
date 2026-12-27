/**
 * Configuration schema and path policy helpers for @flg1217/dsh-code-mcp.
 *
 * All editable fields are volatile so the settings card updates the running
 * plugin live; the service manager then writes a runtime JSON snapshot for the
 * bundled Python processes (server.py + host_runner.py).
 */

import { existsSync, readFileSync, readdirSync, realpathSync, statSync } from 'node:fs'
import { homedir } from 'node:os'
import { basename, dirname, isAbsolute, join, normalize, relative, resolve, sep } from 'node:path'
import type { Volatile } from '@deepseek-ai/cordis'
import z from '@deepseek-ai/schemastery'
import type {} from '@deepseek-ai/dsh-settings'

export const CODE_MCP_NAMESPACE = 'code-mcp'
export const DEFAULT_PORT = 8932

export interface McpKeyInput {
  id?: string
  name?: string
  token?: string
  hint?: string
  paths?: string[]
  allowWorktrees?: boolean
  schedulerSessionId?: string
}

export interface RemoteTestServiceInput {
  name?: string
  hostname: string
  localPort: number
  apiPort?: number
}

export interface RemoteTestServiceResolved {
  name: string
  hostname: string
  localPort: number
  apiPort: number
}

export interface ConfigInput {
  remoteTestServices?: RemoteTestServiceInput[]
  remoteTestProxyPort?: number
  enabled?: boolean
  autoStart?: boolean
  subagentEnabled?: boolean
  host?: string
  port?: number
  publicBase?: string
  pythonPath?: string
  stateDir?: string
  commandConfigPath?: string
  baseRoot?: string
  subagentProvider?: string
  subagentModel?: string
  subagentReasoningEffort?: string
  remoteLanEnabled?: boolean
  remotePort?: number
  remoteTunnelMode?: 'off' | 'quick' | 'token'
  remoteTunnelToken?: string
  cloudflaredPath?: string
  keys?: McpKeyInput[]
}

export interface Config {
  remoteTestServices: Volatile<RemoteTestServiceInput[]>
  remoteTestProxyPort: Volatile<number>
  enabled: Volatile<boolean>
  autoStart: Volatile<boolean>
  subagentEnabled: Volatile<boolean>
  host: Volatile<string>
  port: Volatile<number>
  publicBase: Volatile<string>
  pythonPath: Volatile<string>
  stateDir: Volatile<string>
  commandConfigPath: Volatile<string>
  baseRoot: Volatile<string>
  subagentProvider: Volatile<string>
  subagentModel: Volatile<string>
  subagentReasoningEffort: Volatile<string>
  remoteLanEnabled: Volatile<boolean>
  remotePort: Volatile<number>
  remoteTunnelMode: Volatile<'off' | 'quick' | 'token'>
  remoteTunnelToken: Volatile<string>
  cloudflaredPath: Volatile<string>
  keys: Volatile<McpKeyInput[]>
}

export const Config: z<ConfigInput, Config> = z.object({
  remoteTestServices: z.array(z.object({
    name: z.string().default(''),
    hostname: z.string().default(''),
    localPort: z.natural().min(1).max(65535).default(5181),
    apiPort: z.natural().min(1).max(65535).default(10961),
  })).default([]).description('远程测试服务：本机隧道域名映射到本地端口（各实例独立配置，保存后热生效）').volatile(),
  remoteTestProxyPort: z.natural().min(1).max(65535).default(8935).description('本地测试代理监听端口（隧道 Public Hostname 指向此端口）').volatile(),
  enabled: z.boolean().default(true).description('启用 code-mcp 插件').volatile(),
  autoStart: z.boolean().default(true).description('DSH 启动时自动运行 code-mcp 服务').volatile(),
  subagentEnabled: z.boolean().default(true).description('全局启用 DSH 子代理功能；禁用后所有 key 的子代理工具返回错误，但直接向用户反馈的 tool_call_feedback 仍可用').volatile(),
  host: z.string().default('127.0.0.1').description('MCP 监听地址（远程访问需改为 0.0.0.0 并配置 publicBase）').volatile(),
  port: z.natural().min(1).max(65535).default(DEFAULT_PORT).description('MCP 监听端口（默认 8932，避开旧桥 8931）').volatile(),
  publicBase: z.string().default('').description('对外公开地址（可选，例如反向代理 / 隧道地址）').volatile(),
  pythonPath: z.string().default('').description('Python 可执行文件路径（留空自动探测 Python 3）').volatile(),
  stateDir: z.string().default('').description('状态目录（留空使用 ~/.dsh/code-mcp）').volatile(),
  commandConfigPath: z.string().default('').description('扩展命令配置文件（留空使用 <状态目录>/commands.json）').volatile(),
  baseRoot: z.string().default('').description('默认工作目录（留空使用第一个可用绑定路径）').volatile(),
  subagentProvider: z.string().default('').description('DSH 子代理供应商 provider（留空使用 DSH 当前默认）').volatile(),
  subagentModel: z.string().default('').description('DSH 子代理模型 model（留空使用 DSH 当前默认）').volatile(),
  subagentReasoningEffort: z.string().default('').description('DSH 子代理推理强度 reasoning effort（留空跟随模型默认）').volatile(),
  remoteLanEnabled: z.boolean().default(false).description('启用局域网远程访问（反代到本机 code-mcp，必须带 key）').volatile(),
  remotePort: z.natural().min(1).max(65535).default(8942).description('远程访问反代端口（默认 8942）').volatile(),
  remoteTunnelMode: z.union(['off', 'quick', 'token']).default('off').description('Cloudflare 隧道模式：关闭 / 临时隧道 / 固定 Token').volatile(),
  remoteTunnelToken: z.string().role('secret').default('').description('Cloudflare Tunnel Token（固定域名模式）').volatile(),
  cloudflaredPath: z.string().default('').description('cloudflared 可执行文件路径（留空自动探测 PATH；插件不自动下载）').volatile(),
  keys: z.array(z.object({
    id: z.string().default(''),
    name: z.string().default(''),
    token: z.string().role('secret').default(''),
    hint: z.string().default(''),
    paths: z.array(z.string()).default([]),
    allowWorktrees: z.boolean().default(true).description('允许访问绑定目录同父目录下规范命名的 <目录名>_<Name> linked Git worktree'),
    schedulerSessionId: z.string().default('').description('DSH 调度主代理会话（与用户对话的会话）ID（可选；tool_call_feedback 用于直接向用户反馈，消息经该会话投递；留空时返回「没有主代理在接收」）'),
  })).default([]).description('访问密钥；每个 key 绑定一个或多个可访问文件夹').volatile(),
})

export interface ResolvedKey {
  id: string
  name: string
  token: string
  hint: string
  paths: string[]
  allowWorktrees: boolean
  schedulerSessionId: string
}

export interface ResolvedConfig {
  remoteTestServices: RemoteTestServiceResolved[]
  remoteTestProxyPort: number
  enabled: boolean
  autoStart: boolean
  subagentEnabled: boolean
  host: string
  port: number
  publicBase: string
  pythonPath: string
  stateDir: string
  commandConfigPath: string
  baseRoot: string
  subagentProvider: string
  subagentModel: string
  subagentReasoningEffort: string
  remoteLanEnabled: boolean
  remotePort: number
  remoteTunnelMode: 'off' | 'quick' | 'token'
  remoteTunnelToken: string
  cloudflaredPath: string
  keys: ResolvedKey[]
}

export function expandPath(raw: string, base = process.cwd()): string {
  const trimmed = raw.trim()
  if (trimmed === '') return ''
  if (trimmed === '~') return homedir()
  if (trimmed.startsWith('~/') || trimmed.startsWith('~\\')) return join(homedir(), trimmed.slice(2))
  const expanded = trimmed.replace(/^%([^%]+)%/g, (_match, name: string) => process.env[name] ?? _match)
  return normalize(isAbsolute(expanded) ? expanded : resolve(base, expanded))
}

function uniquePaths(paths: readonly string[]): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const raw of paths) {
    const value = expandPath(raw)
    if (value === '') continue
    const key = process.platform === 'win32' ? value.toLowerCase() : value
    if (seen.has(key)) continue
    seen.add(key)
    result.push(value)
  }
  return result
}

export function isDirectory(path: string): boolean {
  try {
    return existsSync(path) && statSync(path).isDirectory()
  } catch {
    return false
  }
}

export function readConfig(config: Config): ResolvedConfig {
  const host = config.host.get().trim() || '127.0.0.1'
  const portRaw = Number(config.port.get())
  const port = Number.isInteger(portRaw) && portRaw > 0 && portRaw <= 65535 ? portRaw : DEFAULT_PORT
  const stateRaw = config.stateDir.get().trim()
  const stateDir = stateRaw === '' ? join(homedir(), '.dsh', 'code-mcp') : expandPath(stateRaw)
  const commandRaw = config.commandConfigPath.get().trim()
  const commandConfigPath = commandRaw === '' ? join(stateDir, 'commands.json') : expandPath(commandRaw, stateDir)
  const keys: ResolvedKey[] = []
  for (const [index, raw] of (config.keys.get() ?? []).entries()) {
    if (raw === null || typeof raw !== 'object') continue
    const token = typeof raw.token === 'string' ? raw.token.trim() : ''
    const name = typeof raw.name === 'string' && raw.name.trim() !== ''
      ? raw.name.trim()
      : `Key ${index + 1}`
    const id = typeof raw.id === 'string' && raw.id.trim() !== '' ? raw.id.trim() : `key-${index + 1}`
    const paths = uniquePaths(Array.isArray(raw.paths) ? raw.paths : [])
    const hint = typeof raw.hint === 'string' && raw.hint.trim() !== ''
      ? raw.hint.trim()
      : (token.length >= 4 ? token.slice(-4) : '')
    keys.push({
      id,
      name,
      token,
      hint,
      paths,
      allowWorktrees: raw.allowWorktrees !== false,
      schedulerSessionId: typeof raw.schedulerSessionId === 'string' ? raw.schedulerSessionId.trim() : '',
    })
  }
  const remoteTestServices: RemoteTestServiceResolved[] = []
  for (const raw of (config.remoteTestServices.get() ?? [])) {
    if (raw === null || typeof raw !== 'object') continue
    const hostname = typeof raw.hostname === 'string' ? raw.hostname.trim().toLowerCase() : ''
    const localPort = Number(raw.localPort)
    const apiPort = Number(raw.apiPort ?? 10961)
    if (!hostname || !Number.isInteger(localPort) || localPort < 1 || localPort > 65535) continue
    remoteTestServices.push({
      name: typeof raw.name === 'string' && raw.name.trim() !== '' ? raw.name.trim() : hostname,
      hostname,
      localPort,
      apiPort: Number.isInteger(apiPort) && apiPort >= 1 && apiPort <= 65535 ? apiPort : 10961,
    })
  }
  const proxyPortRaw = Number(config.remoteTestProxyPort.get())
  return {
    remoteTestServices,
    remoteTestProxyPort: Number.isInteger(proxyPortRaw) && proxyPortRaw >= 1 && proxyPortRaw <= 65535 ? proxyPortRaw : 8935,
    enabled: config.enabled.get(),
    autoStart: config.autoStart.get(),
    subagentEnabled: config.subagentEnabled.get() !== false,
    host,
    port,
    publicBase: config.publicBase.get().trim().replace(/\/+$/, ''),
    pythonPath: config.pythonPath.get().trim(),
    stateDir,
    commandConfigPath,
    baseRoot: expandPath(config.baseRoot.get()),
    subagentProvider: config.subagentProvider.get().trim(),
    subagentModel: config.subagentModel.get().trim(),
    subagentReasoningEffort: config.subagentReasoningEffort.get().trim(),
    remoteLanEnabled: config.remoteLanEnabled.get(),
    remotePort: (() => {
      const value = Number(config.remotePort.get())
      return Number.isInteger(value) && value > 0 && value <= 65535 ? value : 8942
    })(),
    remoteTunnelMode: config.remoteTunnelMode.get() === 'quick' || config.remoteTunnelMode.get() === 'token'
      ? config.remoteTunnelMode.get() as 'quick' | 'token'
      : 'off',
    remoteTunnelToken: config.remoteTunnelToken.get().trim(),
    cloudflaredPath: config.cloudflaredPath.get().trim(),
    keys,
  }
}

export interface RootEntry {
  name: string
  path: string
}

function readFirstLine(path: string): string | undefined {
  try {
    return readFileSync(path, 'utf8').split(/\r?\n/, 1)[0]?.trim()
  } catch {
    return undefined
  }
}

/** A normative linked Git worktree has a `.git` file pointing at a worktrees admin directory. */
function isLinkedGitWorktree(candidate: string): boolean {
  const marker = join(candidate, '.git')
  try {
    if (!statSync(marker).isFile()) return false
  } catch {
    return false
  }
  const line = readFirstLine(marker)
  if (line === undefined || !/^gitdir:/i.test(line)) return false
  const raw = line.slice(line.indexOf(':') + 1).trim()
  if (raw === '') return false
  try {
    const gitdir = isAbsolute(raw) ? resolve(raw) : resolve(candidate, raw)
    if (!statSync(gitdir).isDirectory()) return false
    const back = readFirstLine(join(gitdir, 'gitdir'))
    if (back === undefined || back === '') return false
    const backPath = isAbsolute(back) ? resolve(back) : resolve(gitdir, back)
    return comparablePath(canonicalPath(backPath)) === comparablePath(canonicalPath(marker))
  } catch {
    return false
  }
}

/** Same-parent normative `<boundDirName>_<Name>` linked Git worktrees only. */
export function discoverWorktrees(path: string): string[] {
  if (!isDirectory(path)) return []
  const prefix = `${basename(path)}_`
  let names: string[]
  try {
    names = readdirSync(dirname(path)).sort()
  } catch {
    return []
  }
  const found: string[] = []
  for (const name of names) {
    if (!name.startsWith(prefix)) continue
    const suffix = name.slice(prefix.length)
    if (suffix === '' || suffix.trim() !== suffix || suffix === '.' || suffix === '..') continue
    const candidate = join(dirname(path), name)
    if (!isDirectory(candidate)) continue
    if (!isLinkedGitWorktree(candidate)) continue
    found.push(candidate)
  }
  return found
}

function canonicalPath(path: string): string {
  try {
    return realpathSync(path)
  } catch {
    return normalize(path)
  }
}

function comparablePath(path: string): string {
  const normalized = normalize(path)
  return process.platform === 'win32' ? normalized.toLowerCase() : normalized
}

/** Directories a key may access for DSH sessions: its bound folders plus allowed sibling Git worktrees. */
export function allowedSessionRoots(paths: readonly string[], allowWorktrees: boolean): string[] {
  const roots: string[] = []
  const seen = new Set<string>()
  const add = (path: string): void => {
    const canonical = canonicalPath(path)
    const key = comparablePath(canonical)
    if (seen.has(key)) return
    seen.add(key)
    roots.push(canonical)
  }
  for (const raw of paths) {
    if (typeof raw !== 'string') continue
    const expanded = expandPath(raw)
    if (expanded === '' || !isDirectory(expanded)) continue
    add(expanded)
    if (allowWorktrees) {
      for (const worktree of discoverWorktrees(expanded)) add(worktree)
    }
  }
  return roots
}

/** True when the DSH session cwd is inside one of the allowed roots (or the root itself). */
export function isPathInAllowedRoots(cwd: string | undefined, roots: readonly string[]): boolean {
  if (typeof cwd !== 'string' || cwd.trim() === '') return false
  const expanded = expandPath(cwd)
  if (expanded === '') return false
  const target = comparablePath(canonicalPath(expanded))
  for (const root of roots) {
    const base = comparablePath(canonicalPath(root))
    if (target === base) return true
    const rel = relative(base, target)
    if (rel !== '' && rel !== '..' && !rel.startsWith(`..${sep}`) && !isAbsolute(rel)) return true
  }
  return false
}

/** Mirrors runtime/plugin_config.py's deterministic root alias assignment. */
export function buildRootEntries(config: ResolvedConfig): { baseRoot: string; roots: RootEntry[]; missing: string[] } {
  const ordered = [config.baseRoot, ...config.keys.flatMap(key => key.paths)].filter(item => item !== '')
  for (const key of config.keys) {
    if (!key.allowWorktrees) continue
    for (const path of key.paths) ordered.push(...discoverWorktrees(path))
  }
  const seen = new Set<string>()
  const usedNames = new Set<string>()
  const roots: RootEntry[] = []
  const missing: string[] = []
  for (const path of ordered) {
    const norm = process.platform === 'win32' ? path.toLowerCase() : path
    if (seen.has(norm)) continue
    seen.add(norm)
    if (!isDirectory(path)) {
      if (!seen.has(`warn:${norm}`)) {
        seen.add(`warn:${norm}`)
        missing.push(path)
      }
      continue
    }
    const baseName = basename(path) || path.replace(/:.*$/, '') || 'root'
    let name = baseName
    let suffix = 2
    while (usedNames.has(name)) {
      name = `${baseName}-${suffix}`
      suffix += 1
    }
    usedNames.add(name)
    roots.push({ name, path })
  }
  const baseRoot = roots.find(root => root.path === config.baseRoot)?.path ?? roots[0]?.path ?? ''
  return { baseRoot, roots, missing }
}
