import { describe, expect, it } from 'vitest'
import {
  explainCron,
  filterJobs,
  formatDuration,
  humanCountdown,
  humanCountdownPast,
  humanTime,
  isOkStatus,
  isUpcomingRun,
  jobCreatedFrom,
  jobDotState,
  jobElevated,
  jobPermissionMode,
  jobKindClass,
  jobKindLabel,
  jobRuntimeHealth,
  jobSchedule,
  shortCronId,
  jobTarget,
  nextRunAbs,
  nextRuns,
  nextRunText,
  parseCron,
  parseField,
  runRow,
  sortJobs,
  type RawJob,
} from './logic'

// A fixed clock so countdown / next-run text is deterministic.
const NOW = new Date('2026-05-18T09:00:00.000Z').getTime()

describe('jobKindLabel / jobKindClass', () => {
  it('labels reminder / system_event / agent (camel or snake)', () => {
    expect(jobKindLabel({ payloadKind: 'reminder' })).toBe('Reminder')
    expect(jobKindLabel({ payload_kind: 'system_event' })).toBe('System event')
    expect(jobKindLabel({ payloadKind: 'agent_turn' })).toBe('Agent task')
    expect(jobKindLabel({ payloadKind: 'script' })).toBe('Script')
    expect(jobKindLabel({})).toBe('Agent task')
  })
  it('maps reminder→is-reminder, else is-agent', () => {
    expect(jobKindClass({ payloadKind: 'reminder' })).toBe('is-reminder')
    expect(jobKindClass({ payloadKind: 'system_event' })).toBe('is-agent')
    expect(jobKindClass({})).toBe('is-agent')
  })
  it('groups script jobs with reminders — neither reaches a model', () => {
    expect(jobKindClass({ payloadKind: 'script' })).toBe('is-reminder')
  })
})

describe('jobTarget / jobSchedule', () => {
  it('resolves target (camel|snake|—)', () => {
    expect(jobTarget({ sessionTarget: 'isolated' })).toBe('isolated')
    expect(jobTarget({ session_target: 'main' })).toBe('main')
    expect(jobTarget({})).toBe('—')
  })
  it('resolves schedule (expression|schedule|—)', () => {
    expect(jobSchedule({ expression: '0 9 * * *' })).toBe('0 9 * * *')
    expect(jobSchedule({ schedule: '@daily' })).toBe('@daily')
    expect(jobSchedule({})).toBe('—')
  })
})

describe('jobCreatedFrom', () => {
  it('resolves display metadata across wire aliases', () => {
    expect(jobCreatedFrom({ createdFrom: 'agent:main:telegram:1' })).toBe('agent:main:telegram:1')
    expect(jobCreatedFrom({ creator_session_key: 'agent:main:slack:2' })).toBe('agent:main:slack:2')
    expect(jobCreatedFrom({})).toBe('')
  })
})

describe('shortCronId', () => {
  it('elides the middle of a uuid but leaves short ids alone', () => {
    expect(shortCronId('3f9a2b1c-77d0-4e21-9c33-8a1b2c3d9d4e')).toBe('3f9a2b1c…9d4e')
    expect(shortCronId('job-rem')).toBe('job-rem')
    expect(shortCronId('0123456789abcdef')).toBe('0123456789abcdef')
    expect(shortCronId('')).toBe('')
  })
})

describe('isUpcomingRun', () => {
  it('is true only for enabled, non-running jobs with a future next_run', () => {
    const future = new Date(NOW + 60_000).toISOString()
    expect(isUpcomingRun({ enabled: true, next_run: future }, NOW)).toBe(true)
  })
  it('is false when disabled, running, missing, or in the past', () => {
    const future = new Date(NOW + 60_000).toISOString()
    const past = new Date(NOW - 60_000).toISOString()
    expect(isUpcomingRun({ enabled: false, next_run: future }, NOW)).toBe(false)
    expect(isUpcomingRun({ enabled: true, status: 'running', next_run: future }, NOW)).toBe(false)
    expect(isUpcomingRun({ enabled: true }, NOW)).toBe(false)
    expect(isUpcomingRun({ enabled: true, next_run: past }, NOW)).toBe(false)
    expect(isUpcomingRun({ enabled: true, next_run: 'not-a-date' }, NOW)).toBe(false)
  })
})

describe('jobDotState', () => {
  it('off when disabled', () => {
    expect(jobDotState({ enabled: false })).toBe('off')
  })
  it('error on a failed last run', () => {
    expect(jobDotState({ enabled: true, last_status: 'error' })).toBe('error')
    expect(jobDotState({ enabled: true, last_status: 'fail' })).toBe('error')
  })
  it('on otherwise (incl. inferred ok from last_run)', () => {
    expect(jobDotState({ enabled: true, last_status: 'ok' })).toBe('on')
    expect(jobDotState({ enabled: true, last_run: 123 })).toBe('on')
    expect(jobDotState({ enabled: true })).toBe('on')
  })
})

describe('isOkStatus', () => {
  it('true only for ok/success', () => {
    expect(isOkStatus('ok')).toBe(true)
    expect(isOkStatus('success')).toBe(true)
    expect(isOkStatus('error')).toBe(false)
    expect(isOkStatus(null)).toBe(false)
  })
})

describe('nextRunText', () => {
  it('— when disabled / absent / invalid', () => {
    expect(nextRunText({ enabled: false }, NOW)).toBe('—')
    expect(nextRunText({ enabled: true }, NOW)).toBe('—')
    expect(nextRunText({ enabled: true, next_run: 'bad' }, NOW)).toBe('—')
  })
  it('running while running', () => {
    expect(nextRunText({ enabled: true, status: 'running', next_run: 1 }, NOW)).toBe('running')
  })
  it('awaiting update when the timestamp is already in the past', () => {
    const past = new Date(NOW - 1000).toISOString()
    expect(nextRunText({ enabled: true, next_run: past }, NOW)).toBe('awaiting update')
  })
  it('a countdown when the timestamp is in the future', () => {
    const future = new Date(NOW + 5 * 60_000).toISOString()
    expect(nextRunText({ enabled: true, next_run: future }, NOW)).toBe('in 5m 0s')
  })
})

