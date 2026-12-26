import { describe, expect, mock, test } from 'claude-code/testing'

type Sent = { path: string; body: Record<string, unknown> }
type Setup = {
  answers?: Record<string, object[]>
  /** Resolves the launcher's exit code. */
  launch?: () => Promise<number>
  hasFile?: () => boolean
  /** How long each /wait takes to answer. */
  waitMs?: number
  /** How long other paths take. */
  slow?: Record<string, number>
  sessionId?: () => string
}

const LOST = {}
const QUEUED = {
  ticket: 't1',
  status: 'queued',
  position: 1,
  reasons: ['GPU temp 83°C (limit 80°C)'],
}
const GRANTED = { ticket: 't1', status: 'granted', position: null, reasons: [] }

/** Stands for the engine: answers each path from a queue, the last one kept. */
function fakeEngine(on: any, setup: Setup = {}) {
  const { answers = {}, launch = async () => 0, hasFile = () => true } = setup
  const sent: Sent[] = []
  const statuses: (string | undefined)[] = []
  const clock = mock.clock(on)

  mock.env(on, { USERPROFILE: 'C:/home' })
  on('session.id', () => ({ value: setup.sessionId?.() ?? 'session-1' }))
  on('fs.read', () => {
    if (!hasFile()) throw new Error('ENOENT')

    return { value: JSON.stringify({ port: 5000, token: 'secret', pid: 1 }) }
  })
  on('process.run', async () => ({
    value: { exitCode: await launch(), stdout: '', stderr: '' },
  }))
  on('ui.status', (_: unknown, e: { text?: string }) => {
    statuses.push(e.text)

    return { value: undefined }
  })
  on('http.fetch', async (_: unknown, e: any) => {
    const path = new URL(e.url).pathname
    sent.push({ path, body: e.init?.body ? JSON.parse(e.init.body) : {} })
    if (path === '/wait' && setup.waitMs) await clock.sleep(setup.waitMs)
    if (setup.slow?.[path]) await clock.sleep(setup.slow[path])
    const list = answers[path] ?? [{ ok: true }]
    const answer = list.length > 1 ? list.shift() : list[0]
    if (answer === LOST) return { deny: 'timed out' }

    return {
      value: { status: 200, ok: true, headers: {}, text: JSON.stringify(answer) },
    }
  })

  return { sent, statuses, clock, paths: () => sent.map(one => one.path) }
}

/** Stands for the tool: how many requests had gone out when it ran. */
function fakeTool(on: any, sent: Sent[], result: object = {}) {
  const ran: { after: string[] }[] = []
  on('tool.run', () => {
    ran.push({ after: sent.map(one => one.path) })

    return { result }
  })

  return ran
}

const run = ($: any, command: string, more: object = {}) =>
  $.tool.run({ tool: 'Bash', command, ...more })

