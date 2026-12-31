// @vitest-environment node
import { spawn as nodeSpawn } from 'node:child_process'
import { EventEmitter } from 'node:events'
import {
  chmodSync,
  existsSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { PassThrough } from 'node:stream'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { GatewaySettings } from '@shared/settings'
import { BootstrapController, type BootstrapControllerDeps } from './bootstrap/controller'
import { probeCli } from './bootstrap/discovery'
import { BootstrapRunner } from './bootstrap/runner'
import { OUTPUT_GRACE_MS } from './child-output'
import { EngineUpdater } from './updates/engine-updater'

class FakeChild extends EventEmitter {
  pid = 4242
  stdout = new PassThrough()
  stderr = new PassThrough()
  kill = vi.fn(() => true)

  /** The process ends; its pipes stay open. */
  exit(code: number | null = 0) {
    this.emit('exit', code, null)
  }

  /** Both pipes end, and `close` follows, as Node does it. */
  close() {
    this.stdout.once('end', () => this.emit('close', 0, null))
    this.stdout.end()
    this.stderr.end()
  }
}

let dir: string
beforeEach(() => {
  dir = realpathSync(mkdtempSync(path.join(tmpdir(), 'agentos-child-')))
  writeFileSync(path.join(dir, 'python'), '')
})
afterEach(() => {
  vi.useRealTimers()
  rmSync(dir, { recursive: true, force: true })
})

type Behave = (child: FakeChild, output: string) => void

/** Every child this spawns prints `output(args)` and ends the way `behave` says. */
function spawner(output: (args: string[]) => string, behave: Behave) {
  const children: FakeChild[] = []
  const spawn = (_command: string, args: string[]) => {
    const child = new FakeChild()
    children.push(child)
    queueMicrotask(() => behave(child, output(args)))
    return child
  }
  return { spawn: spawn as unknown as typeof nodeSpawn, children }
}

const settings: GatewaySettings = {
  mode: 'managed',
  scheme: 'http',
  host: '127.0.0.1',
  port: 18791,
  token: null,
  cliPath: '/opt/agentos',
}

const MANIFEST = '{"stages":[{"name":"uv","title":"Install uv"}]}'

function installer(spawn: typeof nodeSpawn) {
  return new BootstrapRunner({
    scriptPath: '/app/install.sh',
    version: '2026.9.12',
    logDir: path.join(dir, 'logs'),
    cwd: dir,
    spawn: spawn as never,
    kill: (child) => child.kill(),
  })
}

interface Place {
  name: string
  output: (args: string[]) => string
  run: (spawn: typeof nodeSpawn) => Promise<unknown>
  good: unknown
  /** The time limit of the first child, and what is reported when it is reached. */
  limitMs?: number
  timedOut?: unknown
}

/** Every place that judges a child by its output. */
const PLACES: Place[] = [
  {
    name: 'agentos --version',
    output: () => '2026.9.12\n',
    run: (spawn) => probeCli('/opt/agentos', spawn),
    good: { ok: true, version: '2026.9.12', detail: '' },
    limitMs: 15_000,
    timedOut: { ok: false, version: null, detail: 'agentos --version timed out' },
  },
  {
    name: 'the version through the interpreter',
    output: () => '2026.9.9\n',
    run: (spawn) =>
      probeCli(path.join(dir, 'agentos'), ((command: string, args: string[], options: object) => {
        if (args[0] !== '--version') return spawn(command, args, options)
        const old = new FakeChild()
        queueMicrotask(() => {
          old.stderr.write('No such option: --version\n')
          old.exit(2)
          old.close()
        })
        return old
      }) as unknown as typeof nodeSpawn),
    good: { ok: true, version: '2026.9.9', detail: 'via importlib.metadata' },
    limitMs: 15_000,
    timedOut: { ok: true, version: null, detail: 'engine predates --version' },
  },
  {
    name: 'the installer',
    output: (args) =>
      args.includes('--manifest') ? `${MANIFEST}\n` : '{"ok":true,"stage":"uv"}\n',
    run: async (spawn) => {
      const { phase, error } = await installer(spawn).run()
      return { phase, error }
    },
    good: { phase: 'succeeded', error: null },
    limitMs: 30_000,
    timedOut: {
      phase: 'failed',
      error: "Could not read the installer's stage list (exit null).",
    },
  },
  {
    name: 'uv tool uninstall',
    output: () => 'Uninstalled 1 executable: agentos\n',
    run: (spawn) =>
      new BootstrapController({
        gateway: { stop: async () => ({}) },
        spawn,
      } as unknown as BootstrapControllerDeps).uninstallEngine(),
    good: { ok: true, detail: 'Uninstalled 1 executable: agentos' },
  },
  {
    name: 'agentos upgrade',
    output: () => '{"current":"2026.9.9","latest":"2026.9.12","status":"outdated"}\n',
    run: async (spawn) => {
      const { phase, latest, error } = await new EngineUpdater({
        getSettings: () => settings,
        gateway: {} as never,
        markerPath: path.join(dir, 'engine-update.json'),
        locate: (override) => override,
        spawn: spawn as never,
        kill: (child) => child.kill(),
      }).check()
      return { phase, latest, error }
    },
    good: { phase: 'idle', latest: '2026.9.12', error: null },
    limitMs: 20_000,
    timedOut: { phase: 'error', latest: null, error: 'Checking for updates timed out.' },
  },
]
const LIMITED = PLACES.filter((p) => p.limitMs !== undefined)

/** Starts `place` on a fake clock; `result()` is undefined until it settles. */
function start(place: Place, behave: Behave) {
  vi.useFakeTimers()
  const { spawn, children } = spawner(place.output, behave)
  let result: unknown
  void place.run(spawn).then((r) => (result = r))
  return { children, result: () => result }
}

/** The grace and the pass of the event loop after it. */
const GRACE_MS = OUTPUT_GRACE_MS + 1
/** The installer runs two children, one after the other. */
const TWO_GRACES = 2 * GRACE_MS

describe.each(PLACES)('$name', (place) => {
  it('reads output that comes after exit', async () => {
    const { spawn } = spawner(place.output, (child, output) => {
      child.exit()
      setTimeout(() => {
        child.stdout.write(output)
        child.close()
      }, 5)
    })
    expect(await place.run(spawn)).toEqual(place.good)
  })

  it('ends although a process left behind keeps the pipes open', async () => {
    const { children, result } = start(place, (child, output) => {
      child.stdout.write(output)
      child.exit()
    })
    await vi.advanceTimersByTimeAsync(TWO_GRACES)
    expect(result()).toEqual(place.good)
    for (const child of children) expect(child.kill).not.toHaveBeenCalled()
  })
})

describe.each(LIMITED)('$name: the time limit', (place) => {
  it('stops a child that does not end, whoever else holds the pipes', async () => {
    const { children, result } = start(place, (child) => {
      child.kill.mockImplementation(() => {
        child.exit(null)
        return true
      })
    })
    await vi.advanceTimersByTimeAsync(place.limitMs! - 1)
    expect(children[0]!.kill).not.toHaveBeenCalled()
    expect(result()).toBeUndefined()
    await vi.advanceTimersByTimeAsync(1 + GRACE_MS)
    expect(children[0]!.kill).toHaveBeenCalledTimes(1)
    expect(result()).toEqual(place.timedOut)
  })

  it('is over at exit: nothing is killed while the last output is read', async () => {
    const { children, result } = start(place, (child, output) => {
      child.stdout.write(output)
      setTimeout(() => child.exit(), place.limitMs! - 1)
    })
    await vi.advanceTimersByTimeAsync(2 * place.limitMs! + TWO_GRACES)
    expect(result()).toEqual(place.good)
    for (const child of children) expect(child.kill).not.toHaveBeenCalled()
  })
})

describe('cancelling the installer', () => {
  /** The stage list answers at once; the stage is left to the test. */
  async function atStage() {
    vi.useFakeTimers()
    const { spawn, children } = spawner(
      () => `${MANIFEST}\n`,
      (child, output) => {
        if (children.length > 1) return
        child.stdout.write(output)
        child.exit()
        child.close()
      },
    )
    const runner = installer(spawn)
    const done = vi.fn()
    void runner.run().then((state) => done(state.phase))
    await vi.advanceTimersByTimeAsync(1)
    expect(children).toHaveLength(2)
    return { runner, stage: children[1]!, done }
  }

  it('ends although a process left behind keeps the pipes open', async () => {
    const { runner, stage, done } = await atStage()
    stage.kill.mockImplementation(() => {
      stage.exit(null)
      return true
    })
    runner.cancel()
    expect(stage.kill).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(GRACE_MS)
    expect(done).toHaveBeenCalledWith('cancelled')
  })

  it('kills nothing once the stage has exited', async () => {
    const { runner, stage, done } = await atStage()
    stage.exit()
    runner.cancel()
    await vi.advanceTimersByTimeAsync(GRACE_MS)
    expect(stage.kill).not.toHaveBeenCalled()
    expect(done).toHaveBeenCalledWith('cancelled')
  })
})

describe('with real processes', () => {
  function script(name: string, body: string): string {
    const file = path.join(dir, name)
    writeFileSync(file, `#!/bin/sh\n${body}\n`)
    chmodSync(file, 0o755)
    return file
  }
  const block = (ms: number) =>
    void Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms)
  /** Blocks the event loop until `file` is there and its writer has ended. */
  function blockUntil(file: string) {
    const deadline = Date.now() + 5_000
    while (!existsSync(file) && Date.now() < deadline) block(5)
    block(50)
  }

  /**
   * On Linux this makes Node emit `exit` before `data`: libuv collects every
   * ended child when one of them has ended, and here the engine prints and
   * ends while the loop is busy with the output of another one. Then the loop
   * stays busy for longer than the grace. Elsewhere the order may differ; the
   * answer may not.
   */
  it('reads what was printed even when the loop was busy for the whole grace', async () => {
    const [go, printed, other] = ['go', 'printed', 'other'].map((f) => path.join(dir, f))
    const cli = script(
      'agentos',
      `while [ ! -e '${go}' ]; do sleep 0.01; done\necho 2026.9.12\n: > '${printed}'`,
    )
    const result = probeCli(cli, ((...args: Parameters<typeof nodeSpawn>) => {
      const child = nodeSpawn(...args)
      // Registered after the probe's own listener, so the grace runs already.
      queueMicrotask(() => child.once('exit', () => block(OUTPUT_GRACE_MS + 100)))
      return child
    }) as typeof nodeSpawn)
    const bystander = nodeSpawn('/bin/sh', ['-c', `echo x; : > '${other}'`], {
      stdio: ['ignore', 'pipe', 'ignore'],
    })
    bystander.stdout.once('data', () => {
      writeFileSync(go!, '')
      blockUntil(printed!)
    })
    blockUntil(other!) // its output and its end arrive together
    expect(await result).toEqual({ ok: true, version: '2026.9.12', detail: '' })
  })

  it('leaves the process a child started in the background alone', async () => {
    const pidFile = path.join(dir, 'pid')
    const cli = script('agentos', `sleep 60 &\necho $! > '${pidFile}'\necho 2026.9.12`)
    const result = await probeCli(cli)
    const pid = Number(readFileSync(pidFile, 'utf8'))
    try {
      expect(result).toEqual({ ok: true, version: '2026.9.12', detail: '' })
      expect(process.kill(pid, 0)).toBe(true)
    } finally {
      process.kill(pid, 'SIGKILL')
    }
  })
})
