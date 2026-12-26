<img src="logo.svg" width="96" alt="">

# Headroom

A Claude Code plugin for Windows, for when several agents work at once on the PC you are
using. It is an icon by the clock that opens a strip on the right edge of the rightmost
screen, with CPU and GPU heat, CPU, GPU, memory, the heaviest programs and what each
Claude Code session is doing.

While a reading is over its limit, new work the agents want to start is queued. A full
processor holds only the heavy jobs. When it is heat, memory or the GPU, small ones wait
too, but still go one at a time, a few seconds apart. Once what was over has been back
to healthy for a few seconds, the queue is released a job at a time. Agents' work always
gives way to what you are doing, and to games most of all. What is already running is
never stopped, so one long job can still max out the PC on its own.

<img src="docs/panel.png" width="252" alt="The panel with two heavy jobs waiting while the CPU is full">

## Install

In Claude Code in a terminal, answering `y` and choosing the user scope:

```
/plugin install headroom --marketplace jguardiola-dev/headroom
```

In the desktop app: **+** beside the message box, **Plugins**, **Add marketplace**,
`jguardiola-dev/headroom`, and then **Add plugin**.

Then look for the icon under the **^** arrow by the clock, and drag it out to have it
in sight.

## What it holds

- Shell commands, monitors, agents and workflows started by Claude Code, in every
  session that has this plugin.
- Heavy jobs (builds, tests, installs...) also need clear headroom, and two run at
  once at most. One left running in the background counts for 90 seconds. When memory
  or another reading settles just under its limit, one at a time still runs.
- The rest, such as a small script, waits only for memory, heat and the GPU, and one
  still goes every 10 seconds (`trickle_s` in the settings), so that agents are slowed
  down and not stopped. The closer memory gets to 98 %, or heat to its safe maximum, the
  slower they go, down to one a minute, and there none does. They also go slower while
  the programs agents started take more and more memory.
- Reading commands (`ls`, `git status`, `grep`...), web requests (`curl`...), changes to
  single files (`cp`, `rm`, `sed`...) and the usual ones that stop a process (`kill`,
  `taskkill`, `docker stop`...) are never held.

It does not hold programs you start yourself, and it never pauses or closes
anything that is already running.

It does tell. When memory stays short for 10 seconds and the programs that one Claude
Code session started hold a quarter of it or more (`tell_share` in the settings), that
agent is told how much, so that it can stop them, make them use less, or tell you why
they need it. An idle agent is woken for it. One whose command Headroom is holding is
told at once, in place of running it. One that is running a command is told when it ends,
so not in time if that command is what fills the memory.

It is told once, and again only if it comes to hold half as much again, or half an hour
later if memory recovered in between. Only Claude Code sessions opened with this version
or a later one can be told. Clicking the top of the panel shows who was told and who
could not be.

Click the top of the panel, or an alert, to see it all: why work waits, each command
that waits or did not run and, when memory is short, what uses the most.

Under **Agents**, each Claude Code session says what it is doing: the job it runs or
waits to run, in the agent's own words, the file it edits, its subagents, or that it
waits for your answer. Rest the pointer on a row to read all of it. Click a waiting job
to put it first, or the star of its session to let its jobs go before those that came up
to three minutes earlier. Sessions of the last hour keep their star there even with
nothing queued.

A command held for 10 minutes is refused, 15 if you were playing or had paused, and
Claude is told why. Other agents wait 8. The time the PC sleeps does not count. The
agent may then stop, so the icon turns red and says which session has to be told to
carry on. If the panel is closed or broken, work runs without being held and the status
line says so.

## In the background

What agents started runs a step below normal priority. The processor serves what you
are using first, so video and windows stay smooth while a build fills it, and with
nothing else to do the build takes as long as ever. That is why a full processor holds
only heavy jobs. With this option off, small ones wait for it too and go a few seconds
apart, unless you are playing.

Programs with a window of their own keep their priority, whoever opened them, except
browsers that a tool drives. All of it is given back when the panel closes, or the next
time it opens if it was forced to close.

## Games

While a game is open and you have been in it in the last five minutes:

- What agents started runs at the lowest priority and prefers the last quarter of
  the processor, so it advances with what the game leaves. The agents' own windows
  keep theirs.
- One heavy job runs at once. GPU use and GPU memory hold nothing, since the game is
  meant to fill them, not even while it stays open behind other windows. GPU heat
  holds only at its safe maximum.
- Only heat, or sensors that stop answering, can call you.

It all goes back when the game closes. A game is one that Windows lists as such or
that is in the folder of a game store. Under **⚙ › Programs** any of the ones in use can
be taken for a game, or told not to be. Clicking the game's name in the strip also
takes it off. The game itself, what opened it and what it opens are never changed,
unless you limit it yourself.

## When you are away

After ten minutes without keyboard, mouse or video, twice as many heavy jobs may run.
Whoever watches a stream is there, even without touching anything: any program that
keeps the screen on counts, as browsers do while a video plays. The limits of heat and
use stay the same. When you come back no more are started, but the ones running go on.

## Using it

Rest the pointer on almost anything for an explanation. It speaks English and Spanish,
following Windows unless you choose one. What it tells Claude is in English.

It starts with the session. `/headroom` reopens it, or shows it if it is
hidden. Closing it for good turns the holding off until the next session starts.

