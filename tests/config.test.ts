import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterAll, describe, expect, it } from 'vitest'
import { allowedSessionRoots, buildRootEntries, expandPath, isPathInAllowedRoots, readConfig, type Config } from '../src/config.js'

const temp = mkdtempSync(join(tmpdir(), 'dsh-code-mcp-config-'))
const first = join(temp, 'a', 'project')
const second = join(temp, 'b', 'project')
const other = join(temp, 'other')
for (const dir of [first, second, other]) mkdirSync(dir, { recursive: true })
const firstWorktree = join(temp, 'a', 'project_wt')
const secondWorktree = join(temp, 'b', 'project_wt')
function makeLinkedWorktree(dir: string, adminName: string): void {
  mkdirSync(dir, { recursive: true })
  const admin = join(dirname(dir), '.git', 'worktrees', adminName)
  mkdirSync(admin, { recursive: true })
  const marker = join(dir, '.git')
  writeFileSync(marker, `gitdir: ${admin}\n`)
  writeFileSync(join(admin, 'gitdir'), `${marker}\n`)
}
makeLinkedWorktree(firstWorktree, 'wt-a')
makeLinkedWorktree(secondWorktree, 'wt-b')
// Non-normative siblings and lookalikes that only carry a .git directory or a broken .git file.
const notAWorktree = join(temp, 'a', 'project_bad')
mkdirSync(join(notAWorktree, '.git'), { recursive: true })
const fakeWorktree = join(temp, 'a', 'project_fake')
mkdirSync(fakeWorktree, { recursive: true })
writeFileSync(join(fakeWorktree, '.git'), 'gitdir: ../missing-admin-dir\n')
const emptySuffix = join(temp, 'a', 'project_')
mkdirSync(emptySuffix, { recursive: true })

afterAll(() => { rmSync(temp, { recursive: true, force: true }) })

function volatile<T>(value: T) {
  return { get: () => value } as never
}

function fakeConfig(overrides: Record<string, unknown> = {}): Config {
  const base = {
    remoteTestServices: [],
    remoteTestProxyPort: 8935,
    enabled: true,
    autoStart: true,
    subagentEnabled: true,
    host: '127.0.0.1',
    port: 8932,
    publicBase: '',
    pythonPath: '',
    stateDir: '',
    commandConfigPath: '',
    baseRoot: '',
    subagentProvider: '',
    subagentModel: '',
    subagentReasoningEffort: '',
    remoteLanEnabled: false,
    remotePort: 8942,
    remoteTunnelMode: 'off',
    remoteTunnelToken: '',
    cloudflaredPath: '',
    keys: [],
    ...overrides,
  }
  const result: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(base)) result[key] = volatile(value)
  return result as unknown as Config
}

describe('config helpers', () => {
  it('expands ~ and keeps absolute paths normalized', () => {
    expect(expandPath('')).toBe('')
    expect(expandPath('~').length).toBeGreaterThan(1)
    expect(expandPath(first)).toBe(first)
  })

  it('resolves command config from stateDir by default and supports relative paths', () => {
    const withDefault = readConfig(fakeConfig({ stateDir: temp }))
    expect(withDefault.commandConfigPath).toBe(join(temp, 'commands.json'))
    const custom = readConfig(fakeConfig({ stateDir: temp, commandConfigPath: 'extensions/commands.json' }))
    expect(custom.commandConfigPath).toBe(join(temp, 'extensions', 'commands.json'))
  })

  it('keeps unique root aliases when basenames collide', () => {
    const resolved = readConfig(fakeConfig({
      baseRoot: first,
      keys: [
        { id: 'k1', name: 'one', token: 't1', paths: [first, other], allowWorktrees: false },
        { id: 'k2', name: 'two', token: 't2', paths: [second], allowWorktrees: false },
      ],
    }))
    const roots = buildRootEntries(resolved)
    expect(roots.baseRoot).toBe(first)
    expect(roots.roots.map(root => root.name)).toEqual(['project', 'other', 'project-2'])
    expect(roots.missing).toEqual([])
  })

  it('reports missing bound folders and skips tokenless keys', () => {
    const missing = join(temp, 'does-not-exist')
    const resolved = readConfig(fakeConfig({
      keys: [
        { id: 'no-token', name: 'bad', token: '', paths: [first], allowWorktrees: false },
        { id: 'with-missing', name: 'ok', token: 't', paths: [first, missing], allowWorktrees: false },
      ],
    }))
    const roots = buildRootEntries(resolved)
    expect(roots.missing).toEqual([missing])
    expect(roots.roots.map(root => root.name)).toEqual(['project'])
  })

  it('includes sibling git worktrees by default and honors per-key opt-out', () => {
    const resolved = readConfig(fakeConfig({
      keys: [
        { id: 'k1', name: 'default-worktrees', token: 't1', paths: [first] },
        { id: 'k2', name: 'no-worktrees', token: 't2', paths: [second], allowWorktrees: false },
      ],
    }))
    expect(resolved.keys[0]!.allowWorktrees).toBe(true)
    expect(resolved.keys[1]!.allowWorktrees).toBe(false)
    const roots = buildRootEntries(resolved)
    const paths = roots.roots.map(root => root.path)
    expect(paths).toContain(first)
    expect(paths).toContain(firstWorktree)
    expect(paths).toContain(second)
    expect(paths).not.toContain(secondWorktree)
    expect(paths).not.toContain(notAWorktree)
    expect(paths).not.toContain(fakeWorktree)
    expect(paths).not.toContain(emptySuffix)
  })

  it('resolves the global subagent switch and trims the per-key scheduler session', () => {
    const resolved = readConfig(fakeConfig({
      keys: [
        { id: 'k1', name: 'feedback', token: 't1', paths: [first], allowWorktrees: false, schedulerSessionId: ' session-abc ' },
        { id: 'k2', name: 'defaults', token: 't2', paths: [second], allowWorktrees: false },
      ],
    }))
    expect(resolved.subagentEnabled).toBe(true)
    expect(resolved.keys[0]).toMatchObject({ schedulerSessionId: 'session-abc' })
    expect(resolved.keys[1]).toMatchObject({ schedulerSessionId: '' })
    expect('subagentEnabled' in resolved.keys[0]!).toBe(false)
    const disabled = readConfig(fakeConfig({ subagentEnabled: false, keys: [] }))
    expect(disabled.subagentEnabled).toBe(false)
  })

  it('scopes session cwd to bound folders and allowed sibling worktrees only', () => {
    const withWorktrees = allowedSessionRoots([first], true)
    const withoutWorktrees = allowedSessionRoots([first], false)
    expect(isPathInAllowedRoots(first, withWorktrees)).toBe(true)
    expect(isPathInAllowedRoots(join(first, 'src', 'nested'), withWorktrees)).toBe(true)
    expect(isPathInAllowedRoots(firstWorktree, withWorktrees)).toBe(true)
    expect(isPathInAllowedRoots(firstWorktree, withoutWorktrees)).toBe(false)
    expect(isPathInAllowedRoots(second, withWorktrees)).toBe(false)
    expect(isPathInAllowedRoots(other, withWorktrees)).toBe(false)
    expect(isPathInAllowedRoots(undefined, withWorktrees)).toBe(false)
  })
})
