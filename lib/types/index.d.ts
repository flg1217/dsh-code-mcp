/**
 * @flg1217/dsh-code-mcp — run the code-mcp bridge inside dsh.
 *
 * The plugin owns both Python processes (server.py + host_runner.py), writes
 * the key/folder policy, exposes a settings card, and routes every code-mcp
 * subagent action to real DSH Agent sessions through DshAgentBridge.
 */
import type { Context } from '@deepseek-ai/cordis';
import { Config } from './config.js';
export declare const name = "code-mcp";
export { CODE_MCP_NAMESPACE, Config, readConfig } from './config.js';
export type { Config as CodeMcpConfig, ConfigInput, McpKeyInput, ResolvedConfig, ResolvedKey } from './config.js';
export { DshAgentBridge } from './dsh-agent-bridge.js';
export type { AgentSummary, DshBridgeInfo, SchedulerSessionSummary } from './dsh-agent-bridge.js';
export { ModelCatalog } from './model-catalog.js';
export { RemoteAccessManager, listLanAddresses } from './remote-access.js';
export type { LanAddress, RemoteStatus, TunnelStatus } from './remote-access.js';
export { CodeMcpServiceManager, resolvePython } from './service-manager.js';
export type { RuntimeStatus } from './service-manager.js';
export { codeMcpProjectionDefinition } from './session-projection.js';
export type { CodeMcpRecord } from './session-projection.js';
export declare function apply(ctx: Context, config: Config): void;
