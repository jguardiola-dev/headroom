# Headroom

A strip on the right edge of the rightmost screen that shows CPU and GPU heat,
CPU, GPU, memory and the heaviest programs. While any of them is over its limit,
new work Claude Code wants to start is queued. Once readings have been back to
healthy for a few seconds, the queue is released a job at a time.

## Install

In Claude Code in a terminal, answering `y` and choosing the user scope:

```
/plugin install headroom --marketplace jguardiola-dev/headroom
```

In the desktop app: **+** beside the message box, **Plugins**, **Add marketplace**,
`jguardiola-dev/headroom`, and then **Add plugin**.

## What it holds

- Shell commands, monitors, agents and workflows started by Claude Code, in every
  session that has this plugin.
- Heavy jobs (builds, tests, installs...) also need clear headroom, and two run at
  once at most. One left running in the background counts for 90 seconds.
- Reading commands (`ls`, `git status`, `grep`...) and the usual ones that stop a
  process (`kill`, `taskkill`, `docker stop`...) are never held.

It does not hold programs you start yourself, and it never pauses or closes
anything that is already running.

A command held for 10 minutes is refused, and Claude is told why. If the panel is
closed or broken, work runs without being held and the status line says so.

## Using it

It opens with the session. `/headroom` reopens it, or shows it if it is
hidden. Closing it turns the holding off.

- **–** hides it, leaving only its button in the taskbar. Press the button to open or
  hide it. Its colour is the state, and its name says how many jobs are waiting.
- When a job has waited for a minute, or the CPU or GPU has been too hot for 30
  seconds, a notice appears inside the strip with what can be done, and a sound. If
  the strip is hidden, the taskbar button blinks.
- **⚙** opens the options: starting with Windows, starting minimized, staying always
  visible, the sound, when to tell you, heavy jobs at once, and where holding starts and ends.
- **− +** beside a reading move its limit. The ones for heat stop at a safe maximum.
- Click a program to keep it to half of the processor's threads, again for a
  quarter, and again to lift it. All limits are lifted when the panel closes, or
  the next time it opens if it was forced to close.
- In the options, the programs under **Slow down when the CPU is full** are kept to
  half of the threads by themselves while the CPU is over its limit or too hot, for
  a minute at least. It goes by name, so every window of that program slows down.
  Games and recorders are a bad choice: they would stutter.
- **Pause new work** holds everything until you resume it, and **Let the next one
  through** makes one exception.

## Always visible

While this option is on and the strip is open, every app on that screen keeps clear
of it: ordinary windows over it are moved beside it, and full screen ones are
narrowed. They go back when the strip is hidden or closed, unless you have moved
them since. Games in exclusive full screen are left alone, and the strip steps
behind them. If the panel is forced to close, windows stay where they were moved.

With it off, the strip takes no room and touches no window, and others may cover it.
Its button in the taskbar brings it back to the front.


## Settings

The panel's changes are kept in `~/.headroom/config.json`. The rest of
`engine/defaults.json` can be changed there too. Write only what differs, and
reopen the panel:

```json
{ "alert_wait_s": 120, "limits": { "cpu": { "pause": 95, "resume": 80 } } }
```

`pause` is where holding starts and `resume` is what every reading must fall to.

## Needs

- Windows 10 or later, 64-bit. It does not work on macOS or Linux.
- Python 3.11 or later, 64-bit, with nothing else to install. Take it from
  python.org: with the one from the Microsoft Store, starting with Windows may not
  work.
- An NVIDIA card for the GPU readings. With several, the first one is read.
- Core Temp running for the CPU temperature, or LibreHardwareMonitor with its web
  server on, at its usual port 8085. Windows does not offer it by itself.

A reading that is missing says "no sensor" and is left out of the limits. The rest
works the same.

## Removing it

Turn off "Start with Windows" in the options first, or Windows will keep looking for
it. Then close the panel and uninstall the plugin. The settings stay in `~/.headroom`.

## Privacy

Everything stays on the PC. The panel and the plugin talk over a local connection
that asks for a key, made anew each time. The start of each
command is shown in the panel while it waits, and while it runs if it is a heavy job.
None is written to disk.

## Tests

`claude plugin test .`, and each file in `engine/tests` with Python.
