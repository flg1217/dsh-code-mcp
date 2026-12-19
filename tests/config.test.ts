import { mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterAll, describe, expect, it } from 'vitest'
import { buildRootEntries, expandPath, readConfig, type Config } from '../src/config.js'

const temp = mkdtempSync(join(tmpdir(), 'dsh-code-mcp-config-'))
const first = join(temp, 'a', 'project')
const second = join(temp, 'b', 'project')
const other = join(temp, 'other')
for (const dir of [first, second, other]) mkdirSync(dir, { recursive: true })
const firstWorktree = join(temp, 'a', 'project_wt')
const secondWorktree = join(temp, 'b', 'project_wt')
for (const dir of [firstWorktree, secondWorktree]) {
  mkdirSync(join(dir, '.git'), { recursive: true })
}

afterAll(() => { rmSync(temp, { recursive: true, force: true }) })

function volatile<T>(value: T) {
  return { get: () => value } as never
}

function fakeConfig(overrides: Record<string, unknown> = {}): Config {
  const base = {
    enabled: true,
    autoStart: true,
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
  })
})
