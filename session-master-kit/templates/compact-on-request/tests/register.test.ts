import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

import { register } from '../hooks/register'

const turn = (answer: string, more: object = {}) =>
  ({ answer, durationMs: 1, isAborted: false, turnId: 't', reason: 'answer', ...more }) as any

type Setting = { python3?: string; python?: string } // what each interpreter prints; absent = it cannot start

const world = (on: On, tokens: number, busy = 0, setting: Setting = { python3: 'on' }) => {
  const seen = { compacts: 0, tries: 0, nudges: 0, runs: [] as string[] }
  on('session.root' as any, () => ({ value: '/project' }) as any)
  on('ui.log', () => ({ value: undefined }) as any)
  on('process.run' as any, (_, e: any) => {
    const [python, ...rest] = e.argv
    seen.runs.push(`${python} ${rest.join(' ')} in ${e.init?.cwd}`)
    const out = setting[python as keyof Setting]
    if (out === undefined) throw new Error('not found')
    return { value: { exitCode: out === 'fails' ? 1 : 0, stdout: `${out}\n`, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } } as any
  })
  const clock = mock.clock(on)
  on('turn.complete', (_, e) => ({ text: e.answer }))
  on('ui.toast', () => ({ value: undefined }) as any)
  on('session.usage' as any, () => ({ value: { startedAt: 0, context: { tokens, window: 1_000_000 }, rateLimits: [] } }) as any)
  on('prompt.submit', (_, e) => {
    seen.nudges += 1
    return { text: e.text } as any
  })
  on('session.compact', () => {
    seen.tries += 1
    if (seen.tries <= busy) throw new Error('a turn runs')
    seen.compacts += 1
    return { messages: [{ role: 'user', text: 'summary', toolUses: [], toolResults: [] }] } as any
  })
  return { seen, clock }
}

test('the marker as last line compacts once', async ($, on) => {
  const { seen, clock } = world(on, 300_000)
  await $.turn.complete(turn('Done.\n\n[[compact now]]\n'))
  await clock.advance(5_000)
  await $.turn.complete(turn('next answer'))
  await clock.advance(5_000)
  expect(seen.compacts).toBe(1)
  expect(seen.nudges).toBe(1)
})

test('a compaction nobody requested gets no nudge', async ($, on) => {
  const { seen, clock } = world(on, 300_000)
  await $.session.compact({ trigger: 'manual', messages: [{ role: 'user', text: 'hello', toolUses: [], toolResults: [] }] } as any)
  await clock.advance(5_000)
  expect(seen.compacts).toBe(1)
  expect(seen.nudges).toBe(0)
})

test('quoted marker, agent, aborted turn and small context do nothing', async ($, on) => {
  const { seen, clock } = world(on, 300_000)
  await $.turn.complete(turn('I write [[compact now]] at the end'))
  await $.turn.complete(turn('[[compact now]]\nmore text'))
  await $.turn.complete(turn('[[compact now]]', { agentId: 'a1' }))
  await $.turn.complete(turn('[[compact now]]', { reason: 'aborted', isAborted: true }))
  await clock.advance(5_000)
  expect(seen.tries).toBe(0)
})

test('a running turn: tried again when it ends', async ($, on) => {
  const { seen, clock } = world(on, 300_000, 1)
  await $.turn.complete(turn('[[compact now]]'))
  await clock.advance(5_000)
  expect(seen.compacts).toBe(0)
  await $.turn.complete(turn('answer of the other turn'))
  await clock.advance(5_000)
  expect(seen.compacts).toBe(1)
})

test('small context is skipped', async ($, on) => {
  const { seen, clock } = world(on, 50_000)
  await $.turn.complete(turn('[[compact now]]'))
  await clock.advance(5_000)
  expect(seen.tries).toBe(0)
})

const RUN = '-I session-master-kit/master.py self-compaction in /project'

test('setting off: the marker is ignored', async ($, on) => {
  const { seen, clock } = world(on, 300_000, 0, { python3: 'off', python: 'on' })
  await $.turn.complete(turn('[[compact now]]'))
  await clock.advance(5_000)
  expect(seen.tries).toBe(0)
  expect(seen.runs).toEqual([`python3 ${RUN}`])
})

test('python3 that cannot start or fails: python answers', async ($, on) => {
  const setting: Setting = { python: 'on' }
  const { seen, clock } = world(on, 300_000, 0, setting)
  await $.turn.complete(turn('[[compact now]]'))
  await clock.advance(5_000)
  setting.python3 = 'fails'
  await $.turn.complete(turn('[[compact now]]'))
  await clock.advance(5_000)
  expect(seen.compacts).toBe(2)
  // read at the marker and again before the compaction
  expect(seen.runs).toEqual(Array(4).fill([`python3 ${RUN}`, `python ${RUN}`]).flat())
})

test('a setting that cannot be read counts as off', async ($, on) => {
  const { seen, clock } = world(on, 300_000, 0, {})
  await $.turn.complete(turn('[[compact now]]'))
  await clock.advance(5_000)
  expect(seen.tries).toBe(0)
})

