"""Slows the programs the user listed while the processor is full or hot. Pure logic, given the time."""
import threading

from limiter import SHARES

# Only these get better when a program is given fewer threads.
HELPED = ("cpu", "cpu_temp")
# Slowing a program is what brings the load down, so lifting it at once would
# only bring the load back.
AT_LEAST_S = 60
CALM_S = 8


class AutoLimit:
    def __init__(self, config, limiter):
        self.config, self.limiter = config, limiter
        self.applied = set()  # what this slowed, so that it lifts nothing the user limited
        self._by_hand = set()  # what the user has decided on since the processor filled up
        self._since = self._calm_since = None
        self._lock = threading.RLock()

    def by_hand(self, name, act):
        """The user changes a program's limit: it is theirs until the processor is calm again."""
        with self._lock:
            self.applied.discard(name.lower())
            self._by_hand.add(name.lower())
            act()

    def update(self, state, t):
        with self._lock:
            self._update(state, t)

    def _update(self, state, t):
        metrics = [state["metrics"][name] for name in HELPED if name in state["metrics"]]
        if any(metric["over"] for metric in metrics):
            self._since = t if self._since is None else self._since
            self._calm_since = None
        elif self._since is not None:
            is_calm = all(metric["avg"] is None or metric["avg"] <= metric["resume"] for metric in metrics)
            if not is_calm:
                self._calm_since = None
            elif self._calm_since is None:
                self._calm_since = t
            elif t - self._calm_since >= CALM_S and t - self._since >= AT_LEAST_S:
                self._since = self._calm_since = None

        if self._since is None:
            self._by_hand.clear()
        wanted = set(self.config["auto_limit"]) - self._by_hand if self._since is not None else set()
        for name in self.applied - wanted:
            if self.limiter.share(name) == SHARES[0]:
                self.limiter.set(name, None)
            self.applied.discard(name)
        for name in wanted - self.applied:
            if self.limiter.share(name) is None:
                self.applied.add(name)
                self.limiter.set(name, SHARES[0])