describe('gating', () => {
  test('a heavy command waits, runs once granted, then frees its slot', async ($, on) => {
    const engine = fakeEngine(on, {
      answers: { '/acquire': [QUEUED], '/wait': [QUEUED, GRANTED] },
    })
    const ran = fakeTool(on, engine.sent)

    await run($, 'npm run build')

    expect(ran.map(one => one.after)).toEqual([['/acquire', '/note', '/wait', '/note', '/wait']])
    expect(engine.sent.at(-1)).toEqual({
      path: '/release',
      body: { ticket: 't1' },
    })
    expect(engine.statuses.some(text => text?.includes('GPU temp 83°C'))).toBe(true)
  })

  test('lost answers are asked for again, never taken for a yes', async ($, on) => {
    const engine = fakeEngine(on, {
      answers: {
        '/acquire': [LOST, QUEUED],
        '/wait': [LOST, LOST, QUEUED, GRANTED],
      },
    })
    const ran = fakeTool(on, engine.sent)

    await run($, 'npm test')

    expect(ran.length).toBe(1)
    expect(ran[0]?.after.filter(path => path === '/wait').length).toBe(4)
    // The place in the queue is kept: asking again is not joining again.
    expect(ran[0]?.after.filter(path => path === '/acquire').length).toBe(2)
  })

  test('a place that expired is asked for again', async ($, on) => {
    const engine = fakeEngine(on, {
      answers: {
        '/acquire': [QUEUED, { ...QUEUED, ticket: 't2' }],
        '/wait': [{ ticket: 't1', status: 'unknown' }, { ...GRANTED, ticket: 't2' }],
      },
    })
    fakeTool(on, engine.sent)

    await run($, 'npm test')

    expect(engine.sent.at(-1)).toEqual({
      path: '/release',
      body: { ticket: 't2' },
    })
  })

  test('a command that beats the panel to it waits for the panel', async ($, on) => {
    let launches = 0
    let isUp = false
    let finish = () => {}
    const up = new Promise<void>(resolve => {
      finish = resolve
    })
    const engine = fakeEngine(on, {
      answers: { '/acquire': [GRANTED] },
      launch: async () => {
        launches += 1
        // Up only once the command itself has come to wait for it.
        if (launches === 2) {
          isUp = true
          finish()
        }
        await up

        return 0
      },
      hasFile: () => isUp,
    })
    on('command.register', () => ({ value: { command: 'headroom' } }))
    on('session.start', (_, e) => ({ cwd: e.cwd }))
    fakeTool(on, engine.sent)

    await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
    await run($, 'npm test')

    expect(engine.paths().includes('/acquire')).toBe(true)
  })

  test('a background command leaves its slot to expire', async ($, on) => {
    const engine = fakeEngine(on, { answers: { '/acquire': [GRANTED] } })
    fakeTool(on, engine.sent, { backgroundTaskId: 'b1' })

    await run($, 'npm run build', { run_in_background: true })

    expect(engine.paths()).toEqual(['/acquire'])
  })

  test('a long command keeps its slot alive', async ($, on) => {
    const engine = fakeEngine(on, { answers: { '/acquire': [GRANTED] } })
    on('tool.run', async () => {
      await engine.clock.sleep(60_000)

      return { result: {} }
    })

    const running = run($, 'npm run build')
    await engine.clock.settle()
    await engine.clock.advance(60_000)
    await running

    expect(engine.paths()).toEqual(['/acquire', '/renew', '/renew', '/release'])
  })

  test('what a command leaves running keeps its slot', async ($, on) => {
    const engine = fakeEngine(on, { answers: { '/acquire': [GRANTED] } })
    fakeTool(on, engine.sent)

    await run($, 'nohup npm run build > log 2>&1 &')

    expect(engine.paths()).toEqual(['/acquire'])
  })

  test('an engine that started again is told of what is running', async ($, on) => {
    const engine = fakeEngine(on, {
      answers: { '/acquire': [GRANTED], '/renew': [{ ok: false }], '/adopt': [{ ok: true, ticket: 't2' }] },
    })
    on('tool.run', async () => {
      await engine.clock.sleep(30_000)

      return { result: {} }
    })

    const running = run($, 'npm run build')
    await engine.clock.settle()
    await engine.clock.advance(30_000)
    await running

    expect(engine.paths()).toEqual(['/acquire', '/renew', '/adopt', '/release'])
    // What the engine asks for, or it would refuse.
    expect(engine.sent[2].body).toEqual(engine.sent[0].body)
    expect(engine.sent[2].body).toMatchObject({ kind: 'heavy', session: 'session-1' })
    expect(typeof engine.sent[2].body.label).toBe('string')
    expect(engine.sent.at(-1)?.body).toEqual({ ticket: 't2' })
  })

  test('a command that ends while it is taken in again leaves no slot behind', async ($, on) => {
    const engine = fakeEngine(on, {
      answers: { '/acquire': [GRANTED], '/renew': [{ ok: false }], '/adopt': [{ ok: true, ticket: 't2' }] },
      slow: { '/renew': 10_000 },
    })
    on('tool.run', async () => {
      await engine.clock.sleep(30_000)

      return { result: {} }
    })

    const running = run($, 'npm run build')
    await engine.clock.settle()
    await engine.clock.advance(50_000)
    await running

    expect(engine.paths()).toEqual(['/acquire', '/renew', '/release'])
  })

  test('the time the PC sleeps is not a wait', async ($, on) => {
    const engine = fakeEngine(on, {
      answers: { '/acquire': [QUEUED], '/wait': [QUEUED, QUEUED, GRANTED] },
      waitMs: 3_600_000,
    })
    const ran = fakeTool(on, engine.sent)

    const running = run($, 'npm run build')
    await engine.clock.settle()
    await engine.clock.advance(3 * 3_600_000)
    await running

    expect(ran.length).toBe(1)
  })

  test('work held too long is refused, with the reason', async ($, on) => {
    const engine = fakeEngine(on, {
      answers: { '/acquire': [QUEUED], '/wait': [QUEUED] },
      waitMs: 20_000,
    })
    const ran = fakeTool(on, engine.sent)

    const running = run($, 'npm test')
    for (let i = 0; i < 40; i += 1) await engine.clock.advance(20_000)
    const answer = await running

    expect(answer.deny).toContain('GPU temp 83°C')
    expect(ran.length).toBe(0)
    expect(engine.paths().at(-1)).toBe('/cancel')
  })

  test('reading commands never wait', async ($, on) => {
    const engine = fakeEngine(on, { answers: { '/acquire': [QUEUED] } })
    const ran = fakeTool(on, engine.sent)

    await run($, 'git status')

    expect(ran.length).toBe(1)
    expect(engine.sent.length).toBe(0)
  })

  test('an engine that will not start is said, and does not block', async ($, on) => {
    const engine = fakeEngine(on, {
      answers: { '/acquire': [LOST] },
      launch: async () => 1,
    })
    const ran = fakeTool(on, engine.sent)

    await run($, 'npm test')

    expect(ran.length).toBe(1)
    expect(engine.statuses.at(-1)).toContain('not being held')
  })

  test('closing the panel turns the holding off', async ($, on) => {
    const engine = fakeEngine(on, { hasFile: () => false })
    const ran = fakeTool(on, engine.sent)

    await run($, 'npm test')

    expect(ran.length).toBe(1)
    expect(engine.sent.length).toBe(0)
    expect(engine.statuses.at(-1)).toContain('Headroom off')
  })

  test('the request says who asks, and from where', async ($, on) => {
    const engine = fakeEngine(on, { answers: { '/acquire': [GRANTED] } })
    on('session.root', () => ({ value: 'C:/work/demo' }))
    on('session.info', () => ({ value: { transcriptPath: 'C:/home/demo.jsonl' } }))
    fakeTool(on, engine.sent)

    await run($, 'npm test')

    expect(engine.sent[0]?.body).toMatchObject({
      agent: 'Claude',
      folder: 'C:/work/demo',
      transcript: 'C:/home/demo.jsonl',
    })
  })

  test('a folder or transcript that cannot be read does not stop the holding', async ($, on) => {
    const engine = fakeEngine(on, { answers: { '/acquire': [GRANTED] } })
    on('session.root', () => {
      throw new Error('unavailable')
    })
    on('session.info', () => {
      throw new Error('unavailable')
    })
    const ran = fakeTool(on, engine.sent)

    await run($, 'npm test')

    expect(ran.length).toBe(1)
    expect(engine.paths()).toEqual(['/acquire', '/release'])
    expect(engine.sent[0]?.body.folder).toBeUndefined()
  })
})

