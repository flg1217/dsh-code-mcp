/** Code-mcp session projection: marks DSH subagent sessions managed by this plugin. */
import { z } from 'zod';
import { appendPluginRecord } from '@deepseek-ai/dsh-session-store';
const recordSchema = z.object({
    agentId: z.string(),
    taskName: z.string(),
    state: z.string(),
    mode: z.string(),
    root: z.string(),
    workspace: z.string(),
    occupiedBy: z.string().nullable(),
    pendingMessages: z.number(),
    latestMessage: z.string().nullable(),
    currentRunKind: z.string().nullable(),
    updatedAt: z.number(),
}).strict();
export const codeMcpProjectionDefinition = {
    key: 'codeMcp',
    stateVersion: 1,
    stateSchema: recordSchema.nullable(),
    init: () => null,
    apply: (state, event) => {
        if (event.type !== 'plugin:dsh-code-mcp/agent')
            return state;
        return { ...event.data };
    },
    wire: {
        viewSchema: recordSchema.nullable(),
        view: (state) => state,
    },
};
export function appendCodeMcpRecord(session, record) {
    appendPluginRecord(session, 'plugin:dsh-code-mcp/agent', { ...record });
}
export async function registerCodeMcpProjection(scope) {
    return await scope.sessionProjections.register(codeMcpProjectionDefinition);
}
