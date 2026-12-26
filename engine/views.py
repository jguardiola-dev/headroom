"""What the strip shows: the readings, the peaks and the options."""
import re
import time
import tkinter as tk

import logo
from limiter import SHARES
from words import STATES as STATE_WORDS
from surface import BUTTON, BUTTON_HOVER, INK, INK_2, PAD, RULE, SURFACE, WIDTH

AGENT = "|agent"
TOLD_SHOWN_S = 1800
# state -> (fill, unfilled track of the same hue)
FILL = {"ok": ("#338ced", "#1b2f45"), "near": ("#fbb315", "#43351a"), "over": ("#dc3c3d", "#45201f")}
GOOD = "#0aac23"
LINES = (("cpu", "CPU", "#338ced"), ("gpu", "GPU", "#d95926"))
STATES = {
    "ok": (STATE_WORDS["ok"], GOOD),
    "tight": (STATE_WORDS["tight"], FILL["near"][0]),
    "holding": (STATE_WORDS["holding"], FILL["over"][0]),
    "manual": (STATE_WORDS["manual"], FILL["near"][0]),
    "blind": (STATE_WORDS["blind"], FILL["near"][0]),
}
# The logo's water, light and dark.
BLUE, AMBER, RED = ((0x3F, 0xE0, 0xFF), (0x25, 0x63, 0xFF)), ((0xFF, 0xD0, 0x4A), (0xF0, 0x8A, 0x10)), ((0xFF, 0x7A, 0x6E), (0xD0, 0x20, 0x2C))
WATER = {"ok": BLUE, "tight": AMBER, "holding": RED, "manual": AMBER, "blind": AMBER}
LOGO_STEPS = 12

METERS = [
    ("cpu_temp", "CPU temperature", "°C"),
    ("gpu_temp", "GPU temperature", "°C"),
    ("cpu", "CPU", "%"),
    ("gpu", "GPU usage", "%"),
    ("vram", "GPU memory", "%"),
    ("ram", "Memory", "%"),
]
METER_TIPS = {
    "cpu_temp": "How hot the processor is. Above the limit, the white mark, new work waits until it cools.",
    "gpu_temp": "How hot the graphics card is. Above the limit new work waits. In a game only its safe maximum counts.",
    "cpu": "How much of the processor is in use. Above the limit heavy jobs wait; what is running goes on.",
    "gpu": "How much of the time the graphics card is busy. It is not counted while you play: the game is meant to fill it.",
    "vram": "The graphics card's own memory. When it runs out, games and video stutter.",
    "ram": "Memory in use. When it runs out, Windows moves it to disk and everything crawls.",
    "commit": "Memory promised to programs, counting what is on disk. When it runs out, programs close by themselves.",
}
WATTS_TIP = "It draws {watts}. With its power limited it may be busy all the time and still draw little. Watts hold nothing."
FULL = 95  # From here on nothing is really free, and what counts is how much waits.
ROOM_TIP = "Now: {room}. Full is making the most of it, but with more than {threads} threads waiting each goes at less than half speed."
OPTION_LABELS = {"gpu": "GPU", "cpu_temp": "CPU heat", "gpu_temp": "GPU heat", "vram": "GPU mem.", "commit": "Committed"}
UNITS = {key: unit for key, _, unit in METERS}
PEAK_NAMES = {key: label for key, label, _ in METERS}
NO_HEAT = "No reading, so heat does not hold anything. Open Core Temp, or LibreHardwareMonitor with its web server on."
LANGUAGES = {"auto": "Automatic", "en": "English", "es": "Español"}
TABS = ("General", "Limits", "Programs")
CHART_MINUTES = 180
# What each state means, for whoever wants to know more.
MEANINGS = {
    "ok": "Nothing is being held.",
    "tight": "Only heavy jobs wait: builds, tests, installs... The rest goes on.",
    "holding": "Heavy jobs wait until it goes down. Small ones start one at a time, spaced out. What is running goes on.",
    "critical": "The agents start nothing new until it goes down. What is running goes on.",
    "manual": "The agents start nothing new until you resume.",
    "blind": "Without readings there is no way to know how loaded the PC is.",
}
MEMORY = {"ram", "commit"}
# What an agent is at -> how it is said. What it runs is told in the agent's own words.
DOING = {"run": "Running a command", "edit": "Editing {what}", "read": "Reading {what}", "search": "Searching: {what}", "web": "Looking at {what}",
         "agent": "Starting an agent: {what}", "plan": "Planning", "ask": "Waiting for your answer", "think": "Thinking", "use": "Using {what}"}
# What a command does before what matters: naming a folder, or going to it.
PREAMBLE = re.compile(r"""^\s*(?:(?:\w+=(?:"(?:[^"`$]|\$(?!\())*"|'[^']*'|(?:[^\s;&|`"'$]|\$(?!\())+)|\$\w+ ?= ?(?:"(?:[^"`$]|\$(?!\())*"|'[^']*')|cd (?:"(?:[^"`$]|\$(?!\())*"|'[^']*'|(?:[^\s;&|`"'$]|\$(?!\())+))\s*(?:;|&&|\n)\s*)+(?=\S)""")


