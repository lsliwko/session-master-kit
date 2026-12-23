import type { EngineInterface, Register } from 'claude-code'

// Only the exact last line of the main session's answer counts, so quoting it in a text does nothing.
const MARKER = '[[compact now]]'
// Below this there is nothing worth compacting; it also makes a loop impossible.
const MIN_TOKENS = 100_000
const WAIT_MS = 2_000
// A request that fails this often is given up, with a message.
const MAX_TRIES = 5
// Without a new prompt the session would sit idle after the compaction.
const NUDGE =
  'The conversation was compacted at your own request. Go on with the open next step now; ' +
  'read the handover file first if the summary leaves anything unclear. ' +
  'If nothing can be done now, say in one line what you are waiting for.'

const isRequested = (answer: string): boolean =>
  answer.trimEnd().split('\n').at(-1)?.trim() === MARKER

// The setting "self_compaction" of the project's session-master kit; unreadable counts as off.
const isEnabled = async ($: EngineInterface): Promise<boolean> => {
  const cwd = await $.session.root()

  for (const python of ['python3', 'python']) {
    try {
      const { exitCode, stdout } = await $.process.run([python, '-I', 'session-master-kit/master.py', 'self-compaction'], { cwd })

      if (exitCode === 0) {
        return stdout.trim() === 'on'
      }
    } catch {
      // this interpreter cannot start: the next one is tried
    }
  }

  $.ui.log('the self-compaction setting cannot be read: the marker is ignored')

  return false
}

let isPending = false
let tries = 0
let request = 0 // counts the requests: an attempt acts only on the one it started for
let isCompacting = false
let isNudgeDue = false

const nudge = ($: EngineInterface): void => {
  if (!isNudgeDue) {
    return
  }

  isNudgeDue = false // once per request, whichever way reports the compaction first
  $.prompt.submit({ text: NUDGE }).catch((reason: unknown) => {
    $.ui.log(`nudge refused: ${String(reason)}`)
  })
}

const attempt = async ($: EngineInterface): Promise<void> => {
  const mine = request
  const { context } = await $.session.usage()

  if ((context.tokens ?? 0) < MIN_TOKENS) {
    isPending = false
    $.ui.toast('Compact skipped: the context is still small')

    return
  }

  const enabled = await isEnabled($)

  // the last wait is over: compacted, stopped or asked anew while the setting was read
  if (!isPending || request !== mine) {
    return
  }

  if (!enabled) {
    isPending = false // switched off while the request waited

    return
  }

  try {
    const { skip } = await $.session.compact()
    isPending = false
    isNudgeDue = skip === undefined
    nudge($)
    $.ui.toast(skip === undefined ? 'Compacted on request' : `Compact refused: ${skip}`)
  } catch (error) {
    // A session run by an SDK host (an editor extension, -p) compacts only through the typed command.
    if (String(error).includes('headless')) {
      isPending = false
      isNudgeDue = true // the session.compact hook below sends it when the compaction is done
      await $.command.run({ command: 'compact' }).catch((reason: unknown) => {
        isNudgeDue = false
        $.ui.log(`compact command refused: ${String(reason)}`)
      })

      return
    }

    // Usually a new turn is already running: the request stays and is tried again when that turn ends.
    tries += 1
    $.ui.log(`compact not done (try ${tries}): ${String(error)}`)

    if (tries >= MAX_TRIES) {
      isPending = false
      $.ui.toast(`Compact given up: ${String(error)}`)
    }
  }
}

const compact = async ($: EngineInterface): Promise<void> => {
  if (!isPending || isCompacting) {
    return
  }

  isCompacting = true

  try {
    await attempt($)
  } finally {
    isCompacting = false
  }
}

export const register: Register = on => {
  on('session.compact', async ($, e, next) => {
    if (e.agentId !== undefined || e.trigger === 'precompute') {
      return next(e)
    }

    try {
      const result = await next(e)

      if ('skip' in result && result.skip !== undefined) {
        isNudgeDue = false
      } else {
        isPending = false // whoever started it, a waiting request is done
      }

      // After this hook has answered, so the prompt lands behind the summary.
      $.clock.after(WAIT_MS, () => nudge($))

      return result
    } catch (error) {
      isNudgeDue = false
      throw error
    }
  })

  on('turn.complete', async ($, e, next) => {
    const result = await next(e)

    if (e.agentId !== undefined) {
      return result
    }

    if (e.reason === 'aborted') {
      isPending = false // the user stopped the turn: never compact behind their back

      return result
    }

    if (e.reason === 'answer' && isRequested(e.answer) && (await isEnabled($))) {
      isPending = true
      tries = 0
      request += 1
    }

    if (isPending) {
      $.clock.after(WAIT_MS, () => compact($))
    }

    return result
  })
}