describe('nextRunAbs', () => {
  it("'' when disabled / running / absent / past", () => {
    expect(nextRunAbs({ enabled: false }, NOW)).toBe('')
    expect(nextRunAbs({ enabled: true, status: 'running', next_run: 1 }, NOW)).toBe('')
    expect(nextRunAbs({ enabled: true }, NOW)).toBe('')
    expect(nextRunAbs({ enabled: true, next_run: new Date(NOW - 1000).toISOString() }, NOW)).toBe(
      '',
    )
  })
  it('a friendly time for a future run', () => {
    const future = new Date(NOW + 5 * 60_000).toISOString()
    expect(nextRunAbs({ enabled: true, next_run: future }, NOW)).toMatch(/today/)
  })
})

describe('sortJobs', () => {
  const jobs: RawJob[] = [
    { name: 'beta', next_run: new Date(NOW + 3000).toISOString() },
    { name: 'alpha', next_run: new Date(NOW + 1000).toISOString() },
    { name: 'gamma' }, // missing next_run
  ]
  it('sorts by string column asc/desc without mutating', () => {
    const asc = sortJobs(jobs, 'name', true)
    expect(asc.map((j) => j.name)).toEqual(['alpha', 'beta', 'gamma'])
    const desc = sortJobs(jobs, 'name', false)
    expect(desc.map((j) => j.name)).toEqual(['gamma', 'beta', 'alpha'])
    // original untouched
    expect(jobs.map((j) => j.name)).toEqual(['beta', 'alpha', 'gamma'])
  })
  it('sorts date columns numerically, pushing missing timestamps to the end', () => {
    const asc = sortJobs(jobs, 'next_run', true)
    expect(asc.map((j) => j.name)).toEqual(['alpha', 'beta', 'gamma'])
    // desc: missing goes to -Infinity → last
    const desc = sortJobs(jobs, 'next_run', false)
    expect(desc[desc.length - 1]!.name).toBe('gamma')
    expect(desc[0]!.name).toBe('beta')
  })
})

describe('filterJobs', () => {
  const jobs: RawJob[] = [
    { name: 'Daily standup', message: 'time for standup', expression: '0 9 * * 1-5' },
    {
      name: 'Health check',
      prompt: 'run health',
      payloadKind: 'agent_turn',
      sessionTarget: 'isolated',
      createdFrom: 'agent:main:telegram:health',
    },
  ]
  it('returns a copy on empty query', () => {
    const out = filterJobs(jobs, '')
    expect(out).toHaveLength(2)
    expect(out).not.toBe(jobs)
  })
  it('matches name / message / prompt / kind / target / creator / expression', () => {
    expect(filterJobs(jobs, 'STANDUP').map((j) => j.name)).toEqual(['Daily standup'])
    expect(filterJobs(jobs, 'run health').map((j) => j.name)).toEqual(['Health check'])
    expect(filterJobs(jobs, 'agent_turn').map((j) => j.name)).toEqual(['Health check'])
    expect(filterJobs(jobs, 'isolated').map((j) => j.name)).toEqual(['Health check'])
    expect(filterJobs(jobs, 'telegram:health').map((j) => j.name)).toEqual(['Health check'])
    expect(filterJobs(jobs, '1-5').map((j) => j.name)).toEqual(['Daily standup'])
    expect(filterJobs(jobs, 'zzz')).toHaveLength(0)
  })
})

describe('runRow', () => {
  const rel = (ts: string | number) => `rel:${ts}`
  it('renders an object deliveryStatus as ch/ws', () => {
    const row = runRow(
      {
        started_at: 100,
        status: 'ok',
        duration_ms: 42,
        summary: 'done',
        sessionKey: 'k',
        deliveryStatus: { channel: 'slack', ws: 'sent' },
      },
      rel,
    )
    expect(row).toEqual({
      timeLabel: 'rel:100',
      status: 'ok',
      statusOk: true,
      duration: '42ms',
      delivery: 'ch: slack, ws: sent',
      reply: 'done',
      replyFull: 'done',
      runId: '',
      truncated: false,
      sessionKey: 'k',
      chatAvailable: true,
    })
  })
  it('treats chatAvailable as opt-out so an older gateway keeps its Chat buttons', () => {
    // A script job's session is never created; the server says so explicitly.
    expect(runRow({ sessionKey: 'cron:j:run:ab', chatAvailable: false }, rel).chatAvailable).toBe(
      false,
    )
    // Field absent — we cannot know, so do not hide what used to work.
    expect(runRow({ sessionKey: 'cron:j:run:ab' }, rel).chatAvailable).toBe(true)
  })
  it('carries the run id and truncation flag through for the lazy output fetch', () => {
    expect(runRow({ id: 'run-9', summary: 'head…', summaryTruncated: true }, rel)).toMatchObject({
      runId: 'run-9',
      truncated: true,
    })
  })
  it('falls back for a string / absent deliveryStatus and missing fields', () => {
    expect(runRow({ delivery_status: 'queued', status: 'error' }, rel)).toMatchObject({
      delivery: 'queued',
      statusOk: false,
      duration: '—',
      reply: '—',
      replyFull: '',
      timeLabel: '—',
      sessionKey: '',
    })
    expect(runRow({}, rel)).toMatchObject({ status: 'unknown', delivery: '—' })
  })
  it('flattens multi-line script stdout for the cell but keeps it whole', () => {
    // A script job's stdout is the whole result, and it is routinely multi-line
    // and longer than the cell — the preview must not be the only copy.
    const stdout = 'line one\nline two\n' + 'x'.repeat(200)
    const row = runRow({ status: 'ok', summary: stdout }, rel)

    expect(row.reply).not.toContain('\n')
    expect(row.reply.startsWith('line one line two')).toBe(true)
    expect(row.reply).toHaveLength(120)
    expect(row.replyFull).toBe(stdout)
  })
})

describe('formatDuration', () => {
  it('formats s / m+s / h+m / d+h', () => {
    expect(formatDuration(5_000)).toBe('5s')
    expect(formatDuration(65_000)).toBe('1m 5s')
    expect(formatDuration(3_660_000)).toBe('1h 1m')
    expect(formatDuration(90_000_000)).toBe('1d 1h')
  })
})

