import { mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import type { ResolvedConfig } from '../src/config.js'
import { CodeMcpServiceManager } from '../src/service-manager.js'

function makeConfig(temp: string, project: string): ResolvedConfig {
  return {
    remoteTestServices: [],
    remoteTestProxyPort: 8935,
    enabled: true,
    autoStart: true,
    subagentEnabled: false,
    host: '127.0.0.1',
    port: 18950,
    publicBase: '',
    pythonPath: '',
    stateDir: temp,
    baseRoot: project,
    subagentProvider: '',
    subagentModel: '',
    subagentReasoningEffort: '',
    remoteLanEnabled: false,
    remotePort: 8942,
    remoteTunnelMode: 'off',
    remoteTunnelToken: '',
    cloudflaredPath: '',
    keys: [
      { id: 'valid-key', name: 'valid-key', token: 't1', hint: 't1', paths: [project], allowWorktrees: false, schedulerSessionId: 'session-valid' },
      { id: 'invalid-key', name: 'invalid-key', token: 't2', hint: 't2', paths: [project], allowWorktrees: false, schedulerSessionId: 'session-outside' },
      { id: 'empty-key', name: 'empty-key', token: 't3', hint: 't3', paths: [project], allowWorktrees: false, schedulerSessionId: '' },
    ],
  }
}

type RuntimeConfigOf = (config: ResolvedConfig) => Promise<{ subagentEnabled?: boolean; keys: Array<Record<string, unknown>> }>

describe('CodeMcpServiceManager scheduler session snapshot', () => {
  it('serializes the global subagent switch and drops scheduler targets that are outside the key scope', async () => {
    const temp = mkdtempSync(join(tmpdir(), 'dsh-code-mcp-manager-'))
    const project = join(temp, 'project')
    mkdirSync(project, { recursive: true })
    const warnings: string[] = []
    try {
      const config = makeConfig(temp, project)
      const manager = new CodeMcpServiceManager(
        { logger: { warn: (message: string) => warnings.push(message) } } as never,
        () => config,
        {
          ensureStarted: async () => ({ url: 'http://127.0.0.1:1', token: 'bridge-token' }),
          summaries: () => [],
          validateKeySchedulerSession: async (key) => key.schedulerSessionId === 'session-valid'
            ? { ok: true }
            : { ok: false, error: '不在允许的目录范围内' },
        },
      )
      const runtime = await (manager as unknown as { runtimeConfigOf: RuntimeConfigOf }).runtimeConfigOf(config)
      expect(runtime.subagentEnabled).toBe(false)
      expect(runtime.keys.map(key => key.schedulerSessionId)).toEqual(['session-valid', '', ''])
      expect(runtime.keys.every(key => !('subagentEnabled' in key))).toBe(true)
      expect(warnings.some(message => message.includes('invalid-key') && message.includes('不在允许的目录范围内'))).toBe(true)
    } finally {
      rmSync(temp, { recursive: true, force: true })
    }
  })

  it('keeps the configured scheduler when DSH session listing is not ready yet', async () => {
    const temp = mkdtempSync(join(tmpdir(), 'dsh-code-mcp-manager-'))
    const project = join(temp, 'project')
    mkdirSync(project, { recursive: true })
    const warnings: string[] = []
    try {
      const config = makeConfig(temp, project)
      const manager = new CodeMcpServiceManager(
        { logger: { warn: (message: string) => warnings.push(message) } } as never,
        () => config,
        {
          ensureStarted: async () => ({ url: 'http://127.0.0.1:1', token: 'bridge-token' }),
          summaries: () => [],
          validateKeySchedulerSession: async () => { throw new Error('DSH 子代理服务尚未就绪') },
        },
      )
      const runtime = await (manager as unknown as { runtimeConfigOf: RuntimeConfigOf }).runtimeConfigOf(config)
      expect(runtime.keys.map(key => key.schedulerSessionId)).toEqual(['session-valid', 'session-outside', ''])
      expect(warnings.some(message => message.includes('暂时无法校验') && message.includes('尚未就绪'))).toBe(true)
    } finally {
      rmSync(temp, { recursive: true, force: true })
    }
  })
})
