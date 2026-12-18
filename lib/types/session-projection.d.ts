/** Code-mcp session projection: marks DSH subagent sessions managed by this plugin. */
import type { Context } from '@deepseek-ai/cordis';
import { z } from 'zod';
import type { Session, SessionEvent } from '@deepseek-ai/dsh-session';
import type { ProjectionHandle } from '@deepseek-ai/dsh-session-projection';
export interface CodeMcpRecord {
    agentId: string;
    taskName: string;
    state: string;
    mode: string;
    root: string;
    workspace: string;
    occupiedBy: string | null;
    pendingMessages: number;
    latestMessage: string | null;
    currentRunKind: string | null;
    updatedAt: number;
}
declare module '@deepseek-ai/dsh-session/types' {
    interface PluginRecordMap {
        'plugin:dsh-code-mcp/agent': CodeMcpRecord;
    }
}
declare module '@deepseek-ai/dsh-session-projection/types' {
    interface SessionProjectionMap {
        codeMcp: CodeMcpRecord | null;
    }
}
export declare const codeMcpProjectionDefinition: {
    key: "codeMcp";
    stateVersion: number;
    stateSchema: z.ZodNullable<z.ZodObject<{
        agentId: z.ZodString;
        taskName: z.ZodString;
        state: z.ZodString;
        mode: z.ZodString;
        root: z.ZodString;
        workspace: z.ZodString;
        occupiedBy: z.ZodNullable<z.ZodString>;
        pendingMessages: z.ZodNumber;
        latestMessage: z.ZodNullable<z.ZodString>;
        currentRunKind: z.ZodNullable<z.ZodString>;
        updatedAt: z.ZodNumber;
    }, z.core.$strict>>;
    init: () => null;
    apply: (state: CodeMcpRecord | null, event: SessionEvent) => CodeMcpRecord | null;
    wire: {
        viewSchema: z.ZodNullable<z.ZodObject<{
            agentId: z.ZodString;
            taskName: z.ZodString;
            state: z.ZodString;
            mode: z.ZodString;
            root: z.ZodString;
            workspace: z.ZodString;
            occupiedBy: z.ZodNullable<z.ZodString>;
            pendingMessages: z.ZodNumber;
            latestMessage: z.ZodNullable<z.ZodString>;
            currentRunKind: z.ZodNullable<z.ZodString>;
            updatedAt: z.ZodNumber;
        }, z.core.$strict>>;
        view: (state: CodeMcpRecord | null) => CodeMcpRecord | null;
    };
};
export declare function appendCodeMcpRecord(session: Session, record: CodeMcpRecord): void;
export declare function registerCodeMcpProjection(scope: Context): Promise<ProjectionHandle<CodeMcpRecord | null>>;
