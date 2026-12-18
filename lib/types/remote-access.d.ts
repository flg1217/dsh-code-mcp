/**
 * Remote access for the code-mcp MCP endpoint.
 *
 * Mirrors dsh-bridge's remote-access approach (physical-network LAN URL
 * discovery, loopback reverse proxy, Cloudflare quick/named tunnel) while the
 * upstream code-mcp server stays bound to 127.0.0.1. The proxy exposes /mcp,
 * /shots/*.png, a minimal /healthz and the OAuth 2.1 discovery/authorization
 * endpoints (the authorize page requires a bound code-mcp key); the root page
 * and internal APIs stay local.
 */
import type { Context } from '@deepseek-ai/cordis';
import { type ResolvedConfig } from './config.js';
export interface LanAddress {
    name: string;
    label: string;
    address: string;
    isVirtual: boolean;
    recommended: boolean;
    endpoint: string;
}
export interface TunnelStatus {
    mode: 'off' | 'quick' | 'token';
    running: boolean;
    state: 'idle' | 'starting' | 'ready' | 'reconnecting' | 'error';
    url: string | null;
    endpoint: string | null;
    error: string | null;
    binary: string | null;
    tokenConfigured: boolean;
    logs: string[];
}
export interface RemoteStatus {
    enabled: boolean;
    lanEnabled: boolean;
    proxyRunning: boolean;
    bindHost: string | null;
    proxyPort: number;
    upstreamPort: number;
    error: string | null;
    warnings: string[];
    lanUrls: LanAddress[];
    recommendedLanEndpoint: string | null;
    tunnel: TunnelStatus;
}
/** List IPv4 LAN addresses with physical adapters and private ranges ranked first. */
export declare function listLanAddresses(port: number): LanAddress[];
export declare class RemoteAccessManager {
    private readonly ctx;
    private readonly readConfig;
    private readonly proxy;
    private readonly tunnel;
    private error;
    private stopped;
    private queue;
    constructor(ctx: Context, readConfig: () => ResolvedConfig);
    sync(): Promise<void>;
    private syncNow;
    getStatus(): RemoteStatus;
    dispose(): Promise<void>;
}
