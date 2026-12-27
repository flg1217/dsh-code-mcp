/**
 * Owns the bundled Python runtime (server.py + host_runner.py) for the plugin.
 *
 * The manager writes one runtime config JSON, starts both processes with a
 * private state directory and callback port, and watches their health. Agent
 * tools are handled by DshAgentBridge inside the DSH host process.
 */
import type { Context } from '@deepseek-ai/cordis';
import { type ResolvedConfig, type ResolvedKey } from './config.js';
import type { AgentSummary, DshBridgeInfo } from './dsh-agent-bridge.js';
import type { RemoteStatus } from './remote-access.js';
export type { AgentSummary } from './dsh-agent-bridge.js';
export declare const RUNTIME_DIR: string;
export interface RuntimeStatus {
    enabled: boolean;
    desiredRunning: boolean;
    running: boolean;
    starting: boolean;
    endpoint: string;
    host: string;
    port: number;
    stateDir: string;
    python: string;
    server: {
        running: boolean;
        pid: number | null;
        healthy: boolean;
    };
    runner: {
        running: boolean;
        pid: number | null;
        online: boolean;
    };
    agents: AgentSummary[];
    agentCount: number;
    keys: number;
    warnings: string[];
    error: string | null;
    logs: {
        server: string[];
        runner: string[];
    };
    remote: RemoteStatus | null;
    updatedAt: number;
}
export declare function resolvePython(preferred: string): string;
export declare class CodeMcpServiceManager {
    private readonly ctx;
    private readonly readConfig;
    private readonly bridge?;
    private readonly remote?;
    private serverProc;
    private runnerProc;
    private testProxyProc;
    private desiredRunning;
    private starting;
    private disposed;
    private stopping;
    private lastError;
    private lastConfigJson;
    private lastStateDir;
    private health;
    private readonly logBuffers;
    private readonly logPaths;
    private pollTimer;
    private queue;
    private callbackPortCache;
    constructor(ctx: Context, readConfig: () => ResolvedConfig, bridge?: {
        ensureStarted: () => Promise<DshBridgeInfo>;
        summaries: () => AgentSummary[];
        validateKeySchedulerSession?: (key: Pick<ResolvedKey, "schedulerSessionId" | "paths" | "allowWorktrees">) => Promise<{
            ok: boolean;
            error?: string;
        }>;
    } | undefined, remote?: (() => RemoteStatus) | undefined);
    /** Serialize config syncs so rapid settings writes restart the runtime once. */
    sync(): Promise<void>;
    private syncNow;
    action(action: 'start' | 'stop' | 'restart'): Promise<void>;
    private enqueue;
    private ensureLogPaths;
    private runtimeConfigOf;
    private appendLog;
    private attachLogs;
    private isAlive;
    private startNow;
    private waitHealthy;
    private startTestProxy;
    private stopNow;
    private restartNow;
    private startPolling;
    private stopPolling;
    private pollOnce;
    private fetchHealth;
    refreshStatus(): Promise<RuntimeStatus>;
    getStatus(): RuntimeStatus;
    private statusOf;
    agentSummaries(): AgentSummary[];
    dispose(): Promise<void>;
}
