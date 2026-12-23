// The PreToolUse and PostToolUse hook of Codex and of Antigravity: `gate.mjs <codex|antigravity> [post]`.
// Reads one JSON from stdin, prints the answer and exits 0. Any failure lets the command run.

const [agent, phase] = process.argv.slice(2)
const isAntigravity = agent === 'antigravity'
// These processes end before the command does, so nothing can renew their ticket. It is
// taken before the user is asked for permission, and a refusal is never told: longer than
// this and two of them would hold up the heavy jobs of every agent.
const LEASE_S = 120

// Antigravity wants an answer: "allow" keeps the user's own permission prompts.
// Codex takes silence for "go on".
const passed = isPost => (!isAntigravity ? undefined : isPost ? {} : { decision: 'allow' })

const refused = why =>
  isAntigravity
    ? { decision: 'deny', reason: why }
    : {
        hookSpecificOutput: {
          hookEventName: 'PreToolUse',
          permissionDecision: 'deny',
          permissionDecisionReason: why,
        },
      }

/** The shell command of a hook's input, or undefined for any other tool. */
function read(input) {
  if (isAntigravity) {
    const tool = input.toolCall
    return {
      command: tool?.name === 'run_command' ? tool.args?.CommandLine : undefined,
      agent: 'Antigravity',
      session: input.conversationId,
      call: tool?.id,
      folder: input.cwd,
      transcript: input.transcriptPath,
    }
  }

  return {
    command: input.tool_name === 'Bash' ? input.tool_input?.command : undefined,
    agent: 'Codex',
    session: input.session_id,
    call: input.tool_use_id,
    folder: input.cwd,
    transcript: input.transcript_path,
  }
}

let isPost = phase === 'post'

async function decide() {
  if (agent !== 'codex' && !isAntigravity) return undefined

  process.stdin.setEncoding('utf8')
  let text = ''
  for await (const chunk of process.stdin) text += chunk
  const input = JSON.parse(text.replace(/^\uFEFF/, ''))
  isPost ||= (input.hookEventName ?? input.hook_event_name) === 'PostToolUse'

  const { command, ...who } = read(input)
  if (typeof command !== 'string') return passed(isPost)

  // Imported here so that a Node too old to read .ts still gets an answer out.
  const { admit, ask, goesOn, kindOf, wish } = await import('./hold.mjs')
  const kind = kindOf(command)
  if (kind === 'light') return passed(isPost)

  if (isPost) {
    // What it left running keeps its slot until that expires.
    if (who.call && !goesOn(command)) await ask('/release', { session: who.session ?? '', call: who.call })

    return passed(isPost)
  }

  const turn = await admit(
    { ...wish(kind, command, who), lease_s: LEASE_S },
    Number(process.env.HEADROOM_GIVE_UP_MS) || undefined,
  )
  if (turn.deny) return refused(turn.deny)
  // With no call id, PostToolUse could not name the ticket: give the slot back now.
  if (turn.ticket && !who.call && !goesOn(command)) await ask('/release', { ticket: turn.ticket })

  return passed(isPost)
}

let answer
try {
  answer = await decide()
} catch {
  answer = passed(isPost)
}
if (answer !== undefined) process.stdout.write(JSON.stringify(answer))
