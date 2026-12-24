// node --test agents/gate.test.mjs
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, test } from 'node:test'
import { fileURLToPath } from 'node:url'

import plugin from './opencode.js'

const GATE = fileURLToPath(new URL('./gate.mjs', import.meta.url))
const QUEUED = { ticket: 't1', status: 'queued', position: 1, reasons: ['GPU temp 83°C (limit 80°C)'] }
const GRANTED = { ticket: 't1', status: 'granted', position: null, reasons: [] }

const CODEX = {
  hook_event_name: 'PreToolUse',
  tool_name: 'Bash',
  tool_input: { command: 'npm test' },
  session_id: 's1',
  tool_use_id: 'c1',
  cwd: 'C:/work/demo',
  transcript_path: null,
}
const ANTIGRAVITY = {
  hookEventName: 'PreToolUse',
  toolCall: { id: 'c2', name: 'run_command', args: { CommandLine: 'npm test' } },
  conversationId: 's2',
  cwd: 'C:/work/demo',
}

let home
let server
let sent
let answers

async function endpoint(port) {
  await mkdir(join(home, '.headroom'), { recursive: true })
  await writeFile(join(home, '.headroom', 'endpoint.json'), JSON.stringify({ port, token: 'secret' }))
}

beforeEach(async () => {
  home = await mkdtemp(join(tmpdir(), 'headroom-'))
  process.env.HOME = process.env.USERPROFILE = home
  sent = []
  answers = {}
  server = createServer((request, response) => {
    let text = ''
    request.on('data', chunk => {
      text += chunk
    })
    request.on('end', () => {
      // As the engine does: no Origin, and the right key.
      if (request.headers.origin !== undefined || request.headers['x-headroom-token'] !== 'secret') {
        response.writeHead(403).end('{}')
        return
      }
      sent.push({ path: request.url, body: JSON.parse(text) })
      const list = answers[request.url] ?? [{ ok: true }]
      response.end(JSON.stringify(list.length > 1 ? list.shift() : list[0]))
    })
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  await endpoint(server.address().port)
})

afterEach(async () => {
  server.closeAllConnections()
  await new Promise(resolve => server.close(resolve))
  await rm(home, { recursive: true, force: true })
})

/** Runs the hook as its agent does, and resolves what it printed. */
function gate(args, input, env = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [GATE, ...args], { env: { ...process.env, ...env } })
    let out = ''
    child.stdout.on('data', chunk => {
      out += chunk
    })
    child.on('error', reject)
    child.on('close', code => resolve({ code, out: out === '' ? undefined : JSON.parse(out) }))
    child.stdin.end(typeof input === 'string' ? input : JSON.stringify(input))
  })
}

const paths = () => sent.map(one => one.path)

test('codex: held, then granted, prints nothing and keeps the slot', async () => {
  answers = { '/acquire': [QUEUED], '/wait': [QUEUED, GRANTED] }

  assert.deepEqual(await gate(['codex'], CODEX), { code: 0, out: undefined })
  assert.deepEqual(paths(), ['/acquire', '/wait', '/wait'])
  assert.deepEqual(sent[0].body, {
    kind: 'heavy', label: 'npm test', session: 's1', agent: 'Codex', call: 'c1',
    folder: 'C:/work/demo', lease_s: 120, wait_s: 0,
  })
  assert.equal(sent[1].body.wait_s, 20)
})

test('antigravity: granted is "allow", never "auto_approve"', async () => {
  answers = { '/acquire': [GRANTED] }

  assert.deepEqual(await gate(['antigravity'], ANTIGRAVITY), { code: 0, out: { decision: 'allow' } })
  assert.equal(sent[0].body.agent, 'Antigravity')
  assert.equal(sent[0].body.session, 's2')
})

test('a place that expired is asked for again', async () => {
  answers = {
    '/acquire': [QUEUED, { ...GRANTED, ticket: 't2' }],
    '/wait': [{ ticket: 't1', status: 'unknown' }],
  }

  await gate(['codex'], CODEX)

  assert.deepEqual(paths(), ['/acquire', '/wait', '/acquire'])
})

