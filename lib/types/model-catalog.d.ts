/** Dynamic provider / model / reasoning-effort catalog backed by the live DSH LLM service. */
import type { Context } from '@deepseek-ai/cordis';
export interface CatalogProvider {
    id: string;
    name: string;
    default?: boolean;
}
export interface CatalogDefault {
    provider: string;
    model: string;
    reasoningEffort?: string;
}
export interface CatalogModel {
    id: string;
    name: string;
    description?: string;
    default?: boolean;
}
export interface CatalogEffort {
    id: string;
    name: string;
    description?: string;
}
export declare class ModelCatalog {
    private readonly ctx;
    private scope;
    constructor(ctx: Context);
    setScope(scope: Context): void;
    clearScope(scope: Context): void;
    private requireScope;
    private defaultSelection;
    providers(): Promise<{
        providers: CatalogProvider[];
        default: CatalogDefault | null;
        error?: string;
    }>;
    models(provider: string): Promise<{
        models: CatalogModel[];
        error?: string;
    }>;
    reasoning(provider: string, model: string): Promise<{
        efforts: CatalogEffort[];
        defaultEffort: string | null;
        error?: string;
    }>;
}
