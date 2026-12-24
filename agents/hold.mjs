// The holding protocol of hooks/register.ts, for the agents that are not Claude Code.
import { readFile } from 'node:fs/promises'
import { request } from 'node:http'
import { homedir } from 'node:os'
import { join } from 'node:path'

import { classify, leavesRunning } from '../hooks/classify.ts'

const WAIT_S = 20
// Below the 900 s the agents' configs give the hook.
const GIVE_UP_MS = 8 * 60_000
const CALL_MS = 30_000
const RANK = { light: 0, normal: 1, heavy: 2 }

const POWERSHELL = /(^|[\s;|({=])(Get|Set|Select|Where|Format|Out|Stop|Remove|Copy|Move|Rename|New|Test|Invoke|ForEach|Sort|Measure|Write|Start|Add|Clear)-[A-Z][a-z]\w*|\$_\b|\$env:|^\s*\$\w+ ?= /
const BASH = /\bdo\b[^]*\bdone\b|\bthen\b[^]*\bfi\b|<<-?\s*['"]?\w/

/**
 * Nothing says which shell these agents will use: the heavier of both readings.
 * Only what is plainly written for one of them, and is not heavy in the other,
 * is read as that one alone.
 */
export function kindOf(command) {
  const bash = classify(command, 'bash')
  const powershell = classify(command, 'powershell')
  const heavier = RANK[powershell] > RANK[bash] ? powershell : bash
  // A program between quotes is only a text for PowerShell.
  if (heavier === 'heavy' || /(^|[;&|(\n])\s*["']/.test(command)) return heavier
  const bare = command.replace(/"[^"]*"|'[^']*'/g, '""')
  const isPowershell = POWERSHELL.test(bare)
  if (isPowershell === BASH.test(bare)) return heavier

  return isPowershell ? powershell : bash
}

/** Whether what it starts goes on after it ends, in either shell. */
export const goesOn = command => leavesRunning(command, 'bash') || leavesRunning(command, 'powershell')

async function endpoint() {
  try {
    return JSON.parse(await readFile(join(homedir(), '.headroom', 'endpoint.json'), 'utf8'))
  } catch {
    return undefined
  }
}

// node:http and not fetch: Bun's fetch would hand a loopback call to a system proxy.
function send(at, path, body) {
  return new Promise(resolve => {
    try {
      const data = JSON.stringify(body)
      const call = request(
        {
          host: '127.0.0.1',
          port: at.port,
          path,
          method: 'POST',
          headers: {
            'X-Headroom-Token': at.token,
            'Content-Type': 'application/json',
            'Content-Length': Buffer.byteLength(data),
          },
          signal: AbortSignal.timeout(CALL_MS),
        },
        reply => {
          let text = ''
          reply.setEncoding('utf8')
          reply.on('data', chunk => {
            text += chunk
          })
          reply.on('error', () => resolve(undefined))
          reply.on('end', () => {
            try {
              resolve(reply.statusCode === 200 ? JSON.parse(text) : undefined)
            } catch {
              resolve(undefined)
            }
          })
        },
      )
      call.on('error', () => resolve(undefined))
      call.end(data)
    } catch {
      resolve(undefined)
    }
  })
}

/** Undefined when the panel is closed or not answering. It is never started from here. */
export async function ask(path, body, times = 3, pauseMs = 0) {
  const since = Date.now()
  for (let tries = 0; tries < times; tries += 1) {
    // One that takes the call and does not answer uses up each try whole.
    if (tries > 2 && Date.now() - since > CALL_MS) break
    if (tries > 0) await new Promise(resolve => setTimeout(resolve, pauseMs))
    // Closing the panel removes the file, so no file means "off on purpose".
    const at = await endpoint()
    if (at === undefined) return undefined

    const reply = await send(at, path, body)
    if (reply !== undefined) return reply
  }

  return undefined
}

/**
 * Waits for the engine to let this work start. Resolves the ticket it runs
 * under, none when there is no engine to ask, or why it may not run.
 */
export async function admit(wish, giveUpMs = GIVE_UP_MS) {
  let reply = await ask('/acquire', { ...wish, wait_s: 0 })
  let ticket = reply?.ticket
  let last = Date.now()
  let waited = 0

  while (reply?.status === 'queued') {
    const why = reply.reasons?.[0] ?? 'waiting for headroom'
    // A turn longer than its call is the PC asleep, or its clock set: not a wait.
    waited += Math.min(Math.max(Date.now() - last, 0), (WAIT_S + 10) * 1000)
    last = Date.now()
    const left = giveUpMs - waited
    if (left <= 0) {
      await ask('/cancel', { ticket, late: true })

      return {
        deny:
          why === 'paused by you'
            ? 'The user has paused new work in the Headroom panel, so this did ' +
              'not run. Do not work around it: tell them it is waiting for them.'
            : `Headroom held this for 8 minutes and did not run it: ${why}. ` +
              'Do not work around it: do lighter work, or tell the user and ' +
              'try again later. Reading files, and stopping a process (kill, ' +
              'taskkill, Stop-Process), are never held: if something you started ' +
              'yourself is still open and no longer needed, close it.',
      }
    }

    // It may be starting again by itself, which takes some seconds: what waits goes on waiting.
    reply = await ask('/wait', { ticket, wait_s: Math.min(WAIT_S, left / 1000) }, 20, 1000)

    // The place expired, as after the PC slept, or the engine is a new one.
    if (reply?.status === 'unknown') {
      reply = await ask('/acquire', { ...wish, wait_s: 0 })
      ticket = reply?.ticket
    }
  }

  return reply?.status === 'granted' ? { ticket } : {}
}

/** What /acquire is told. The engine refuses very long requests. */
export function wish(kind, command, { agent, session, call, folder, transcript }) {
  const text = (value, most) => (typeof value === 'string' && value !== '' ? value.slice(0, most) : undefined)

  return {
    kind,
    label: command.slice(0, 400),
    session: text(session, 160) ?? '',
    agent,
    call: text(call, 160),
    folder: text(folder, 1000),
    transcript: text(transcript, 1000),
  }
}