It is an icon by the clock and is meant to be forgotten: open it when you want to know
what is going on. It never opens by itself and, unless you ask for it, makes no sound.
Rest the pointer on it to know why work waits, without opening anything.

- Click the icon to open the strip, and again or **✕** to put it away. It goes on
  working. Right-click it to pause new work or to close it for good.
- The logo fills as the PC gets close to its limits.
- **◷** opens the peaks: the last three hours of CPU and GPU, and what filled up or
  got hot in the last day, when, and the program that was using most of it.
- The icon turns red, and a button appears in the taskbar, only for what will not get
  better by itself: five minutes with a job waiting and none running that will make
  room, a job that gave up waiting, or three minutes without readings or over the safe
  maximum of heat. The strip says what can
  be done. Work that waits for a while is not told, nor is any while you play.
- **⚙** opens the options: starting with Windows, starting minimized, staying always
  visible, working in the background, warning agents that fill the memory, games, being away, the sound,
  when to tell you, heavy jobs at once, the language, and where holding starts and ends.
- **− +** beside a reading move its limit. The ones for heat stop at a safe maximum.
- Click a program to keep it to half of the processor's threads, again for a
  quarter, and again to lift it. All limits are lifted when the panel closes, or
  the next time it opens if it was forced to close.
- Browsers that an agent opened without a window are listed apart, as "chrome
  (agents)", and limiting them does not touch yours.
- In the options, the programs switched on under **Slow** are kept to half of the
  threads by themselves while the CPU is over its limit or too hot, for a minute at
  least. It goes by name, so every window of that program slows down.
  Games and recorders are a bad choice: they would stutter.
- **Pause new work** holds everything until you resume it, and **Let the next one
  through** makes one exception.

## Always visible

With this option off, the strip opens over the other apps and goes away when you click
elsewhere, like the volume of Windows. It touches no window.

With it on, it stays until you put it away, and every app on that screen keeps clear
of it: ordinary windows over it are moved beside it, and full screen ones are
narrowed. They go back when the strip is put away or closed, unless you have moved
them since. The windows of a game are left alone, and the strip steps behind one that
fills its screen. If the panel is forced to close, windows stay where they were moved.

## Other agents

Under **⚙ › Programs**, the ones found on the PC can be switched on, and their commands
wait in the same queue. It adds a hook to that agent's own settings, and switching it
off removes it. They need Node 22.18 or later; without it nothing is held.

| Agent | State |
| --- | --- |
| opencode 2 | Tried with a pretend model: it holds, runs and releases |
| Codex | Written from its documentation, not tried. Accept the hook with `/hooks` |
| Antigravity | Written from its documentation, not tried |

With Codex and Antigravity a job counts as running for two minutes at most, since they
do not tell when a command was refused or went on in the background.

Orca and T3 Code run agents such as these or Claude Code itself, so what those
agents have should apply inside them. Neither has been tried.

## Settings

The panel's changes are kept in `~/.headroom/config.json`. The rest of
`engine/defaults.json` can be changed there too. Write only what differs, and
reopen the panel:

```json
{ "alert_wait_s": 240, "limits": { "cpu": { "pause": 95, "resume": 80 } } }
```

If that file has an error, the original values are used, the strip says so, and yours is
kept as `config.json.bad`.

`pause` is where holding starts. `resume` is what the readings that got there must fall to,
and all of them for a heavy job to start next to another.

## Needs

- Windows 10 or later, 64-bit. It does not work on macOS or Linux.
- Python 3.11 or later, 64-bit, with nothing else to install. Take it from
  python.org: with the one from the Microsoft Store, starting with Windows may not
  work.
- An NVIDIA card for the GPU readings. With several, the first one is read.
- Core Temp running for the CPU temperature, or LibreHardwareMonitor with its web
  server on, at its usual port 8085. Windows does not offer it by itself.

A reading that is missing says "no sensor" and is left out of the limits. The rest
works the same. If the readings stop altogether, as when the NVIDIA driver is replaced,
Headroom starts again by itself in a minute or two, with what was queued and paused. If
that does not bring them back, it tries every ten minutes and the icon says so.

## Removing it

Turn off "Start with Windows" in the options first, or Windows will keep looking for
it, and the other agents, or their hooks will stay. Then close the panel and uninstall
the plugin. The settings stay in `~/.headroom`.

## Privacy

Everything stays on the PC. The panel and the plugin talk over a local connection
that asks for a key, made anew each time. While the panel is open it shows the start of
each command that is held or has been let through, or what the agent said it was for, and
of the rest what each agent is doing: the names of files, what it searches for and the
descriptions of its commands, never the commands. None of it is written to disk.

To name a session and say what it is doing, the end of Claude Code's own record of it
is read, only while the panel is open. To know what an agent started, the command line
of browsers and Node is looked at, and, for programs run from Git Bash, whether an
agent's mark is in their environment. Only the answer is kept, in memory. While memory
is short, the id of the Claude Code session is also read from the environment of the
agents' programs that hold 20 MB or more, to know which session to tell; nothing else
of it is kept, and it is not written to disk.

In `~/.headroom` it writes your settings, what must be undone if it is forced to
close, and the peaks of the last day, with the name of the program or game of each.

## Tests

`claude plugin test .`, and each file in `engine/tests` with Python.
