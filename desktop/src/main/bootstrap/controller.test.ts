// @vitest-environment node
import { EventEmitter } from 'node:events'
import { mkdtempSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { PassThrough } from 'node:stream'
import { describe, expect, it, vi } from 'vitest'
import type { BootstrapState } from '@shared/bootstrap'
import type { GatewaySettings, SettingsPatch } from '@shared/settings'
import { GatewaySupervisor } from '../gateway/supervisor'
import { BootstrapController, EARLY_ADOPT_FRESH_MS } from './controller'
import type { ProbeResult } from './discovery'
import type { BootstrapRunner } from './runner'

const managed: GatewaySettings = {
  mode: 'managed',
  scheme: 'http',
  host: '127.0.0.1',
  port: 18791,
  token: null,
  cliPath: null,
}

function fakeRunner(outcome: BootstrapState['phase'] = 'succeeded') {
  const runner = {
    markReady: vi.fn((d) => ({ phase: 'ready', discovery: d }) as BootstrapState),
    offer: vi.fn((d) => ({ phase: 'choice', discovery: d }) as BootstrapState),
    dismiss: vi.fn(() => ({ phase: 'ready' }) as BootstrapState),
    run: vi.fn(async () => ({ phase: outcome }) as BootstrapState),
  }
  return runner as unknown as BootstrapRunner & typeof runner
}

function make(opts: {
  settings?: GatewaySettings
  probe?: (cli: string) => Promise<ProbeResult>
  locate?: (override: string | null) => string | null
  outcome?: BootstrapState['phase']
  /** A gateway already answering on the endpoint (terminal, earlier launch). */
  runningGateway?: boolean
}) {
  let settings = opts.settings ?? managed
  const patches: SettingsPatch[] = []
  const gateway = {
    start: vi.fn(async () => ({ state: 'running', pid: 1, url: 'x', error: null }) as const),
    stop: vi.fn(async () => ({ state: 'stopped', pid: null, url: null, error: null }) as const),
    current: () => ({ state: 'running', pid: 1, url: 'x', error: null }) as const,
    adopt: vi.fn(async () =>
      opts.runningGateway
        ? ({ state: 'running', pid: null, url: 'x', error: null } as const)
        : null,
    ),
  }
  const runner = fakeRunner(opts.outcome)
  const controller = new BootstrapController({
    runner,
    gateway,
    getSettings: () => settings,
    updateSettings: (patch) => {
      patches.push(patch)
      settings = { ...settings, ...(patch.gateway ?? {}) }
    },
    appVersion: '2026.9.12',
    locate: opts.locate ?? (() => null),
    probe: opts.probe ?? (async () => ({ ok: false, version: null, detail: 'none' })),
  })
  return { controller, runner, gateway, patches }
}

describe('BootstrapController.launch', () => {
  it('starts the gateway straight away when the engine matches', async () => {
    const { controller, runner, gateway } = make({
      locate: () => '/u/.local/bin/agentos',
      probe: async () => ({ ok: true, version: '2026.9.12', detail: '' }),
    })
    const state = await controller.launch()
    expect(state.phase).toBe('ready')
    expect(gateway.start).toHaveBeenCalledTimes(1)
    expect(runner.offer).not.toHaveBeenCalled()
  })

  it('offers the install and does NOT start a gateway when the engine is missing', async () => {
    const { controller, runner, gateway } = make({})
    const state = await controller.launch()
    expect(state.phase).toBe('choice')
    expect(runner.offer).toHaveBeenCalledTimes(1)
    expect(gateway.start).not.toHaveBeenCalled()
  })

  it('adopts a gateway that is already running instead of blocking on an install', async () => {
    const { controller, runner, gateway } = make({
      runningGateway: true,
      locate: () => '/u/.local/bin/agentos',
      probe: async () => ({ ok: true, version: '2026.8.23', detail: '' }),
    })
    const state = await controller.launch()
    expect(state.phase).toBe('ready')
    expect(gateway.adopt).toHaveBeenCalledTimes(1)
    expect(gateway.start).not.toHaveBeenCalled()
    expect(runner.offer).not.toHaveBeenCalled()
  })

  it('skips discovery-driven installs in external mode', async () => {
    const { controller, runner, gateway } = make({ settings: { ...managed, mode: 'external' } })
    const state = await controller.launch()
    expect(state.phase).toBe('ready')
    expect(gateway.start).toHaveBeenCalledTimes(1)
    expect(runner.offer).not.toHaveBeenCalled()
  })
})

describe('BootstrapController.install', () => {
  it('runs the stages, drops a dead cliPath override, then starts the gateway', async () => {
    const { controller, gateway, patches } = make({
      settings: { ...managed, cliPath: '/gone/agentos' },
      locate: () => null,
    })
    const state = await controller.install()
    expect(state.phase).toBe('succeeded')
    expect(patches).toEqual([{ gateway: { cliPath: null } }])
    expect(gateway.start).toHaveBeenCalledTimes(1)
  })

  it('leaves the gateway alone when the install fails', async () => {
    const { controller, gateway } = make({ outcome: 'failed' })
    const state = await controller.install()
    expect(state.phase).toBe('failed')
    expect(gateway.start).not.toHaveBeenCalled()
  })
})

describe('BootstrapController.connectExisting', () => {
  it('switches to external mode and connects', async () => {
    const { controller, gateway, patches, runner } = make({})
    const state = await controller.connectExisting()
    expect(patches).toEqual([{ gateway: { mode: 'external' } }])
    expect(gateway.start).toHaveBeenCalledTimes(1)
    expect(runner.dismiss).toHaveBeenCalledTimes(1)
    expect(state.phase).toBe('ready')
  })
})

describe('BootstrapController.reinstall', () => {
  it('forces an install even when the engine matches', async () => {
    const { controller, runner } = make({
      locate: () => '/u/.local/bin/agentos',
      probe: async () => ({ ok: true, version: '2026.9.12', detail: '' }),
    })
    const state = await controller.reinstall()
    expect(runner.offer).toHaveBeenCalledWith(expect.objectContaining({ needsInstall: true }))
    expect(runner.run).toHaveBeenCalledTimes(1)
    expect(state.phase).toBe('succeeded')
  })
})

/**
 * The launch sequence against a real supervisor (probe, locate and spawn
 * stubbed), so each case ends in the status the window would show.
 */
describe('BootstrapController.launch: the adopt probe and the version check', () => {
  type Cli = 'current' | 'old' | 'broken' | 'missing' | 'override-broken'
  const versionOf: Record<Exclude<Cli, 'missing'>, ProbeResult> = {
    current: { ok: true, version: '2026.9.12', detail: '' },
    old: { ok: true, version: '2026.8.23', detail: '' },
    broken: { ok: false, version: null, detail: 'exit 1: Traceback' },
    'override-broken': { ok: false, version: null, detail: 'exit 1: Traceback' },
  }

  function quietSpawn() {
    let count = 0
    const spawn = vi.fn(() => {
      count++
      const child = new EventEmitter() as EventEmitter & {
        pid: number
        stdout: PassThrough
        stderr: PassThrough
        kill: () => boolean
      }
      child.pid = 7000 + count
      child.stdout = new PassThrough()
      child.stderr = new PassThrough()
      child.kill = () => true
      return child
    })
    return {
      spawn: spawn as unknown as typeof import('node:child_process').spawn,
      spawned: () => count,
    }
  }

  function launchCase(opts: {
    cli: Cli
    mode?: GatewaySettings['mode']
    /** Whether something answers /health, asked at each probe. */
    answering: () => boolean
    /** Holds `agentos --version` until the test releases it. */
    versionGate?: Promise<void>
  }) {
    const settings: GatewaySettings = {
      ...managed,
      mode: opts.mode ?? 'managed',
      cliPath: opts.cli === 'override-broken' ? '/src/agentos' : null,
    }
    const events: string[] = []
    const { spawn, spawned } = quietSpawn()
    // The overrides in these cases are found; otherwise the default location.
    const locate = (override: string | null): string | null =>
      override ?? (opts.cli === 'missing' || opts.cli === 'override-broken' ? null : '/u/agentos')
    const supervisor = new GatewaySupervisor(() => settings, {
      probe: async () => {
        const up = opts.answering()
        events.push(`health:${up ? 'up' : 'down'}`)
        return up
      },
      probeReady: async () => 'ready',
      locate,
      secretDir: mkdtempSync(path.join(os.tmpdir(), 'agentos-boot-')),
      spawn,
    })
    supervisor.subscribe((s) => events.push(`gateway:${s.state}`))
    const runner = fakeRunner()
    const controller = new BootstrapController({
      runner,
      gateway: supervisor,
      getSettings: () => settings,
      updateSettings: () => {},
      appVersion: '2026.9.12',
      locate,
      probe: async () => {
        events.push('version:start')
        await opts.versionGate
        events.push('version:end')
        return versionOf[opts.cli as Exclude<Cli, 'missing'>]
      },
    })
    return { controller, supervisor, runner, events, spawned }
  }

  /** Lets a start() the controller fired and forgot finish. */
  async function settle(supervisor: GatewaySupervisor): Promise<void> {
    await vi.waitFor(() => expect(supervisor.current().state).not.toBe('starting'))
  }

  // The outcome of every combination, identical before and after the probe
  // moved alongside the version check: the bootstrap phase, the gateway's
  // state, whether the app spawned it, and whether the window offers an install.
  const cases: {
    gateway: 'running' | 'not running'
    cli: Cli
    mode: GatewaySettings['mode']
    phase: 'ready' | 'choice'
    state: string
    spawned: number
  }[] = [
    {
      gateway: 'running',
      mode: 'managed',
      cli: 'current',
      phase: 'ready',
      state: 'running',
      spawned: 0,
    },
    {
      gateway: 'running',
      mode: 'managed',
      cli: 'old',
      phase: 'ready',
      state: 'running',
      spawned: 0,
    },
    {
      gateway: 'running',
      mode: 'managed',
      cli: 'broken',
      phase: 'ready',
      state: 'running',
      spawned: 0,
    },
    {
      gateway: 'running',
      mode: 'managed',
      cli: 'missing',
      phase: 'ready',
      state: 'running',
      spawned: 0,
    },
    {
      gateway: 'running',
      mode: 'managed',
      cli: 'override-broken',
      phase: 'ready',
      state: 'running',
      spawned: 0,
    },
    {
      gateway: 'not running',
      mode: 'managed',
      cli: 'current',
      phase: 'ready',
      state: 'running',
      spawned: 1,
    },
    {
      gateway: 'not running',
      mode: 'managed',
      cli: 'old',
      phase: 'choice',
      state: 'stopped',
      spawned: 0,
    },
    {
      gateway: 'not running',
      mode: 'managed',
      cli: 'broken',
      phase: 'choice',
      state: 'stopped',
      spawned: 0,
    },
    {
      gateway: 'not running',
      mode: 'managed',
      cli: 'missing',
      phase: 'choice',
      state: 'stopped',
      spawned: 0,
    },
    {
      gateway: 'not running',
      mode: 'managed',
      cli: 'override-broken',
      phase: 'ready',
      state: 'running',
      spawned: 1,
    },
    {
      gateway: 'running',
      cli: 'current',
      mode: 'external',
      phase: 'ready',
      state: 'running',
      spawned: 0,
    },
    {
      gateway: 'running',
      cli: 'missing',
      mode: 'external',
      phase: 'ready',
      state: 'running',
      spawned: 0,
    },
  ]

  it.each(cases)(
    'gateway $gateway, CLI $cli, $mode mode: $phase, gateway $state, $spawned spawned',
    async (c) => {
      const { controller, supervisor, runner, spawned } = launchCase({
        cli: c.cli,
        mode: c.mode,
        answering: () => c.gateway === 'running',
      })
      const state = await controller.launch()
      await settle(supervisor)
      expect(state.phase).toBe(c.phase)
      expect(supervisor.current().state).toBe(c.state)
      expect(supervisor.current().pid).toBe(c.spawned ? 7001 : null)
      expect(spawned()).toBe(c.spawned)
      expect(runner.offer).toHaveBeenCalledTimes(c.phase === 'choice' ? 1 : 0)
    },
  )

  it('external mode with nothing answering ends in the same error as before', async () => {
    vi.useFakeTimers()
    try {
      const { controller, supervisor, spawned } = launchCase({
        cli: 'current',
        mode: 'external',
        answering: () => false,
      })
      const state = await controller.launch()
      expect(state.phase).toBe('ready')
      await vi.advanceTimersByTimeAsync(6_000)
      expect(supervisor.current()).toMatchObject({ state: 'error', pid: null })
      expect(supervisor.current().error).toContain('No gateway answering')
      expect(spawned()).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('reports a running gateway before `agentos --version` has finished', async () => {
    let release: () => void = () => {}
    const versionGate = new Promise<void>((resolve) => (release = resolve))
    const { controller, supervisor, runner, events } = launchCase({
      cli: 'current',
      answering: () => true,
      versionGate,
    })
    const launched = controller.launch()
    await vi.waitFor(() => expect(supervisor.current().state).toBe('running'))
    // Both asked at once; the gateway answered while the CLI had not.
    expect(events).toEqual(['health:up', 'version:start', 'gateway:running'])
    expect(runner.markReady).not.toHaveBeenCalled()
    release()
    expect((await launched).phase).toBe('ready')
    expect(events.slice(3)).toEqual(['version:end'])
  })

  it('does not report a gateway that stopped while a slow `agentos --version` ran', async () => {
    vi.useFakeTimers()
    try {
      for (const c of [
        { cli: 'current', phase: 'ready', state: 'running', spawned: 1 },
        { cli: 'old', phase: 'choice', state: 'stopped', spawned: 0 },
      ] as const) {
        let up = true
        let release: () => void = () => {}
        const versionGate = new Promise<void>((resolve) => (release = resolve))
        const { controller, supervisor, runner, events, spawned } = launchCase({
          cli: c.cli,
          answering: () => up,
          versionGate,
        })
        const launched = controller.launch()
        await vi.waitFor(() => expect(supervisor.current().state).toBe('running'))
        up = false
        await vi.advanceTimersByTimeAsync(EARLY_ADOPT_FRESH_MS + 1)
        release()
        const state = await launched
        await settle(supervisor)
        // The same outcome as a launch that never saw it running.
        expect(state.phase).toBe(c.phase)
        expect(supervisor.current().state).toBe(c.state)
        expect(spawned()).toBe(c.spawned)
        expect(runner.offer).toHaveBeenCalledTimes(c.phase === 'choice' ? 1 : 0)
        expect(events.filter((e) => e.startsWith('health:')).slice(0, 2)).toEqual([
          'health:up',
          'health:down',
        ])
      }
    } finally {
      vi.useRealTimers()
    }
  })

  it('still adopts a gateway that came up while `agentos --version` ran', async () => {
    for (const cli of ['current', 'old'] as const) {
      let up = false
      let release: () => void = () => {}
      const versionGate = new Promise<void>((resolve) => (release = resolve))
      const { controller, supervisor, runner, events, spawned } = launchCase({
        cli,
        answering: () => up,
        versionGate,
      })
      const launched = controller.launch()
      await vi.waitFor(() => expect(events).toContain('health:down'))
      up = true
      release()
      expect((await launched).phase).toBe('ready')
      await settle(supervisor)
      expect(supervisor.current()).toMatchObject({ state: 'running', pid: null })
      expect(spawned()).toBe(0)
      expect(runner.offer).not.toHaveBeenCalled()
      expect(events.filter((e) => e.startsWith('health:'))).toEqual(['health:down', 'health:up'])
    }
  })
})