describe('humanCountdown / humanCountdownPast', () => {
  it('signs the countdown', () => {
    expect(humanCountdown(new Date(NOW + 5 * 60_000), NOW)).toBe('in 5m 0s')
    expect(humanCountdown(new Date(NOW), NOW)).toBe('now')
    expect(humanCountdown(new Date(NOW - 5 * 60_000), NOW)).toBe('5m 0s ago')
  })
  it('past-facing formatter', () => {
    expect(humanCountdownPast(new Date(NOW), NOW)).toBe('just now')
    expect(humanCountdownPast(new Date(NOW - 5 * 60_000), NOW)).toBe('5m 0s ago')
    expect(humanCountdownPast(new Date(NOW + 5 * 60_000), NOW)).toBe('in 5m 0s')
  })
})

describe('humanTime', () => {
  it('labels today / tomorrow / a dated weekday', () => {
    expect(humanTime(new Date(NOW + 3 * 3600_000), NOW)).toMatch(/^today /)
    expect(humanTime(new Date(NOW + 26 * 3600_000), NOW)).toMatch(/^tomorrow /)
    expect(humanTime(new Date(NOW + 5 * 86400_000), NOW)).not.toMatch(/^(today|tomorrow) /)
  })
})

describe('parseField', () => {
  it('handles wildcard, list, range, step, and names', () => {
    expect(parseField('*', 0, 59).all).toBe(true)
    expect([...parseField('1,3,5', 0, 59).set!]).toEqual([1, 3, 5])
    expect([...parseField('1-3', 0, 59).set!]).toEqual([1, 2, 3])
    expect([...parseField('*/15', 0, 59).set!]).toEqual([0, 15, 30, 45])
    expect([
      ...parseField('mon-fri', 0, 6, { sun: 0, mon: 1, tue: 2, wed: 3, thu: 4, fri: 5, sat: 6 })
        .set!,
    ]).toEqual([1, 2, 3, 4, 5])
  })
})

describe('parseCron', () => {
  it('returns null for non-5-field or garbage input', () => {
    expect(parseCron('')).toBeNull()
    expect(parseCron('0 9 * *')).toBeNull()
    expect(parseCron('0 9 * * * *')).toBeNull()
  })
  it('parses a 5-field expression; Sunday via 0 lands in the dow set', () => {
    const p = parseCron('0 9 * * 0')
    expect(p).not.toBeNull()
    expect(p!.dow.set!.has(0)).toBe(true)
  })
  const days = (dow: string) => [...parseCron(`0 9 * * ${dow}`)!.dow.set!].sort((a, b) => a - b)
  it('reads Sunday written as 7, alone and in a range, as the scheduler does', () => {
    expect(days('7')).toEqual([0])
    expect(days('5-7')).toEqual([0, 5, 6])
    expect(days('1-7')).toEqual([0, 1, 2, 3, 4, 5, 6])
    expect(days('sat-sun')).toEqual([0, 6])
    expect(days('sun-wed')).toEqual([0, 1, 2, 3])
    expect(days('*/2')).toEqual([0, 2, 4, 6])
  })
  it('steps from a single value to the end of the field', () => {
    expect([...parseCron('5/15 * * * *')!.minute.set!]).toEqual([5, 20, 35, 50])
    expect([...parseCron('0 8/6 * * *')!.hour.set!]).toEqual([8, 14, 20])
    expect(days('1/2')).toEqual([1, 3, 5])
    // The seven days are 0-6: a step from the last one covers the whole week.
    expect(days('6/2')).toEqual([0, 2, 4, 6])
    expect(days('7/3')).toEqual([0, 3, 6])
  })
})

describe('nextRuns', () => {
  it('returns the next N fire times from a fixed start', () => {
    // "every day at 09:00" — from NOW (09:00Z) the next fires are on subsequent
    // days. Assert count + strictly increasing + all in the future.
    const p = parseCron('0 9 * * *')
    const runs = nextRuns(p, 3, NOW)
    expect(runs).toHaveLength(3)
    for (let i = 1; i < runs.length; i++) {
      expect(runs[i]!.getTime()).toBeGreaterThan(runs[i - 1]!.getTime())
    }
    expect(runs[0]!.getTime()).toBeGreaterThan(NOW)
  })
  it('fires on Sunday for a schedule that names it 7', () => {
    const from = Date.UTC(2026, 8, 10, 12, 0) // Thursday
    const runs = nextRuns(parseCron('0 9 * * 7'), 2, from, '')
    expect(runs.map((d) => d.toISOString())).toEqual([
      '2026-09-13T09:00:00.000Z',
      '2026-09-20T09:00:00.000Z',
    ])
  })
  it('returns [] for an unparseable expression', () => {
    expect(nextRuns(parseCron('nope'), 3, NOW)).toEqual([])
  })
  it('evaluates in the job zone: empty is UTC, as the scheduler does', () => {
    const from = Date.UTC(2026, 10, 10, 4, 0) // 2026-11-10 04:00Z
    const iso = (zone: string) =>
      nextRuns(parseCron('0 9 * * *'), 2, from, zone).map((d) => d.toISOString())
    expect(iso('')).toEqual(['2026-11-10T09:00:00.000Z', '2026-11-11T09:00:00.000Z'])
    expect(iso('UTC')).toEqual(iso(''))
    // 09:00 in Ho Chi Minh City (UTC+7) is 02:00Z: today's has passed.
    expect(iso('Asia/Bangkok')).toEqual(['2026-11-11T02:00:00.000Z', '2026-11-12T02:00:00.000Z'])
    expect(nextRuns(parseCron('0 9 * * *'), 2, from, 'Not/A_Zone')).toEqual([])
  })
  it('follows a daylight-saving change in the job zone', () => {
    // New York leaves DST on 2026-11-01: 09:00 is 13:00Z before, 14:00Z after.
    const from = Date.UTC(2026, 9, 31, 12, 0)
    const runs = nextRuns(parseCron('0 9 * * *'), 2, from, 'America/New_York')
    expect(runs.map((d) => d.toISOString())).toEqual([
      '2026-10-31T13:00:00.000Z',
      '2026-11-01T14:00:00.000Z',
    ])
  })
})

