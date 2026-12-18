import { describe, expect, it } from 'vitest'
import { ModelCatalog } from '../src/model-catalog.js'

function catalogWith(llm: Record<string, unknown>, defaults?: Record<string, unknown>) {
  const catalog = new ModelCatalog({} as never)
  catalog.setScope({
    get(name: string) {
      if (name === 'llm') return llm
      if (name === 'agentDefaultModel') return defaults
      return undefined
    },
  } as never)
  return catalog
}

describe('ModelCatalog', () => {
  it('lists live providers with the default selection marked', async () => {
    const catalog = catalogWith(
      { listProviders: () => [{ id: 'buddy2api', name: 'Buddy' }, { id: 'cpa', name: 'CPA' }] },
      { currentSelection: () => ({ provider: 'buddy2api', model: 'deepseek-v4.1-flash', reasoningEffort: 'low' }) },
    )
    const result = await catalog.providers()
    expect(result.default).toEqual({ provider: 'buddy2api', model: 'deepseek-v4.1-flash', reasoningEffort: 'low' })
    expect(result.providers).toEqual([
      { id: 'buddy2api', name: 'Buddy', default: true },
      { id: 'cpa', name: 'CPA' },
    ])
  })

  it('loads models for one provider and reasoning efforts for one model', async () => {
    const catalog = catalogWith({
      listProviders: () => [],
      listModels: async (provider: string) => [
        { provider, id: 'deepseek-v4.1-flash', name: 'DeepSeek V4.1 Flash' },
        { provider, id: 'kimi-k3', name: 'Kimi K3' },
      ],
      resolveModelInfo: async () => ({
        reasoning: {
          efforts: [{ id: 'off', name: 'Off' }, { id: 'low', name: 'Low' }],
          defaultEffort: 'low',
        },
      }),
    })
    const models = await catalog.models('cpa')
    expect(models.models.map(item => item.id)).toEqual(['deepseek-v4.1-flash', 'kimi-k3'])
    const reasoning = await catalog.reasoning('cpa', 'deepseek-v4.1-flash')
    expect(reasoning.efforts.map(item => item.id)).toEqual(['off', 'low'])
    expect(reasoning.defaultEffort).toBe('low')
  })

  it('returns a readable error when the service or model lookup fails', async () => {
    const offline = new ModelCatalog({} as never)
    expect((await offline.providers()).error).toContain('尚未就绪')
    const failing = catalogWith({
      listProviders: () => [],
      listModels: async () => { throw new Error('provider offline') },
    })
    const result = await failing.models('cpa')
    expect(result.models).toEqual([])
    expect(result.error).toContain('provider offline')
  })
})
