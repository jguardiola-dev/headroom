import ctypes
import os
import subprocess
import sys
import unittest
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import family  # noqa: E402


class FakeProcesses:
    """A made-up process tree. Ids double as creation times unless given."""

    def __init__(self):
        self.rows, self.lines, self.asked = {}, {}, []
        self.git_bash, self.signed, self.looked = set(), set(), []
        self.sessions, self.asked_sessions = {}, []
        self.family = family.Family(self.command_line, self.git_bash.__contains__, self.has_sign, self.read_session)

    def read_session(self, pid):
        self.asked_sessions.append(pid)
        return self.sessions.get(pid, "")

    def has_sign(self, pid):
        self.looked.append(pid)
        return pid in self.signed

    def command_line(self, pid):
        self.asked.append(pid)
        return self.lines.get(pid)

    def add(self, pid, exe, parent=0, line=None, created=None):
        self.rows[pid] = (pid, parent, pid if created is None else created, exe)
        self.lines[pid] = line

    def update(self, *gone):
        for pid in gone:
            del self.rows[pid]
        self.family.update(list(self.rows.values()))
        return self.family


class FamilyTest(unittest.TestCase):
    def setUp(self):
        self.pc = FakeProcesses()

    def test_git_bash_work_that_lost_its_parent(self):
        self.pc.add(10, "timeout.exe", 9)
        self.pc.add(11, "python.exe", 10)
        self.pc.add(12, "cl.exe", 11)
        self.pc.add(20, "bash.exe", 19)  # the user's own terminal
        self.pc.add(21, "python.exe", 20)
        self.pc.add(30, "game.exe", 29)
        self.pc.add(31, "crash.exe", 30)
        self.pc.git_bash.update({10, 20})
        self.pc.signed.update({11, 12, 30, 31})
        self.assertEqual(self.pc.update().agent_work(), {11, 12})
        self.pc.update()
        self.assertEqual(sorted(self.pc.looked), [11, 12, 21])  # Once each, and never the game.

    def test_a_store_an_agent_opened_is_the_users(self):
        self.pc.add(3, "claude.exe")
        self.pc.add(4, "steam.exe", 3)
        self.pc.add(5, "launcher.exe", 4)
        self.pc.add(6, "game.exe", 5)
        self.pc.signed.update({4, 5, 6})
        self.assertEqual(self.pc.update().agent_work(), set())
        self.assertEqual(self.pc.looked, [])  # Nor is a game looked into.

    def test_what_keeps_its_priority(self):
        self.pc.add(3, "claude.exe")
        self.pc.add(4, "bash.exe", 3)
        self.pc.add(5, "launcher.exe", 4)
        self.pc.add(6, "game.exe", 5)
        self.pc.add(7, "guard.exe", 6)
        self.pc.add(10, "cmd.exe", 3)  # a terminal in sight, and what it builds
        self.pc.add(11, "cl.exe", 10)
        self.pc.add(12, "obs.exe", 3)
        self.pc.add(13, "obs.exe", 12)
        self.pc.add(14, "chrome.exe", 3, "chrome.exe --enable-automation")
        self.pc.add(15, "powershell.exe")  # the console the agent itself was opened in
        self.pc.add(16, "claude.exe", 15)
        self.pc.add(17, "powershell.exe", 16)
        family = self.pc.update()
        self.assertEqual(family.spared(None, {10, 12, 14, 15, 99}), {10, 12, 13})
        self.assertEqual(family.spared(6, set()), {4, 5, 6, 7})

    def test_agent_work_at_any_depth_without_the_agent(self):
        self.pc.add(1, "explorer.exe")
        self.pc.add(2, "Claude.exe", 1)
        self.pc.add(3, "claude.exe", 2)
        self.pc.add(4, "bash.exe", 3)
        self.pc.add(5, "python.exe", 4)
        self.pc.add(6, "claude.exe", 4)
        self.pc.add(7, "notepad.exe", 1)
        self.assertEqual(self.pc.update().agent_work(), {4, 5})

    def test_lineage_outlives_a_parent_and_is_then_forgotten(self):
        self.pc.add(2, "codex.exe")
        self.pc.add(3, "cmd.exe", 2)
        self.pc.add(4, "python.exe", 3)
        self.pc.update()
        found = self.pc.update(2, 3)
        self.assertEqual(found.agent_work(), {4})
        self.assertIsNone(found.group_of(3))
        self.pc.update(4)
        self.assertEqual((found._exes, found._parents, found._marks), ({}, {}, {}))

    def test_parent_that_ended_as_the_child_appeared(self):
        self.pc.add(2, "claude.exe")
        self.pc.update()
        self.pc.add(3, "python.exe", 2)
        self.assertEqual(self.pc.update(2).agent_work(), {3})

    def test_reused_id_is_not_a_parent(self):
        self.pc.add(2, "claude.exe", created=50)
        self.pc.add(3, "python.exe", 2, created=10)
        self.assertEqual(self.pc.update().agent_work(), set())

    def test_reused_id_of_an_ended_parent_gives_nothing_to_the_child(self):
        self.pc.add(2, "cmd.exe")
        self.pc.add(3, "python.exe", 2)
        self.pc.update()
        self.pc.add(2, "claude.exe", created=99)
        self.assertEqual(self.pc.update().agent_work(), set())

    def test_group_of(self):
        self.pc.add(5, "Discord.exe")
        found = self.pc.update()
        self.assertEqual(found.group_of(5), "discord.exe")
        self.assertIsNone(found.group_of(6))

    def test_npm_agent_under_node(self):
        script = r'"C:\n\node.exe" --require x.js "C:\a b\node_modules\@openai\codex\bin\codex.js"'
        self.pc.add(2, "node.exe", line=script)
        self.pc.add(3, "node.exe", 2, line="node helper.js")
        self.pc.add(4, "cmd.exe", 2)
        self.pc.add(5, "node.exe", 4, line="node test.js")
        self.pc.add(6, "node.exe", line="node server.js --name opencode")
        self.pc.add(7, "cmd.exe", 6)
        self.assertEqual(self.pc.update().agent_work(), {4, 5})

    def test_headless_browser_is_the_tools_and_its_children_follow(self):
        # The tool that started it has already ended.
        self.pc.add(9, "node.exe", line="node run.js")
        self.pc.add(10, "chrome.exe", 9, line='chrome.exe "--headless=new"')
        self.pc.add(11, "chrome.exe", 10, line="chrome.exe --type=renderer")
        self.pc.update()
        found = self.pc.update(9)
        self.assertEqual((found.group_of(10), found.group_of(11)), ("chrome.exe|agent",) * 2)
        self.assertEqual(found.group_of(10), "chrome.exe" + family.AGENT)
        # They stay together after the top one ends.
        self.assertEqual(self.pc.update(10).group_of(11), "chrome.exe|agent")

    def test_the_users_own_browser(self):
        self.pc.add(1, "explorer.exe")
        self.pc.add(10, "chrome.exe", 1, line=r'"C:\x\chrome.exe" --profile-directory="a --headless"')
        self.pc.add(11, "chrome.exe", 10, line="chrome.exe --type=gpu --headless")
        found = self.pc.update()
        self.assertEqual((found.group_of(10), found.group_of(11)), ("chrome.exe",) * 2)

    def test_browser_started_by_an_agent(self):
        self.pc.add(2, "claude.exe")
        self.pc.add(3, "msedge.exe", 2, line="msedge.exe --headless=new")
        self.pc.add(4, "msedge.exe", 3)
        found = self.pc.update()
        self.assertEqual(found.group_of(4), "msedge.exe|agent")
        self.assertEqual(found.agent_work(), {3, 4})

    def test_a_link_clicked_in_an_agents_window_opens_the_users_browser(self):
        self.pc.add(2, "claude.exe")
        self.pc.add(3, "chrome.exe", 2, line="chrome.exe https://example.com")
        self.pc.add(4, "chrome.exe", 3)
        self.pc.add(5, "helper.exe", 4)
        found = self.pc.update()
        self.assertEqual((found.group_of(3), found.group_of(4)), ("chrome.exe",) * 2)
        self.assertEqual(found.agent_work(), set())

    def test_what_is_opened_from_a_desktop_an_agent_restarted_is_the_users(self):
        self.pc.add(2, "claude.exe")
        self.pc.add(3, "powershell.exe", 2)
        self.pc.add(4, "Explorer.exe", 3)
        self.pc.add(5, "steam.exe", 4)
        self.pc.add(6, "game.exe", 5)
        self.assertEqual(self.pc.update().agent_work(), {3})

    def test_each_switch(self):
        for pid, switch in enumerate(sorted(family.AUTOMATION), 1):
            self.pc.add(pid, "brave.exe", line=f"brave.exe {switch}=1")
        found = self.pc.update()
        self.assertEqual({found.group_of(pid) for pid in self.pc.rows}, {"brave.exe|agent"})

    def test_command_lines_are_read_once_and_only_where_needed(self):
        self.pc.add(1, "explorer.exe")
        self.pc.add(2, "chrome.exe", 1)
        self.pc.add(3, "chrome.exe", 2)
        self.pc.add(4, "node.exe", 1)
        self.pc.update()
        self.pc.update()
        self.assertEqual(sorted(self.pc.asked), [2, 4])


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.pc = FakeProcesses()
        self.pc.add(3, "claude.exe")
        self.pc.add(4, "python.exe", 3)
        self.pc.add(5, "node.exe", 3)
        self.pc.add(9, "game.exe")
        self.pc.sessions = {3: "own", 4: "a", 9: "game"}
        self.pc.update()

    def test_only_of_what_agents_started_and_only_asked_once(self):
        for _ in range(2):
            self.assertEqual([self.pc.family.session_of(pid) for pid in (3, 4, 5, 9, 77)], ["", "a", "", "", ""])
        self.assertEqual(self.pc.asked_sessions, [4, 5])

    def test_forgotten_with_the_process(self):
        self.pc.family.session_of(4)
        self.pc.update(4)
        self.assertEqual(self.pc.family.session_of(4), "")
        self.pc.add(4, "python.exe", 3, created=50)  # Windows gave its id to another.
        self.pc.sessions[4] = "b"
        self.pc.update()
        self.assertEqual(self.pc.family.session_of(4), "b")
        self.assertEqual(len(self.pc.family._sessions), 1)