describe('explainCron', () => {
  it('describes common patterns', () => {
    expect(explainCron('* * * * *')).toBe('Every minute')
    expect(explainCron('30 * * * *')).toBe('Every hour at :30')
    expect(explainCron('0 9 * * *')).toBe('Every day at 09:00')
    expect(explainCron('0 9 * * 1-5')).toBe('Weekdays at 09:00')
    expect(explainCron('0 0 * * 0,6')).toBe('Weekends at 00:00')
    expect(explainCron('*/15 * * * *')).toBe('Every 15 minutes')
    expect(explainCron('0 0 1 * *')).toBe('Day 1 of every month at 00:00')
  })
  it('returns "" for an unparseable expression', () => {
    expect(explainCron('nope')).toBe('')
  })
  it('falls back to an at-minute/hour phrasing for uncommon cadences', () => {
    expect(explainCron('5 8,20 * * *')).toContain('at minute')
  })
})

// ═══════════════════════════════════════════════════════════════════════════
// Create / Edit panel builders
// ═══════════════════════════════════════════════════════════════════════════

import {
  EMPTY_CRON_FORM,
  activeChatSessionKey,
  buildDelivery,
  buildFailureDest,
  targetsForChannel,
  buildSavePayload,
  canonicalSessionKey,
  deliveryFormFromJob,
  jobSessionKey,
  joinScriptArgs,
  resolveTarget,
  seedForm,
  validateScriptPath,
  type CronForm,
} from './logic'

function form(overrides: Partial<CronForm> = {}): CronForm {
  return { ...EMPTY_CRON_FORM, ...overrides }
}

describe('canonicalSessionKey', () => {
  it('normalizes the legacy aliases', () => {
    expect(canonicalSessionKey('')).toBe('')
    expect(canonicalSessionKey('  ')).toBe('')
    expect(canonicalSessionKey('default')).toBe('agent:main:webchat:default')
    expect(canonicalSessionKey('webchat:default')).toBe('agent:main:webchat:default')
    expect(canonicalSessionKey('agent:default:webchat:x')).toBe('agent:main:webchat:x')
    expect(canonicalSessionKey('sess-abc')).toBe('agent:main:webchat:abc')
    expect(canonicalSessionKey('agent:main:webchat:z')).toBe('agent:main:webchat:z')
  })
})

describe('jobSessionKey', () => {
  it('resolves across the field aliases in order', () => {
    expect(jobSessionKey(null)).toBe('')
    expect(jobSessionKey({ origin_session_key: 'a' })).toBe('a')
    expect(jobSessionKey({ targetSessionKey: 'b' })).toBe('b')
    expect(jobSessionKey({ session_key: 'c' })).toBe('c')
    expect(jobSessionKey({ originSessionKey: 'first', sessionKey: 'later' })).toBe('first')
  })
})

describe('activeChatSessionKey', () => {
  it('prefers the (canonicalized) URL session, else the stored one', () => {
    expect(activeChatSessionKey('sess-abc', 'agent:main:webchat:stored')).toBe(
      'agent:main:webchat:abc',
    )
    expect(activeChatSessionKey('', 'default')).toBe('agent:main:webchat:default')
    expect(activeChatSessionKey('', '')).toBe('')
  })
})

describe('seedForm', () => {
  it('create seed: reminder default, isolated target, cron kind, agent main', () => {
    const f = seedForm(null, null, 'agent:main:webchat:live')
    expect(f.payloadKind).toBe('reminder')
    expect(f.sessionTarget).toBe('isolated')
    expect(f.scheduleKind).toBe('cron')
    expect(f.agentId).toBe('main')
    expect(f.enabled).toBe(true)
    expect(f.targetSessionKey).toBe('agent:main:webchat:live')
  })
  it('create seed honors a template (name/expression/payloadKind/message)', () => {
    const f = seedForm(
      null,
      { name: 'Standup', expression: '0 9 * * 1-5', payloadKind: 'agent_turn', message: 'go' },
      '',
    )
    expect(f.name).toBe('Standup')
    expect(f.cron).toBe('0 9 * * 1-5')
    expect(f.payloadKind).toBe('agent_turn')
    expect(f.message).toBe('go')
  })
  it('edit seed: agent_turn default kind, snake/camel fallbacks, message from prompt', () => {
    const f = seedForm(
      {
        id: 'j1',
        name: 'Health',
        enabled: false,
        prompt: 'run',
        expression: '0 * * * *',
        session_target: 'main',
        tz: 'UTC',
        wake_mode: 'next-heartbeat',
      },
      null,
      '',
    )
    expect(f.payloadKind).toBe('agent_turn')
    expect(f.enabled).toBe(false)
    expect(f.message).toBe('run')
    expect(f.sessionTarget).toBe('main')
    expect(f.tz).toBe('UTC')
    expect(f.wakeMode).toBe('next-heartbeat')
  })
  it('edit seed maps every/at scheduleRaw only for the matching kind', () => {
    const every = seedForm({ id: 'e', schedule_kind: 'every', schedule_raw: 300 }, null, '')
    expect(every.scheduleKind).toBe('every')
    expect(every.every).toBe('300')
    expect(every.at).toBe('')
    const at = seedForm(
      { id: 'a', scheduleKind: 'at', scheduleRaw: '2026-05-18T09:00:00Z' },
      null,
      '',
    )
    expect(at.at).toBe('2026-05-18T09:00:00Z')
    expect(at.every).toBe('')
  })
})

describe('deliveryFormFromJob', () => {
  it('no delivery → inferred (empty modes, no echoed tokens)', () => {
    const d = deliveryFormFromJob({ id: 'x' })
    expect(d.deliveryMode).toBe('')
    expect(d.fdMode).toBe('')
    expect(d.deliveryWebhookToken).toBe('')
  })
  it('maps announce/channel → announce and never echoes tokens', () => {
    const d = deliveryFormFromJob({
      id: 'x',
      delivery: {
        mode: 'channel',
        channelName: 'slack',
        to: 'C1',
        accountId: 'acct',
        webhookUrl: 'u',
        bestEffort: true,
      },
    })
    expect(d.deliveryMode).toBe('announce')
    expect(d.deliveryChannel).toBe('slack')
    expect(d.deliveryTo).toBe('C1')
    expect(d.deliveryAccount).toBe('acct')
    expect(d.deliveryBestEffort).toBe(true)
    expect(d.deliveryWebhookToken).toBe('')
  })
  it("preserves 'none' as an explicit user choice", () => {
    expect(deliveryFormFromJob({ id: 'x', delivery: { mode: 'none' } }).deliveryMode).toBe('none')
  })
  it('maps a failure destination (webhook/channel)', () => {
    const d = deliveryFormFromJob({
      id: 'x',
      delivery: {
        mode: 'announce',
        failureDestination: { mode: 'webhook', webhookUrl: 'https://h' },
      },
    })
    expect(d.fdMode).toBe('webhook')
    expect(d.fdWebhookUrl).toBe('https://h')
  })
})