// One row per rule: how the compaction attempts end, the steps of the session and what has been seen afterwards.
// The rows drive the hooks with an engine of their own, because the test engine cannot make a compaction fail with a chosen error.
type End = 'ok' | 'busy' | 'headless' | 'skip'
type Row = {
  name: string
  ends?: End[] // per attempt; the last one repeats
  tokens?: number
  setting?: string | null // what the command prints; null = it cannot start
  refused?: boolean // the typed command is refused
  steps: string
  during?: string // step that happens while the setting is read the second time
  usageFails?: boolean // the first read of the context size fails
  want: Partial<{ usages: number; reads: number; tries: number; compacts: number; nudges: number; commands: number }>
  log?: string
  toast?: string
  noLog?: string
  noToast?: boolean
}

const hooks: Record<string, ($: any, e: any, next: any) => Promise<any>> = {}
register(((name: string, hook: any) => {
  hooks[name] = hook
}) as any, undefined as any)

const run = async (row: Row) => {
  let tokens = row.tokens ?? 300_000
  let setting = row.setting === undefined ? 'on' : row.setting
  let timers: (() => unknown)[] = []
  const seen = { usages: 0, reads: 0, tries: 0, compacts: 0, nudges: 0, commands: 0, logs: '', toasts: '' }
  // the next attempt ends as the row says, for the mod's own compaction and for one it did not request
  const attempt = async () => {
    const ends = row.ends ?? ['ok']
    const end = ends[Math.min(seen.tries, ends.length - 1)]
    seen.tries += 1
    if (end === 'busy') throw new Error('a turn runs')
    if (end === 'headless') throw new Error('not available in a headless session')
    if (end === 'skip') return { skip: 'refused' }
    seen.compacts += 1
    return { messages: [] }
  }
  const compaction = (more: object = {}) => hooks['session.compact']!($, { trigger: 'manual', ...more }, attempt)
  const $: any = {
    session: { root: async () => '/project', usage: async () => {
        seen.usages += 1
        if (row.usageFails && seen.usages === 1) throw new Error('no usage')
        return { context: { tokens } }
      }, compact: () => compaction() },
    process: {
      run: async () => {
        if (setting === null) throw new Error('not found')
        seen.reads += 1
        if (seen.reads === 2 && row.during) await steps[row.during]!()
        return { exitCode: 0, stdout: `${setting}\n` }
      },
    },
    command: {
      run: async () => {
        seen.commands += 1
        if (row.refused) throw new Error('no such command')
      },
    },
    prompt: {
      submit: async () => {
        seen.nudges += 1
      },
    },
    clock: { after: (_: number, then: () => unknown) => void timers.push(then) },
    ui: { log: (text: string) => void (seen.logs += `${text}\n`), toast: (text: string) => void (seen.toasts += `${text}\n`) },
  }
  const turn_ = (answer: string, more: object = {}) =>
    hooks['turn.complete']!($, turn(answer, more), async () => ({ text: answer }))
  const settle = async () => {
    for (let round = 0; round < 3; round += 1) {
      const due = timers
      timers = []
      await Promise.all(due.map(async then => then()).map(done => done.catch(() => undefined))) // a timer's failure ends nothing else
      await new Promise(done => setTimeout(done, 0))
    }
  }
  // nothing is left over from the row before
  await turn_('reset', { reason: 'aborted' })
  await hooks['session.compact']!($, { trigger: 'manual' }, async () => ({ skip: 'reset' }))
  timers = []

  const MARK = '[[compact now]]'
  const steps: Record<string, () => unknown> = {
    mark: () => turn_(MARK),
    // the request is dropped before its timer fires
    markabort: async () => {
      await turn_(MARK)
      tokens = 50_000
      await turn_('stopped', { reason: 'aborted' })
    },
    markuser: async () => {
      await turn_(MARK)
      await compaction()
    },
    marks: async () => {
      await turn_(MARK)
      await turn_(MARK)
    },
    plain: () => turn_('an answer'),
    agent: () => turn_(MARK, { agentId: 'a1' }),
    error: () => turn_(MARK, { reason: 'error' }),
    abort: () => turn_('stopped', { reason: 'aborted' }),
    user: () => compaction(), // typed, or started by the limit
    sub: () => compaction({ agentId: 'a1' }),
    pre: () => compaction({ trigger: 'precompute' }),
    small: () => void (tokens = 50_000),
    large: () => void (tokens = 300_000),
    off: () => void (setting = 'off'),
    on: () => void (setting = 'on'),
  }
  for (const step of row.steps.split(' ')) {
    try {
      await steps[step]!()
    } catch {
      // a compaction of the step failed: the hooks have seen it
    }
    await settle()
  }
  return seen
}

