/**
 * Same-origin status/control routes for the code-mcp settings card.
 * GET  /api/code-mcp/status   -> runtime health, key/agent counts, log tails
 * POST /api/code-mcp/action   -> { action: 'start' | 'stop' | 'restart' }
 * GET  /api/code-mcp/key      -> copy one saved key token (same-origin only)
 *
 * Trust fencing mirrors the official /api gateway (Host allow-list + same-origin
 * browser markers); these routes are not an authentication boundary.
 */
import type { Context } from '@deepseek-ai/cordis';
import type { ModelCatalog } from './model-catalog.js';
import type { CodeMcpServiceManager } from './service-manager.js';
import type { ResolvedConfig } from './config.js';
export declare function registerCodeMcpRoutes(ctx: Context, manager: CodeMcpServiceManager, modelCatalog?: ModelCatalog, readConfig?: () => ResolvedConfig): () => void;
