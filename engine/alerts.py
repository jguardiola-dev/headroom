"""Decides when something needs the user. Pure logic: the caller supplies the time."""
from dataclasses import dataclass

HEAT = {"cpu_temp": "CPU", "gpu_temp": "GPU"}
# A program below this share of the CPU is not what is filling it.
CULPRIT_CPU = 15


@dataclass
class Alert:
    kind: str
    title: str
    detail: str
    program: str | None = None  # limiting it would help


class Alerts:
    def __init__(self, config, can_limit):
        """can_limit(name): whether offering to limit that program makes sense now."""
        self.config, self.can_limit = config, can_limit
        self._since = {}
        self._told = set()

    def update(self, state, sample, t):
        """A new Alert, or None. Each problem is told once until it has cleared."""
        over = {name for name, metric in state["metrics"].items() if metric["over"]}
        waits = [job["waited_s"] for job in state["waiting"]]
        now = {
            # Held by hand is the user's own doing: nothing to tell them.
            "stuck": bool(waits) and state["status"] != "manual" and max(waits) >= self.config["alert_wait_s"],
            "heat": self._lasting("heat", bool(over & HEAT.keys()), t, self.config["alert_heat_s"]),
            "blind": self._lasting("blind", state["status"] == "blind", t, self.config["alert_heat_s"]),
        }
        self._told &= {kind for kind, is_on in now.items() if is_on}
        for kind in ("heat", "stuck", "blind"):
            if now[kind] and kind not in self._told:
                self._told.add(kind)
                return self._describe(kind, state, sample, over)
        return None

    def is_on(self, kind):
        return kind in self._told

    def _lasting(self, kind, is_on, t, seconds):
        if not is_on:
            self._since.pop(kind, None)
            return False
        return t - self._since.setdefault(kind, t) >= seconds

    def _describe(self, kind, state, sample, over):
        reasons = " · ".join(state["reasons"][:2])
        if kind == "blind":
            return Alert(kind, "No sensor readings", "New work is not being held until they come back.")
        if kind == "heat":
            hot = " and ".join(HEAT[name] for name in HEAT if name in over)
            program = self._culprit(sample) if "cpu_temp" in over else None
            return Alert(kind, f"{hot} too hot", reasons, program)
        count = len(state["waiting"])
        title = "1 job is waiting" if count == 1 else f"{count} jobs are waiting"
        program = self._culprit(sample) if over & {"cpu", "cpu_temp"} else None
        return Alert(kind, title, reasons or "Waiting for headroom", program)

    def _culprit(self, sample):
        procs = [p for p in (sample.procs if sample else []) if p.cpu >= CULPRIT_CPU and self.can_limit(p.name)]
        return max(procs, key=lambda p: p.cpu).name if procs else None
