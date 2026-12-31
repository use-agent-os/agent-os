import { describe, expect, it } from 'vitest'
import { serverFromDraft, type McpServerConfig } from '@/views/mcp/logic'
import { MCP_PRESETS, presetDraft, presetFor, type McpPreset } from './mcp-presets'

const robinhood = MCP_PRESETS.find((p) => p.id === 'robinhood')!

const server = (over: Partial<McpServerConfig>): McpServerConfig => ({
  name: 'broker',
  transport: 'streamable_http',
  url: robinhood.url,
  command: null,
  args: [],
  env: {},
  headers: {},
  oauth: true,
  tool_timeout_seconds: 30,
  ...over,
})

describe('MCP presets', () => {
  it('keeps the Robinhood connection as it was', () => {
    expect(serverFromDraft(presetDraft(robinhood, []))).toEqual(
      server({ name: 'robinhood-trading', url: 'https://agent.robinhood.com/mcp/trading' }),
    )
    expect(robinhood.helpUrl).toContain('robinhood.com/us/en/support/articles/agentic-trading')
    expect(robinhood.riskKey).toBeDefined()
  })

  it('has unique ids and endpoints', () => {
    expect(new Set(MCP_PRESETS.map((p) => p.id)).size).toBe(MCP_PRESETS.length)
    expect(new Set(MCP_PRESETS.map((p) => p.url)).size).toBe(MCP_PRESETS.length)
  })

  it.each([
    ['https://agent.robinhood.com/mcp/trading/', true],
    ['https://AGENT.robinhood.com/mcp/trading', true],
    ['http://agent.robinhood.com/mcp/trading', false],
    ['https://agent.robinhood.com.example.com/mcp/trading', false],
    ['https://agent.robinhood.com/mcp/trading/v2', false],
    ['https://agent.robinhood.com/mcp/trading?account=1', false],
    ['not a url', false],
    [null, false],
  ])('matches the endpoint precisely: %s', (url, match) => {
    expect(presetFor(server({ url }))).toBe(match ? robinhood : undefined)
  })

  it('edits the configured server, renamed or not, instead of adding a second one', () => {
    const renamed = server({
      name: 'my-broker',
      url: `${robinhood.url}/`,
      tool_timeout_seconds: 90,
    })
    expect(presetDraft(robinhood, [renamed])).toMatchObject({
      originalName: 'my-broker',
      name: 'my-broker',
      timeout: '90',
    })
  })

  it('takes a free name when another server has the default one', () => {
    const others = ['robinhood-trading', 'robinhood-trading-2'].map((name) =>
      server({ name, url: 'https://example.com/mcp' }),
    )
    expect(presetDraft(robinhood, others)).toMatchObject({
      originalName: null,
      name: 'robinhood-trading-3',
    })
  })

  it('needs only an entry for a further preset', () => {
    const docs: McpPreset = {
      ...robinhood,
      id: 'docs',
      riskKey: undefined,
      url: 'https://docs.example.com/sse',
      transport: 'sse',
      auth: 'none',
      serverName: 'docs',
    }
    const presets = [...MCP_PRESETS, docs]
    const added = serverFromDraft(presetDraft(docs, [server({})], presets))
    expect(added).toEqual(server({ name: 'docs', transport: 'sse', url: docs.url, oauth: false }))
    expect(presetFor(added, presets)).toBe(docs)
  })
})
