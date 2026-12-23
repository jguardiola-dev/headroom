"""Holding the work of other agents: hooks for Antigravity and Codex, a plugin for opencode.

Their config files only ever name the shims in <runtime>/agents, so that an update
of the plugin, which moves it to another folder, leaves those files alone.
"""
import json
import os
import shutil
from pathlib import Path
from typing import NamedTuple

NAMES = {"opencode": "opencode", "antigravity": "Antigravity", "codex": "Codex"}
EVENTS = ("PreToolUse", "PostToolUse")
# Longer than the gate holds a command before refusing it.
TIMEOUT_S = 900


# Should the plugin be gone, commands still run: Antigravity wants to be told so.
GATE = """import("{url}").catch(() => {{
  if (process.argv[2] === "antigravity") console.log(process.argv[3] === "post" ? "{{}}" : '{{"decision":"allow"}}')
}})
"""


class Agent(NamedTuple):
    key: str
    name: str
    is_on: bool


def _read_json(path):
    """{} for a missing file. ValueError for one that must not be overwritten."""
    try:
        text = path.read_text("utf-8-sig")
    except FileNotFoundError:
        return {}
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} does not hold an object")
    return value


def _write(path, text):
    # A linked config file stays linked.
    target = Path(os.path.realpath(path))
    draft = target.with_name(target.name + ".tmp")
    draft.write_text(text, "utf-8", newline="\n")
    os.replace(draft, target)


def _groups(data, path):
    """The "hooks" of Codex's file, checked to be of the shape that can be merged into."""
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict) or any(not isinstance(hooks.get(event, []), list) for event in EVENTS):
        raise ValueError(f"{path.name} has hooks of an unknown shape")
    return hooks