class Views:
    """The drawing half of the panel."""

    def say(self, text, **params):
        return self.words(text, **params)

    def program(self, group):
        """A program's name as it is shown."""
        name, is_agent, _ = group.partition(AGENT)
        name = name[:-4] if name.lower().endswith(".exe") else name
        return self.say("{name} (agents)", name=name) if is_agent else name

    def whole(self, text, shown, explained=""):
        """What to explain of a text: all of it first, if it did not fit."""
        return "\n\n".join(part for part in (text if shown != text else "", explained) if part) or None

    def span(self, seconds):
        return self.say("{count} s", count=round(seconds)) if seconds < 100 else self.say("{count} min", count=round(seconds / 60))

    def artwork(self, size, state, status):
        """The logo as it is now: its level is the reading closest to its limit."""
        levels = [metric["avg"] / metric["pause"] for metric in state["metrics"].values()
                  if metric["avg"] is not None and not metric.get("ignored")]
        return logo.png(size, round(min(1, max(levels, default=0)) * LOGO_STEPS) / LOGO_STEPS, *WATER[status])

    def picture(self, size, state, status):
        data = self.artwork(size, state, status)
        if data not in self.pictures:
            if len(self.pictures) > 60:
                self.pictures.clear()
            self.pictures[data] = tk.PhotoImage(master=self.root, data=data)
        return self.pictures[data]

    def draw(self):
        with self.lock:
            state = self.governor.snapshot(self.clock())
        # Holding work for a while is no news: the icon changes colour only to call the user, or while paused by hand.
        status = "holding" if self.alert else "manual" if state["status"] == "manual" else "ok"
        if self.alert:
            self.button.show(self.picture(32, state, status), "Headroom: " + self.alert_title(state))
        if self.tray:
            self.tray.show(self.artwork(self.tray.size, state, status),
                           "\n".join(self.summary(state)))
        if self.is_minimized:
            return
        self.sheet.clear()
        self.sheet.on_move = self.sheet.on_wheel = None
        {"options": self.draw_options, "peaks": self.draw_peaks, "details": self.draw_details}.get(self.page, self.draw_strip)(state)
        self.sheet.finish()

    def summary(self, state):
        """What the icon says when the pointer rests on it."""
        lines = ["Headroom: " + (self.alert_title(state) if self.alert else self.say(STATES[state["status"]][0]))]
        lines += self.reasons(state)[:1]
        if state["waiting"] or state["running"]:
            lines.append(self.say("{running} running · {waiting} queued", running=len(state["running"]), waiting=len(state["waiting"])))
        limited = [self.program(name) for name in list(self.limiter.shares)]
        if limited:
            lines.append(self.say("Limited: {name}", name=", ".join(limited)))
        return lines

    # -- the readings ----------------------------------------------------

    def draw_strip(self, state):
        sample = self.latest()
        s, right = self.sheet, WIDTH - PAD

        s.canvas.create_image(s.px(PAD), s.px(11), image=self.picture(s.px(22), state, state["status"]), anchor="nw")
        s.text(PAD + 29, 12, "Headroom", size=14, weight="bold")
        s.tip(PAD, 9, PAD + 100, 33, self.say("The logo fills as the PC gets close to its limits."))
        for x, sign, action, tip in (
                (right - 72, "◷", lambda: self.show_page("peaks"), "Peaks: when something filled up or got hot, and which program did it."),
                (right - 46, "⚙", lambda: self.show_page("options"), "Options"),
                (right - 20, "✕", lambda: self.minimize(True), "Puts it away by the clock. It keeps working.")):
            s.area(x, 9, x + 24, 33, action, tip=self.say(tip))
            s.text(x + 12, 21, sign, size=14, color=INK_2, anchor="center")

        title, color = STATES[state["status"]]
        s.icon(PAD, 44, state["status"], color)
        s.text(right, 43, "›", size=15, color=INK_2, anchor="ne")
        y = s.text(PAD + 22, 43, self.say(title), size=13, weight="bold", width=right - PAD - 36) + 2
        for reason in self.reasons(state)[:3 if s.height() > 800 else 1]:
            y = s.text(PAD + 22, y, reason, size=11, color=INK_2, width=right - PAD - 22)
        s.area(PAD - 6, 39, right + 6, y + 3, lambda: self.show_page("details"), tip=self.say("Click to see it all: why, what waits and what to do."), is_under=True)
        y = self.draw_mode(y, state["mode"])
        y = self.draw_alert(y + 8, state) if self.alert else y
        y = s.rule(y + 10)

        def gb(used, total):
            return self.say("{used} of {total} GB", used=f"{used:.1f}", total=f"{total:.0f}") if used is not None and total else ""

        details, told = {}, {}
        if sample and sample.gpu_watts is not None:
            watts = f"{sample.gpu_watts:.0f} W"
            if sample.gpu_watts_limit:
                watts = self.say("{used} of {total} W ({share}%)", used=f"{sample.gpu_watts:.0f}", total=f"{sample.gpu_watts_limit:.0f}",
                                 share=f"{100 * sample.gpu_watts / sample.gpu_watts_limit:.0f}")
            told["gpu"] = watts, self.say(WATTS_TIP, watts=watts)
        if sample and sample.cpu is not None and sample.cpu_threads:
            room = self.room(sample)
            told["cpu"] = room, self.say(ROOM_TIP, room=room, threads=sample.cpu_threads)
        if sample:
            details = {"ram": gb(sample.ram_used_gb, sample.ram_total_gb),
                       "vram": gb(sample.vram_used_gb, sample.vram_total_gb)}
        meters = METERS
        commit = state["metrics"].get("commit")
        if commit and commit["over"]:
            meters = METERS + [("commit", "Committed memory", "%")]
        for key, label, unit in meters:
            y = self.meter(y, key, self.say(label), unit, state["metrics"].get(key), details.get(key, ""), *told.get(key, ()))
        y = s.rule(y)

        y = self.draw_programs(y, sample.procs if sample else [])
        y = s.rule(y + 6)
        self.draw_jobs(y, state)

    def reasons(self, state):
        return [self.say(self.templates[key], **params) for key, params in state["notes"]]

    def room(self, sample):
        """Whether the processor can take more. What waits says nothing until it is full: work kept to a few threads waits too."""
        threads, waiting = sample.cpu_threads, round(sample.cpu_waiting or 0)
        if sample.cpu < FULL:
            return self.say("{free} of {threads} threads free", free=max(1, int(threads * (1 - sample.cpu / 100))), threads=threads)
        if waiting < 2:
            return self.say("full")
        return self.say("overloaded, {count} wait" if waiting > threads else "full, {count} threads wait", count=waiting)

    def draw_mode(self, y, mode):
        s, right = self.sheet, WIDTH - PAD
        if self.undo and self.clock() < self.undo[2]:
            text, action, _ = self.undo
            end = s.text(PAD + 22, y + 2, text, size=11, width=right - PAD - 22)
            s.area(PAD, y, right + 6, end + 2, lambda: self.change(action), BUTTON)
            s.text(PAD + 22, y + 2, text, size=11, color=FILL["near"][0], width=right - PAD - 22)
            return end + 2
        if not mode["game"] and not mode["away"]:
            return y
        text = (self.say("Playing {game}", game=mode["game"]) if mode["game"]
                else self.say("PC idle: more jobs at once"))
        end = s.text(PAD + 22, y + 2, text, size=11, color=LINES[0][2], width=right - PAD - 22)
        tip = ("While you play, agents' work uses only spare processor time and one heavy job runs at once. Click if this is not a game."
               if mode["game"] else "No keyboard, mouse or video for a while: twice as many heavy jobs may run. Heat limits do not change.")
        if mode["game"]:
            self.sheet.area(PAD, y, right + 6, end + 2, lambda: self.not_a_game(mode["game"]), tip=self.say(tip))
            s.text(PAD + 22, y + 2, text, size=11, color=LINES[0][2], width=right - PAD - 22)
        else:
            s.tip(PAD, y, right + 6, end + 2, self.say(tip))
        return end

    def meter(self, y, key, label, unit, metric, detail, told="", more=""):
        """told takes the place of the state, which the color of the bar and the ▲ at the limit still tell."""
        s, right = self.sheet, WIDTH - PAD
        value = metric["value"] if metric else None
        s.tip(PAD - 6, y - 2, right + 6, y + (20 if value is None else 30), self.say(NO_HEAT if value is None and key == "cpu_temp" else METER_TIPS[key])
              + (" " + more if more and value is not None else ""))
        if value is None:
            s.text(PAD, y, label, color=INK_2)
            s.text(right, y, self.say("no sensor"), color=INK_2, anchor="ne")
            return y + 26
        level = max(value, metric["avg"] if metric["avg"] is not None else value)
        state = "over" if metric["over"] else "near" if level > metric["resume"] else "ok"
        note = {"over": self.say("▲ over limit"), "near": self.say("near limit"), "ok": detail}[state]
        if metric.get("ignored"):
            state, note = "ok", self.say("used by the game")
        elif told:
            note = told
        fill, track = FILL[state]
        s.text(PAD, y, label)
        s.text(right, y - 2, f"{value:.0f}{unit}", size=14, weight="bold", anchor="ne")
        top, span = y + 21, right - PAD
        s.box(PAD, top, right, top + 6, track)
        if value > 0:
            s.box(PAD, top, PAD + span * min(value, 100) / 100, top + 6, fill)
        mark = PAD + span * metric["pause"] / 100
        s.box(mark, top - 2, mark + 1, top + 8, INK)
        if s.height() < 800:  # The jobs would not fit; the limits are in the options too.
            return top + 14
        s.text(PAD, top + 9, note, size=11, color=INK_2)
        limit = self.say("limit {value}", value=f"{metric['pause']:.0f}{unit}")
        self.stepper(top + 8, f"▲ {limit}" if told and state == "over" else limit, lambda by: self.settings.move_limit(key, by),
                     tip="Moves where holding starts. Where it ends moves with it.")
        return top + 34

    def stepper(self, y, label, move, right=WIDTH - PAD, tip=None):
        """label with - and + to its right."""
        s = self.sheet
        for x, sign, by in ((right - 38, "−", -1), (right - 18, "+", 1)):
            s.area(x, y, x + 18, y + 17, lambda by=by: self.change(lambda: move(by)), BUTTON, self.say(tip) if tip else None)
            s.text(x + 9, y + 8, sign, size=12, anchor="center")
        s.text(right - 44, y + 1, label, size=11, color=INK_2, anchor="ne")

    def draw_programs(self, y, procs):
        s, right = self.sheet, WIDTH - PAD
        rows = [(p.name, p) for p in procs[:6]]
        # Rows that swap places under the pointer would be clicked by mistake.
        if s.pointer and y <= s.pointer[1] / s.scale < y + 40 + 34 * len(rows):
            rows.sort(key=lambda row: self.order.index(row[0]) if row[0] in self.order else len(self.order))
        self.order = [name for name, _ in rows]
        shown = {name.lower() for name, _ in rows}
        # A limited program stays in sight, or there would be no way to undo it.
        rows += [(name, None) for name in list(self.limiter.shares) if name not in shown]
        # On a short screen the rest give way to the jobs and the buttons.
        room = s.height() - 88 - 38 - 80 - (y + 38) - 15 * sum(self.limiter.share(name) is not None for name, _ in rows)
        while rows and len(rows) * 19 > room:
            free = [row for row in rows if self.limiter.share(row[0]) is None]
            if not free:
                break
            rows.remove(free[-1])
        if not rows:
            return y - 18

        s.text(PAD, y, self.say("Heaviest programs"), weight="bold")
        y += 17
        for x, title in ((right - 86, "CPU"), (right - 52, "GPU"), (right, "Mem.")):
            s.text(x, y, self.say(title), size=11, color=INK_2, anchor="ne")
        y += 18

        for name, proc in rows:
            share = self.limiter.share(name)
            height = 34 if share else 19
            full = self.program(name)
            shown = s.clip(full, 12, 108)
            if self.limiter.can_limit(name):
                tip = ("{count} processes of browsers without a window, opened by an agent. Limiting them does not touch yours."
                       if AGENT in name else "{count} processes. Click: half of the processor's threads. Again: a quarter. Again: no limit.")
                s.area(PAD - 6, y - 1, right + 6, y + height - 2, lambda name=name: self.cycle(name),
                       tip=self.whole(full, shown, self.say(tip, count=proc.count if proc else 0)))
            else:
                s.tip(PAD - 6, y - 1, right + 6, y + height - 2, self.whole(full, shown, self.say("It belongs to Windows and is never limited.")))
            s.text(PAD, y, shown)
            if proc:
                memory = self.memory(proc)
                s.text(right - 86, y, f"{proc.cpu:.0f}%", anchor="ne")
                s.text(right - 52, y, f"{proc.gpu:.0f}%", anchor="ne")
                s.text(right, y, memory, anchor="ne")
            if share:
                is_own = self.auto_limit and name.lower() in self.auto_limit.applied and share == SHARES[0]
                note = self.say("slowed for now: {some} of {all} threads" if is_own else "limited to {some} of {all} threads",
                                some=self.limiter.threads_for(share), all=self.limiter.threads)
                if name.lower() in self.limiter.refused:
                    note = self.say("Windows does not allow limiting it")
                s.text(PAD, y + 15, note, size=11, color=FILL["near"][0])
            y += height
        return y

    def draw_jobs(self, y, state):
        s, right = self.sheet, WIDTH - PAD
        waiting, running = state["waiting"], state["running"]
        s.text(PAD, y, self.say("Agents"), weight="bold")
        s.text(right, y + 1, self.say("{running} running · {waiting} queued", running=len(running), waiting=len(waiting)),
               size=11, color=INK_2, anchor="ne")
        most = round(self.settings.config["max_heavy"])
        label = self.say("heavy jobs at once: {count}", count=most)
        if state["max_heavy"] != most:
            label = self.say("heavy jobs at once: {count} (now {now})", count=most, now=state["max_heavy"])
        self.stepper(y + 19, label, self.settings.move_max_heavy,
                     tip="Builds, tests, installs, video... The ones over this number wait even if the PC is idle.")
        y += 42
        blocks = self.agent_blocks(state)
        end = s.height() - 96
        for i, (job, rows) in enumerate(blocks):
            is_last = i == len(blocks) - 1
            if y + 18 + 17 * len(rows) + (0 if is_last else 18) > end:
                room = int((end - 18 - 18 - y) // 17)
                if room < min(2, len(rows)):
                    more = sum(1 for _, others in blocks[i:] if others)
                    if more:  # The rest do nothing now.
                        s.text(PAD + 18, y, self.say("and {count} more", count=more), size=11, color=INK_2)
                    break
                if room < len(rows):
                    more = self.say("and {count} more", count=len(rows) - room + 1)
                    rows = rows[:room - 1] + [("", more, more, None, INK_2, None)]
            self.draw_session(y, job)
            y += 18
            for row in rows:
                self.draw_row(y, *row)
                y += 17
            y += 6 if rows else 0
        if not blocks:
            s.text(PAD, y, self.say("Nothing running or queued"), color=INK_2)

        y = s.height() - 88
        is_held = state["status"] == "manual"
        y = s.button(PAD, y, right, self.say("Resume new work" if is_held else "Pause new work"),
                     lambda: self.change(lambda: self.governor.set_manual_hold(not is_held)),
                     tip=self.say("Nothing new from the agents starts until you resume. After 15 minutes waiting an agent gives up, and you have to tell it to carry on."))
        s.button(PAD, y, right, self.say("Let the next one through"), self.let_next,
                 tip=self.say("Starts the first job of the queue now, even over the limits." if waiting else "Nothing is queued."),
                 color=INK if waiting else INK_2)

    def agent_blocks(self, state):
        """[(what names the session, its rows)]: those with jobs first, then those at work, then the rest."""
        blocks = {}

        def rows_of(session, agent="Claude"):
            known = {"session": session, "agent": agent, "preferred": session in state["preferred"]}
            return blocks.setdefault((session, "" if session else agent), (known, []))[1]

        for job in state["running"]:
            rows_of(job["session"], job["agent"]).append(("▶", *self.job_text(job), job["ran_s"], INK_2, None))
        for i, job in enumerate(state["waiting"], 1):
            text, whole = self.job_text(job)
            rows_of(job["session"], job["agent"]).append((
                f"{i}.", text, "\n\n".join((whole, self.say("Click to put this job first in the queue."))), job["waited_s"], FILL["near"][0],
                lambda ticket=job["ticket"]: self.change(lambda: self.governor.bring_first(ticket))))
        for one in self.activity.sessions() if self.activity else []:
            if one.state == "done" and not one.helpers:
                continue
            rows = rows_of(one.id)
            text = self.doing(one.action)
            # A command that Headroom holds or let through has its row already.
            is_told = one.action and one.action.verb == "run" and (rows if not one.action.what else text in [row[1] for row in rows])
            if text and not is_told:
                is_asking = one.state == "asking"
                rows.append(("?" if is_asking else "•", text, text, time.time() - one.action.since, FILL["near"][0] if is_asking else INK_2, None))
            for helper in one.helpers:
                task, now = helper.task or helper.kind or self.say("An agent"), self.doing(helper.action)
                rows.append(("↳", task, "\n\n".join(filter(None, (task, helper.kind if helper.kind != task else "", now))),
                             time.time() - helper.action.since if helper.action else None, INK_2, None))
        for one in state["idle_sessions"]:
            rows_of(one["session"], one["agent"])
        return list(blocks.values())

    def job_text(self, job):
        """What a job is for, if its agent said so, or else its command; and all of it."""
        order = job["label"].strip()
        told = self.activity.told(job["session"], order) if self.activity else None
        return (told, f"{told}\n\n{order}") if told else (PREAMBLE.sub("", order), order)

    def doing(self, action):
        if action is None:
            return ""
        return action.what if action.verb == "run" and action.what else self.say(DOING.get(action.verb, "Working"), what=action.what)

    def draw_row(self, y, mark, text, whole, seconds, color, action):
        """One thing a session is doing."""
        s, right = self.sheet, WIDTH - PAD
        left = PAD + 32
        shown = s.clip(" ".join(text.split()), 11, right - left - 34)
        if action:
            s.area(PAD + 12, y - 1, right + 6, y + 15, action, tip=whole)
        elif shown != whole:
            s.tip(PAD + 12, y - 1, right + 6, y + 15, whole)
        s.text(PAD + 18, y, mark, size=11, color=color)
        s.text(left, y, shown, size=11, color=INK_2)
        if seconds is not None:
            seconds = max(0, seconds)
            s.text(right, y, f"{seconds:.0f}s" if seconds < 100 else f"{seconds / 60:.0f}m", size=11, color=INK_2, anchor="ne")

    def draw_session(self, y, job):
        """The session's name, with the star that puts it first."""
        s, right, is_first = self.sheet, WIDTH - PAD, job["preferred"]
        full = self.session(job)
        shown = s.clip(full, 11, right - PAD - 18)
        s.area(PAD - 6, y, right + 6, y + 16,
               lambda: self.change(lambda: self.governor.prefer(job["session"], not is_first)),
               tip=self.whole(full, shown, self.say("Click to give this session priority: its jobs go first until you click again.")))
        s.text(PAD, y - 1, "★" if is_first else "☆", color=FILL["near"][0] if is_first else INK_2)
        s.text(PAD + 18, y, shown, size=11)

    def session(self, job):
        title = self.title_of(job["session"])
        return " · ".join(part for part in (title, job["agent"] if job["agent"] != "Claude" or not title else "") if part) or "—"

    def alert_title(self, state):
        count = len(state["waiting"])
        if self.alert.kind == "stuck":
            return self.say("1 job is waiting") if count == 1 else self.say("{count} jobs are waiting", count=count)
        if self.alert.kind == "heat":
            return self.say("{what} too hot", what=self.alert.params["hot"])
        if self.alert.kind == "gave_up":
            count = max(1, len(state["gave_up"]))
            return self.say("1 job gave up waiting") if count == 1 else self.say("{count} jobs gave up waiting", count=count)
        return self.say("No sensor readings")

    def draw_alert(self, y, state):
        """What needs the user, inside the strip."""
        s, right = self.sheet, WIDTH - PAD
        name, title = self.alert.program, self.alert_title(state)
        advice = self.say(self.alert.advice) if self.alert.advice and not name else ""
        if self.alert.kind == "gave_up":
            names = list(dict.fromkeys(self.session(job) for job in state["gave_up"]))
            advice = self.say("Tell the agent to carry on in: {name}", name=", ".join(s.clip(one, 11, 150) for one in names[:3]))
        height = (64 if name else 30) + 20
        if advice:  # Measured first: the box goes under it.
            height += s.tall(advice, 11, right - PAD - 20)
        s.area(PAD, y, right, y + height, lambda: self.show_page("details"), BUTTON)
        s.box(PAD, y, PAD + 3, y + height, FILL["over" if self.alert.kind == "heat" else "near"][0])
        s.text(PAD + 12, y + 7, s.clip(title, 12, right - PAD - 44), weight="bold")
        s.area(right - 26, y + 4, right - 4, y + 26, self.dismiss, BUTTON)
        s.text(right - 15, y + 15, "✕", color=INK_2, anchor="center")
        if advice:
            s.text(PAD + 12, y + 25, advice, size=11, color=INK_2, width=right - PAD - 20)
        if name:
            s.area(PAD + 12, y + 32, right - 8, y + 57, lambda: self.limit(name), BUTTON_HOVER)
            s.text((PAD + 12 + right - 8) / 2, y + 44, self.say("Limit {name}", name=s.clip(self.program(name), 12, 140)), anchor="center")
        s.text(right - 8, y + height - 20, self.say("See it all") + " ›", size=11, anchor="ne")
        return y + height

    # -- everything about what is going on --------------------------------

    def memory(self, proc, kind="ram_mb"):
        amount = getattr(proc, kind)
        return f"{amount / 1024:.1f} GB" if amount >= 1000 else f"{amount:.0f} MB"

    def draw_details(self, state):
        """What the top of the strip and its alerts say, whole."""
        s, right, waiting = self.sheet, WIDTH - PAD, state["waiting"]
        wide = right - PAD
        end = s.height() - 88 - 38 * bool(self.alert) - 26
        y = 56 - self.scroll
        if self.alert:
            advice = self.say(self.alert.advice) if self.alert.advice else ""
            if self.alert.kind == "gave_up":
                advice = self.say("These did not run. Tell the agent to carry on in each conversation:")
            y = s.text(PAD, y, self.alert_title(state), size=13, weight="bold", color=FILL["over" if self.alert.kind == "heat" else "near"][0], width=wide) + 2
            y = s.text(PAD, y, advice, width=wide) + 8 if advice else y + 6
            if self.alert.kind == "gave_up":
                for job in reversed(state["gave_up"]):
                    y = self.draw_order(y, job, self.say("{time} ago", time=self.span(job["ago_s"])), job["notes"])
            y = s.rule(y + 2)
        title, color = STATES[state["status"]]
        y = s.text(PAD, y, self.say(title), size=13, weight="bold", color=color, width=wide) + 2
        meaning = "critical" if state["status"] == "holding" and (state["is_critical"] or ["blind_hold", {}] in state["notes"]) else state["status"]
        for text in [*self.reasons(state), self.say(MEANINGS[meaning])]:
            y = s.text(PAD, y, text, color=INK_2, width=wide) + 1
        y += 10
        told = state["notes"] + [note for one in state["gave_up"] for note in one["notes"]]
        sample = self.latest()
        short = MEMORY & {params.get("metric") for _, params in told}
        if sample and short:
            y = s.text(PAD, y, self.say("Uses the most memory"), weight="bold") + 3
            # What a program was promised can be far more than what it has in memory.
            kind = "ram_mb" if "ram" in short else "commit_mb"
            procs = {proc.name: proc for proc in [*sample.procs, sample.top.get("ram")] if proc}
            for proc in sorted(procs.values(), key=lambda proc: -proc.ram_mb)[:4] if kind == "ram_mb" else sample.promised:
                s.text(right, y, self.memory(proc, kind), anchor="ne")
                y = s.text(PAD, y, s.clip(self.program(proc.name), 12, wide - 64)) + 1
            y += 10
        y = self.draw_told(y)
        if waiting:
            y = s.text(PAD, y, self.say("Waiting"), weight="bold") + 3
            for job in waiting:
                y = self.draw_order(y, job, self.span(job["waited_s"]), [])

        # Over what scrolls, the title and the buttons, each always in its place.
        s.box(0, 0, WIDTH, 44, SURFACE)
        s.box(0, end, WIDTH, s.height(), SURFACE)
        s.text(PAD, 12, self.say("What is going on"), size=14, weight="bold")
        s.rule(44)
        most = max(0, y + self.scroll - end)

        def move(by):
            self.scroll = min(max(0, self.scroll + by), most)
            self.draw()

        s.on_wheel = move
        if self.scroll > most:  # What was there has gone.
            move(0)
            return
        if most:
            is_last = self.scroll >= most - 3  # It varies by the rounding of each redraw.
            s.area(PAD, end + 2, right, end + 22, lambda: move(-most if is_last else end - 80), tip=self.say("The mouse wheel works too."))
            s.text(WIDTH / 2, end + 12, self.say("▲ To the top" if is_last else "▼ More"), size=11, color=INK_2, anchor="center")
        y = end + 26
        if self.alert:
            y = s.button(PAD, y, right, self.say("Remove the alert"), self.dismiss)
        y = s.button(PAD, y, right, self.say("Let the next one through"), self.let_next, color=INK if waiting else INK_2,
                     tip=self.say("Starts the first job of the queue now, even over the limits." if waiting else "Nothing is queued."))
        s.button(PAD, y, right, self.say("Done"), lambda: self.show_page(None))

    def draw_told(self, y):
        """The sessions that were told their programs fill the memory, and those there is no way to tell."""
        s, wide = self.sheet, WIDTH - 2 * PAD
        now = self.clock()
        recent = [one for one in self.told() if now - one["at"] < TOLD_SHOWN_S]
        if recent:
            y = s.text(PAD, y, self.say("Told to use less memory"), weight="bold", width=wide) + 3
            y = self.draw_hogs(y, recent) + 10
        deaf = self.deaf()
        if deaf:
            y = s.text(PAD, y, self.say("Could not be told"), weight="bold", width=wide) + 1
            y = s.text(PAD, y, self.say("Its conversation is closed, or was open before Headroom was updated."),
                       size=11, color=INK_2, width=wide) + 3
            y = self.draw_hogs(y, deaf) + 10
        return y

    def draw_hogs(self, y, hogs):
        s, right = self.sheet, WIDTH - PAD
        for one in hogs:
            what = f"{one['gb']:.1f} GB · " + self.say("{time} ago", time=self.span(self.clock() - one["at"]))
            name = self.session({"session": one["session"], "agent": "Claude"})
            s.text(right, y + 1, what, size=11, color=INK_2, anchor="ne")
            y = s.text(PAD, y, s.clip(name, 12, right - PAD - s.measure(what, 11) - 8)) + 1
        return y

    def draw_order(self, y, job, when, notes):
        """A job whole: its conversation, the command, and when and why."""
        s, wide = self.sheet, WIDTH - 2 * PAD
        why = " · ".join([when, *(self.say(self.templates[key], **params) for key, params in notes[:2])])
        y = s.text(PAD, y, self.session(job), weight="bold", width=wide)
        y = s.text(PAD, y, job["label"].strip(), size=11, width=wide)
        return s.text(PAD, y, why, size=11, color=INK_2, width=wide) + 10

    # -- the peaks -------------------------------------------------------

    def draw_peaks(self, state):
        s, right = self.sheet, WIDTH - PAD
        s.text(PAD, 12, self.say("Peaks"), size=14, weight="bold")
        y = s.rule(44)
        y = self.draw_chart(y)
        y = s.rule(y + 8)
        peaks, now = self.history.peaks() if self.history else [], time.time()
        if not peaks:
            s.text(PAD, y, self.say("No peaks in the last 24 hours"), color=INK_2, width=right - PAD)
        for peak in peaks[:max(0, int((s.height() - 58 - y) // 36))]:
            unit = UNITS.get(peak["metric"], "%")
            s.text(PAD, y, f"{s.clip(self.say(OPTION_LABELS.get(peak['metric'], PEAK_NAMES.get(peak['metric'], peak['metric']))), 12, 140)} {peak['peak']:.0f}{unit}", weight="bold")
            s.text(right, y + 1, self.when(peak, now), size=11, color=INK_2, anchor="ne")
            blame = self.program(peak["program"]) if peak["program"] else self.say("unknown")
            if peak.get("game"):
                blame += " · " + self.say("playing {game}", game=peak["game"])
            shown = s.clip(blame, 12, right - PAD)
            s.text(PAD, y + 16, shown, color=INK_2)
            if shown != blame:
                s.tip(PAD, y, right, y + 34, blame)
            y += 36
        s.button(PAD, s.height() - 50, right, self.say("Done"), lambda: self.show_page(None))

    def when(self, peak, now):
        if peak["end"] is None:
            return self.say("now") + " · " + self.span(now - peak["start"])
        start, today = time.localtime(peak["start"]), time.localtime(now)
        text = time.strftime("%H:%M", start)
        if start.tm_yday != today.tm_yday:
            text = self.say("yesterday {time}", time=text)
        return text + " · " + self.span(max(1, peak["end"] - peak["start"]))

    def draw_chart(self, y):
        """The largest value of each minute, CPU and GPU, on one scale."""
        s, right = self.sheet, WIDTH - PAD
        lines = {key: self.history.line(key, CHART_MINUTES) if self.history else [] for key, _, _ in LINES}
        left, bottom, height = PAD + 26, y + 128, 90
        for mark in (0, 50, 100):
            at = bottom - height * mark / 100
            s.canvas.create_line(s.px(left), s.px(at), s.px(right), s.px(at), fill=RULE)
            s.text(left - 6, at, f"{mark}", size=11, color=INK_2, anchor="e")
        step = (right - left) / (CHART_MINUTES - 1)
        for key, _, color in LINES:
            points = []
            for i, value in enumerate(lines[key] + [None]):
                if value is not None:
                    points += [s.px(left + i * step), s.px(bottom - height * min(100, value) / 100)]
                elif points:
                    points += [points[0] + 1, points[1]] if len(points) == 2 else []
                    s.canvas.create_line(*points, fill=color, width=s.px(2), joinstyle="round")
                    points = []
        s.text(left, bottom + 4, "−3 h", size=11, color=INK_2)
        s.text(right, bottom + 4, self.say("now"), size=11, color=INK_2, anchor="ne")

        def caption():
            """The values under the pointer, or the last ones."""
            s.canvas.delete("caption")
            index, at = CHART_MINUTES - 1, None
            if s.pointer:
                x, across = s.pointer[0] / s.scale, s.pointer[1] / s.scale
                if left <= x <= right and bottom - height - 4 <= across <= bottom + 4:
                    index = round((x - left) / step)
                    at = left + index * step
                    s.canvas.create_line(s.px(at), s.px(bottom - height), s.px(at), s.px(bottom), fill=INK_2, tags="caption")
            first = s.canvas.find_all()[-1]
            title = self.say("Last 3 hours") if at is None else time.strftime("%H:%M", time.localtime(time.time() - 60 * (CHART_MINUTES - 1 - index)))
            s.text(PAD, y, title, size=11, color=INK_2)
            x = right
            for key, label, color in reversed(LINES):
                values = lines[key]
                value = values[index] if index < len(values) else None
                text = f"{label} {value:.0f}%" if value is not None else label
                s.text(x, y, text, size=11, anchor="ne")
                x -= s.measure(text, 11) + 14
                s.box(x + 2, y + 6, x + 10, y + 9, color)
                x -= 10
            for item in s.canvas.find_all():
                if item > first:
                    s.canvas.addtag_withtag("caption", item)

        caption()
        s.on_move = caption
        return bottom + 18

    # -- the options -----------------------------------------------------

    def draw_options(self, _state):
        s, right = self.sheet, WIDTH - PAD
        s.text(PAD, 12, self.say("Options"), size=14, weight="bold")
        third = (right - PAD) / len(TABS)
        for i, tab in enumerate(TABS):
            x = PAD + i * third
            s.area(x, 38, x + third, 62, lambda tab=tab: self.show_tab(tab))
            s.text(x + third / 2, 49, self.say(tab), color=INK if tab == self.tab else INK_2,
                   weight="bold" if tab == self.tab else "normal", anchor="center")
            if tab == self.tab:
                s.box(x + 6, 61, x + third - 6, 63, LINES[0][2])
        s.rule(63)
        {"General": self.draw_general, "Limits": self.draw_limits, "Programs": self.draw_choices}[self.tab](76)
        s.button(PAD, s.height() - 50, right, self.say("Done"), lambda: self.show_page(None))

    def switch(self, y, label, is_on, action, tip=None):
        s, right = self.sheet, WIDTH - PAD
        s.area(PAD - 6, y - 4, right + 6, y + 22, lambda: self.change(lambda: action(not is_on)), tip=self.say(tip) if tip else None)
        s.text(PAD, y, self.say(label))
        s.text(right, y, self.say("On" if is_on else "Off"), weight="bold", color=GOOD if is_on else INK_2, anchor="ne")
        return y + 28

    def draw_general(self, y):
        s, right, settings = self.sheet, WIDTH - PAD, self.settings
        config = settings.config
        if self.startup:
            y = self.switch(y, "Start with Windows", self.startup.is_on(), self.startup.set)
        y = self.switch(y, "Always visible", config["always_visible"], self.pin,
                        "On: it stays, and the other apps make room for it. Off: it goes away when you click elsewhere.")
        if config["always_visible"]:  # Otherwise it never opens unasked.
            y = self.switch(y, "Start minimized", config["start_minimized"], lambda on: settings.switch("start_minimized", on),
                            "It starts as an icon by the clock, and makes room only when you open it.")
        y = self.switch(y, "Agents in the background", config["background"], lambda on: settings.switch("background", on),
                        "Agents' work runs with what you leave free, so the PC stays smooth. A full processor then holds heavy jobs only.")
        y = self.switch(y, "Warn agents filling memory", config["tell_agents"], lambda on: settings.switch("tell_agents", on),
                        "When memory is short, the agents whose programs hold a quarter of it are told, so that they stop them or use less. "
                        "Headroom stops nothing.")
        y = self.switch(y, "Give way to games", config["game_mode"], lambda on: settings.switch("game_mode", on),
                        "In a game, agents' work uses only spare processor time and one heavy job at once.")
        y = self.switch(y, "Do more when I am away", config["away_boost"], lambda on: settings.switch("away_boost", on),
                        "After 10 minutes without keyboard, mouse or video playing, twice as many heavy jobs may run.")
        y = self.switch(y, "Sound when it needs you", config["alert_sound"], lambda on: settings.switch("alert_sound", on),
                        "A chime when a job waits too long or something gets hot. Never in a game.")
        for label, value, move, tip in (
                ("Tell me after waiting", self.say("{count} min", count=f"{config['alert_wait_s'] / 60:g}"), settings.move_alert_wait, "How long a job waits with nothing running before it tells you."),
                ("Heavy jobs at once", f"{config['max_heavy']:.0f}", settings.move_max_heavy,
                 "Builds, tests, installs, video... The ones over this number wait even if the PC is idle.")):
            s.text(PAD, y, self.say(label))
            self.stepper(y, value, move, tip=tip)
            y += 28
        language, choices = config["language"], list(LANGUAGES)
        following = choices[(choices.index(language) + 1) % len(choices)]
        s.area(PAD - 6, y - 4, right + 6, y + 22, lambda: self.change(lambda: settings.choose("language", following)))
        s.text(PAD, y, self.say("Language"))
        s.text(right, y, self.say(LANGUAGES[language]), weight="bold", anchor="ne")

    def draw_limits(self, y):
        s, right, settings = self.sheet, WIDTH - PAD, self.settings
        middle = right - 76
        s.tip(PAD, y, right, y + 20, self.say("Holding starts at the first value and ends when what got there is below the second."))
        s.text(middle, y + 1, self.say("Hold at"), size=11, color=INK_2, anchor="ne")
        s.text(right, y + 1, self.say("Release at"), size=11, color=INK_2, anchor="ne")
        y += 26
        for key, label, unit in METERS:
            limit = settings.config["limits"][key]
            s.text(PAD, y, self.say(OPTION_LABELS.get(key, label)))
            self.stepper(y, f"{limit['pause']:.0f}{unit}", lambda by, key=key: settings.move_limit(key, by), middle)
            self.stepper(y, f"{limit['resume']:.0f}{unit}", lambda by, key=key: settings.move_resume(key, by))
            y += 26
        s.button(PAD, y + 10, right, self.say("Click again to confirm" if self.is_sure else "Restore the original values"), lambda: self.change(self.reset))

    def draw_choices(self, y):
        """The programs that slow down by themselves, the games, and the other agents."""
        s, right, settings = self.sheet, WIDTH - PAD, self.settings
        config, slow, game = settings.config, right - 62, right
        s.tip(PAD, y, right, y + 20, self.say("Slow: half of its threads while the CPU is full or hot. Game: give way to it when it is in front."))
        s.text(slow, y + 1, self.say("Slow"), size=11, color=INK_2, anchor="ne")
        s.text(game, y + 1, self.say("Game"), size=11, color=INK_2, anchor="ne")
        y += 22
        agents = self.other_agents
        room = int((s.height() - 60 - y - (44 + 28 * len(agents) if agents else 0)) // 24)
        for name in self.candidates[:max(0, room)]:
            full = self.program(name)
            shown = s.clip(full, 12, 118)
            s.text(PAD, y, shown)
            if shown != full:
                s.tip(PAD, y, slow - 46, y + 20, full)
            is_browser = AGENT in name
            for x, key, is_offered in ((slow, "auto_limit", True), (game, "games", not is_browser)):
                if not is_offered:
                    continue
                is_on = name in config[key] or (key == "games" and self.was_game(name) and name not in config["not_games"])
                s.area(x - 46, y - 3, x + 6, y + 19, lambda key=key, name=name, on=not is_on: self.change(
                    lambda: self.set_game(name, on) if key == "games" else settings.switch_name(key, name, on)))
                s.text(x, y, self.say("On" if is_on else "Off"), weight="bold", color=GOOD if is_on else INK_2, anchor="ne")
            y += 24
        if agents:
            y = s.rule(y + 6)
            s.text(PAD, y, self.say("Other agents"), weight="bold")
            y += 26
            for agent in agents:
                y = self.switch(y, agent.name, agent.is_on, lambda on, agent=agent: self.connect(agent, on),
                                "Holds this agent's commands too, by adding a hook to its settings. Turning it off removes it.")
            if self.notice:
                s.text(PAD, y, self.notice, size=11, color=FILL["near"][0], width=right - PAD)
