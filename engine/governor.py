"""Decides when new work may start. Pure logic: the caller supplies every time value."""

import math
import uuid
from collections import deque
from dataclasses import dataclass

NAMES = {
    "cpu": "CPU",
    "cpu_temp": "CPU temp",
    "gpu": "GPU",
    "gpu_temp": "GPU temp",
    "vram": "VRAM",
    "ram": "RAM",
    "commit": "Commit",
}

NORMAL_STAGGER_S = 1.0
MAX_LEASE_S = 900
MAX_AWAY_HEAVY = 8
# The game fills the graphics card itself, so holding agent work would not help.
GAME_IGNORED = ("gpu", "vram")
# Agents' work that yields does no harm to a full processor: only heavy jobs wait for it.
YIELDED = ("cpu",)
# However full, these slow the PC down and no more. Full memory or heat can bring it to a stop.
HARMLESS = ("cpu", "gpu")
# What tells how much memory jobs take, and what that fills. All of it in use would not do:
# the user's own programs make it swing. Of video memory there is nothing better.
# With the RAM full, Windows moves what they take to disk: only what they were promised still rises.
FILLS = {"work_ram": "ram", "work_promised": "ram", "work_commit": "commit", "vram": "vram"}
# Some of what they take cannot be told, such as what Docker does for them. Those programs do
# not make it rise by more than this.
SWING = 6
# How many times slower small jobs start as those get close to their safe maximum.
SLOWEST = 6
# The next one goes once the last has had this long to show what it takes, if they take no
# more than this since the first of those still running, or if they have stopped growing
# (GROWTH_S) and as much again would leave this free below the maximum. Each one more that
# began less than LATE_S ago adds to the wait, as some take a while to begin to grow.
WATCH_S = 15
GROWTH_S = 30
MORE_S = 10
LATE_S = 45
RISE = 1.0
SPARE = 6
# It may be another job that makes it rise: after this long one goes all the same,
# while there is room for what it may take.
PATIENCE_S = 120
ROOMY = 0.35
# A session seen this recently can be given priority even with nothing queued.
RECENT_S = 3600
# What a session with priority gains over the others: more, and they would never get a turn.
HEAD_START_S = 180
# Readings that stay between the two marks this long are how the PC is, not a peak.
SETTLED_S = 120
# The clock runs on while the PC sleeps: longer than this between two looks, it slept.
SLEPT_S = 30
MOST_KEPT = 50

# Why work waits. The panel translates by key; the English is what hooks see.
REASONS = {
    "paused": "paused by you",
    "blind_hold": "sensor readings stopped",
    "no_data": "no sensor data",
    "releasing": "releasing the queue one at a time",
    "running_one": "{count} heavy job already running",
    "running_many": "{count} heavy jobs already running",
    "settling": "letting the last job settle",
    "behind": "waiting behind an earlier heavy job",
    "limit": "{name} {value}{unit} (limit {limit}{unit})",
    "headroom": "waiting for headroom: {name} {value}{unit} (needs {need}{unit})",
    "steady": "waiting for headroom: steady for {seconds} s more",
}


def text(key, params):
    return REASONS[key].format(**params)


@dataclass
class _Ticket:
    id: str
    kind: str
    label: str
    session: str
    created: float
    polled: float
    granted: float = None
    renewed: float = None
    held: bool = False
    forced: bool = False
    agent: str = ""
    call: str = None
    lease_s: float = None  # None: the configured lease
    first: int = 0  # above 0: brought first, the latest highest
    before: dict | None = None  # the lowest memory since it started, if it did during a hold


class _Hold:
    """From the first reading at its limit until all that got there have been healthy for a while.
    One that never did is as it would be with no hold on, when it stops nothing."""

    def __init__(self):
        self.is_on = False
        self.since = None  # when it began
        self.calm_since = None
        self.last_over = None  # when a reading was last at its limit
        self.names = set()  # those that got there since it began

    def update(self, over, above, t, calm_s):
        """Whether it has just ended."""
        if over:
            if not self.is_on:
                self.is_on, self.since, self.names = True, t, set()
            self.names.update(over)
            self.calm_since, self.last_over = None, t
        elif self.is_on:
            if self.names.intersection(above) and t - self.last_over < SETTLED_S:
                self.calm_since = None
                return False
            if self.calm_since is None:
                self.calm_since = t
            if t - self.calm_since >= calm_s:
                self.is_on, self.calm_since = False, None
                return True
        return False