describe('resolveTarget', () => {
  it('system_event → locked main, Event text, no session row', () => {
    expect(resolveTarget('system_event', 'isolated', 'k')).toEqual({
      target: 'main',
      locked: true,
      messageLabel: 'Event text',
      showTargetSessionRow: false,
    })
  })
  it('reminder → locked isolated, Reminder text', () => {
    expect(resolveTarget('reminder', 'current', 'k')).toMatchObject({
      target: 'isolated',
      locked: true,
      messageLabel: 'Reminder text',
    })
  })
  it('agent_turn coerces a stale main → current (with key) or isolated (without)', () => {
    expect(resolveTarget('agent_turn', 'main', 'k').target).toBe('current')
    expect(resolveTarget('agent_turn', 'main', '').target).toBe('isolated')
  })
  it('agent_turn shows the session-key row for current/session', () => {
    expect(resolveTarget('agent_turn', 'current', 'k').showTargetSessionRow).toBe(true)
    expect(resolveTarget('agent_turn', 'session', '').showTargetSessionRow).toBe(true)
    expect(resolveTarget('agent_turn', 'isolated', '').showTargetSessionRow).toBe(false)
  })
})

describe('buildFailureDest', () => {
  it('disabled → null', () => {
    expect(buildFailureDest(form())).toEqual({ ok: true, delivery: null })
  })
  it('webhook requires a URL', () => {
    expect(buildFailureDest(form({ fdMode: 'webhook' }))).toEqual({
      ok: false,
      error: 'Failure-destination webhook URL is required',
    })
    expect(
      buildFailureDest(form({ fdMode: 'webhook', fdWebhookUrl: 'https://h', fdWebhookToken: 't' })),
    ).toEqual({
      ok: true,
      delivery: { mode: 'webhook', webhookUrl: 'https://h', webhookToken: 't' },
    })
  })
  it('channel needs a channel name; keeps it as typed', () => {
    expect(buildFailureDest(form({ fdMode: 'channel', fdTo: 'C1' }))).toEqual({
      ok: false,
      error: 'Failure-destination channel is required',
    })
    expect(
      buildFailureDest(form({ fdMode: 'channel', fdChannel: 'Slack', fdTo: 'C1', fdAccount: 'a' })),
    ).toEqual({
      ok: true,
      delivery: { mode: 'channel', channelName: 'Slack', to: 'C1', accountId: 'a' },
    })
  })
})

describe('buildDelivery', () => {
  it('nothing set → null', () => {
    expect(buildDelivery(form())).toEqual({ ok: true, delivery: null })
  })
  it('none mode', () => {
    expect(buildDelivery(form({ deliveryMode: 'none' }))).toEqual({
      ok: true,
      delivery: { mode: 'none' },
    })
  })
  it('webhook requires a URL; carries token + bestEffort', () => {
    expect(buildDelivery(form({ deliveryMode: 'webhook' }))).toEqual({
      ok: false,
      error: 'Webhook URL is required for webhook delivery',
    })
    expect(
      buildDelivery(
        form({
          deliveryMode: 'webhook',
          deliveryWebhookUrl: 'https://h',
          deliveryWebhookToken: 't',
          deliveryBestEffort: true,
        }),
      ),
    ).toEqual({
      ok: true,
      delivery: { mode: 'webhook', webhookUrl: 'https://h', webhookToken: 't', bestEffort: true },
    })
  })
  it('announce keeps the channel name as typed, includes to/account', () => {
    expect(
      buildDelivery(
        form({ deliveryMode: 'announce', deliveryChannel: 'MyTele', deliveryTo: 'C1' }),
      ),
    ).toEqual({
      ok: true,
      delivery: { mode: 'announce', channelName: 'MyTele', to: 'C1' },
    })
  })
  it('nests a failure destination', () => {
    expect(
      buildDelivery(
        form({
          deliveryMode: 'announce',
          deliveryChannel: 'slack',
          fdMode: 'channel',
          fdChannel: 'ops',
        }),
      ),
    ).toEqual({
      ok: true,
      delivery: {
        mode: 'announce',
        channelName: 'slack',
        failureDestination: { mode: 'channel', channelName: 'ops' },
      },
    })
  })
  it('propagates a failure-dest validation error', () => {
    expect(buildDelivery(form({ deliveryMode: 'announce', fdMode: 'webhook' }))).toEqual({
      ok: false,
      error: 'Failure-destination webhook URL is required',
    })
  })
  it('standalone failure-destination patch when only fd is set', () => {
    expect(buildDelivery(form({ fdMode: 'channel', fdChannel: 'ops' }))).toEqual({
      ok: true,
      delivery: { failureDestination: { mode: 'channel', channelName: 'ops' } },
    })
  })
})

