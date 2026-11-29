import { describe, expect, it } from 'vitest'
import { BROWSER_TOOL_METHODS, FILES_TOOL_METHODS, toolAvailable } from './gateway-methods'
import { REQUIRED_METHODS } from './required-methods'

describe('tool method gating', () => {
  it('offers a tool when the gateway lists its methods, or lists none', () => {
    const files = { methods: FILES_TOOL_METHODS }
    const browser = { methods: BROWSER_TOOL_METHODS }
    expect(toolAvailable(files, null)).toBe(true)
    expect(toolAvailable(files, ['workspace.files.list', 'workspace.files.read'])).toBe(true)
    expect(toolAvailable(files, ['workspace.files.list'])).toBe(false)
    expect(toolAvailable(browser, ['workspace.files.list', 'workspace.files.read'])).toBe(false)
    expect(toolAvailable(browser, ['browser.status', 'browser.snapshot', 'health'])).toBe(true)
  })

  it('names only methods the console lists as required', () => {
    for (const method of [...FILES_TOOL_METHODS, ...BROWSER_TOOL_METHODS]) {
      expect(REQUIRED_METHODS).toContain(method)
    }
  })
})