def _unit(name):
    return "°C" if name.endswith("_temp") else "%"


class Governor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.limits = cfg["limits"]
        self._windows = {name: deque() for name in self.limits}
        self._values = {name: None for name in self.limits}
        self._avgs = {name: None for name in self.limits}
        self._seen = {name: None for name in self.limits}
        self._taken = {name: deque() for name in {*FILLS, *FILLS.values()}}  # over the last GROWTH_S
        self._last_t = None
        self._holds = {"heavy": _Hold(), "normal": _Hold()}  # by the kind of job they stop
        self._manual = False
        self._draining = False
        self._last_normal_grant = None
        self._last_heavy_grant = None
        self._game = None
        self._game_open = False
        self._last_busy = None  # when a heavy job was last running
        self._last_tick = None
        self._away = False
        self._brought = 0
        self.preferred = set()
        self.gave_up = {}  # ticket -> what was refused after waiting too long, until its session gets going
        self._sessions = {}  # session -> (agent, when it last asked), oldest first
        # Insertion order is queue order.
        self._tickets = {}
        self.granted_total = 0
        self.held_total = 0

    # -- mode

    def set_mode(self, game, away, is_open=False):
        """game: its name while it is played, or None. is_open: one is still there, though not in use.
        The next observe() judges holding by the new marks."""
        self._game = game
        self._game_open = is_open or game is not None
        self._away = bool(away) and game is None

    def _ignored(self, name):
        return self._game_open and name in GAME_IGNORED

    def _stops(self, name, kind):
        """Whether a reading matters to a kind of job."""
        does_yield = self._game is not None or self.cfg.get("background")
        return not self._ignored(name) and not (kind == "normal" and does_yield and name in YIELDED)

    def _marks(self, name):
        """(pause, resume) in force for a reading."""
        limit = self.limits[name]
        if self._game is not None and name == "gpu_temp":
            top = limit.get("max", limit["pause"])
            return top, top - 4
        return limit["pause"], limit["resume"]

    def _max_heavy(self):
        if self._game is not None:
            return min(1, self.cfg["max_heavy"])
        if self._away:
            return min(MAX_AWAY_HEAVY, self.cfg["max_heavy"] * 2)
        return self.cfg["max_heavy"]

    # -- readings

    def observe(self, sample):
        t = sample.t
        # A gap in the data breaks the "continuously calm" requirement.
        if self._last_t is not None and t - self._last_t > self.cfg["stale_s"]:
            for hold in self._holds.values():
                hold.calm_since = None
        self._last_t = t

        for name, limit in self.limits.items():
            value = getattr(sample, name, None)
            window = self._windows[name]
            self._values[name] = value
            if value is None:
                # A hot or full reading that vanishes is not evidence that things got better.
                avg = self._avgs[name]
                if not (avg is not None and avg > limit["resume"]
                        and t - self._seen[name] <= self.cfg["metric_grace_s"]):
                    window.clear()
                    self._avgs[name] = None
                continue
            self._seen[name] = t
            window.append((t, value))
            while len(window) > 1 and window[0][0] <= t - limit["avg_s"]:
                window.popleft()
            self._avgs[name] = sum(v for _, v in window) / len(window)

        for name, window in self._taken.items():
            value = getattr(sample, name, None)
            if value is not None:
                window.append((t, value))
            while window and window[0][0] < t - GROWTH_S:
                window.popleft()
        memory = self._memory()
        for item in self._tickets.values():
            if item.before is not None:  # What the one before it held may still be going down.
                item.before = {**memory, **{name: min(level, memory.get(name, level))
                                            for name, level in item.before.items()}}
        for kind, hold in self._holds.items():
            was_on = hold.is_on
            has_ended = hold.update(self._over_pause(kind), self._above_resume(kind), t, self.cfg["resume_hold_s"])
            if has_ended and kind == "normal":
                self._start_drain()
            if kind == "normal" and hold.is_on and not was_on:
                for item in self._tickets.values():
                    if item.before is not None:  # From an earlier hold: what matters is this one.
                        item.before = memory

    def _over_pause(self, kind="heavy"):
        return [n for n, a in self._avgs.items()
                if a is not None and self._stops(n, kind) and a >= self._marks(n)[0]]

    def _above_resume(self, kind="heavy"):
        return [n for n, a in self._avgs.items()
                if a is not None and self._stops(n, kind) and a > self._marks(n)[1]]

    def _blind(self, t):
        return self._last_t is None or t - self._last_t > self.cfg["stale_s"]

    def _blind_holding(self, t, kind="normal"):
        """Readings stopped while holding, too recently to assume the load has gone."""
        return (self._holds[kind].is_on and self._blind(t)
                and t - self._last_t <= self.cfg["blind_hold_s"])

    # -- tickets

    def request(self, kind, label, session, t, agent="", call=None, lease_s=None):
        if kind not in ("normal", "heavy"):
            raise ValueError("kind must be 'normal' or 'heavy'")
        if lease_s is not None:
            lease_s = min(lease_s, MAX_LEASE_S) if lease_s > 0 else None
        ticket = _Ticket(uuid.uuid4().hex, kind, label, session, created=t, polled=t,
                         agent=agent, call=call, lease_s=lease_s)
        self._tickets[ticket.id] = ticket
        if session:
            self._sessions.pop(session, None)
            self._sessions[session] = agent, t
            if len(self._sessions) > MOST_KEPT:
                del self._sessions[next(iter(self._sessions))]
        return ticket.id

    def poll(self, ticket, t):
        blind = self._blind(t)
        item = self._tickets.get(ticket)
        # A game or a pause outlasts the usual wait: it is worth being patient.
        patient = self._manual or self._game is not None
        if item is None:
            return {"status": "unknown", "position": None, "reasons": [], "blind": blind}
        item.polled = t
        if item.granted is None:
            reasons = self._blockers(item, t)
            if reasons:
                if not item.held:
                    item.held = True
                    self.held_total += 1
                queue = [w.id for w in self._waiting(item.kind)]
                position = queue.index(item.id) + 1 if item.id in queue else None
                return {"status": "queued", "position": position,
                        "reasons": [text(*r) for r in reasons], "blind": blind,
                        "notes": [[key, params] for key, params in reasons], "patient": patient}
            self._grant(item, t)
        return {"status": "granted", "position": None, "reasons": [], "blind": blind}

    def _blockers(self, item, t):
        """Reasons why this waiting ticket cannot start now; empty means it can."""
        if item.forced:
            return []
        if self._manual:
            return [("paused", {})]
        blind = self._blind(t)
        if self._blind_holding(t, item.kind):
            return [("blind_hold", {})]
        if self._holds[item.kind].is_on and not blind:
            is_next = item.kind == "normal" and self._waiting("normal")[0] is item
            return [] if is_next and self._trickles(t) else self._hold_reasons(t, item.kind)
        if item.kind == "normal":
            if blind or not self._draining:
                return []
            first = self._waiting("normal")[0]
            spaced = (self._last_normal_grant is None
                      or t - self._last_normal_grant >= NORMAL_STAGGER_S)
            return [] if first is item and spaced else [("releasing", {})]

        reasons = []
        # Stale readings say nothing about headroom; the job limits still apply.
        above = [] if blind else self._above_resume()
        running = len(self._running())
        if running:
            self._last_busy = t
        since = max(item.created, self._last_busy or item.created, self._holds["heavy"].last_over or item.created)
        # With memory settled at 80 % no job would ever start: one at a time may.
        if above and (running or t - since < SETTLED_S):
            reasons.extend(self._headroom_reason(n) for n in above)
        if running >= self._max_heavy():
            key = "running_one" if running == 1 else "running_many"
            reasons.append((key, {"count": running}))
        if (self._last_heavy_grant is not None
                and t - self._last_heavy_grant < self.cfg["settle_s"]):
            reasons.append(("settling", {}))
        if not reasons and self._waiting("heavy")[0] is not item:
            reasons.append(("behind", {}))
        return reasons

    def _danger(self):
        """How far memory and heat are from their limits, 0, to their safe maximums, 1."""
        shares = [0.0]
        for name, avg in self._risks().items():
            most = self.limits[name]["max"]
            if avg >= most:
                return 1.0
            low = self._low(name)
            shares.append((avg - low) / (most - low))
        return max(shares)

    def _low(self, name):
        """Where a reading starts to matter: its limit, or below it when that is moved up to the
        maximum, so that the way there is as long as ever."""
        return min(self._marks(name)[0], self.limits[name]["max"] - (5 if name.endswith("_temp") else 13))

    def _risks(self):
        """The readings that can bring the PC to a stop."""
        return {name: avg for name, avg in self._avgs.items()
                if avg is not None and name not in HARMLESS and self._stops(name, "normal")}

    def _memory(self):
        return {name: window[-1][1] for name, window in self._taken.items() if window and self._stops(name, "normal")}

    def _fits_another(self, before, t):
        """Whether as much as the jobs since `before` have taken would fit once more."""
        now, risks = self._memory(), self._risks()
        if not {"work_ram", "work_commit"} <= now.keys() & before.keys():
            return False  # No telling.
        for name, level in before.items():
            if not self._stops(name, "normal"):
                continue
            if name not in now:
                return False
            taken, full = now[name] - level, FILLS.get(name, name)
            # Promised is often far more than used: it only tells with the RAM full, and when it is much.
            if name == "work_promised" and (taken <= SWING or risks.get(full, 0) < self._low(full)):
                continue
            # With room to spare it does not matter who takes it.
            if full not in risks or risks[full] + 2 * taken < self._low(full):
                continue
            if name not in FILLS:
                if taken > SWING:
                    return False
                continue
            if taken <= RISE:
                continue
            seen = self._taken[name]
            # Still growing: against the lowest, as one that ended would hide it.
            if t - seen[0][0] < WATCH_S - 1 or now[name] - min(value for _, value in seen) > RISE:
                return False
            if risks[full] + taken > self.limits[full]["max"] - SPARE:
                return False
        return True

    def _trickles(self, t):
        """During a hold, whether it is time for one more normal job. Held for good they would
        stop the agents for as long as it lasts, and some of them are what would end it."""
        since = self._holds["normal"].since
        if self._last_normal_grant is not None:
            since = max(since, self._last_normal_grant)
        danger = self._danger()
        started = [i for i in self._tickets.values() if i.before is not None and i.granted is not None]
        if started:
            before = min(started, key=lambda i: i.granted).before
            passed = t - max(i.granted for i in started)
            recent = sum(t - i.granted < LATE_S for i in started)
            if passed < min(WATCH_S + MORE_S * max(0, recent - 1), GROWTH_S):
                return False
            if not self._fits_another(before, t) and (passed < PATIENCE_S or danger > ROOMY):
                return False
        # What they add shows up in the readings, so the fuller it gets the slower they go.
        return danger < 1 and t - since >= self.cfg["trickle_s"] * (1 + (SLOWEST - 1) * danger ** 3)

    def _grant(self, item, t):
        item.granted = item.renewed = t
        self.granted_total += 1
        for ticket, refused in list(self.gave_up.items()):
            if refused["session"] == item.session and item.kind in (refused["kind"], "heavy"):
                del self.gave_up[ticket]
        if item.kind == "heavy":
            self._last_heavy_grant = t
        else:
            self._last_normal_grant = t
            if self._holds["normal"].is_on:
                item.before = self._memory()
            self._end_drain_if_empty()

    def _place(self, item):
        """Sorting key of the line; the sort keeps arrival order within a group."""
        if item.first:
            return 0, -item.first
        return 1, item.created - (HEAD_START_S if item.session in self.preferred else 0)

    def _waiting(self, kind=None):
        # Forced tickets have left the line: they must not block the ones behind.
        return sorted((i for i in self._tickets.values()
                       if i.granted is None and not i.forced and (kind is None or i.kind == kind)),
                      key=self._place)

    def _running(self):
        return [i for i in self._tickets.values() if i.kind == "heavy" and i.granted is not None]

    def _start_drain(self):
        self._draining = bool(self._waiting("normal"))

    def _end_drain_if_empty(self):
        if not self._waiting("normal"):
            self._draining = False

    def release(self, ticket, t):
        self._tickets.pop(ticket, None)
        self._end_drain_if_empty()

    def cancel(self, ticket, t):
        self.release(ticket, t)

    def give_up(self, ticket, t):
        """Its agent has stopped waiting and will not run it: the user may have to tell it to go on."""
        item = self._tickets.get(ticket)
        if item is not None and item.granted is None:
            self.gave_up[ticket] = {"session": item.session, "agent": item.agent, "label": item.label, "kind": item.kind,
                                    "notes": [[key, params] for key, params in self._blockers(item, t)], "at": t}
            if len(self.gave_up) > MOST_KEPT:
                del self.gave_up[next(iter(self.gave_up))]
        self.release(ticket, t)

    def release_call(self, session, call, t):
        if not call:
            return
        for item in list(self._tickets.values()):
            if item.session == session and item.call == call:
                self.release(item.id, t)

    def bring_first(self, ticket):
        item = self._tickets.get(ticket)
        if item is not None and item.granted is None:
            self._brought += 1
            item.first = self._brought

    def prefer(self, session, on):
        if on:
            self.preferred.add(session)
        else:
            self.preferred.discard(session)

    def renew(self, ticket, t):
        item = self._tickets.get(ticket)
        if item is None or item.granted is None:
            return False
        item.renewed = t
        return True

    def adopt(self, kind, label, session, t, agent=""):
        """One that is running already, let through by an engine that is no more."""
        ticket = self.request(kind, label, session, t, agent=agent)
        self._tickets[ticket].granted = self._tickets[ticket].renewed = t
        return ticket

    def hurry(self, ticket, t):
        """Whoever waited for it has gone: it is soon forgotten unless they come back."""
        item = self._tickets.get(ticket)
        if item is not None and item.granted is None:
            item.polled = min(item.polled, t - self.cfg["ticket_idle_s"] + 10)

    def set_manual_hold(self, on):
        was_on, self._manual = self._manual, bool(on)
        if was_on and not self._manual:
            self._start_drain()

    def let_next_through(self, t):
        waiting = self._waiting()
        if waiting:
            waiting[0].forced = True
            self._end_drain_if_empty()

    def tick(self, t):
        slept = 0 if self._last_tick is None else t - self._last_tick
        self._last_tick = t
        if slept > SLEPT_S:  # Nobody could give a sign of life: the time does not count.
            if self._last_t is not None:  # Nor were there readings: they are about to come.
                self._last_t = min(t, self._last_t + slept)
            if self._last_normal_grant is not None:
                self._last_normal_grant = min(t, self._last_normal_grant + slept)
            for hold in self._holds.values():
                if hold.since is not None:
                    hold.since = min(t, hold.since + slept)
            for item in self._tickets.values():
                item.created, item.polled = min(t, item.created + slept), min(t, item.polled + slept)
                if item.granted is not None:
                    item.granted, item.renewed = min(t, item.granted + slept), min(t, item.renewed + slept)
        expired = []
        for item in self._tickets.values():
            if item.granted is None:
                if t - item.polled > self.cfg["ticket_idle_s"]:
                    expired.append(item.id)
            # Normal grants are forgotten on the same clock so they do not pile up.
            elif t - item.renewed > (self.cfg["lease_idle_s"] if item.lease_s is None else item.lease_s):
                expired.append(item.id)
        for ticket in expired:
            del self._tickets[ticket]
        self._end_drain_if_empty()

    # -- description

    def _reading_reason(self, key, name, value, mark, amount):
        return key, {"metric": name, "name": NAMES.get(name, name), "unit": _unit(name),
                     "value": value, mark: amount}

    def _limit_reason(self, name):
        return self._reading_reason("limit", name, f"{self._avgs[name]:.0f}",
                                    "limit", self._marks(name)[0])

    def _headroom_reason(self, name):
        # Rounded up so a value just above the mark never reads as equal to it.
        return self._reading_reason("headroom", name, math.ceil(self._avgs[name]),
                                    "need", self._marks(name)[1])

    def _hold_reasons(self, t, kind):
        over = self._over_pause(kind)
        if over:
            return [self._limit_reason(n) for n in over]
        above = self._above_resume(kind)
        if kind == "normal":  # Heavy jobs wait for all of them, hold or no hold.
            above = [n for n in above if n in self._holds[kind].names]
        if above:
            return [self._headroom_reason(n) for n in above]
        left = self.cfg["resume_hold_s"]
        calm_since = self._holds[kind].calm_since
        if calm_since is not None:
            left -= t - calm_since
        return [("steady", {"seconds": max(1, math.ceil(left))})]

    def snapshot(self, t):
        blind = self._blind(t)
        if self._manual:
            status, reasons = "manual", [("paused", {})]
        elif self._blind_holding(t):
            status, reasons = "holding", [("blind_hold", {})]
        elif self._blind_holding(t, "heavy"):
            status, reasons = "tight", [("blind_hold", {})]
        elif blind:
            status, reasons = "blind", [("no_data", {})]
        elif self._holds["normal"].is_on:
            # With only heavy jobs in line, what they wait for: it may be the processor too.
            is_all_heavy = self._waiting("heavy") and not self._waiting("normal")
            status, reasons = "holding", self._hold_reasons(t, "heavy" if is_all_heavy else "normal")
        elif self._waiting("heavy") and self._holds["heavy"].is_on:
            status, reasons = "tight", self._hold_reasons(t, "heavy")
        elif self._waiting("heavy") and self._above_resume():
            status = "tight"
            reasons = [self._headroom_reason(n) for n in self._above_resume()]
        elif self._waiting("heavy") and self._blockers(self._waiting("heavy")[0], t):
            status, reasons = "tight", self._blockers(self._waiting("heavy")[0], t)
        else:
            status, reasons = "ok", []

        metrics = {}
        for name in self.limits:
            avg = None if blind else self._avgs[name]
            pause, resume = self._marks(name)
            ignored = self._ignored(name)
            metrics[name] = {
                "value": None if blind else self._values[name],
                "avg": avg,
                "pause": pause,
                "resume": resume,
                "over": not ignored and avg is not None and avg >= pause,
                "ignored": ignored,
            }

        def who(i):
            return {"ticket": i.id, "label": i.label, "session": i.session, "agent": i.agent,
                    "first": i.first > 0, "preferred": i.session in self.preferred}

        # Unlike _waiting(), this still lists those let through but not yet told.
        line = sorted((i for i in self._tickets.values() if i.granted is None), key=self._place)
        waiting = [{**who(i), "kind": i.kind, "waited_s": max(0.0, t - i.created)} for i in line]
        running = [{**who(i), "ran_s": max(0.0, t - i.granted)} for i in self._running()]
        busy = {i.session for i in self._tickets.values()}
        idle = [{"session": session, "agent": agent, "preferred": session in self.preferred}
                for session, (agent, seen) in reversed(self._sessions.items())
                if session not in busy and (t - seen <= RECENT_S or session in self.preferred)]
        return {"status": status, "reasons": [text(*r) for r in reasons],
                "notes": [[key, params] for key, params in reasons], "metrics": metrics,
                "waiting": waiting, "running": running, "granted_total": self.granted_total,
                "held_total": self.held_total, "mode": {"game": self._game, "away": self._away},
                "max_heavy": self._max_heavy(), "preferred": sorted(self.preferred),
                "idle_sessions": idle, "is_critical": self._danger() >= 1, "gave_up": [{**one, "ago_s": max(0.0, t - one["at"])} for one in self.gave_up.values()]}