describe('buildSavePayload', () => {
  it('requires a name', () => {
    expect(buildSavePayload(form(), null, '')).toEqual({ ok: false, error: 'Name is required' })
  })
  it('create: cron schedule + reminder → cron.create with the right payload', () => {
    const res = buildSavePayload(
      form({ name: 'Standup', payloadKind: 'reminder', cron: '0 9 * * 1-5', message: 'go' }),
      null,
      'agent:main:webchat:live',
    )
    expect(res.ok).toBe(true)
    if (!res.ok) return
    expect(res.method).toBe('cron.create')
    expect(res.payload).toMatchObject({
      name: 'Standup',
      enabled: true,
      payloadKind: 'reminder',
      agentId: 'main',
      sessionTarget: 'isolated',
      text: 'go',
      schedule: { kind: 'cron', expr: '0 9 * * 1-5' },
      // reminder binds the active session as the origin
      originSessionKey: 'agent:main:webchat:live',
    })
    expect(res.payload).not.toHaveProperty('id')
  })
  it('sends permissionMode "default" when the job has no mode of its own, so an edit clears it', () => {
    const res = buildSavePayload(form({ name: 'X', cron: '* * * * *' }), null, '')
    expect(res.ok).toBe(true)
    if (!res.ok) return
    expect(res.payload.permissionMode).toBe('default')
    expect(res.payload).not.toHaveProperty('elevated')
  })
  it.each(['ask', 'auto', 'bypass'] as const)(
    "sends an agent turn's mode under its public name: %s",
    (permissionMode) => {
      const res = buildSavePayload(
        form({ name: 'X', cron: '* * * * *', payloadKind: 'agent_turn', permissionMode }),
        null,
        '',
      )
      expect(res.ok).toBe(true)
      if (!res.ok) return
      expect(res.payload.permissionMode).toBe(permissionMode)
      expect(res.payload).not.toHaveProperty('elevated')
    },
  )
  it('rejects a permission mode on a job kind that never runs an agent turn', () => {
    const res = buildSavePayload(
      form({ name: 'X', cron: '* * * * *', payloadKind: 'reminder', permissionMode: 'auto' }),
      null,
      '',
    )
    expect(res).toEqual({
      ok: false,
      error:
        'A permission mode needs an agent turn. Reminder, system-event and script jobs never run one',
    })
  })
  it('edit: carries {id} and switches to cron.update', () => {
    const res = buildSavePayload(form({ name: 'X', cron: '* * * * *' }), { id: 'job-9' }, '')
    expect(res.ok).toBe(true)
    if (!res.ok) return
    expect(res.method).toBe('cron.update')
    expect(res.payload.id).toBe('job-9')
  })
  it('every: requires a positive integer interval', () => {
    expect(
      buildSavePayload(form({ name: 'X', scheduleKind: 'every', every: '0' }), null, ''),
    ).toEqual({
      ok: false,
      error: 'Interval must be an integer number of seconds',
    })
    const res = buildSavePayload(form({ name: 'X', scheduleKind: 'every', every: '60' }), null, '')
    expect(res.ok && res.payload.schedule).toEqual({ kind: 'every', every_seconds: 60 })
  })
  it('at: requires an ISO time', () => {
    expect(buildSavePayload(form({ name: 'X', scheduleKind: 'at', at: '' }), null, '')).toEqual({
      ok: false,
      error: 'ISO time is required',
    })
    const res = buildSavePayload(
      form({ name: 'X', scheduleKind: 'at', at: '2026-05-18T09:00:00Z' }),
      null,
      '',
    )
    expect(res.ok && res.payload.schedule).toEqual({ kind: 'at', at: '2026-05-18T09:00:00Z' })
  })
  it('tz stamps the payload and the cron schedule', () => {
    const res = buildSavePayload(
      form({ name: 'X', cron: '0 9 * * *', tz: 'Asia/Shanghai' }),
      null,
      '',
    )
    expect(res.ok).toBe(true)
    if (!res.ok) return
    expect(res.payload.tz).toBe('Asia/Shanghai')
    expect(res.payload.schedule).toMatchObject({ kind: 'cron', tz: 'Asia/Shanghai' })
  })
  it('edit: clearing the tz sends an explicit empty tz, not an omission', () => {
    const res = buildSavePayload(
      form({ name: 'X', cron: '0 9 * * *', tz: '' }),
      { id: 'job-9', tz: 'America/New_York' },
      '',
    )
    expect(res.ok).toBe(true)
    if (!res.ok) return
    expect(res.method).toBe('cron.update')
    expect(res.payload.tz).toBe('')
    expect(res.payload.schedule).toEqual({ kind: 'cron', expr: '0 9 * * *', tz: '' })
  })
  it('wakeMode is included only when not "now"', () => {
    const now = buildSavePayload(form({ name: 'X', cron: '* * * * *', wakeMode: 'now' }), null, '')
    expect(now.ok && now.payload).not.toHaveProperty('wakeMode')
    const nh = buildSavePayload(
      form({ name: 'X', cron: '* * * * *', wakeMode: 'next-heartbeat' }),
      null,
      '',
    )
    expect(nh.ok && nh.payload.wakeMode).toBe('next-heartbeat')
  })
  it('edit: going back to wake "now" is sent, since an omission keeps the old mode', () => {
    const job = { id: 'job-9', wakeMode: 'next-heartbeat', expression: '* * * * *', name: 'X' }
    const res = buildSavePayload({ ...seedForm(job, null, ''), wakeMode: 'now' }, job, '')
    expect(res.ok && res.payload.wakeMode).toBe('now')
  })
  it('edit: a reminder stays with the chat it was made in', () => {
    const save = (job: RawJob) =>
      buildSavePayload(
        { ...seedForm(job, null, 'agent:main:webchat:open'), payloadKind: 'reminder' },
        job,
        'agent:main:webchat:open',
      )
    const base = { id: 'job-9', name: 'X', expression: '* * * * *' }
    const kept = save({
      ...base,
      payloadKind: 'reminder',
      originSessionKey: 'agent:main:webchat:a',
    })
    expect(kept.ok && kept.payload).not.toHaveProperty('originSessionKey')
    // One made without a chat (from the CLI) does not get one by being renamed.
    const none = save({ ...base, payloadKind: 'reminder', originSessionKey: '' })
    expect(none.ok && none.payload).not.toHaveProperty('originSessionKey')
    // A system event has no chat of its own: turned into a reminder it takes this one.
    const turned = save({ ...base, payloadKind: 'system_event', sessionTarget: 'main' })
    expect(turned.ok && turned.payload.originSessionKey).toBe('agent:main:webchat:open')
  })
  it('edit: a job in a named session stays there, not in the chat that made it', () => {
    const job: RawJob = {
      id: 'job-9',
      name: 'X',
      expression: '* * * * *',
      payloadKind: 'agent_turn',
      sessionTarget: 'session',
      targetSessionKey: 'agent:main:webchat:reports',
      originSessionKey: 'agent:main:webchat:a',
    }
    const res = buildSavePayload(seedForm(job, null, ''), job, '')
    expect(res.ok && res.payload.targetSessionKey).toBe('agent:main:webchat:reports')
  })
  it('agent_turn current: binds the session key three ways; errors without one', () => {
    const missing = buildSavePayload(
      form({ name: 'X', cron: '* * * * *', payloadKind: 'agent_turn', sessionTarget: 'current' }),
      null,
      '',
    )
    expect(missing).toEqual({ ok: false, error: 'Current session key is required' })
    const bound = buildSavePayload(
      form({ name: 'X', cron: '* * * * *', payloadKind: 'agent_turn', sessionTarget: 'current' }),
      null,
      'agent:main:webchat:live',
    )
    expect(bound.ok).toBe(true)
    if (!bound.ok) return
    expect(bound.payload).toMatchObject({
      sessionKey: 'agent:main:webchat:live',
      targetSessionKey: 'agent:main:webchat:live',
      originSessionKey: 'agent:main:webchat:live',
    })
  })
  it('agent_turn session: requires a named key', () => {
    expect(
      buildSavePayload(
        form({ name: 'X', cron: '* * * * *', payloadKind: 'agent_turn', sessionTarget: 'session' }),
        null,
        '',
      ),
    ).toEqual({ ok: false, error: 'Named session key is required' })
    const ok = buildSavePayload(
      form({
        name: 'X',
        cron: '* * * * *',
        payloadKind: 'agent_turn',
        sessionTarget: 'session',
        targetSessionKey: 'agent:main:webchat:k',
      }),
      null,
      '',
    )
    expect(ok.ok && ok.payload.targetSessionKey).toBe('agent:main:webchat:k')
  })
  it('system_event forces sessionTarget main regardless of the form', () => {
    const res = buildSavePayload(
      form({ name: 'X', cron: '* * * * *', payloadKind: 'system_event', sessionTarget: 'current' }),
      null,
      '',
    )
    expect(res.ok && res.payload.sessionTarget).toBe('main')
  })
  it('edit: switching the failure alert off is sent when the delivery is the default', () => {
    const job: RawJob = {
      id: 'job-9',
      name: 'X',
      expression: '* * * * *',
      delivery: {
        mode: 'origin',
        failureDestination: { mode: 'webhook', webhookUrl: 'https://h' },
      },
    }
    const off = buildSavePayload({ ...seedForm(job, null, ''), fdMode: '' }, job, '')
    expect(off.ok && off.payload.delivery).toEqual({ failureDestination: null })
    // A job without an alert still sends no delivery block.
    const plain = { ...job, delivery: { mode: 'origin' } }
    const none = buildSavePayload(seedForm(plain, null, ''), plain, '')
    expect(none.ok && none.payload).not.toHaveProperty('delivery')
  })
  it('propagates a delivery validation error before saving', () => {
    expect(
      buildSavePayload(form({ name: 'X', cron: '* * * * *', deliveryMode: 'webhook' }), null, ''),
    ).toEqual({ ok: false, error: 'Webhook URL is required for webhook delivery' })
  })
})

