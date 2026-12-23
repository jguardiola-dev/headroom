"""What was high in the last day: peaks with the program behind them, and a line per minute.

Only program and game names are written to disk: no command lines, no titles.
"""
import json
import os
import threading
import time

PEAK_METRICS = ("cpu", "gpu", "cpu_temp", "gpu_temp", "ram", "vram")
LINE_METRICS = ("cpu", "gpu", "cpu_temp", "gpu_temp")
# Which of sample.top is to blame for each metric.
BLAME = {"cpu": "cpu", "cpu_temp": "cpu", "gpu": "gpu", "gpu_temp": "gpu", "vram": "gpu", "ram": "ram"}
AMOUNT = {"cpu": "cpu", "gpu": "gpu", "ram": "ram_mb"}
# These two count as a peak from here even when their limit is set higher.
FULL_METRICS, FULL = ("cpu", "gpu"), 95
START_COUNT = 3
END_AFTER_S = 10.0
MERGE_S = 60.0
KEEP_S = 24 * 3600
MAX_PEAKS = 300
SAVE_S = 60.0


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class _Episode:
    def __init__(self, record):
        self.record = record
        self.totals = {}  # program -> what it used while the metric was over
        self.last_over = record["end"]

    def add(self, t, value, proc, kind):
        self.last_over = t
        self.record["peak"] = max(self.record["peak"], value)
        if proc is not None:
            self.totals[proc.name] = self.totals.get(proc.name, 0.0) + getattr(proc, AMOUNT[kind])
            self.record["program"] = max(self.totals, key=self.totals.get)


class History:
    def __init__(self, path, wall=time.time):
        self.path = os.fspath(path)
        self.wall = wall
        self.lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._peaks = []    # records, oldest first
        self._minutes = {}  # minute number -> {metric: largest value}
        self._latest = {}   # metric -> its last episode, kept to merge a close one
        self._streaks = {}  # metric -> [(t, value, proc, game)] not yet a peak
        self._last_t = None
        self._load()
        self._saved_at = wall()

    def observe(self, sample, state):
        t = self.wall()
        metrics = state.get("metrics") or {}
        game = (state.get("mode") or {}).get("game")
        top = getattr(sample, "top", None) or {}
        with self.lock:
            if self._last_t is not None and t < self._last_t - END_AFTER_S:  # The clock was set back.
                for episode in self._latest.values():
                    if episode.record["end"] is None:
                        episode.record["end"] = episode.last_over
                self._latest.clear()
                self._saved_at = t
            if self._last_t is not None and abs(t - self._last_t) > END_AFTER_S:
                self._streaks.clear()  # Not "in a row" across a gap.
            self._last_t = t
            minute = self._minutes.setdefault(int(t // 60), {})
            for name in LINE_METRICS:
                value = getattr(sample, name, None)
                if value is not None:
                    minute[name] = max(value, minute.get(name, value))
            for name in PEAK_METRICS:
                self._watch(name, t, metrics.get(name) or {}, top.get(BLAME[name]), game)
            self._prune(t)
            due = t - self._saved_at >= SAVE_S
            if due:
                self._saved_at = t
        if due:
            self._save()

    def _watch(self, name, t, metric, proc, game):
        value, pause = metric.get("value"), metric.get("pause")
        over = value is not None and (
            (pause is not None and value >= pause) or (name in FULL_METRICS and value >= FULL))
        episode = self._latest.get(name)
        if episode is not None and episode.record["end"] is None:
            if t - episode.last_over >= END_AFTER_S:
                episode.record["end"] = episode.last_over
            else:
                if over:
                    episode.add(t, value, proc, BLAME[name])
                return
        if not over:
            self._streaks.pop(name, None)
            return
        streak = self._streaks.setdefault(name, [])
        streak.append((t, value, proc, game))
        if len(streak) < START_COUNT:
            return
        del self._streaks[name]
        start, first, _, game = streak[0]
        if episode is not None and start - episode.record["end"] < MERGE_S:
            episode.record["end"] = None
        else:
            record = {"metric": name, "peak": first, "start": start, "end": None,
                      "program": None, "game": game}
            episode = self._latest[name] = _Episode(record)
            self._peaks.append(record)
        for when, value, proc, _ in streak:
            episode.add(when, value, proc, BLAME[name])

    def _prune(self, t):
        old = t - KEEP_S
        self._peaks = [p for p in self._peaks if p["end"] is None or p["end"] >= old][-MAX_PEAKS:]
        for minute in [m for m in self._minutes if (m + 1) * 60 <= old]:
            del self._minutes[minute]

    def peaks(self):
        with self.lock:
            return [dict(p) for p in sorted(self._peaks, key=lambda p: p["start"], reverse=True)]

    def line(self, name, minutes):
        """The largest value of each of the last minutes, oldest first."""
        with self.lock:
            now = int(self.wall() // 60)
            return [self._minutes.get(m, {}).get(name) for m in range(now - minutes + 1, now + 1)]

    def close(self):
        self._save()

    def _save(self):
        with self._write_lock:
            with self.lock:
                text = json.dumps({"saved": self.wall(), "peaks": self._peaks, "minutes": self._minutes})
            draft = self.path + ".tmp"
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
                with open(draft, "w", encoding="utf-8") as handle:
                    handle.write(text)
                os.replace(draft, self.path)
            except OSError:
                pass  # History is a nicety: the next save tries again.

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            saved = float(data["saved"])
            peaks = []
            for item in data["peaks"]:
                record = {key: item[key] for key in ("metric", "peak", "start", "end", "program", "game")}
                if record["end"] is None:
                    record["end"] = saved  # It was on when the file was written.
                if (record["metric"] not in PEAK_METRICS
                        or not all(_number(record[key]) for key in ("peak", "start", "end"))):
                    raise ValueError("not a peak")
                peaks.append(record)
            minutes = {int(minute): {name: value for name, value in values.items()
                                     if name in LINE_METRICS and _number(value)}
                       for minute, values in data["minutes"].items()}
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return
        self._peaks, self._minutes = peaks, minutes
        for record in peaks:
            self._latest[record["metric"]] = _Episode(record)
        self._prune(self.wall())
