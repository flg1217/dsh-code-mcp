/** Dynamic provider / model / reasoning-effort catalog backed by the live DSH LLM service. */
export class ModelCatalog {
    ctx;
    scope;
    constructor(ctx) {
        this.ctx = ctx;
    }
    setScope(scope) {
        this.scope = scope;
    }
    clearScope(scope) {
        if (this.scope === scope)
            this.scope = undefined;
    }
    requireScope() {
        if (this.scope === undefined)
            throw new Error('DSH 模型目录尚未就绪');
        return this.scope;
    }
    defaultSelection(scope) {
        const defaults = scope.get('agentDefaultModel');
        const selection = defaults?.currentSelection?.();
        if (selection === undefined || typeof selection.provider !== 'string' || typeof selection.model !== 'string'
            || selection.provider === '' || selection.model === '')
            return null;
        return {
            provider: selection.provider,
            model: selection.model,
            ...typeof selection.reasoningEffort === 'string' && selection.reasoningEffort !== ''
                ? { reasoningEffort: selection.reasoningEffort }
                : {},
        };
    }
    async providers() {
        let scope;
        try {
            scope = this.requireScope();
        }
        catch (error) {
            return { providers: [], default: null, error: error instanceof Error ? error.message : String(error) };
        }
        const llm = scope.get('llm');
        if (llm?.listProviders === undefined) {
            return { providers: [], default: null, error: 'DSH LLM 服务不可用' };
        }
        const defaultSelection = this.defaultSelection(scope);
        const seen = new Set();
        const providers = [];
        for (const entry of llm.listProviders() ?? []) {
            if (typeof entry?.id !== 'string' || entry.id === '' || seen.has(entry.id))
                continue;
            seen.add(entry.id);
            providers.push({
                id: entry.id,
                name: typeof entry.name === 'string' && entry.name !== '' ? entry.name : entry.id,
                ...defaultSelection?.provider === entry.id ? { default: true } : {},
            });
        }
        if (defaultSelection !== null && !seen.has(defaultSelection.provider)) {
            providers.unshift({ id: defaultSelection.provider, name: defaultSelection.provider, default: true });
        }
        return { providers, default: defaultSelection };
    }
    async models(provider) {
        const name = provider.trim();
        if (name === '')
            return { models: [], error: '缺少 provider' };
        let scope;
        try {
            scope = this.requireScope();
        }
        catch (error) {
            return { models: [], error: error instanceof Error ? error.message : String(error) };
        }
        const llm = scope.get('llm');
        if (llm?.listModels === undefined)
            return { models: [], error: 'DSH LLM 服务不可用' };
        try {
            const defaultSelection = this.defaultSelection(scope);
            const seen = new Set();
            const models = [];
            for (const model of await llm.listModels(name)) {
                if (typeof model?.id !== 'string' || model.id === '' || seen.has(model.id))
                    continue;
                seen.add(model.id);
                models.push({
                    id: model.id,
                    name: typeof model.name === 'string' && model.name !== '' ? model.name : model.id,
                    ...typeof model.description === 'string' && model.description !== '' ? { description: model.description } : {},
                    ...defaultSelection?.provider === name && defaultSelection.model === model.id ? { default: true } : {},
                });
            }
            return { models };
        }
        catch (error) {
            return { models: [], error: error instanceof Error ? error.message : String(error) };
        }
    }
    async reasoning(provider, model) {
        const providerId = provider.trim();
        const modelId = model.trim();
        if (providerId === '' || modelId === '')
            return { efforts: [], defaultEffort: null, error: '缺少 provider 或 model' };
        let scope;
        try {
            scope = this.requireScope();
        }
        catch (error) {
            return { efforts: [], defaultEffort: null, error: error instanceof Error ? error.message : String(error) };
        }
        const llm = scope.get('llm');
        if (llm?.resolveModelInfo === undefined)
            return { efforts: [], defaultEffort: null };
        try {
            const info = await llm.resolveModelInfo(providerId, modelId);
            const efforts = [];
            const seen = new Set();
            for (const effort of info.reasoning?.efforts ?? []) {
                if (typeof effort?.id !== 'string' || effort.id === '' || seen.has(effort.id))
                    continue;
                seen.add(effort.id);
                efforts.push({
                    id: effort.id,
                    name: typeof effort.name === 'string' && effort.name !== '' ? effort.name : effort.id,
                    ...typeof effort.description === 'string' && effort.description !== '' ? { description: effort.description } : {},
                });
            }
            return { efforts, defaultEffort: typeof info.reasoning?.defaultEffort === 'string' ? info.reasoning.defaultEffort : null };
        }
        catch (error) {
            return { efforts: [], defaultEffort: null, error: error instanceof Error ? error.message : String(error) };
        }
    }
}