describe('script jobs', () => {
  it('locks a script job to an isolated session', () => {
    expect(resolveTarget('script', 'current', 'k')).toMatchObject({
      target: 'isolated',
      locked: true,
      showTargetSessionRow: false,
    })
  })

  it('accepts a relative script path', () => {
    expect(validateScriptPath('watch-memory.sh')).toBe('')
    expect(validateScriptPath('watchers/disk.py')).toBe('')
  })

  it('refuses a path that leaves the scripts directory', () => {
    expect(validateScriptPath('')).toMatch(/required/)
    expect(validateScriptPath('/etc/passwd')).toMatch(/relative/)
    expect(validateScriptPath('~/evil.sh')).toMatch(/relative/)
    expect(validateScriptPath('../escape.sh')).toMatch(/inside/)
  })

  it('sends the script and workdir with an isolated target', () => {
    const res = buildSavePayload(
      form({
        name: 'Memory watchdog',
        payloadKind: 'script',
        script: 'watch-memory.sh',
        workdir: '/srv/app',
        cron: '*/5 * * * *',
      }),
      null,
      'agent:main:webchat:abc',
    )

    expect(res.ok).toBe(true)
    expect(res.ok && res.payload).toMatchObject({
      payloadKind: 'script',
      script: 'watch-memory.sh',
      workdir: '/srv/app',
      sessionTarget: 'isolated',
    })
  })

  it('refuses to save a script job without a script', () => {
    expect(
      buildSavePayload(form({ name: 'X', payloadKind: 'script', cron: '* * * * *' }), null, ''),
    ).toEqual({ ok: false, error: 'Script path is required' })
  })

  it('refuses a permission mode on a script job — there is no agent turn to run under it', () => {
    const res = buildSavePayload(
      form({
        name: 'X',
        payloadKind: 'script',
        script: 'watch.sh',
        cron: '* * * * *',
        permissionMode: 'bypass',
      }),
      null,
      '',
    )

    expect(res.ok).toBe(false)
  })

  it('seeds the script fields when editing', () => {
    const seeded = seedForm(
      {
        id: 'j1',
        payloadKind: 'script',
        script: 'watch.sh',
        workdir: '/srv',
        scriptArgs: ['--url', 'https://example.com/feed.xml'],
      },
      null,
      '',
    )

    expect(seeded.payloadKind).toBe('script')
    expect(seeded.script).toBe('watch.sh')
    expect(seeded.workdir).toBe('/srv')
    expect(seeded.scriptArgs).toBe('--url https://example.com/feed.xml')
  })

  it('quotes stored args that contain spaces so the round trip survives', () => {
    expect(joinScriptArgs(['--name', 'my feed', '--limit', '5'])).toBe('--name "my feed" --limit 5')
    expect(joinScriptArgs(undefined)).toBe('')
    expect(joinScriptArgs('--already text')).toBe('--already text')
  })

  it('quotes backslashes, quotes and empty args, which the split would eat', () => {
    expect(joinScriptArgs(['--match', String.raw`^\d+$`])).toBe(String.raw`--match "^\\d+$"`)
    expect(joinScriptArgs([String.raw`C:\feeds\a b`])).toBe(String.raw`"C:\\feeds\\a b"`)
    expect(joinScriptArgs(['say "hi"', "it's"])).toBe(String.raw`"say \"hi\"" "it's"`)
    expect(joinScriptArgs(['--prefix', ''])).toBe('--prefix ""')
  })

  it('sends script args as the typed line', () => {
    const res = buildSavePayload(
      form({
        name: 'Feed',
        payloadKind: 'script',
        script: 'watch_rss.py',
        scriptArgs: '--url https://example.com/feed.xml',
        cron: '*/5 * * * *',
      }),
      null,
      '',
    )

    expect(res.ok && res.payload.scriptArgs).toBe('--url https://example.com/feed.xml')
  })
})

