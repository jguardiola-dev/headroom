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
        self._last_t = None
        self._holding = False
        self._calm_since = None
        self._manual = False
        self._draining = False
        self._last_normal_grant = None
        self._last_heavy_grant = None
        # Insertion order is queue order.
        self._tickets = {}
        self.granted_total = 0
        self.held_total = 0

    # -- readings

    def observe(self, sample):
        t = sample.t
        # A gap in the data breaks the "continuously calm" requirement.
        if self._last_t is not None and t - self._last_t > self.cfg["stale_s"]:
            self._calm_since = None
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

        if self._over_pause():
            self._holding = True
            self._calm_since = None
        elif self._holding:
            if self._above_resume():
                self._calm_since = None
                return
            if self._calm_since is None:
                self._calm_since = t
            if t - self._calm_since >= self.cfg["resume_hold_s"]:
                self._holding = False
                self._calm_since = None
                self._start_drain()

    def _over_pause(self):
        return [n for n, a in self._avgs.items() if a is not None and a >= self.limits[n]["pause"]]

    def _above_resume(self):
        return [n for n, a in self._avgs.items() if a is not None and a > self.limits[n]["resume"]]

    def _blind(self, t):
        return self._last_t is None or t - self._last_t > self.cfg["stale_s"]

    def _blind_holding(self, t):
        """Readings stopped while holding, too recently to assume the load has gone."""
        return (self._holding and self._blind(t)
                and t - self._last_t <= self.cfg["blind_hold_s"])

    # -- tickets

    def request(self, kind, label, session, t):
        if kind not in ("normal", "heavy"):
            raise ValueError("kind must be 'normal' or 'heavy'")
        ticket = _Ticket(uuid.uuid4().hex, kind, label, session, created=t, polled=t)
        self._tickets[ticket.id] = ticket
        return ticket.id

    def poll(self, ticket, t):
        blind = self._blind(t)
        item = self._tickets.get(ticket)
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
                return {"status": "queued", "position": position, "reasons": reasons, "blind": blind}
            self._grant(item, t)
        return {"status": "granted", "position": None, "reasons": [], "blind": blind}

    def _blockers(self, item, t):
        """Reasons why this waiting ticket cannot start now; empty means it can."""
        if item.forced:
            return []
        if self._manual:
            return ["paused by you"]
        blind = self._blind(t)
        if self._blind_holding(t):
            return ["sensor readings stopped"]
        if self._holding and not blind:
            return self._hold_reasons(t)
        if item.kind == "normal":
            if blind or not self._draining:
                return []
            first = self._waiting("normal")[0]
            spaced = (self._last_normal_grant is None
                      or t - self._last_normal_grant >= NORMAL_STAGGER_S)
            return [] if first is item and spaced else ["releasing the queue one at a time"]

        reasons = []
        # Stale readings say nothing about headroom; the job limits still apply.
        above = [] if blind else self._above_resume()
        if above:
            reasons.extend(self._headroom_reason(n) for n in above)
        running = len(self._running())
        if running >= self.cfg["max_heavy"]:
            noun = "job" if running == 1 else "jobs"
            reasons.append(f"{running} heavy {noun} already running")
        if (self._last_heavy_grant is not None
                and t - self._last_heavy_grant < self.cfg["settle_s"]):
            reasons.append("letting the last job settle")
        if not reasons and self._waiting("heavy")[0] is not item:
            reasons.append("waiting behind an earlier heavy job")
        return reasons

    def _grant(self, item, t):
        item.granted = item.renewed = t
        self.granted_total += 1
        if item.kind == "heavy":
            self._last_heavy_grant = t
        else:
            self._last_normal_grant = t
            self._end_drain_if_empty()

    def _waiting(self, kind=None):
        # Forced tickets have left the line: they must not block the ones behind.
        return [i for i in self._tickets.values()
                if i.granted is None and not i.forced and (kind is None or i.kind == kind)]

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

    def renew(self, ticket, t):
        item = self._tickets.get(ticket)
        if item is None or item.granted is None:
            return False
        item.renewed = t
        return True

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
        expired = []
        for item in self._tickets.values():
            if item.granted is None:
                if t - item.polled > self.cfg["ticket_idle_s"]:
                    expired.append(item.id)
            # Normal grants are forgotten on the same clock so they do not pile up.
            elif t - item.renewed > self.cfg["lease_idle_s"]:
                expired.append(item.id)
        for ticket in expired:
            del self._tickets[ticket]
        self._end_drain_if_empty()

    # -- description

    def _limit_reason(self, name):
        unit = _unit(name)
        return (f"{NAMES.get(name, name)} {self._avgs[name]:.0f}{unit} "
                f"(limit {self.limits[name]['pause']}{unit})")

    def _headroom_reason(self, name):
        unit = _unit(name)
        # Rounded up so a value just above the mark never reads as equal to it.
        return (f"waiting for headroom: {NAMES.get(name, name)} {math.ceil(self._avgs[name])}{unit} "
                f"(needs {self.limits[name]['resume']}{unit})")

    def _hold_reasons(self, t):
        over = self._over_pause()
        if over:
            return [self._limit_reason(n) for n in over]
        above = self._above_resume()
        if above:
            return [self._headroom_reason(n) for n in above]
        left = self.cfg["resume_hold_s"]
        if self._calm_since is not None:
            left -= t - self._calm_since
        return [f"waiting for headroom: steady for {max(1, math.ceil(left))} s more"]

    def snapshot(self, t):
        blind = self._blind(t)
        if self._manual:
            status, reasons = "manual", ["paused by you"]
        elif self._blind_holding(t):
            status, reasons = "holding", ["sensor readings stopped"]
        elif blind:
            status, reasons = "blind", ["no sensor data"]
        elif self._holding:
            status, reasons = "holding", self._hold_reasons(t)
        elif self._waiting("heavy") and self._above_resume():
            status = "tight"
            reasons = [self._headroom_reason(n) for n in self._above_resume()]
        else:
            status, reasons = "ok", []

        metrics = {}
        for name, limit in self.limits.items():
            avg = None if blind else self._avgs[name]
            metrics[name] = {
                "value": None if blind else self._values[name],
                "avg": avg,
                "pause": limit["pause"],
                "resume": limit["resume"],
                "over": avg is not None and avg >= limit["pause"],
            }

        waiting = [{"ticket": i.id, "kind": i.kind, "label": i.label, "session": i.session,
                    "waited_s": max(0.0, t - i.created)}
                   for i in self._tickets.values() if i.granted is None]
        running = [{"ticket": i.id, "label": i.label, "session": i.session,
                    "ran_s": max(0.0, t - i.granted)}
                   for i in self._running()]
        return {"status": status, "reasons": reasons, "metrics": metrics, "waiting": waiting,
                "running": running, "granted_total": self.granted_total,
                "held_total": self.held_total}
