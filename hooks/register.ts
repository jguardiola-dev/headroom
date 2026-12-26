import type { EngineInterface, Register } from 'claude-code'

import { classify, leavesRunning } from './classify'

type Endpoint = { port: number; token: string; pid: number }
type Reply = {
  ticket?: string
  status?: 'granted' | 'queued' | 'unknown'
  position?: number | null
  reasons?: string[]
  blind?: boolean
  // The place and the reason, in the user's language.
  said?: string
  // While they play, or have paused work: worth a longer wait.
  patient?: boolean
  ok?: boolean
}
type Note = { note: string | null; session?: string }

// Below the 30 s a fetch may take.
const WAIT_S = 20
// A tool hook may spend 20 minutes in calls; stop well short of that.
const GIVE_UP_MS = 10 * 60_000
const PATIENT_MS = 15 * 60_000
// A slot is given up after 90 s without a sign of life.
const BEAT_MS = 25_000
// How often it asks whether what this conversation started is filling the memory.
const TELL_MS = 15_000
const MAX_IDS = 20
const OFF = 'Headroom off: work is not being held'
const LOST = 'Headroom not answering: work is not being held'

let isStarting = false
let isDownUntil = 0
// The telling under way, with its note once that is sent and waits to enter.
let telling: { note?: string } | undefined
// Told, but the panel does not know it yet.
let unconfirmed: string | undefined
// Commands of this session waiting for their turn: a note would wait behind them.
let held = 0
// Every id this conversation has had: a /clear changes it, and what was
// started before keeps the old one.
let ids: string[] = []

async function endpoint($: EngineInterface): Promise<Endpoint | undefined> {
  try {
    const text = await $.fs.read(
      `${await $.env.get('USERPROFILE')}/.headroom/endpoint.json`,
    )

    return JSON.parse(String(text)) as Endpoint
  } catch {
    return undefined
  }
}

async function call<T>(
  $: EngineInterface,
  at: Endpoint,
  path: string,
  body?: object,
): Promise<T | undefined> {
  try {
    const { ok, text } = await $.http.fetch(
      `http://127.0.0.1:${at.port}${path}`,
      {
        method: body ? 'POST' : 'GET',
        headers: {
          'X-Headroom-Token': at.token,
          'Content-Type': 'application/json',
        },
        ...(body ? { body: JSON.stringify(body) } : {}),
      },
    )

    return ok ? (JSON.parse(text) as T) : undefined
  } catch {
    return undefined
  }
}

async function launch($: EngineInterface): Promise<boolean> {
  const script = `${$.plugin.root}/engine/main.py`

  for (const python of ['python', 'py']) {
    try {
      const { exitCode } = await $.process.run([python, script, '--launch'], {
        timeoutMs: 40_000,
      })
      if (exitCode === 0) return true
    } catch {
      // Not on PATH under this name: try the next one.
    }
  }

  return false
}

/**
 * Asks the engine, however slow the PC makes it: a lost answer is asked for
 * again, and a crashed engine is started again. Resolves undefined only when
 * it is closed or will not start.
 */
async function ask(
  $: EngineInterface,
  path: string,
  body: object,
): Promise<Reply | undefined> {
  // The first command can come before the panel is up, which on a busy PC
  // takes many seconds. Launching again starts nothing new: it waits for the
  // one under way, in a call of this hook's own, which its time limit ignores.
  if (isStarting) await launch($)

  for (let tries = 0; tries < 4; tries += 1) {
    const at = await endpoint($)
    // Closing the panel removes the file, so no file means "off on purpose".
    if (at === undefined) return undefined

    const reply = await call<Reply>($, at, path, body)
    if (reply !== undefined) return reply

    const now = await $.clock.now()
    if (now < isDownUntil) return undefined
    if (!(await launch($))) {
      isDownUntil = now + 60_000

      return undefined
    }
  }

  return undefined
}

/**
 * Waits for the engine to let this work start. Resolves the ticket it runs
 * under, none when there is no engine to ask, or why it may not run.
 */
