/**
 * DSH-backed implementation of the code-mcp agent tools.
 *
 * The MCP server's spawn_agent / list_agents / wait_agent / send_message /
 * followup_task / interrupt_agent actions are forwarded here over a private
 * loopback HTTP endpoint. Every code-mcp subagent is a real DSH Agent session
 * (visible in the DSH session list, running with the configured DSH provider,
 * model and reasoning effort) instead of a Codex app-server thread.
 */
import type { Context } from '@deepseek-ai/cordis';
import { type ResolvedConfig, type ResolvedKey } from './config.js';
export interface AgentSummary {
    agentId: string;
    taskName: string;
    state: string;
    mode: string;
    root: string;
    workspace: string;
    currentRunId: string | null;
    currentRunKind: string | null;
    occupiedBy: string | null;
    pendingMessages: number;
    latestMessage: string | null;
    sessionId: string;
    createdAt: number;
    updatedAt: number;
}
export interface DshBridgeInfo {
    url: string;
    token: string;
}
export interface SchedulerSessionSummary {
    sessionId: string;
    title: string;
    updatedAt: number;
    running: boolean;
}
export declare class DshAgentBridge {
    private readonly ctx;
    private readonly readConfig;
    private scope;
    private server;
    private url;
    private token;
    private readonly agents;
    private readonly runs;
    private readonly settled;
    private readonly dedup;
    private readonly pumping;
    private loadedStateDir;
    private disposed;
    constructor(ctx: Context, readConfig: () => ResolvedConfig);
    setScope(scope: Context): void;
    clearScope(scope: Context): void;
    /** Start the private loopback action endpoint used by server.py. */
    ensureStarted(): Promise<DshBridgeInfo>;
    private ensureLoaded;
    private save;
    private handleHttp;
    private requireScope;
    private dedupKey;
    private rememberDedup;
    private handleAction;
    private requireText;
    /** Deliver direct user-facing feedback through the key's configured DSH scheduler main session (the user conversation). */
    private sendToolCallFeedback;
    private archivedSessionIds;
    /** List selectable DSH scheduler sessions whose cwd is inside this key's allowed directories. */
    listSchedulerSessions(paths: readonly string[], allowWorktrees: boolean): Promise<SchedulerSessionSummary[]>;
    /** Validate that a scheduler session is still selectable inside the key's current directory scope. */
    validateSchedulerSession(sessionId: string, paths: readonly string[], allowWorktrees: boolean): Promise<{
        ok: boolean;
        error?: string;
    }>;
    validateKeySchedulerSession(key: Pick<ResolvedKey, 'schedulerSessionId' | 'paths' | 'allowWorktrees'>): Promise<{
        ok: boolean;
        error?: string;
    }>;
    private resolveSchedulerAgent;
    private resolveRoot;
    private modelSelectionOf;
    private spawnAgent;
    private steerAgent;
    private enqueueFollowup;
    private interruptAgent;
    private liveSessionOf;
    private ensureLiveAgent;
    private appendRecord;
    private recordOf;
    private launchRun;
    /** code-mcp subagents have no approval UI, so never leave them on an ask-policy preset. */
    private ensureFullAccess;
    private watchRun;
    private pumpQueue;
    private agentState;
    private agentView;
    private runView;
    private getRuns;
    private addParentMessage;
    private listParentMessages;
    private ackParentMessages;
    agentSummaries(): AgentSummary[];
    dispose(): Promise<void>;
}
