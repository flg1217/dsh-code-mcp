/** Code-mcp session projection: marks DSH subagent sessions managed by this plugin. */

import type { Context } from '@deepseek-ai/cordis'
import { z } from 'zod'
import type { Session, SessionEvent } from '@deepseek-ai/dsh-session'
import type {} from '@deepseek-ai/dsh-session-projection'
import type { ProjectionDefinition, ProjectionHandle } from '@deepseek-ai/dsh-session-projection'
import type {} from '@deepseek-ai/dsh-session-projection/types'
import { appendPluginRecord } from '@deepseek-ai/dsh-session-store'

export interface CodeMcpRecord {
  agentId: string
  taskName: string
  state: string
  mode: string
  root: string
  workspace: string
  occupiedBy: string | null
  pendingMessages: number
  latestMessage: string | null
  currentRunKind: string | null
  updatedAt: number
}

declare module '@deepseek-ai/dsh-session/types' {
  interface PluginRecordMap {
    'plugin:dsh-code-mcp/agent': CodeMcpRecord
  }
}

declare module '@deepseek-ai/dsh-session-projection/types' {
  interface SessionProjectionMap {
    codeMcp: CodeMcpRecord | null
  }
}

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
}).strict()

export const codeMcpProjectionDefinition = {
  key: 'codeMcp',
  stateVersion: 1,
  stateSchema: recordSchema.nullable(),
  init: () => null,
  apply: (state: CodeMcpRecord | null, event: SessionEvent): CodeMcpRecord | null => {
    if ((event.type as string) !== 'plugin:dsh-code-mcp/agent') return state
    return { ...(event.data as CodeMcpRecord) }
  },
  wire: {
    viewSchema: recordSchema.nullable(),
    view: (state: CodeMcpRecord | null) => state,
  },
} satisfies ProjectionDefinition<'codeMcp', CodeMcpRecord | null>

export function appendCodeMcpRecord(session: Session, record: CodeMcpRecord): void {
  appendPluginRecord(session, 'plugin:dsh-code-mcp/agent', { ...record })
}

export async function registerCodeMcpProjection(scope: Context): Promise<ProjectionHandle<CodeMcpRecord | null>> {
  return await scope.sessionProjections.register(codeMcpProjectionDefinition)
}
