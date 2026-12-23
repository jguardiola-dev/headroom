import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine"))

from connect import GATE, Agent, Agents


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / "home with space"
        self.home.mkdir()
        self.installed = set()

    def agents(self, root=ROOT, env=None):
        return Agents(root, home=self.home, which=lambda name: name if name in self.installed else None,
                      env=env or {})

    def read(self, *parts):
        return json.loads(self.home.joinpath(*parts).read_text("utf-8"))

    def write(self, text, *parts):
        path = self.home.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
        return path

    def tree(self):
        return sorted(p.relative_to(self.home).as_posix() for p in self.home.rglob("*")
                      if ".headroom" not in p.parts)


class FoundTest(Case):
    def test_only_the_installed_ones(self):
        self.assertEqual(self.agents().found(), [])
        self.installed = {"opencode", "codex"}
        self.assertEqual([a.key for a in self.agents().found()], ["opencode", "codex"])

    def test_their_folders_count_too(self):
        (self.home / ".config" / "opencode").mkdir(parents=True)
        (self.home / ".codex").mkdir()
        local = self.home.parent / "local"
        (local / "Programs" / "antigravity").mkdir(parents=True)
        found = self.agents(env={"LOCALAPPDATA": str(local)}).found()
        self.assertEqual(found, [Agent("opencode", "opencode", False), Agent("antigravity", "Antigravity", False),
                                 Agent("codex", "Codex", False)])

    def test_a_broken_config_is_just_off(self):
        self.write("{nope", ".gemini", "config", "hooks.json")
        self.write('{"hooks": []}', ".codex", "hooks.json")
        self.assertEqual([a.is_on for a in self.agents().found()], [False, False])


