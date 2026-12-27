/**
 * Configuration schema and path policy helpers for @flg1217/dsh-code-mcp.
 *
 * All editable fields are volatile so the settings card updates the running
 * plugin live; the service manager then writes a runtime JSON snapshot for the
 * bundled Python processes (server.py + host_runner.py).
 */
import type { Volatile } from '@deepseek-ai/cordis';
import z from '@deepseek-ai/schemastery';
export declare const CODE_MCP_NAMESPACE = "code-mcp";
export declare const DEFAULT_PORT = 8932;
export interface McpKeyInput {
    id?: string;
    name?: string;
    token?: string;
    hint?: string;
    paths?: string[];
    allowWorktrees?: boolean;
    schedulerSessionId?: string;
}
export interface RemoteTestServiceInput {
    name?: string;
    hostname: string;
    localPort: number;
    apiPort?: number;
}
export interface RemoteTestServiceResolved {
    name: string;
    hostname: string;
    localPort: number;
    apiPort: number;
}
export interface ConfigInput {
    remoteTestServices?: RemoteTestServiceInput[];
    remoteTestProxyPort?: number;
    enabled?: boolean;
    autoStart?: boolean;
    subagentEnabled?: boolean;
    host?: string;
    port?: number;
    publicBase?: string;
    pythonPath?: string;
    stateDir?: string;
    commandConfigPath?: string;
    baseRoot?: string;
    subagentProvider?: string;
    subagentModel?: string;
    subagentReasoningEffort?: string;
    remoteLanEnabled?: boolean;
    remotePort?: number;
    remoteTunnelMode?: 'off' | 'quick' | 'token';
    remoteTunnelToken?: string;
    cloudflaredPath?: string;
    keys?: McpKeyInput[];
}
export interface Config {
    remoteTestServices: Volatile<RemoteTestServiceInput[]>;
    remoteTestProxyPort: Volatile<number>;
    enabled: Volatile<boolean>;
    autoStart: Volatile<boolean>;
    subagentEnabled: Volatile<boolean>;
    host: Volatile<string>;
    port: Volatile<number>;
    publicBase: Volatile<string>;
    pythonPath: Volatile<string>;
    stateDir: Volatile<string>;
    commandConfigPath: Volatile<string>;
    baseRoot: Volatile<string>;
    subagentProvider: Volatile<string>;
    subagentModel: Volatile<string>;
    subagentReasoningEffort: Volatile<string>;
    remoteLanEnabled: Volatile<boolean>;
    remotePort: Volatile<number>;
    remoteTunnelMode: Volatile<'off' | 'quick' | 'token'>;
    remoteTunnelToken: Volatile<string>;
    cloudflaredPath: Volatile<string>;
    keys: Volatile<McpKeyInput[]>;
}
export declare const Config: z<ConfigInput, Config>;
export interface ResolvedKey {
    id: string;
    name: string;
    token: string;
    hint: string;
    paths: string[];
    allowWorktrees: boolean;
    schedulerSessionId: string;
}
export interface ResolvedConfig {
    remoteTestServices: RemoteTestServiceResolved[];
    remoteTestProxyPort: number;
    enabled: boolean;
    autoStart: boolean;
    subagentEnabled: boolean;
    host: string;
    port: number;
    publicBase: string;
    pythonPath: string;
    stateDir: string;
    commandConfigPath: string;
    baseRoot: string;
    subagentProvider: string;
    subagentModel: string;
    subagentReasoningEffort: string;
    remoteLanEnabled: boolean;
    remotePort: number;
    remoteTunnelMode: 'off' | 'quick' | 'token';
    remoteTunnelToken: string;
    cloudflaredPath: string;
    keys: ResolvedKey[];
}
export declare function expandPath(raw: string, base?: string): string;
export declare function isDirectory(path: string): boolean;
export declare function readConfig(config: Config): ResolvedConfig;
export interface RootEntry {
    name: string;
    path: string;
}
/** Same-parent normative `<boundDirName>_<Name>` linked Git worktrees only. */
export declare function discoverWorktrees(path: string): string[];
/** Directories a key may access for DSH sessions: its bound folders plus allowed sibling Git worktrees. */
export declare function allowedSessionRoots(paths: readonly string[], allowWorktrees: boolean): string[];
/** True when the DSH session cwd is inside one of the allowed roots (or the root itself). */
export declare function isPathInAllowedRoots(cwd: string | undefined, roots: readonly string[]): boolean;
/** Mirrors runtime/plugin_config.py's deterministic root alias assignment. */
export declare function buildRootEntries(config: ResolvedConfig): {
    baseRoot: string;
    roots: RootEntry[];
    missing: string[];
};