const ROWS: Row[] = [
  { name: 'output that is not "on" counts as off', setting: 'maybe', steps: 'mark', want: { tries: 0 } },
  { name: 'empty output counts as off', setting: '', steps: 'mark', want: { tries: 0 } },
  { name: 'an unreadable setting is logged', setting: null, steps: 'mark', want: { tries: 0 }, log: 'cannot be read' },
  { name: 'marker of a turn that ended otherwise', steps: 'error', want: { tries: 0 } },
  { name: 'marker of a sub-agent', steps: 'agent', want: { tries: 0 } },
  { name: 'one nudge, none for a later compaction', steps: 'mark user', want: { compacts: 2, nudges: 1 } },
  { name: 'just below the floor', tokens: 99_999, steps: 'mark', want: { tries: 0 } },
  { name: 'at the floor', tokens: 100_000, steps: 'mark', want: { compacts: 1, nudges: 1 } },
  { name: 'a skipped request does not stay', tokens: 99_999, steps: 'mark large plain', want: { tries: 0 } },
  { name: 'a refused compaction gets no nudge', ends: ['skip'], steps: 'mark plain', want: { tries: 1, nudges: 0 } },
  { name: 'headless: the typed command, once', ends: ['headless'], steps: 'mark plain', want: { tries: 1, commands: 1 }, noLog: 'compact not done' },
  { name: 'headless: one nudge after the queued compaction', ends: ['headless', 'ok'], steps: 'mark user plain', want: { compacts: 1, nudges: 1, commands: 1 } },
  { name: 'headless: sub-agent compaction', ends: ['headless', 'ok'], steps: 'mark sub', want: { compacts: 1, nudges: 0 } },
  { name: 'headless: precomputed compaction', ends: ['headless', 'ok'], steps: 'mark pre', want: { compacts: 1, nudges: 0 } },
  { name: 'headless: queued compaction refused', ends: ['headless', 'skip'], steps: 'mark user', want: { nudges: 0 } },
  { name: 'headless: queued compaction fails', ends: ['headless', 'busy', 'ok'], steps: 'mark user user', want: { compacts: 1, nudges: 0 } },
  { name: 'headless: command refused', ends: ['headless', 'ok'], refused: true, steps: 'mark user', want: { nudges: 0 }, log: 'compact command refused' },
  { name: 'given up after five failures', ends: ['busy'], steps: 'mark plain plain plain plain plain plain', want: { tries: 5 }, toast: 'given up' },
  { name: 'a new request has five tries of its own', ends: ['busy'], steps: 'mark plain plain mark plain plain plain plain plain plain', want: { tries: 8 } },
  { name: 'a stopped turn drops the request', ends: ['busy', 'ok'], steps: 'mark abort plain', want: { tries: 1, compacts: 0 } },
  { name: 'switched off while waiting', ends: ['busy', 'ok'], steps: 'mark off plain', want: { tries: 1, compacts: 0 } },
  { name: 'a request dropped by the switch stays dropped', ends: ['busy', 'ok'], steps: 'mark off plain on plain', want: { tries: 1, compacts: 0 } },
  { name: 'compacted while the setting is read', steps: 'mark', during: 'user', want: { compacts: 1, nudges: 0 } },
  { name: 'stopped while the setting is read', steps: 'mark', during: 'abort', want: { compacts: 0, nudges: 0 } },
  { name: 'two turns end within the wait', steps: 'marks', want: { compacts: 1, nudges: 1 } },
  { name: 'asked anew while the setting is read', steps: 'mark', during: 'mark', want: { reads: 4, compacts: 1, nudges: 1 } },
  { name: 'stopped before the timer: nothing is read', steps: 'markabort', want: { usages: 0, reads: 1, tries: 0 }, noToast: true },
  { name: 'compacted before the timer: nothing is read', steps: 'markuser', want: { usages: 0, reads: 1, compacts: 1 }, noToast: true },
  { name: 'a failed attempt does not block the next request', usageFails: true, steps: 'mark mark', want: { compacts: 1, nudges: 1 } },
  { name: 'another compaction ends the request', ends: ['busy', 'ok'], steps: 'mark user plain', want: { tries: 2, compacts: 1, nudges: 0 } },
  { name: 'a sub-agent compaction does not end it', ends: ['busy', 'ok'], steps: 'mark sub plain', want: { tries: 3, compacts: 2, nudges: 1 } },
  { name: 'a refused compaction does not end it', ends: ['busy', 'skip', 'ok'], steps: 'mark user plain', want: { tries: 3, compacts: 1, nudges: 1 } },
]

for (const row of ROWS) {
  test(row.name, async () => {
    const seen = await run(row)
    for (const [key, value] of Object.entries(row.want)) expect(`${key} ${(seen as any)[key]}`).toBe(`${key} ${value}`)
    if (row.log) expect(seen.logs).toContain(row.log)
    if (row.toast) expect(seen.toasts).toContain(row.toast)
    if (row.noLog) expect(seen.logs.includes(row.noLog)).toBe(false)
    if (row.noToast) expect(seen.toasts).toBe('')
  })
}