test('what waits goes on waiting while the engine starts again', async () => {
  answers = { '/acquire': [QUEUED, GRANTED], '/wait': [{ ticket: 't1', status: 'unknown' }] }
  const { port } = server.address()
  const held = gate(['codex'], CODEX)
  while (sent.length === 0) await new Promise(resolve => setTimeout(resolve, 1))
  await endpoint(1)
  answers['/wait'] = [{ ...QUEUED }, { ticket: 't1', status: 'unknown' }]
  const before = sent.length
  await new Promise(resolve => setTimeout(resolve, 2500))
  assert.ok(sent.length <= before + 1)
  await endpoint(port)

  assert.deepEqual(await held, { code: 0, out: undefined })
  assert.equal(paths().at(-1), '/acquire')
})

test('held too long is refused in each agent\'s own words', async () => {
  answers = { '/acquire': [QUEUED], '/wait': [QUEUED] }
  const env = { HEADROOM_GIVE_UP_MS: '150' }

  const codex = await gate(['codex'], CODEX, env)
  assert.equal(codex.out.hookSpecificOutput.hookEventName, 'PreToolUse')
  assert.equal(codex.out.hookSpecificOutput.permissionDecision, 'deny')
  assert.match(codex.out.hookSpecificOutput.permissionDecisionReason, /GPU temp 83°C.*Do not work around it/)
  assert.equal(paths().at(-1), '/cancel')

  const other = await gate(['antigravity'], ANTIGRAVITY, env)
  assert.equal(other.out.decision, 'deny')
  assert.match(other.out.reason, /GPU temp 83°C/)
})

test('paused by the user says so', async () => {
  answers = { '/acquire': [{ ...QUEUED, reasons: ['paused by you'] }], '/wait': [{ ...QUEUED, reasons: ['paused by you'] }] }

  const { out } = await gate(['antigravity'], ANTIGRAVITY, { HEADROOM_GIVE_UP_MS: '100' })

  assert.match(out.reason, /has paused new work/)
})

test('after the command, both release by session and call', async () => {
  const after = { ...CODEX, hook_event_name: 'PostToolUse' }
  assert.deepEqual(await gate(['codex'], after), { code: 0, out: undefined })
  // Some versions of Antigravity send no event name: the argument says it.
  const { hookEventName, ...unnamed } = ANTIGRAVITY
  assert.deepEqual(await gate(['antigravity', 'post'], unnamed), { code: 0, out: {} })

  assert.deepEqual(sent, [
    { path: '/release', body: { session: 's1', call: 'c1' } },
    { path: '/release', body: { session: 's2', call: 'c2' } },
  ])
})

test('what a command leaves running keeps its slot, and a redirection is not that', async () => {
  answers['/acquire'] = [GRANTED]
  for (const [command, released] of [['npm test > log 2>&1 &', 0], ['Start-Process npm test', 0], ['npm test 2>&1 | tail -5', 1]]) {
    sent = []
    const more = { tool_input: { command } }
    await gate(['codex'], { ...CODEX, ...more })
    await gate(['codex'], { ...CODEX, ...more, hook_event_name: 'PostToolUse' })
    assert.equal(sent.filter(one => one.path === '/release').length, released, command)
  }
})

test('a call with no id gives its slot back at once', async () => {
  answers = { '/acquire': [GRANTED] }
  const { tool_use_id, ...input } = CODEX

  await gate(['codex'], input)

  assert.deepEqual(sent.at(-1), { path: '/release', body: { ticket: 't1' } })
})

test('light commands and other tools are not held', async () => {
  await gate(['codex'], { ...CODEX, tool_input: { command: 'git status' } })
  await gate(['codex'], { ...CODEX, tool_name: 'apply_patch' })
  const other = { ...ANTIGRAVITY, toolCall: { id: 'c3', name: 'read_file', args: {} } }
  assert.deepEqual((await gate(['antigravity'], other)).out, { decision: 'allow' })

  assert.deepEqual(sent, [])
})

