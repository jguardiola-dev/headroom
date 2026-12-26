"""Defaults, the user's own changes to them, and what must survive a restart."""
import copy
import json
import math
import os
import shutil
import threading
import time
from pathlib import Path

DEFAULTS = Path(__file__).resolve().parent / "defaults.json"
FLOOR = 40
STEP = {"cpu_temp": 1, "gpu_temp": 1}
CHOICES = {"language": ("auto", "en", "es")}
NAME_LISTS = ("auto_limit", "games", "not_games")  # lowercase exe names
# What a hand-edited value may be, so that no slip leaves the PC unwatched.
RANGES = {"sample_s": (0.5, 5), "settle_s": (1, 120), "trickle_s": (5, 600), "resume_hold_s": (1, 300), "max_heavy": (1, 8),
          "lease_idle_s": (60, 900), "blind_hold_s": (10, 600), "metric_grace_s": (5, 300), "ticket_idle_s": (30, 120),
          "stale_s": (6, 60), "away_after_s": (60, 86400), "game_linger_s": (10, 3600), "alert_wait_s": (10, 420),
          "alert_heat_s": (10, 3600), "tell_share": (1, 90)}
OPPOSITES = {"games": "not_games", "not_games": "games"}


def write_json(path, value):
    write_whole(path, json.dumps(value, indent=2))


def write_whole(path, text, newline=None):
    """The file ends up with all of it or as it was, even if the power goes."""
    draft = path.with_name(path.name + ".tmp")
    with open(draft, "w", encoding="utf-8", newline=newline) as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())  # Or the new name may reach the disk before what it holds: a file of zeros.
    for left in reversed(range(5)):
        try:
            os.replace(draft, path)
            return
        except PermissionError:  # Another program is reading it: it takes an instant.
            if not left:
                raise
            time.sleep(0.02)


def read_json(path, tries=3):
    """What the file holds, and whether it could be read. One that could not is kept beside it as .bad:
    the next change writes the file anew."""
    for left in reversed(range(tries)):
        try:
            value = json.loads(path.read_text("utf-8-sig"))
            if isinstance(value, dict):
                return value, True
        except FileNotFoundError:
            return {}, True
        except (OSError, ValueError):
            pass
        if left:
            time.sleep(0.1)  # An editor or an antivirus may be at it.
    try:
        shutil.copyfile(path, path.with_name(path.name + ".bad"))
    except OSError:
        pass
    return {}, False


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class Settings:
    """config is the dict the governor reads; a change here takes effect at once."""

    def __init__(self, runtime):
        self.config_path = runtime / "config.json"
        self.state_path = runtime / "state.json"
        self._lock = threading.Lock()
        self.own, self.is_read = read_json(self.config_path)
        self.state, _ = read_json(self.state_path)
        self.config = json.loads(DEFAULTS.read_text("utf-8"))
        self._merge(self.own)

    def _merge(self, own):
        """Takes what is valid. A slip in a hand-edited file must not stop the guard."""
        for key, value in own.items():
            if key != "limits" and _is_number(self.config.get(key)) and _is_number(value) and value > 0:
                low, high = RANGES.get(key, (0, math.inf))
                self.config[key] = min(high, max(low, value))
            elif isinstance(self.config.get(key), bool) and isinstance(value, bool):
                self.config[key] = value
            elif key in CHOICES and value in CHOICES[key]:
                self.config[key] = value
        for key in NAME_LISTS:
            names = own.get(key)
            if isinstance(names, list):
                self.config[key] = sorted({name.lower() for name in names if isinstance(name, str)})
        limits = own.get("limits")
        for name, values in (limits if isinstance(limits, dict) else {}).items():
            if name not in self.config["limits"] or not isinstance(values, dict):
                continue
            merged = {**self.config["limits"][name],
                      **{k: v for k, v in values.items() if k in ("pause", "resume", "avg_s") and _is_number(v)}}
            if 0 < merged["resume"] < merged["pause"] <= merged["max"]:
                self.config["limits"][name] = merged

    def move_limit(self, name, direction):
        """Raises or lowers where holding starts; where it ends moves along with it."""
        limit = self.config["limits"][name]
        gap = limit["pause"] - limit["resume"]
        step = STEP.get(name, 5)
        pause = min(limit["max"], max(FLOOR, limit["pause"] + direction * step))
        if direction < 0 and limit["pause"] == limit["max"]:
            pause = (limit["max"] - 1) // step * step  # Back to where the last step up began.
        limit["pause"], limit["resume"] = pause, max(1, pause - gap)
        self._keep_limit(name)

    def move_resume(self, name, direction):
        """Raises or lowers only where holding ends, always below where it starts."""
        limit = self.config["limits"][name]
        limit["resume"] = max(1, min(limit["pause"] - 1, limit["resume"] + direction * STEP.get(name, 5)))
        self._keep_limit(name)

    def _keep_limit(self, name):
        own = self.own.get("limits")
        self.own["limits"] = own if isinstance(own, dict) else {}
        mine = self.own["limits"].get(name)
        limit = self.config["limits"][name]
        self.own["limits"][name] = {**(mine if isinstance(mine, dict) else {}),
                                    "pause": limit["pause"], "resume": limit["resume"]}
        write_json(self.config_path, self.own)

    def _keep(self, key, value):
        self.config[key] = self.own[key] = value
        write_json(self.config_path, self.own)

    def move_max_heavy(self, direction):
        self._keep("max_heavy", min(8, max(1, int(self.config["max_heavy"]) + direction)))

    def move_alert_wait(self, direction):
        self._keep("alert_wait_s", min(420, max(60, self.config["alert_wait_s"] + 60 * direction)))

    def switch(self, key, on):
        self._keep(key, bool(on))

    def choose(self, key, value):
        if value in CHOICES.get(key, ()):
            self._keep(key, value)

    def switch_name(self, key, name, on):
        """Puts a program on one of the name lists, or takes it off."""
        if on and key in OPPOSITES and name.lower() in self.config[OPPOSITES[key]]:
            self.switch_name(OPPOSITES[key], name, False)
        others = set(self.config[key]) - {name.lower()}
        self._keep(key, sorted(others | {name.lower()} if on else others))

    def switch_auto_limit(self, name, on):
        self.switch_name("auto_limit", name, on)

    def reset_limits(self):
        """Back to the defaults, inside the dicts that others already hold."""
        for name, limit in json.loads(DEFAULTS.read_text("utf-8"))["limits"].items():
            self.config["limits"][name].update(limit)
        self.own.pop("limits", None)
        write_json(self.config_path, self.own)

    def remember(self, key, value):
        with self._lock:  # The panel and the sampler both remember things.
            if key not in self.state or self.state[key] != value:
                state = {**self.state, key: copy.deepcopy(value)}
                write_json(self.state_path, state)
                self.state = state  # Only once it is on disk, so a failed write is tried again.
