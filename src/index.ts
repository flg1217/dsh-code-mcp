/**
 * @flg1217/dsh-code-mcp — run the code-mcp bridge inside dsh.
 *
 * The plugin owns both Python processes (server.py + host_runner.py), writes
 * the key/folder policy, exposes a settings card, and routes every code-mcp
 * subagent action to real DSH Agent sessions through DshAgentBridge.
 */

import type { Context } from '@deepseek-ai/cordis'
import type {} from '@deepseek-ai/dsh-settings'
import type {} from '@deepseek-ai/dsh-session-projection'
import { CODE_MCP_NAMESPACE, Config, readConfig } from './config.js'
import { DshAgentBridge } from './dsh-agent-bridge.js'
import { ModelCatalog } from './model-catalog.js'
import { RemoteAccessManager } from './remote-access.js'
import { codeMcpProjectionDefinition } from './session-projection.js'
import { CodeMcpServiceManager } from './service-manager.js'
import { registerCodeMcpRoutes } from './status-route.js'

export const name = 'code-mcp'
export { CODE_MCP_NAMESPACE, Config, readConfig } from './config.js'
export type { Config as CodeMcpConfig, ConfigInput, McpKeyInput, ResolvedConfig, ResolvedKey } from './config.js'
export { DshAgentBridge } from './dsh-agent-bridge.js'
export type { AgentSummary, DshBridgeInfo, SchedulerSessionSummary } from './dsh-agent-bridge.js'
export { ModelCatalog } from './model-catalog.js'
export { RemoteAccessManager, listLanAddresses } from './remote-access.js'
export type { LanAddress, RemoteStatus, TunnelStatus } from './remote-access.js'
export { CodeMcpServiceManager, resolvePython } from './service-manager.js'
export type { RuntimeStatus } from './service-manager.js'
export { codeMcpProjectionDefinition } from './session-projection.js'
export type { CodeMcpRecord } from './session-projection.js'

export function apply(ctx: Context, config: Config): void {
  ctx.inject(['settings'], (child) => {
    child.effect(() => child.settings.configure({ auto: false }, ctx.fiber))
  })

  const read = () => readConfig(config)
  const agentBridge = new DshAgentBridge(ctx, read)
  const modelCatalog = new ModelCatalog(ctx)
  const remoteManager = new RemoteAccessManager(ctx, read)
  const manager = new CodeMcpServiceManager(ctx, read, {
    ensureStarted: () => agentBridge.ensureStarted(),
    summaries: () => agentBridge.agentSummaries(),
    validateKeySchedulerSession: key => agentBridge.validateKeySchedulerSession(key),
  }, () => remoteManager.getStatus())
  let debounce: NodeJS.Timeout | undefined

  const scheduleSync = (): void => {
    if (debounce !== undefined) clearTimeout(debounce)
    debounce = setTimeout(() => {
      debounce = undefined
      void manager.sync()
      void remoteManager.sync()
    }, 450)
    debounce.unref?.()
  }

  ctx.effect(() => {
    void manager.sync()
    void remoteManager.sync()
    return () => {
      if (debounce !== undefined) clearTimeout(debounce)
      void manager.dispose()
      void agentBridge.dispose()
      void remoteManager.dispose()
    }
  }, 'code-mcp: runtime')

  ctx.on('settings/document-updated', (ns: string) => {
    if (ns === CODE_MCP_NAMESPACE) scheduleSync()
  })

  ctx.effect(() => registerCodeMcpRoutes(ctx, manager, modelCatalog, read, agentBridge), 'code-mcp: routes')

  ctx.inject(['llm', 'agentDefaultModel'], (child) => {
    child.effect(() => {
      modelCatalog.setScope(child)
      return () => modelCatalog.clearScope(child)
    }, 'code-mcp: model catalog')
  })

  ctx.inject(['sessionController', 'sessionQuery', 'agents', 'sessions', 'workspaceRegistry', 'sessionTitle', 'llm', 'permissionPresets'], (child) => {
    child.effect(() => {
      agentBridge.setScope(child)
      return () => agentBridge.clearScope(child)
    }, 'code-mcp: dsh agent bridge')
  })

  ctx.inject(['sessionProjections'], (child) => {
    child.effect(() => {
      let disposed = false
      let handle: { dispose(): Promise<void> } | undefined
      void child.sessionProjections.register(codeMcpProjectionDefinition).then((registered) => {
        if (disposed) {
          void registered.dispose()
          return
        }
        handle = registered
      }).catch((error: unknown) => {
        ctx.logger.warn(`dsh-code-mcp: projection registration failed: ${String(error)}`)
      })
      return () => {
        disposed = true
        void handle?.dispose()
        handle = undefined
      }
    }, 'code-mcp: projection')
  })
}