test('the heavier of the bash and powershell readings counts', async () => {
  answers = { '/acquire': [GRANTED] }

  await gate(['codex'], { ...CODEX, tool_input: { command: 'Start-Process npm -ArgumentList test' } })

  assert.equal(sent[0].body.kind, 'heavy')
})

test('no endpoint file, a dead server or bad input let the command run', async () => {
  const allow = { code: 0, out: { decision: 'allow' } }
  assert.deepEqual(await gate(['antigravity'], 'not json'), allow)
  assert.deepEqual(await gate(['antigravity'], 'null'), allow)
  assert.deepEqual(await gate(['codex'], '{'), { code: 0, out: undefined })

  await endpoint(1)
  assert.deepEqual(await gate(['antigravity'], ANTIGRAVITY), allow)
  assert.deepEqual(await gate(['codex'], CODEX), { code: 0, out: undefined })

  await rm(join(home, '.headroom'), { recursive: true })
  assert.deepEqual(await gate(['antigravity'], ANTIGRAVITY), allow)
  assert.deepEqual(sent, [])
})

async function opencode() {
  const hooks = {}
  const cleanup = await plugin.setup({
    location: { directory: 'C:/work/demo' },
    tool: { hook: async (name, callback) => (hooks[name] = callback) },
  })

  return { hooks, cleanup }
}

const shell = (command, more = {}) => ({ tool: 'shell', sessionID: 's3', id: 'c4', input: { command, ...more } })
const until = async done => {
  while (!done()) await new Promise(resolve => setImmediate(resolve))
}

test('opencode: holds, renews while the command runs, then releases', async t => {
  t.mock.timers.enable({ apis: ['setInterval'] })
  answers = { '/acquire': [GRANTED] }
  const { hooks, cleanup } = await opencode()

  await hooks['execute.before'](shell('npm run build'))
  t.mock.timers.tick(25_000)
  await until(() => paths().includes('/renew'))
  await hooks['execute.after'](shell('npm run build'))
  t.mock.timers.tick(50_000)

  assert.deepEqual(paths(), ['/acquire', '/renew', '/release'])
  assert.equal(sent[0].body.agent, 'opencode')
  assert.equal(sent[0].body.folder, 'C:/work/demo')
  cleanup()
})

test('opencode: a background command is left to expire', async () => {
  answers = { '/acquire': [GRANTED] }
  const { hooks } = await opencode()

  await hooks['execute.before'](shell('npm run build', { background: true }))
  await hooks['execute.after'](shell('npm run build', { background: true }))

  assert.deepEqual(paths(), ['/acquire'])
})

test('opencode: light commands and other tools are not held', async () => {
  const { hooks } = await opencode()

  await hooks['execute.before'](shell('git status'))
  await hooks['execute.before']({ tool: 'read', sessionID: 's3', id: 'c5', input: {} })

  assert.deepEqual(sent, [])
})

test('reads a command in the shell it is written for', async () => {
  const { kindOf } = await import('./hold.mjs')
  const kinds = {
    'for P in 7801 7802; do curl -s http://127.0.0.1:$P/exit; done': 'light',
    'Get-Process node | Stop-Process': 'light',
    'Remove-Item -Path a.txt -Force': 'light',
    'Get-Content a.txt; npm ci': 'heavy',
    'for f in a b; do npm ci; done': 'heavy',
    'echo Get-Process && npm ci': 'heavy',
    'python a.py': 'normal',
    '"C:/t/ffmpeg.exe" -i a.mp4 b.mp4; powershell -c "Get-Process ffmpeg | Stop-Process"': 'heavy',
    '"$HOME/bin/ffmpeg" -i a.mp4 b.mp4 | grep " Out-File"': 'heavy',
    '"C:/n/npm.cmd" run build && git commit -m "fix: Set-Cookie header"': 'heavy',
    '! npm test && echo " Set-Cookie"': 'heavy',
    'Get-Process; "C:/t/tool.exe" --go': 'normal',
  }
  for (const [command, kind] of Object.entries(kinds)) assert.equal(kindOf(command), kind, command)
})
