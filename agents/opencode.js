// Headroom for opencode 2: holds the shell tool's commands while the PC is over its limits.
import { admit, ask, goesOn, kindOf, wish } from './hold.mjs'

// A slot is given up after 90 s without a sign of life.
const BEAT_MS = 25_000
// opencode's own limit for a command, when the model asks for none.
const COMMAND_MS = 120_000
// An interrupted command may never reach execute.after: stop renewing this long
// after its time was up (the margin covers a permission prompt left unanswered).
const SPARE_MS = 60_000

export default {
  id: 'headroom',
  async setup(ctx) {
    const held = new Map()
    const keyOf = event => `${event.sessionID}:${event.id}`
    const drop = key => {
      const one = held.get(key)
      if (one) clearInterval(one.beat)
      held.delete(key)

      return one
    }

    await ctx.tool.hook('execute.before', async event => {
      const command = event.input?.command
      if (event.tool !== 'shell' || typeof command !== 'string') return

      let turn
      try {
        const kind = kindOf(command)
        if (kind === 'light') return
        turn = await admit(
          wish(kind, command, {
            agent: 'opencode',
            session: event.sessionID,
            call: event.id,
            folder: event.input.workdir ?? ctx.location?.directory,
          }),
        )
      } catch {
        // A broken guard lets work run: it must not lock the agent out.
        return
      }
      if (turn.deny) throw new Error(turn.deny)
      // Nothing says when a background command ends. Its slot is left to expire.
      if (!turn.ticket || event.input.background === true || goesOn(command)) return

      const until = Date.now() + (event.input.timeout || COMMAND_MS) + SPARE_MS
      const key = keyOf(event)
      const beat = setInterval(() => {
        if (Date.now() > until) drop(key)
        else void ask('/renew', { ticket: turn.ticket })
      }, BEAT_MS)
      beat.unref?.()
      held.set(key, { ticket: turn.ticket, beat })
    })

    await ctx.tool.hook('execute.after', async event => {
      const one = drop(keyOf(event))
      if (one) await ask('/release', { ticket: one.ticket })
    })

    return () => {
      for (const key of [...held.keys()]) drop(key)
    }
  },
}