class SwitchTest(Case):
    def test_on_and_off_leaves_nothing_behind(self):
        agents = self.agents()
        for key in ("opencode", "antigravity", "codex"):
            agents.set(key, True)
        self.assertEqual([a.is_on for a in agents.found()], [True, True, True])
        for key in ("opencode", "antigravity", "codex"):
            self.agents().set(key, False)  # A later run remembers what was made.
        self.assertEqual(self.tree(), [])

    def test_off_when_never_on_makes_nothing(self):
        for key in ("opencode", "antigravity", "codex"):
            self.agents().set(key, False)
        self.assertEqual(self.tree(), [])

    def test_configs_name_the_shims_only(self):
        agents = self.agents()
        for key in ("opencode", "antigravity", "codex"):
            agents.set(key, True)
        shim = self.home / ".headroom" / "agents"
        command = f'node "{shim / "gate.mjs"}"'
        hooks = self.read(".gemini", "config", "hooks.json")["headroom"]
        self.assertEqual(hooks["PreToolUse"], [{"matcher": "run_command", "hooks": [
            {"type": "command", "command": command + " antigravity", "timeout": 900}]}])
        self.assertEqual(hooks["PostToolUse"][0]["hooks"][0]["command"], command + " antigravity post")
        codex = self.read(".codex", "hooks.json")["hooks"]
        for event in ("PreToolUse", "PostToolUse"):
            self.assertEqual(codex[event], [{"matcher": "^Bash$", "hooks": [
                {"type": "command", "command": command + " codex", "timeout": 900}]}])
        plugin = self.home / ".config" / "opencode" / "plugins" / "headroom.js"
        self.assertEqual(plugin.read_text("utf-8"),
                         f'export {{ default }} from "{(shim / "opencode.js").resolve().as_uri()}";\n')
        for path in (plugin, self.home / ".codex" / "hooks.json", self.home / ".gemini" / "config" / "hooks.json"):
            self.assertNotIn(ROOT.as_uri(), path.read_text("utf-8"))

    def test_others_entries_are_kept(self):
        mine = {"matcher": "^Bash$", "hooks": [{"type": "command", "command": "mine.cmd"}]}
        codex = {"description": "é", "hooks": {"PreToolUse": [mine], "Stop": []}}
        other = {"lint": {"PreToolUse": []}}
        self.write(json.dumps(codex), ".codex", "hooks.json")
        self.write(json.dumps(other), ".gemini", "config", "hooks.json")
        agents = self.agents()
        for _ in range(2):  # Switching on twice does not add twice.
            agents.set("codex", True)
            agents.set("antigravity", True)
        self.assertEqual(len(self.read(".codex", "hooks.json")["hooks"]["PreToolUse"]), 2)
        self.assertEqual(self.read(".gemini", "config", "hooks.json")["lint"], other["lint"])
        agents.set("codex", False)
        agents.set("antigravity", False)
        self.assertEqual(self.read(".codex", "hooks.json"), codex)
        self.assertEqual(self.read(".gemini", "config", "hooks.json"), other)

    def test_a_hook_that_shares_our_group_is_kept(self):
        agents = self.agents()
        agents.set("codex", True)
        data = self.read(".codex", "hooks.json")
        data["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "mine.cmd"})
        self.write(json.dumps(data), ".codex", "hooks.json")
        agents.set("codex", False)
        self.assertEqual(self.read(".codex", "hooks.json")["hooks"]["PreToolUse"][0]["hooks"],
                         [{"type": "command", "command": "mine.cmd"}])

    def test_what_cannot_be_read_is_never_overwritten(self):
        for text, key, parts in (("{nope", "codex", (".codex", "hooks.json")),
                                 ("[1]", "antigravity", (".gemini", "config", "hooks.json")),
                                 ('{"hooks": []}', "codex", (".codex", "hooks.json"))):
            path = self.write(text, *parts)
            for on in (True, False):
                with self.assertRaises(ValueError):
                    self.agents().set(key, on)
            self.assertEqual(path.read_text("utf-8"), text)
        self.assertFalse((self.home / ".headroom").exists())

    def test_a_file_or_entry_of_the_users_with_our_name_is_left(self):
        plugin = self.write("export default {}\n", ".config", "opencode", "plugins", "headroom.js")
        hooks = self.write('{"headroom": {"PreToolUse": []}}', ".gemini", "config", "hooks.json")
        for key, path in (("opencode", plugin), ("antigravity", hooks)):
            before = path.read_text("utf-8")
            with self.assertRaises(ValueError):
                self.agents().set(key, True)
            self.agents().set(key, False)
            self.assertEqual(path.read_text("utf-8"), before)


class ShimTest(Case):
    def test_refresh_follows_the_plugin_and_touches_nothing_else(self):
        self.agents().refresh()
        self.assertFalse((self.home / ".headroom").exists())
        self.agents().set("codex", True)
        config = (self.home / ".codex" / "hooks.json").read_text("utf-8")
        moved = self.home.parent / "0.3.0"
        self.agents(root=moved).refresh()
        shims = self.home / ".headroom" / "agents"
        self.assertEqual((shims / "gate.mjs").read_text("utf-8"),
                         GATE.format(url=(moved.resolve() / "agents" / "gate.mjs").as_uri()))
        self.assertIn((moved.resolve() / "agents" / "opencode.js").as_uri(),
                      (shims / "opencode.js").read_text("utf-8"))
        self.assertEqual((self.home / ".codex" / "hooks.json").read_text("utf-8"), config)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_without_the_plugin_commands_still_run(self):
        self.agents(root=self.home / "gone").set("antigravity", True)
        shim = self.home / ".headroom" / "agents" / "gate.mjs"
        for words, answer in ((["antigravity"], '{"decision":"allow"}'), (["antigravity", "post"], "{}"), (["codex"], "")):
            done = subprocess.run(["node", str(shim), *words], input="{}", capture_output=True, text=True, timeout=20)
            self.assertEqual((done.returncode, done.stdout.strip()), (0, answer))

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_shim_runs_the_gate(self):
        self.agents().set("antigravity", True)
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        ran = subprocess.run(
            [shutil.which("node"), str(self.home / ".headroom" / "agents" / "gate.mjs"), "antigravity"],
            input='{"toolCall": {"id": "c", "name": "run_command", "args": {"CommandLine": "npm test"}}}',
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual((ran.returncode, ran.stdout), (0, '{"decision":"allow"}'), ran.stderr)


if __name__ == "__main__":
    unittest.main()
