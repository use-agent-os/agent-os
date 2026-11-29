import { describe, expect, it, vi } from 'vitest'
import {
  workspacePathLabel,
  isWriteTool,
  plainRelativePath,
  resolveWorkspacePath,
  toolFilePaths,
  writtenFileCount,
} from './workspace-paths'

function tool(name: string, args: unknown, state = 'done') {
  return { id: name, kind: 'toolCall', toolUseId: name, name, args, state }
}

describe('paths in tool calls', () => {
  it('reads the path of a file tool, and every file a patch adds or updates', () => {
    expect(toolFilePaths(tool('read_file', { path: ' docs/a.md ' }))).toEqual(['docs/a.md'])
    expect(toolFilePaths(tool('exec_command', { path: 'x' }))).toEqual([])
    const patch = [
      '*** Begin Patch',
      '*** Update File: src/a.py',
      '*** Add File: docs/new.md',
      '*** Delete File: old.txt',
      '*** End Patch',
    ].join('\n')
    expect(toolFilePaths(tool('apply_patch', { patch }))).toEqual(['src/a.py', 'docs/new.md'])
  })

  it('vouches only for plain relative paths', () => {
    expect(plainRelativePath('./docs//a.md')).toBe('docs/a.md')
    expect(plainRelativePath('/etc/passwd')).toBeNull()
    expect(plainRelativePath('~/x')).toBeNull()
    expect(plainRelativePath('C:/x')).toBeNull()
    expect(plainRelativePath('../x')).toBeNull()
    expect(plainRelativePath('a\\b')).toBeNull()
  })

  it('asks the gateway when it can, and falls back to plain paths when it cannot', async () => {
    const call = vi.fn().mockResolvedValue({ path: 'src/a.py' })
    expect(await resolveWorkspacePath({ call }, null, '/ws/src/a.py', 'main')).toEqual({
      path: 'src/a.py',
    })
    expect(call).toHaveBeenCalledWith('workspace.files.resolve', {
      path: '/ws/src/a.py',
      agentId: 'main',
    })
    const outside = vi.fn().mockResolvedValue({ path: null, reason: 'outside' })
    expect(await resolveWorkspacePath({ call: outside }, null, '/etc/x', 'main')).toEqual({
      path: null,
      reason: 'outside',
    })
    const old = vi.fn()
    expect(await resolveWorkspacePath({ call: old }, ['health'], 'docs/a.md', 'main')).toEqual({
      path: 'docs/a.md',
    })
    expect(old).not.toHaveBeenCalled()
    const failing = vi.fn().mockRejectedValue(new Error('METHOD_NOT_FOUND'))
    expect(await resolveWorkspacePath({ call: failing }, null, '/abs', 'main')).toEqual({
      path: null,
      reason: 'outside',
    })
  })

  it('counts finished file-changing calls', () => {
    const turns = [
      {
        items: [
          tool('write_file', {}),
          tool('edit_file', {}, 'running'),
          tool('read_file', {}),
          tool('exec_command', {}, 'failed'),
        ],
      },
      { items: [{ kind: 'text' }, { kind: 'toolCall', name: 'apply_patch' }] },
    ]
    expect(writtenFileCount(turns)).toBe(3)
  })

  it('names the tools that change files', () => {
    for (const name of ['write_file', 'edit_file', 'apply_patch', 'exec_command', 'execute_code']) {
      expect(isWriteTool(name)).toBe(true)
    }
    expect(isWriteTool('publish_artifact')).toBe(true)
    expect(isWriteTool('read_file')).toBe(false)
    expect(isWriteTool('browser')).toBe(false)
  })
})

describe('workspacePathLabel', () => {
  it('names a path relative to the workspace when that needs no request', () => {
    expect(workspacePathLabel('/home/node/.agentos/workspace/research/l2-fee-brief.md')).toBe(
      'research/l2-fee-brief.md',
    )
    expect(workspacePathLabel('/workspace/notes.md')).toBe('notes.md')
    expect(workspacePathLabel('~/.agentos/agents/x/workspace/a/b.md')).toBe('a/b.md')
    // The last `workspace` segment, as the resolver reads it.
    expect(workspacePathLabel('/srv/workspace/projects/workspace/q3.md')).toBe('q3.md')
    expect(workspacePathLabel('report/./q3.md')).toBe('report/q3.md')
  })

  it('keeps the path as typed when it cannot be told relative without asking', () => {
    expect(workspacePathLabel('/etc/hosts')).toBe('/etc/hosts')
    expect(workspacePathLabel('/home/node/workspace')).toBe('/home/node/workspace')
    expect(workspacePathLabel('/a/workspace/../b.md')).toBe('/a/workspace/../b.md')
    expect(workspacePathLabel('../up.md')).toBe('../up.md')
    expect(workspacePathLabel('C:\\work\\workspace\\a.md')).toBe('C:\\work\\workspace\\a.md')
  })
})