describe('telling who fills the memory', () => {
  const NOTE = { note: 'too much memory', session: 'session-1' }
  type Delivery = {
    submit?: (text: string) => Promise<object> | object
    append?: () => object
  }

  /** Starts a session whose conversation takes notes as `delivery` says. */
  async function start($: any, on: any, setup: Setup, delivery: Delivery = {}) {
    const submitted: { text: string; wait?: boolean }[] = []
    const appended: unknown[] = []
    let launches = 0
    const engine = fakeEngine(on, {
      launch: async () => {
        launches += 1

        return 0
      },
      ...setup,
    })
    on('command.register', () => ({ value: { command: 'headroom' } }))
    on('session.start', (_: unknown, e: any) => ({ cwd: e.cwd }))
    on('prompt.submit', async (_: unknown, e: any) => {
      submitted.push({ text: e.text, wait: e.wait })

      return delivery.submit ? delivery.submit(e.text) : { text: e.text }
    })
    on('session.append', (_: unknown, e: any, next: any) => {
      appended.push(e.message.content)

      return delivery.append ? delivery.append() : next(e)
    })
    await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
    await engine.clock.settle()
    const tick = async (times = 1) => {
      for (let i = 0; i < times; i += 1) await engine.clock.advance(15_000)
    }
    const told = () => engine.sent.filter(one => one.path === '/told')

    return { engine, submitted, appended, tick, told, launches: () => launches }
  }

  test('asks every 15 s with its ids, submits the note and confirms it', async ($, on) => {
    const all = await start($, on, { answers: { '/note': [{ note: null }, NOTE, { note: null }] } })

    await all.engine.clock.advance(14_000)
    expect(all.engine.sent.length).toBe(0)
    await all.engine.clock.advance(1_000)
    expect(all.engine.sent).toEqual([{ path: '/note', body: { sessions: ['session-1'] } }])
    expect(all.submitted.length).toBe(0)

    await all.tick()

    expect(all.submitted).toEqual([{ text: 'too much memory', wait: false }])
    expect(all.appended.length).toBe(0)
    expect(all.told()).toEqual([{ path: '/told', body: { session: 'session-1' } }])
  })

  test('a note that is dropped is left beside the conversation', async ($, on) => {
    const all = await start($, on, { answers: { '/note': [NOTE] } }, {
      submit: () => ({ drop: 'a Stop stands' }),
    })

    await all.tick()

    expect(all.appended).toEqual([[{ type: 'text', text: 'too much memory' }]])
    expect(all.told().length).toBe(1)
  })

  test('a note that cannot be submitted is left beside the conversation', async ($, on) => {
    const all = await start($, on, { answers: { '/note': [NOTE] } }, {
      submit: () => {
        throw new Error('refused')
      },
    })

    await all.tick()

    expect(all.appended.length).toBe(1)
    expect(all.told().length).toBe(1)
  })

  test('a note that got in nowhere is not told', async ($, on) => {
    const all = await start($, on, { answers: { '/note': [NOTE] } }, {
      submit: () => ({ drop: 'no' }),
      append: () => ({ deny: 'no' }),
    })

    await all.tick(2)

    expect(all.appended.length).toBe(2)
    expect(all.told().length).toBe(0)
  })

  test('with no panel it says nothing and starts none', async ($, on) => {
    const all = await start($, on, { hasFile: () => false, answers: { '/note': [NOTE] } })
    const before = all.launches()

    await all.tick(3)

    expect(all.engine.sent.length).toBe(0)
    expect(all.launches()).toBe(before)
  })

  test('a panel that does not answer is not started either', async ($, on) => {
    const all = await start($, on, { answers: { '/note': [LOST] } })
    const before = all.launches()

    await all.tick(3)

    expect(all.engine.paths()).toEqual(['/note', '/note', '/note'])
    expect(all.launches()).toBe(before)
  })

  test('nothing is asked again while a note waits to get in', async ($, on) => {
    let enter = () => {}
    const entered = new Promise<object>(resolve => {
      enter = () => resolve({ text: 'too much memory' })
    })
    const all = await start($, on, { answers: { '/note': [NOTE, { note: null }] } }, { submit: () => entered })

    await all.tick(4)
    // It only says that it is still here, or the panel would take it for closed.
    expect(all.engine.paths()).toEqual(['/note', '/note', '/note', '/note'])
    expect(all.engine.sent.map(one => one.body.pending)).toEqual([undefined, true, true, true])
    expect(all.submitted.length).toBe(1)

    enter()
    await all.engine.clock.settle()
    expect(all.engine.paths().slice(4)).toEqual(['/told'])
    await all.tick()
    expect(all.engine.paths().slice(4)).toEqual(['/told', '/note'])
    expect(all.engine.sent.at(-1)?.body.pending).toBeUndefined()
  })

  for (const [reason, sessions] of [['clear', ['before', 'after']], ['resume', ['after']]] as const) {
    test(`the ids it asks for after a ${reason}`, async ($, on) => {
      let id = 'before'
      on('session.end', (_: unknown, e: any) => ({ sessionId: e.sessionId }))
      const all = await start($, on, { sessionId: () => id, answers: { '/note': [{ note: null }] } })

      await all.tick()
      await $.session.end({ reason, sessionId: 'before', resume: { id: 'before' } } as any)
      id = 'after'
      await all.tick()

      expect(all.engine.sent.at(-1)?.body).toEqual({ sessions })
    })
  }

  test('a lost confirmation is sent again before asking for anything', async ($, on) => {
    const all = await start($, on, { answers: { '/note': [NOTE], '/told': [LOST, LOST, { ok: true }] } })

    await all.tick(2)
    expect(all.submitted.length).toBe(1)
    expect(all.engine.paths()).toEqual(['/note', '/told', '/told'])
    await all.tick()

    expect(all.engine.paths().slice(3, 5)).toEqual(['/told', '/note'])
  })

  test('a note sent just before a command is held does not wait behind it', async ($, on) => {
    const ran = fakeTool(on, [])
    const all = await start(
      $, on,
      { answers: { '/note': [NOTE, { note: null }], '/acquire': [QUEUED], '/wait': [QUEUED, GRANTED] } },
      { submit: () => new Promise(() => undefined) },
    )

    await all.tick()
    expect(all.submitted.length).toBe(1)
    const first = await run($, 'npm test')
    expect(first.deny).toContain('too much memory')
    expect(first.deny).not.toContain('subagent')

    // Only once: the next one waits for its turn, and runs.
    expect((await run($, 'npm test')).deny).toBeUndefined()
    expect(ran.length).toBe(1)
  })

  test('two commands held at once get one note between them', async ($, on) => {
    fakeTool(on, [])
    const all = await start($, on, {
      answers: { '/note': [NOTE, { note: null }], '/acquire': [QUEUED], '/wait': [QUEUED, GRANTED] },
    })

    const both = await Promise.all([run($, 'npm test'), run($, 'npm run build')])

    expect(both.filter(one => one.deny !== undefined).length).toBe(1)
    expect(all.told().length).toBe(1)
    // Told before the place is given up, or the other could be given it too.
    const paths = all.engine.paths()
    expect(paths.indexOf('/told')).toBeLessThan(paths.indexOf('/cancel'))
    // None is held any more, so the timer asks for notes again.
    await all.tick()
    expect(all.engine.sent.at(-1)).toEqual({ path: '/note', body: { sessions: ['session-1'] } })
  })

  test('a subagent is asked to pass it on', async ($, on) => {
    fakeTool(on, [])
    await start($, on, { answers: { '/note': [NOTE], '/acquire': [QUEUED], '/wait': [QUEUED] } })

    expect((await run($, 'npm test', { agentId: 'a1' })).deny).toContain('tell whoever started you')
  })

  test('what the user paused is not refused with a note', async ($, on) => {
    const ran = fakeTool(on, [])
    const paused = { ...QUEUED, reasons: ['paused by you'] }
    const all = await start($, on, {
      answers: { '/note': [NOTE], '/acquire': [paused], '/wait': [paused, GRANTED] },
    })

    await run($, 'npm test')

    expect(ran.length).toBe(1)
    expect(all.engine.paths()).not.toContain('/note')
  })

  test('a command that is held is told in place of running', async ($, on) => {
    const ran = fakeTool(on, [])
    const all = await start($, on, {
      // The second is the answer to the timer, which only says that it is still here.
      answers: { '/acquire': [QUEUED], '/wait': [QUEUED], '/note': [{ note: null }, { note: null }, NOTE, { note: null }] },
      waitMs: 20_000,
    })

    const running = run($, 'npm test')
    for (let i = 0; i < 3; i += 1) await all.engine.clock.advance(20_000)
    const answer = await running

    expect(answer.deny).toContain('too much memory')
    expect(answer.deny).toContain('did not run')
    expect(ran.length).toBe(0)
    expect(all.submitted.length).toBe(0)
    expect(all.engine.paths().filter(path => path === '/cancel' || path === '/told')).toEqual(['/told', '/cancel'])
  })
})
