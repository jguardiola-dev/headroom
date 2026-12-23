"""Decides when something needs the user. Pure logic: the caller supplies the time.

Holding work for a while is what the panel is for, and is not told: only what will
not get better by itself.
"""
from dataclasses import dataclass, field

HEAT = {"cpu_temp": "CPU", "gpu_temp": "GPU"}
KINDS = ("heat", "gave_up", "stuck", "blind")  # the most pressing first
# A program below this share of the CPU is not what is filling it.
CULPRIT_CPU = 15
# What to do about it, by the reading that holds the work.
ADVICE = {
    "ram": "Close something that uses a lot of memory, or let it through below.",
    "commit": "Close something that uses a lot of memory, or let it through below.",
    "gpu": "Something is filling the graphics card. Close it, or let the job through below.",
    "vram": "Something is filling the graphics card. Close it, or let the job through below.",
    "cpu": "Close what uses the most, or let it through below.",
    "cpu_temp": "If it goes on, close the heaviest program and check the fans.",
    "gpu_temp": "If it goes on, close the heaviest program and check the fans.",
}
BLIND_ADVICE = "Nothing is being held. Close Headroom and open it again with /headroom."


@dataclass
class Alert:
    kind: str
    title: str
    detail: str
    program: str | None = None  # limiting it would help
    # For the panel to translate: title and detail above stay in English.
    key: str = ""
    params: dict = field(default_factory=dict)
    advice: str = ""


class Alerts:
    def __init__(self, config, can_limit):
        """can_limit(name): whether offering to limit that program makes sense now."""
        self.config, self.can_limit = config, can_limit
        self._since = {}
        self._told = set()

    def update(self, state, sample, t):
        """A new Alert, or None. Each problem is told once until it has cleared."""
        # The user may hold work at 60 °C: that is not a reason to be alarmed at 60 °C.
        hot = {name for name in HEAT if (state["metrics"].get(name, {}).get("avg") or 0) >= self.config["limits"][name]["max"]}
        game = state.get("mode", {}).get("game")
        is_manual = state["status"] == "manual"
        waits = [job["waited_s"] for job in state["waiting"]]
        now = {
            # Held by hand is the user's own doing, a game too, and a job that is
            # running will make room when it ends: only the time without them counts.
            "stuck": self._lasting("stuck", bool(waits) and not is_manual and not state.get("running")
                                   and not game, t, self.config["alert_wait_s"])
            and max(waits) >= self.config["alert_wait_s"],
            "heat": self._lasting("heat", bool(hot), t, self.config["alert_heat_s"]),
            # Told when the game or the pause ends: until then there is nothing to do.
            "gave_up": bool(state.get("gave_up")) and not game and not is_manual,
            "blind": self._lasting("blind", state["status"] == "blind", t, self.config["alert_heat_s"]),
        }
        self._told &= {kind for kind, is_on in now.items() if is_on}
        for kind in KINDS:
            if now[kind] and kind not in self._told:
                self._told.add(kind)
                return self._describe(kind, state, sample, hot)
        return None

    def is_on(self, kind):
        return kind in self._told

    def _lasting(self, kind, is_on, t, seconds):
        if not is_on:
            self._since.pop(kind, None)
            return False
        return t - self._since.setdefault(kind, t) >= seconds

    def _describe(self, kind, state, sample, hot):
        reasons = " · ".join(state["reasons"][:2])
        notes = state.get("notes", [])[:2]  # the same two reasons, not yet in words
        if kind == "blind":
            return Alert(kind, "No sensor readings", "New work is not being held until they come back.",
                         key="blind", advice=BLIND_ADVICE)
        game = state.get("mode", {}).get("game")
        if kind == "gave_up":
            count = len(state["gave_up"])
            return Alert(kind, f"{count} jobs gave up waiting", "Tell the agent to carry on.", key="gave_up", params={"count": count})
        if kind == "heat":
            metrics = [name for name in HEAT if name in hot]
            what = " and ".join(HEAT[name] for name in metrics)
            program = self._culprit(sample, game) if "cpu_temp" in hot else None
            return Alert(kind, f"{what} too hot", reasons, program, advice=ADVICE["cpu_temp"],
                         key="heat", params={"metrics": metrics, "hot": what, "notes": notes})
        count = len(state["waiting"])
        title = "1 job is waiting" if count == 1 else f"{count} jobs are waiting"
        holding = [params["metric"] for _, params in notes if "metric" in params]
        program = self._culprit(sample, game) if {"cpu", "cpu_temp"} & set(holding) else None
        key = "stuck_one" if count == 1 else "stuck_many"
        return Alert(kind, title, reasons or "Waiting for headroom", program,
                     key=key, params={"count": count, "notes": notes},
                     advice=ADVICE.get(holding[0], "") if holding else "")

    def _culprit(self, sample, game):
        procs = [p for p in (sample.procs if sample else []) if p.cpu >= CULPRIT_CPU 
                 and self.can_limit(p.name) and p.name.lower() != f"{game}.exe".lower()]
        return max(procs, key=lambda p: p.cpu).name if procs else None
