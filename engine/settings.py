"""Defaults, the user's own changes to them, and what must survive a restart."""
import copy
import json
import os
import threading
from pathlib import Path

DEFAULTS = Path(__file__).resolve().parent / "defaults.json"
FLOOR = 40
STEP = {"cpu_temp": 1, "gpu_temp": 1}


def write_json(path, value):
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(value, indent=2), "utf-8")
    os.replace(draft, path)


def read_json(path):
    try:
        value = json.loads(path.read_text("utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class Settings:
    """config is the dict the governor reads; a change here takes effect at once."""

    def __init__(self, runtime):
        self.config_path = runtime / "config.json"
        self.state_path = runtime / "state.json"
        self._lock = threading.Lock()
        self.own = read_json(self.config_path)
        self.state = read_json(self.state_path)
        self.config = json.loads(DEFAULTS.read_text("utf-8"))
        self._merge(self.own)

    def _merge(self, own):
        """Takes what is valid. A slip in a hand-edited file must not stop the guard."""
        for key, value in own.items():
            if key != "limits" and _is_number(self.config.get(key)) and _is_number(value) and value > 0:
                self.config[key] = value
            elif isinstance(self.config.get(key), bool) and isinstance(value, bool):
                self.config[key] = value
        names = own.get("auto_limit")
        if isinstance(names, list):
            self.config["auto_limit"] = sorted({name.lower() for name in names if isinstance(name, str)})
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
        pause = min(limit["max"], max(FLOOR, limit["pause"] + direction * STEP.get(name, 5)))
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
        self._keep("alert_wait_s", min(600, max(30, self.config["alert_wait_s"] + 30 * direction)))

    def switch(self, key, on):
        self._keep(key, bool(on))

    def switch_auto_limit(self, name, on):
        others = set(self.config["auto_limit"]) - {name.lower()}
        self._keep("auto_limit", sorted(others | {name.lower()} if on else others))

    def reset(self):
        """Back to the defaults, inside the dicts that others already hold."""
        defaults = json.loads(DEFAULTS.read_text("utf-8"))
        for name, limit in defaults.pop("limits").items():
            self.config["limits"][name].update(limit)
        self.config.update(defaults)
        self.own = {}
        write_json(self.config_path, self.own)

    def remember(self, key, value):
        with self._lock:  # The panel and the sampler both remember things.
            if key not in self.state or self.state[key] != value:
                state = {**self.state, key: copy.deepcopy(value)}
                write_json(self.state_path, state)
                self.state = state  # Only once it is on disk, so a failed write is tried again.