async function queue(
  $: EngineInterface,
  kind: 'normal' | 'heavy',
  label: string,
  signal: AbortSignal,
  isSubagent: boolean,
): Promise<{ deny: string } | { ticket?: string; wish?: object }> {
  // The panel shows the start of it, and the engine refuses very long requests.
  const wish = {
    kind,
    label: label.slice(0, 400),
    session: await $.session.id(),
    wait_s: 0,
    agent: 'Claude',
    // For the panel to name the session by. Work is held just the same without.
    folder: await $.session.root().catch(() => undefined),
    transcript: await $.session
      .info()
      .then(info => info.transcriptPath)
      .catch(() => undefined),
  }
  // Ask without waiting first: the ticket must be known before any wait, so
  // an interrupted wait can be cancelled.
  let reply = await ask($, '/acquire', wish)
  let ticket = reply?.ticket
  let patience = GIVE_UP_MS
  let last = await $.clock.now()
  let waited = 0
  const aborted = new Promise<void>(resolve => {
    if (signal.aborted) resolve()
    else signal.addEventListener('abort', () => resolve(), { once: true })
  })

  while (reply?.status === 'queued') {
    const why = reply.reasons?.[0] ?? 'waiting for headroom'
    $.ui.status(`Headroom: ${reply.said ?? `queued #${reply.position ?? '?'} · ${why}`}`)
    // Kept once given, or the end of a game would refuse what waited through it.
    if (reply.patient) patience = PATIENT_MS

    // A turn longer than its call is the PC asleep, or its clock set: not a wait.
    const now = await $.clock.now()
    waited += Math.min(Math.max(now - last, 0), (WAIT_S + 10) * 1000)
    last = now
    const isLate = waited > patience
    if (signal.aborted || isLate) {
      await ask($, '/cancel', { ticket, late: isLate && !signal.aborted })
      $.ui.status(undefined)

      return {
        deny: !isLate
          ? 'Interrupted while queued by Headroom.'
          : why === 'paused by you'
            ? 'The user has paused new work in the Headroom panel, so this did ' +
              'not run. Do not work around it: tell them it is waiting for them.'
            : `Headroom held this for ${patience / 60_000} minutes and did not run it: ${why}. ` +
              'Do not work around it: do lighter work, or tell the user and ' +
              'try again later. Reading files, and stopping a process (kill, ' +
              'taskkill, Stop-Process), are never held: if something you started ' +
              'yourself is still open and no longer needed, close it.',
      }
    }

    // What fills the memory may be its own: it is told now, not when it gets its turn.
    // What the user has paused stays theirs to let through.
    const note = why === 'paused by you' ? undefined : await noteForHeld($, signal)
    if (note !== undefined) {
      await ask($, '/cancel', { ticket })
      $.ui.status(undefined)

      return {
        deny: `${note} This command did not run: Headroom was holding it (${why}). Run it again later.` +
          (isSubagent ? ' You are a subagent: if those programs are not yours, tell whoever started you.' : ''),
      }
    }

    // An interrupt must not sit out the wait: the ticket could be granted
    // meanwhile, and nobody would be left to give the slot back.
    reply = await Promise.race([
      ask($, '/wait', { ticket, wait_s: WAIT_S }),
      aborted.then(() => reply),
    ])

    // The place expired, as after the PC slept, or the engine is a new one.
    if (reply?.status === 'unknown') {
      reply = await ask($, '/acquire', wish)
      ticket = reply?.ticket
    }
  }

  if (reply?.status !== 'granted') {
    $.ui.status((await endpoint($)) === undefined ? OFF : LOST)

    return {}
  }
  $.ui.status(reply.blind ? 'Headroom has no sensor readings' : undefined)

  return { ticket, wish }
}

async function admit(
  $: EngineInterface,
  kind: 'normal' | 'heavy',
  label: string,
  signal: AbortSignal,
  isSubagent: boolean,
): ReturnType<typeof queue> {
  held += 1
  try {
    return await queue($, kind, label, signal, isSubagent)
  } finally {
    held -= 1
  }
}

async function remember($: EngineInterface): Promise<void> {
  const id = await $.session.id()
  ids = [...ids.filter(one => one !== id), id].slice(-MAX_IDS)
}

/** Puts the note in the conversation, and says whether it got in. */
async function deliver($: EngineInterface, note: string): Promise<boolean> {
  try {
    // Enters the running turn, or wakes an idle session.
    const sent = await $.prompt.submit({ text: note, wait: false })
    if (sent.drop === undefined) return true
  } catch {
    // Left beside the conversation instead, for its next request.
  }
  try {
    const kept = await $.session.append({
      message: { type: 'user', content: [{ type: 'text', text: note }] },
    })

    return kept.deny === undefined
  } catch {
    return false
  }
}

/** Runs it as the telling under way. The caller has seen that there is none. */
async function asTelling<T>(pass: (mine: { note?: string }) => Promise<T>): Promise<T> {
  const mine = (telling = {})
  try {
    return await pass(mine)
  } finally {
    // Another may be under way by now, after a /clear.
    if (telling === mine) telling = undefined
  }
}

/** Says that the note is in. Kept until the panel answers, or it would give it again. */
async function confirm($: EngineInterface, session: string): Promise<boolean> {
  unconfirmed = session
  const at = await endpoint($)
  const reply = at && (await call<Reply>($, at, '/told', { session }))
  if (reply?.ok) unconfirmed = undefined

  return unconfirmed === undefined
}

/**
 * What the panel has to say about the memory to this conversation. It never
 * starts the panel: with none there is nothing to say.
 */
async function nextNote($: EngineInterface): Promise<{ note: string; session: string } | undefined> {
  await remember($)
  if (unconfirmed !== undefined && !(await confirm($, unconfirmed))) return undefined
  const at = await endpoint($)
  const reply = at && (await call<Note>($, at, '/note', { sessions: ids }))

  return reply?.note && reply.session ? { note: reply.note, session: reply.session } : undefined
}

/** The note a held command is refused with. It never fails: the holding goes on without one. */
async function noteForHeld($: EngineInterface, signal: AbortSignal): Promise<string | undefined> {
  // One already sent would wait behind this very command. Given once, or it would refuse them all.
  if (telling) {
    const { note } = telling
    telling.note = undefined

    return note
  }
  try {
    return await asTelling(async () => {
      const found = await nextNote($)
      if (!found || signal.aborted) return undefined
      await confirm($, found.session)

      return found.note
    })
  } catch {
    return undefined
  }
}

async function tell($: EngineInterface): Promise<void> {
  try {
    if (telling || held > 0) {
      // A note enters only when the command under way ends: until then this only says it is still here.
      const at = await endpoint($)
      if (at) await call($, at, '/note', { sessions: ids, pending: true })

      return
    }
    await asTelling(async mine => {
      const found = await nextNote($)
      if (!found) return
      mine.note = found.note
      if (await deliver($, found.note)) await confirm($, found.session)
    })
  } catch {
    // Telling is extra: nothing here may disturb the session.
  }
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'headroom',
      description: 'Open the Headroom panel and show what it is holding',
    })
    isStarting = true
    void launch($).then(isUp => {
      isStarting = false
      if (!isUp) $.ui.status('Headroom could not start: work is not being held')
    })
    void remember($).catch(() => undefined)
    $.clock.every(TELL_MS, () => void tell($))

    return next(e)
  })

  // Its programs stay its own after a /clear. Another conversation that takes
  // its place, as on /resume, must not hear about them.
  on('session.end', async ($, e, next) => {
    const ended = await next(e)
    if (e.reason !== 'clear') ids = []
    telling = undefined

    return ended
  })

  on('command.run', { command: 'headroom' }, async $ => {
    if (!(await launch($))) return { text: 'Headroom could not start.' }

    const at = await endpoint($)
    if (at) await call($, at, '/show', {})
    const state =
      at &&
      (await call<{ status: string; reasons: string[]; waiting: unknown[]; said?: string }>(
        $,
        at,
        '/state',
      ))
    if (!state) return { text: 'Headroom started but is not answering.' }

    if (state.said) return { text: `Headroom: ${state.said}` }

    return {
      text:
        `Headroom is ${state.status}, ${state.waiting.length} waiting.` +
        (state.reasons.length > 0 ? ` ${state.reasons.join(' · ')}` : ''),
    }
  })

  // At tool.run, not tool.call: a slot taken before the person has allowed the
  // command would be held, and its reading out of date, for as long as they
  // take to answer.
  on(
    'tool.run',
    { tool: ['Bash', 'PowerShell', 'Monitor'] },
    async ($, e, next) => {
      const command = 'command' in e ? String(e.command ?? '') : ''
      const shell = e.tool === 'PowerShell' ? 'powershell' : 'bash'
      const kind = classify(command, shell)
      if (kind === 'light') return next(e)

      const turn = await admit($, kind, command, next.signal, e.agentId !== undefined)
      if ('deny' in turn) return turn
      let { ticket } = turn
      if (ticket === undefined) return next(e)

      let isOver = false
      let isBeating = false
      const renew = async () => {
        const reply = await ask($, '/renew', { ticket })
        if (reply?.ok !== false || isOver) return
        // An engine that started again does not know of it: it is running all the same.
        const at = await endpoint($)
        const known = at && (await call<Reply>($, at, '/adopt', turn.wish ?? {}))
        if (known?.ticket === undefined) return
        ticket = known.ticket
        if (isOver) await ask($, '/release', { ticket })
      }
      const beat = $.clock.every(BEAT_MS, () => {
        if (isBeating) return
        isBeating = true
        void renew().finally(() => {
          isBeating = false
        })
      })
      let isStillRunning = false

      try {
        const ran = await next(e)
        const result = ran.result as { backgroundTaskId?: string } | undefined
        isStillRunning =
          e.tool === 'Monitor' ||
          result?.backgroundTaskId !== undefined ||
          leavesRunning(command, shell)

        return ran
      } finally {
        beat.cancel()
        isOver = !isStillRunning
        // Nothing says when a background command ends. Its slot is left to
        // expire, so that a burst of them is still spaced out.
        if (!isStillRunning) await ask($, '/release', { ticket })
      }
    },
  ).catch(($, e, next) => {
    // A broken guard lets work run, and says so: it must not lock Claude out.
    if (!next.called) $.ui.status('Headroom failed: work is not being held')

    return next(e)
  })

  // An agent takes no slot: its own commands ask for theirs, and holding one
  // here would leave it waiting on itself.
  on('tool.run', { tool: ['Agent', 'Workflow'] }, async ($, e, next) => {
    const turn = await admit($, 'normal', `${e.tool} start`, next.signal, e.agentId !== undefined)

    return 'deny' in turn ? turn : next(e)
  }).catch(($, e, next) => {
    if (!next.called) $.ui.status('Headroom failed: work is not being held')

    return next(e)
  })
}
