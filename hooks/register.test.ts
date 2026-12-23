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
  on('session.id', () => ({ value: 'session-1' }))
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

    expect(ran.map(one => one.after)).toEqual([['/acquire', '/wait', '/wait']])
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
