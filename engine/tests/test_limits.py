"""Limiting programs, moving the limits and deciding when to alert."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
import winreg
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from alerts import Alerts  # noqa: E402
from autolimit import AutoLimit  # noqa: E402
from limiter import Limiter, Windows, part_of  # noqa: E402
from sensors import Proc, Sample  # noqa: E402
from settings import Settings  # noqa: E402
from startup import Startup  # noqa: E402

ALL = 0xFFFF


class FakeWindows:
    def __init__(self, processes):
        self.rows = {pid: [parent, name, pid * 10, ALL] for pid, parent, name in processes}
        self.closed_to_us, self.fails_to_write = set(), False
        self.clock, self.boot = 5000, 0

    def now(self):
        return self.clock

    def booted(self):
        return self.boot

    def processes(self):
        return [(pid, row[0], row[1]) for pid, row in self.rows.items()]

    def read(self, pid):
        if pid in self.closed_to_us or pid not in self.rows:
            return None
        return self.rows[pid][2], self.rows[pid][3], ALL

    def write(self, pid, mask):
        if self.fails_to_write:
            return False
        self.rows[pid][3] = mask
        return True

    def mask(self, pid):
        return self.rows[pid][3]


class LimiterTest(unittest.TestCase):
    def setUp(self):
        self.windows = FakeWindows([(100, 1, "chrome.exe"), (101, 100, "chrome.exe"), (102, 100, "helper.exe"),
                                    (200, 1, "node.exe"), (300, 1, "explorer.exe")])
        self.saved = None
        self.limiter = Limiter(self.windows, self.keep)

    def keep(self, state):
        self.saved = json.loads(json.dumps(state))

    def test_half_then_quarter_then_back(self):
        self.limiter.cycle("Chrome.exe")
        self.assertEqual([self.windows.mask(p) for p in (100, 101, 102, 200)], [0xFF, 0xFF, 0xFF, ALL])
        self.limiter.cycle("chrome.exe")
        self.assertEqual(self.windows.mask(101), 0xF)
        self.limiter.cycle("chrome.exe")
        self.assertEqual([self.windows.mask(p) for p in (100, 101, 102)], [ALL] * 3)
        self.assertEqual(self.saved, {"since": None, "touched": []})

    def test_a_mask_the_program_had_is_given_back(self):
        self.windows.write(200, 0x0FF0)
        self.limiter.cycle("node.exe")
        self.limiter.set("node.exe", None)
        self.assertEqual(self.windows.mask(200), 0x0FF0)

    def test_new_children_are_limited_and_freed(self):
        self.limiter.cycle("chrome.exe")
        self.windows.rows[103] = [100, "chrome.exe", 6030, 0xFF]  # born with its parent's mask
        self.limiter.apply()
        self.limiter.restore_all()
        self.assertEqual(self.windows.mask(103), ALL)

    def test_undone_after_a_crash(self):
        self.limiter.cycle("chrome.exe")
        again = Limiter(self.windows, self.keep, self.saved)
        self.assertEqual((self.windows.mask(100), again.shares), (ALL, {}))

    def test_a_saved_state_from_before_a_restart_or_broken_is_ignored(self):
        self.limiter.cycle("chrome.exe")
        self.windows.boot = 9000
        for saved in (self.saved, [], {"touched": 3}, {"touched": [[1]], "since": 1}, {"shares": []}):
            Limiter(self.windows, self.keep, saved)
            self.assertEqual(self.windows.mask(100), 0xFF)

    def test_a_child_whose_parent_ended_unseen_is_freed(self):
        self.limiter.cycle("node.exe")
        self.windows.rows[210] = [205, "ping.exe", 6000, 0xFF]
        self.windows.rows[211] = [205, "own.exe", 4000, 0xFF]  # Older than the limit: its own choice.
        self.limiter.set("node.exe", None)
        self.assertEqual([self.windows.mask(p) for p in (210, 211)], [ALL, 0xFF])

    def test_the_game_is_not_touched_on_a_guess(self):
        self.limiter.game_pid = 210
        self.limiter.cycle("node.exe")
        self.windows.rows[210] = [205, "game.exe", 6000, 0xFF]
        self.limiter.set("node.exe", None)
        self.assertEqual(self.windows.mask(210), 0xFF)

    def test_one_kept_to_half_by_someone_else_is_left_alone(self):
        self.limiter.cycle("chrome.exe")
        self.windows.rows[400] = [300, "game.exe", 6000, 0xFF]
        self.limiter.set("chrome.exe", None)
        self.assertEqual(self.windows.mask(400), 0xFF)

    def test_a_new_child_is_freed_while_another_limit_stays(self):
        self.limiter.cycle("chrome.exe")
        self.limiter.cycle("node.exe")
        self.windows.rows[203] = [200, "tool.exe", 6000, 0xFF]
        self.limiter.set("node.exe", None)
        self.assertEqual([self.windows.mask(p) for p in (100, 200, 203)], [0xFF, ALL, ALL])

    def test_a_failed_note_does_not_stop_the_start(self):
        self.limiter.cycle("chrome.exe")

        def fail(_state):
            raise PermissionError

        Limiter(self.windows, fail, self.saved)
        self.assertEqual(self.windows.mask(100), ALL)

    def test_a_grandchild_is_limited_after_its_parent_ends(self):
        self.windows.rows[201] = [200, "tool.exe", 2010, ALL]
        self.limiter.cycle("node.exe")
        del self.windows.rows[200]
        self.windows.rows[202] = [201, "esbuild.exe", 6000, 0xFF]
        self.limiter.cycle("node.exe")
        self.assertEqual(self.windows.mask(202), 0xF)
        self.limiter.restore_all()
        self.assertEqual([self.windows.mask(p) for p in (201, 202)], [ALL, ALL])

    def test_what_windows_starts_from_a_limited_program_is_freed_at_once(self):
        self.limiter.cycle("node.exe")
        self.windows.rows[301] = [200, "explorer.exe", 6000, 0xFF]
        self.limiter.apply()
        self.assertEqual(self.windows.mask(301), ALL)

    def test_a_limited_child_of_a_limited_program_keeps_its_own(self):
        self.limiter.set("chrome.exe", 0.25)
        self.limiter.set("helper.exe", 0.5)
        self.limiter.apply()
        self.assertEqual([self.windows.mask(p) for p in (101, 102)], [0xF, 0xFF])
        self.limiter.restore_all()
        self.assertEqual([self.windows.mask(p) for p in (101, 102)], [ALL, ALL])

    def test_a_failed_change_does_not_forget_what_it_had(self):
        self.limiter.cycle("node.exe")
        self.windows.fails_to_write = True
        self.limiter.cycle("node.exe")
        self.windows.fails_to_write = False
        self.limiter.restore_all()
        self.assertEqual(self.windows.mask(200), ALL)

    def test_a_reused_id_is_left_alone(self):
        self.limiter.cycle("node.exe")
        self.windows.rows[200] = [1, "other.exe", 9999, 0x3]
        self.limiter.restore_all()
        self.assertEqual(self.windows.mask(200), 0x3)

    def test_windows_itself_is_never_limited(self):
        self.limiter.cycle("explorer.exe")
        self.assertEqual((self.windows.mask(300), self.limiter.shares), (ALL, {}))

    def test_says_when_windows_refuses(self):
        self.windows.closed_to_us.add(200)
        self.limiter.cycle("node.exe")
        self.assertIn("node.exe", self.limiter.refused)

    def test_a_browser_a_tool_opened_is_limited_apart(self):
        windows = FakeWindows([(100, 1, "chrome.exe"), (101, 100, "chrome.exe"), (200, 1, "node.exe"),
                               (400, 200, "chrome.exe"), (401, 400, "chrome.exe"), (500, 101, "chrome.exe")])
        groups = {100: "chrome.exe", 101: "chrome.exe", 200: "node.exe", 400: "chrome.exe|agent",
                  401: "chrome.exe|agent", 500: "chrome.exe|agent"}
        limiter = Limiter(windows, group_of=groups.get)
        masks = lambda: [windows.mask(p) for p in (100, 101, 200, 400, 401, 500)]
        limiter.set("chrome.exe", 0.5)
        self.assertEqual(masks(), [0xFF, 0xFF, ALL, ALL, ALL, ALL])
        limiter.set("chrome.exe", None)
        limiter.set("Chrome.exe|agent", 0.25)
        self.assertEqual(masks(), [ALL, ALL, ALL, 0xF, 0xF, 0xF])
        limiter.restore_all()
        self.assertEqual(masks(), [ALL] * 6)

    def test_one_with_no_group_yet_waits_for_the_next_call(self):
        groups = {100: "chrome.exe"}
        limiter = Limiter(self.windows, group_of=groups.get)
        limiter.set("chrome.exe", 0.5)
        self.assertEqual([self.windows.mask(p) for p in (100, 101)], [0xFF, ALL])
        groups[101] = "chrome.exe"
        limiter.apply()
        self.assertEqual(self.windows.mask(101), 0xFF)
        del groups[101]  # Forgotten for a moment: what it had is still known.
        limiter.apply()
        limiter.restore_all()
        self.assertEqual([self.windows.mask(p) for p in (100, 101)], [ALL, ALL])

    def test_a_browser_a_tool_opened_of_windows_is_protected_too(self):
        self.assertFalse(self.limiter.can_limit("Explorer.exe|agent"))
        self.assertTrue(self.limiter.can_limit("chrome.exe|agent"))

    def test_a_real_process(self):
        child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        try:
            windows = Windows()
            own = {row[0]: row for row in windows.processes()}
            self.assertEqual(own[child.pid][1:], (os.getpid(), os.path.basename(sys.executable)))
            _created, before, machine = windows.read(child.pid)
            self.assertTrue(windows.write(child.pid, part_of(machine, 0.25)))
            self.assertEqual(bin(windows.read(child.pid)[1]).count("1"), max(1, round(bin(machine).count("1") / 4)))
            self.assertTrue(windows.write(child.pid, before))
        finally:
            child.communicate(b"\n")


class AutoLimitTest(unittest.TestCase):
    def setUp(self):
        self.limiter = Limiter(FakeWindows([(100, 1, "chrome.exe"), (200, 1, "node.exe")]))
        self.config = {"auto_limit": ["chrome.exe"]}
        self.auto = AutoLimit(self.config, self.limiter)

    def at(self, t, cpu, gpu=10):
        metric = lambda avg: {"avg": avg, "resume": 70, "over": avg >= 88}
        self.auto.update({"metrics": {"cpu": metric(cpu), "cpu_temp": metric(50), "gpu": metric(gpu)}}, t)
        return self.limiter.share("chrome.exe")

    def test_slows_the_listed_ones_until_it_has_been_calm(self):
        self.assertIsNone(self.at(0, 80))
        self.assertEqual(self.at(1, 90), 0.5)
        self.assertIsNone(self.limiter.share("node.exe"))
        self.assertEqual(self.at(20, 60), 0.5)
        self.assertEqual(self.at(50, 60), 0.5)  # Calm, but too soon.
        self.assertEqual(self.at(55, 80), 0.5)
        self.assertEqual(self.at(62, 60), 0.5)
        self.assertIsNone(self.at(70, 60))

    def test_a_listed_browser_is_not_the_one_a_tool_opened(self):
        groups = {100: "chrome.exe", 200: "chrome.exe|agent"}
        self.limiter.group_of = groups.get
        self.config["auto_limit"] = ["chrome.exe|agent"]
        self.at(0, 90)
        self.assertEqual([self.limiter.system.mask(p) for p in (100, 200)], [ALL, 0xFF])

    def test_a_full_graphics_card_slows_nothing(self):
        self.assertIsNone(self.at(0, 50, gpu=99))

    def test_the_user_comes_first(self):
        self.limiter.set("chrome.exe", 0.25)
        self.at(0, 90)
        self.at(70, 50)
        self.assertEqual(self.at(80, 50), 0.25)
        self.limiter.set("chrome.exe", None)
        self.assertEqual(self.at(100, 90), 0.5)
        self.auto.by_hand("chrome.exe", lambda: self.limiter.set("chrome.exe", None))
        self.assertIsNone(self.at(101, 90))  # Not slowed again this time.
        self.at(170, 50)
        self.at(180, 50)
        self.assertEqual(self.at(181, 90), 0.5)

    def test_the_same_limit_set_by_hand_stays(self):
        self.at(0, 90)
        self.auto.by_hand("Chrome.exe", lambda: self.limiter.set("Chrome.exe", None))
        self.auto.by_hand("Chrome.exe", lambda: self.limiter.set("Chrome.exe", 0.5))
        self.at(70, 50)
        self.assertEqual(self.at(80, 50), 0.5)
        self.assertEqual(self.auto.applied, set())

    def test_a_failed_note_does_not_leave_it_slowed(self):
        self.at(0, 90)
        self.limiter.system.rows.update({101: [100, "chrome.exe", 6000, ALL]})

        def fail(_state):
            raise PermissionError

        self.limiter.save = fail
        self.at(70, 50)
        with self.assertRaises(PermissionError):
            self.at(80, 50)
        self.assertIsNone(self.limiter.share("chrome.exe"))
        self.assertEqual([self.limiter.system.mask(p) for p in (100, 101)], [ALL, ALL])
        self.limiter.save = lambda _state: None
        self.assertIsNone(self.at(81, 50))
        self.assertEqual(self.auto.applied, set())

    def test_taken_off_the_list_it_is_freed(self):
        self.at(0, 90)
        self.config["auto_limit"] = []
        self.assertIsNone(self.at(1, 90))


class SettingsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runtime = Path(folder.name)

    def test_changes_last_and_stay_within_what_is_safe(self):
        settings = Settings(self.runtime)
        for _ in range(20):
            settings.move_limit("cpu_temp", 1)
        settings.move_limit("cpu", -1)
        settings.move_max_heavy(-1)
        again = Settings(self.runtime).config
        self.assertEqual((again["limits"]["cpu_temp"]["pause"], again["limits"]["cpu"]["pause"], again["max_heavy"]),
                         (90, 83, 1))
        self.assertLess(again["limits"]["cpu"]["resume"], 83)

    def test_where_holding_ends_moves_alone_and_resets(self):
        settings = Settings(self.runtime)
        limits = settings.config["limits"]["cpu"]
        settings.move_resume("cpu", 1)
        self.assertEqual((limits["pause"], limits["resume"]), (88, 75))
        for _ in range(9):
            settings.move_resume("cpu", 1)
        self.assertEqual(Settings(self.runtime).config["limits"]["cpu"]["resume"], 87)
        settings.switch("game_mode", False)
        settings.reset_limits()
        self.assertIs(settings.config["game_mode"], False)  # Only the limits.
        self.assertEqual((limits["pause"], limits["resume"]), (88, 70))
        self.assertEqual(Settings(self.runtime).config, settings.config)

    def test_starting_with_windows(self):
        key = r"Software\HeadroomTest"
        self.addCleanup(lambda: winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key))
        launcher = self.runtime / "start.pyw"
        old, new = [Startup(self.runtime / name / "main.py", key=key, launcher=launcher, approved_key=key + "\\Approved") for name in ("build-old", "build-new")]
        old.refresh()
        self.assertFalse(old.is_on())
        self.assertFalse(launcher.exists())
        old.set(True)
        self.assertIn(str(launcher), old._read())
        self.assertNotIn("build-old", old._read())
        new.refresh()
        self.assertTrue(new.is_on())
        self.assertIn("build-new", launcher.read_text("utf-8"))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:  # As 0.1 left it.
            winreg.SetValueEx(handle, "Headroom", 0, winreg.REG_SZ, '"pythonw.exe" "0.1\\main.py"')
        new.refresh()
        self.assertEqual(new._read(), new.command)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + "\\Approved") as handle:  # What the Task Manager does.
            winreg.SetValueEx(handle, "Headroom", 0, winreg.REG_BINARY, bytes([3] + [0] * 11))
        self.addCleanup(lambda: winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key + "\\Approved"))
        new.refresh()
        self.assertFalse(new.is_on())
        new.set(True)
        self.assertTrue(new.is_on())
        new.set(False)
        self.assertFalse(new.is_on())
        self.assertFalse(launcher.exists())

    def test_the_launcher_runs_the_script_or_leaves_quietly(self):
        plugin = self.runtime / "plug in's"
        plugin.mkdir()
        (plugin / "beside.py").write_text("WORD = 'ran'", "utf-8")
        (plugin / "main.py").write_text(
            "from pathlib import Path\nimport beside\n"
            "if __name__ == '__main__':\n    Path(__file__).with_name('out').write_text(beside.WORD)\n", "utf-8")
        startup = Startup(plugin / "main.py", key=r"Software\HeadroomTest", launcher=self.runtime / "home" / "start.pyw")
        startup._write_launcher()
        run = lambda: subprocess.run([sys.executable, str(startup.launcher)], capture_output=True, timeout=20)
        self.assertEqual((run().returncode, (plugin / "out").read_text()), (0, "ran"))
        (plugin / "main.py").unlink()
        gone = run()
        self.assertEqual((gone.returncode, gone.stdout, gone.stderr), (0, b"", b""))

    def test_a_broken_file_leaves_the_defaults(self):
        for text in ("{", "[]", '{"limits": 3, "max_heavy": "x", "auto_limit": 4}', '{"limits": {"cpu": {"pause": 10}, "x": {}}}'):
            (self.runtime / "config.json").write_text(text, "utf-8")
            settings = Settings(self.runtime)
            self.assertEqual((settings.config["limits"]["cpu"]["pause"], settings.config["max_heavy"]), (88, 2), text)
            settings.move_limit("cpu", 1)


class AlertsTest(unittest.TestCase):
    def setUp(self):
        self.alerts = Alerts({"alert_wait_s": 60, "alert_heat_s": 30, "limits": {"cpu_temp": {"max": 90}, "gpu_temp": {"max": 88}}}, lambda name: name != "game.exe")
        self.sample = Sample(t=0, procs=[Proc("game.exe", 1, 50, 1), Proc("chrome.exe", 9, 40, 1)])

    def state(self, status="ok", over=(), waited=()):
        names = ("cpu", "cpu_temp", "gpu_temp", "ram")
        return {"status": status, "reasons": ["why"], "notes": [["limit", {"metric": n}] for n in over],
                "metrics": {n: {"over": n in over, "avg": 95 if n in over else 50} for n in names},
                "waiting": [{"waited_s": s} for s in waited]}

    def tell(self, t, **state):
        return self.alerts.update(self.state(**state), self.sample, t)

    def test_what_will_solve_itself_is_not_told(self):
        state = self.state("holding", ["cpu"], [500])
        for extra in ({"running": [{}]}, {"mode": {"game": "game"}}, {"status": "manual"}):
            self.assertIsNone(self.alerts.update({**state, **extra}, self.sample, 0))
        # The one that made room has just ended: its time starts now.
        free = {**state, "running": [], "mode": {"game": None}}
        self.assertIsNone(self.alerts.update(free, self.sample, 1))
        self.assertIsNone(self.alerts.update(free, self.sample, 60))
        self.assertEqual(self.alerts.update(free, self.sample, 61).kind, "stuck")

    def test_stuck_work_is_told_once_until_it_clears(self):
        self.assertIsNone(self.tell(0, status="holding", over=["cpu"], waited=[1]))
        self.assertIsNone(self.tell(59, status="holding", over=["cpu"], waited=[60]))
        alert = self.tell(60, status="holding", over=["cpu"], waited=[61, 3])
        self.assertEqual((alert.kind, alert.title, alert.program), ("stuck", "2 jobs are waiting", "chrome.exe"))
        self.assertIsNone(self.tell(61, status="holding", over=["cpu"], waited=[62]))
        self.assertIsNone(self.tell(62))
        self.assertIsNone(self.tell(63, status="holding", over=["cpu"], waited=[64]))
        self.assertIsNotNone(self.tell(123, status="holding", over=["cpu"], waited=[124]))

    def test_heat_must_last(self):
        self.assertIsNone(self.tell(0, over=["gpu_temp"]))
        self.assertIsNone(self.tell(29, over=["gpu_temp"]))
        alert = self.tell(30, over=["gpu_temp"])
        # Holding back a program's processor use would not cool the graphics card.
        self.assertEqual((alert.title, alert.program), ("GPU too hot", None))
        self.assertIn("fans", alert.advice)

    def test_over_a_low_limit_is_not_too_hot(self):
        state = self.state(over=["cpu_temp"])
        state["metrics"]["cpu_temp"]["avg"] = 89
        for t in (0, 100):
            self.assertIsNone(self.alerts.update(state, self.sample, t))

    def test_the_game_is_never_the_one_to_limit(self):
        state = {**self.state(over=["cpu_temp"]), "mode": {"game": "Chrome"}}
        self.alerts.update(state, self.sample, 0)
        self.assertEqual((alert := self.alerts.update(state, self.sample, 30)).kind, "heat")
        self.assertIsNone(alert.program)

    def test_what_gave_up_is_told_when_the_game_or_the_pause_ends(self):
        state = {**self.state(), "gave_up": [{}]}
        self.assertIsNone(self.alerts.update({**state, "mode": {"game": "x"}}, self.sample, 0))
        self.assertIsNone(self.alerts.update({**state, "status": "manual"}, self.sample, 1))
        self.assertEqual(self.alerts.update(state, self.sample, 2).kind, "gave_up")
        self.assertIsNone(self.alerts.update(state, self.sample, 3))

    def test_says_what_can_be_done(self):
        self.tell(0, status="holding", over=["ram"], waited=[1])
        self.assertIn("memory", self.tell(60, status="holding", over=["ram"], waited=[61]).advice)

    def test_a_pause_by_hand_is_not_news(self):
        self.assertIsNone(self.tell(0, status="manual", waited=[500]))


if __name__ == "__main__":
    unittest.main()