describe('pre-run script on an agent turn', () => {
  it('sends the script alongside the prompt', () => {
    const res = buildSavePayload(
      form({
        name: 'Triage',
        payloadKind: 'agent_turn',
        message: 'Summarize anything urgent.',
        script: 'watch_github.py',
        scriptArgs: '--repo owner/name',
        cron: '*/15 * * * *',
      }),
      null,
      '',
    )

    expect(res.ok).toBe(true)
    expect(res.ok && res.payload).toMatchObject({
      payloadKind: 'agent_turn',
      text: 'Summarize anything urgent.',
      script: 'watch_github.py',
      scriptArgs: '--repo owner/name',
    })
  })

  it('sends an empty script so clearing the field actually clears it', () => {
    // An omitted key means "keep what the job had" on the update path, so a
    // blank field has to travel as an explicit empty string.
    const res = buildSavePayload(
      form({
        name: 'Plain turn',
        payloadKind: 'agent_turn',
        message: 'Do the thing.',
        cron: '0 * * * *',
      }),
      null,
      '',
    )

    expect(res.ok).toBe(true)
    expect(res.ok && res.payload.script).toBe('')
  })

  it('still validates the path when one is given', () => {
    const res = buildSavePayload(
      form({
        name: 'Triage',
        payloadKind: 'agent_turn',
        message: 'Summarize.',
        script: '/etc/passwd',
        cron: '0 * * * *',
      }),
      null,
      '',
    )

    expect(res).toEqual({
      ok: false,
      error: 'Script path must be relative to ~/.agentos/scripts/ — use just the file name',
    })
  })
})

describe('jobPermissionMode', () => {
  it('is empty for a job without a mode of its own', () => {
    expect(jobPermissionMode({ id: 'x' })).toBe('')
    expect(jobPermissionMode({ id: 'x', permissionMode: null })).toBe('')
    expect(jobPermissionMode(null)).toBe('')
  })
  it('reads the public name off the wire', () => {
    expect(jobPermissionMode({ id: 'x', permissionMode: 'ask' })).toBe('ask')
    // The public name wins over the stored token it travels next to.
    expect(jobPermissionMode({ id: 'x', permissionMode: 'auto', elevated: 'bypass' })).toBe('auto')
  })
  it('translates the stored token of a gateway that sends no public name', () => {
    // The trap: the token `bypass` is Auto, `full` is Bypass permissions.
    expect(jobPermissionMode({ id: 'x', elevated: 'on' })).toBe('ask')
    expect(jobPermissionMode({ id: 'x', elevated: 'bypass' })).toBe('auto')
    expect(jobPermissionMode({ id: 'x', toolPolicy: { elevated: 'full' } })).toBe('bypass')
  })
  it('ignores a name it does not know', () => {
    expect(jobPermissionMode({ id: 'x', permissionMode: 'full' })).toBe('')
  })
})

describe('seedForm permission mode', () => {
  it('seeds the form from the job and defaults a new job to Default', () => {
    expect(seedForm({ id: 'x', permissionMode: 'bypass' }, null, '').permissionMode).toBe('bypass')
    expect(seedForm({ id: 'x' }, null, '').permissionMode).toBe('default')
    expect(seedForm(null, null, '').permissionMode).toBe('default')
  })
})

describe('jobElevated', () => {
  it('returns empty for a default read-only job', () => {
    expect(jobElevated({ id: 'x' })).toBe('')
    expect(jobElevated(null)).toBe('')
  })
  it('reads the top-level wire field', () => {
    expect(jobElevated({ id: 'x', elevated: 'bypass' })).toBe('bypass')
    expect(jobElevated({ id: 'x', effectiveElevated: 'bypass' })).toBe('bypass')
  })
  it('falls back to the policy blob the mode is stored in', () => {
    expect(jobElevated({ id: 'x', toolPolicy: { elevated: 'full' } })).toBe('full')
  })
  it('ignores a null wire field rather than reporting it as a mode', () => {
    expect(jobElevated({ id: 'x', elevated: null })).toBe('')
  })
})

describe('jobRuntimeHealth', () => {
  it('prefers the health block when the gateway sends one', () => {
    expect(
      jobRuntimeHealth({
        health: { consecutive_failures: 3, last_error: ' boom ', degraded: true },
        consecutive_errors: 0,
      }),
    ).toEqual({ consecutiveFailures: 3, lastError: 'boom', degraded: true, source: 'health' })
    expect(jobRuntimeHealth({ health: { consecutiveFailures: 1, lastError: 'x' } })).toMatchObject({
      consecutiveFailures: 1,
      degraded: false,
    })
  })

  it('falls back to consecutive_errors and lastResult on older engines', () => {
    expect(jobRuntimeHealth({ consecutive_errors: 3, lastResult: 'provider 429' })).toEqual({
      consecutiveFailures: 3,
      lastError: 'provider 429',
      degraded: true,
      source: 'legacy',
    })
    // The engine's threshold: two failures are a streak, not yet degraded.
    expect(jobRuntimeHealth({ consecutive_errors: 2 })).toMatchObject({
      consecutiveFailures: 2,
      degraded: false,
    })
    expect(jobRuntimeHealth({ consecutive_errors: 0 })).toMatchObject({ degraded: false })
    expect(jobRuntimeHealth({ consecutive_errors: 0, status: 'failed' })).toMatchObject({
      degraded: true,
    })
  })

  it('says nothing when the job carries neither', () => {
    expect(jobRuntimeHealth({ id: 'j', enabled: true })).toBeNull()
  })
})

describe('targetsForChannel', () => {
  const rows = [{ id: '1', label: 'Alice', kind: 'dm' }]
  const targets = { MyTele: rows }

  it('finds the recipients of a channel by its real name', () => {
    expect(targetsForChannel(targets, 'MyTele')).toEqual(rows)
  })

  it('finds them for a job saved with the name in another case', () => {
    expect(targetsForChannel(targets, ' mytele ')).toEqual(rows)
  })

  it('prefers an exact match over one differing only by case', () => {
    const exact = [{ id: '2', label: 'Bob', kind: 'dm' }]
    expect(targetsForChannel({ MyTele: rows, mytele: exact }, 'mytele')).toEqual(exact)
  })

  it('offers nothing for an unknown channel or no targets', () => {
    expect(targetsForChannel(targets, 'other')).toEqual([])
    expect(targetsForChannel(undefined, 'MyTele')).toEqual([])
    expect(targetsForChannel(targets, '')).toEqual([])
  })
})