class RealEnvironmentTest(unittest.TestCase):
    def child(self, **more):
        # Made up: the run of the tests has a real one of its own.
        env = {name: value for name, value in os.environ.items()
               if name.upper() not in ("CLAUDE_CODE_SESSION_ID", *family.SIGNS)}
        child = subprocess.Popen([sys.executable, "-c", "print(flush=True); input()"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, env={**env, **more}, creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(child.communicate)
        self.addCleanup(child.kill)
        child.stdout.readline()
        return child.pid

    def test_the_session_and_the_sign_of_a_child(self):
        pid = self.child(CLAUDE_CODE_SESSION_ID="made-up-id", CLAUDECODE="1")
        self.assertEqual(family.read_session(pid), "made-up-id")
        self.assertTrue(family.has_sign(pid))
        other = self.child()
        self.assertEqual(family.read_session(other), "")
        self.assertFalse(family.has_sign(other))
        self.assertEqual((family.read_session(0), family.read_environment(0)), ("", []))


class RealCommandLineTest(unittest.TestCase):
    def test_reads_this_process_and_only_reads(self):
        own = ctypes.WinDLL("kernel32").GetCommandLineW
        own.restype = wintypes.LPWSTR
        self.assertTrue(family.read_command_line(os.getpid()) == own())  # No echo on failure.
        self.assertIsNone(family.read_command_line(0))


if __name__ == "__main__":
    unittest.main()