class Agents:
    def __init__(self, root, home=Path.home(), runtime=None, which=shutil.which, env=os.environ):
        self.root, self.home = Path(root), Path(home)
        self.runtime = Path(runtime) if runtime else self.home / ".headroom"
        self._which, self._env = which, env
        self.shims = self.runtime / "agents"
        self.files = {
            "opencode": self.home / ".config" / "opencode" / "plugins" / "headroom.js",
            "antigravity": self.home / ".gemini" / "config" / "hooks.json",
            "codex": self.home / ".codex" / "hooks.json",
        }

    def found(self):
        return [Agent(key, name, self._is_on(key)) for key, name in NAMES.items() if self._is_installed(key)]

    def set(self, key, on):
        path = self.files[key]
        change = {"opencode": self._opencode, "antigravity": self._antigravity, "codex": self._codex}[key]
        # What the file should become is worked out first: a file that cannot be read stops here.
        text = change(path, on)
        if on:
            self._write_shims()
            self._keep_created(key, path)
            _write(path, text)
        else:
            if text is not None:
                _write(path, text)
            self._remove_created(key, path)

    def refresh(self):
        """Points the shims at this folder. Nothing is made if none was ever switched on."""
        try:
            if any((self.shims / name).exists() for name in ("gate.mjs", "opencode.js")):
                self._write_shims()
        except OSError:
            pass

    def _is_installed(self, key):
        if key == "opencode":
            return bool(self._which("opencode")) or (self.home / ".config" / "opencode").is_dir()
        if key == "codex":
            return bool(self._which("codex")) or (self.home / ".codex").is_dir()
        local = self._env.get("LOCALAPPDATA")
        return ((self.home / ".gemini" / "config").is_dir()
                or bool(local) and (Path(local) / "Programs" / "antigravity").is_dir())

    def _is_on(self, key):
        path = self.files[key]
        try:
            if key == "opencode":
                return self._is_our_plugin(path.read_text("utf-8-sig"))
            data = _read_json(path)
            if key == "antigravity":
                return self._is_our_entry(data.get("headroom"))
            return any(self._is_our_hook(hook) for group in _groups(data, path).get("PreToolUse", [])
                       if isinstance(group, dict) for hook in group.get("hooks", []))
        except (OSError, ValueError, TypeError):
            return False

    def _write_shims(self):
        self.shims.mkdir(parents=True, exist_ok=True)
        source = self.root.resolve() / "agents"
        for name, line in (("gate.mjs", GATE.format(url=(source / "gate.mjs").as_uri())),
                           ("opencode.js", f'export {{ default }} from "{(source / "opencode.js").as_uri()}";\n')):
            path = self.shims / name
            if not path.exists() or path.read_text("utf-8") != line:
                _write(path, line)

    # What each file becomes. None: leave it as it is.

    def _plugin_url(self):
        return (self.shims / "opencode.js").resolve().as_uri()

    def _is_our_plugin(self, text):
        return self._plugin_url() in text

    def _opencode(self, path, on):
        # Only ever ours: a file of the user's with this name is not touched.
        is_there = path.exists()
        is_ours = is_there and self._is_our_plugin(path.read_text("utf-8-sig"))
        if on:
            if is_there and not is_ours:
                raise ValueError(f"{path.name} is not Headroom's")
            return f'export {{ default }} from "{self._plugin_url()}";\n'
        if is_ours:
            path.unlink()
        return None

    def _command(self, *words):
        return " ".join([f'node "{self.shims / "gate.mjs"}"', *words])

    def _is_our_hook(self, hook):
        def plain(text):
            return text.replace("\\", "/").lower()
        command = hook.get("command") if isinstance(hook, dict) else None
        return isinstance(command, str) and plain(str(self.shims / "gate.mjs")) in plain(command)

    def _is_our_entry(self, entry):
        try:
            return any(self._is_our_hook(hook) for group in entry["PreToolUse"] for hook in group["hooks"])
        except (KeyError, TypeError):
            return False

    def _antigravity(self, path, on):
        data = _read_json(path)
        if "headroom" in data and not self._is_our_entry(data["headroom"]):
            if on:
                raise ValueError(f'{path.name} has a "headroom" entry that is not ours')
            return None
        if not on:
            if "headroom" not in data:
                return None
            del data["headroom"]
        else:
            data["headroom"] = {
                event: [{"matcher": "run_command", "hooks": [
                    {"type": "command", "command": self._command("antigravity", *words), "timeout": TIMEOUT_S}]}]
                for event, words in zip(EVENTS, ((), ("post",)))}
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    def _codex(self, path, on):
        data = _read_json(path)
        hooks = _groups(data, path)
        changed = False
        for event in EVENTS:
            kept = []
            for group in hooks.get(event, []):
                own = group.get("hooks") if isinstance(group, dict) else None
                if isinstance(own, list) and any(map(self._is_our_hook, own)):
                    changed = True
                    others = [hook for hook in own if not self._is_our_hook(hook)]
                    if not others:
                        continue
                    group = {**group, "hooks": others}
                kept.append(group)
            if on:
                kept.append({"matcher": "^Bash$", "hooks": [
                    {"type": "command", "command": self._command("codex"), "timeout": TIMEOUT_S}]})
            if kept:
                hooks[event] = kept
            elif changed:
                hooks.pop(event, None)
        if not on and not changed:
            return None
        if hooks:
            data["hooks"] = hooks
        else:
            data.pop("hooks", None)
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    # What did not exist before is remembered, so that switching off takes it away again.

    def _created(self):
        try:
            return _read_json(self.shims / "created.json")
        except (OSError, ValueError):
            return {}

    def _keep_created(self, key, path):
        missing = []
        for part in (path, *path.parents):
            if part.exists():
                break
            missing.append(str(part))
        if missing:
            created = self._created()
            created[key] = missing + [p for p in created.get(key, []) if p not in missing]
            _write(self.shims / "created.json", json.dumps(created, indent=2))
        path.parent.mkdir(parents=True, exist_ok=True)

    def _remove_created(self, key, path):
        created = self._created()
        if key not in created:
            return
        # The file first, then its folders from the deepest up, and only what is empty.
        for part in map(Path, created.pop(key)):
            try:
                if part.is_dir():
                    part.rmdir()
                elif part == path and _read_json(part) == {}:
                    part.unlink()
            except (OSError, ValueError):
                pass
        _write(self.shims / "created.json", json.dumps(created, indent=2))
