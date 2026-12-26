import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from alerts import Alerts  # noqa: E402
from sensors import Proc, Sample  # noqa: E402
from settings import Settings, write_json  # noqa: E402


class SettingsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runtime = Path(folder.name)

    def write(self, value):
        (self.runtime / "config.json").write_text(json.dumps(value), "utf-8")

    def test_new_defaults(self):
        config = Settings(self.runtime).config
        self.assertEqual(
            [config[key] for key in ("game_mode", "away_boost", "away_after_s", "game_linger_s",
                                     "language", "games", "not_games")],
            [True, True, 600, 300, "auto", [], []])

    def test_telling_who_fills_the_memory(self):
        config = Settings(self.runtime).config
        self.assertEqual((config["tell_agents"], config["tell_share"]), (True, 25))
        for given, taken in ((50, 50), (0.5, 1), (200, 90)):
            self.write({"tell_agents": False, "tell_share": given})
            config = Settings(self.runtime).config
            self.assertEqual((config["tell_agents"], config["tell_share"]), (False, taken))

    def test_a_program_is_a_game_or_is_not(self):
        settings = Settings(self.runtime)
        settings.switch_name("not_games", "Foo.exe", True)
        settings.switch_name("games", "foo.exe", True)
        config = Settings(self.runtime).config
        self.assertEqual((config["games"], config["not_games"]), (["foo.exe"], []))
        settings.switch_name("not_games", "foo.exe", True)
        config = Settings(self.runtime).config
        self.assertEqual((config["games"], config["not_games"]), ([], ["foo.exe"]))

    def test_own_values_are_taken_and_bad_ones_ignored(self):
        self.write({"game_mode": False, "away_after_s": 120, "language": "es",
                    "games": ["Foo.exe", "foo.exe", 3], "not_games": "bar.exe"})
        config = Settings(self.runtime).config
        self.assertEqual((config["game_mode"], config["away_after_s"], config["language"]), (False, 120, "es"))
        self.assertEqual((config["games"], config["not_games"]), (["foo.exe"], []))
        for bad in ("fr", 3, None, ["es"]):
            self.write({"language": bad})
            self.assertEqual(Settings(self.runtime).config["language"], "auto", bad)

    def test_choose(self):
        settings = Settings(self.runtime)
        settings.choose("language", "en")
        for key, value in (("language", "fr"), ("max_heavy", "en"), ("nothing", "en")):
            settings.choose(key, value)
        self.assertEqual(Settings(self.runtime).own, {"language": "en"})

    def test_name_lists(self):
        settings = Settings(self.runtime)
        settings.switch_name("games", "Foo.exe", True)
        settings.switch_name("not_games", "Bar.exe", True)
        settings.switch_name("not_games", "bar.EXE", False)
        settings.switch_auto_limit("Baz.exe", True)
        config = Settings(self.runtime).config
        self.assertEqual((config["games"], config["not_games"], config["auto_limit"]),
                         (["foo.exe"], [], ["baz.exe"]))

    def test_a_file_that_cannot_be_read_is_kept(self):
        (self.runtime / "config.json").write_text('{"max_heavy": 3,}', "utf-8")
        settings = Settings(self.runtime)
        self.assertFalse(settings.is_read)
        settings.switch("alert_sound", True)
        self.assertEqual((self.runtime / "config.json.bad").read_text("utf-8"), '{"max_heavy": 3,}')
        self.assertTrue(Settings(self.runtime).is_read)

    def test_no_slip_leaves_the_pc_unwatched(self):
        self.write({"sample_s": 1e12, "lease_idle_s": 1, "stale_s": 0.1, "max_heavy": 99})
        config = Settings(self.runtime).config
        self.assertEqual([config[key] for key in ("sample_s", "lease_idle_s", "stale_s", "max_heavy")], [5, 60, 6, 8])
        (self.runtime / "config.json").write_text('{"sample_s": Infinity}', "utf-8")
        self.assertEqual(Settings(self.runtime).config["sample_s"], 1.0)

    def test_a_file_in_use_for_an_instant_is_written_all_the_same(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text("{}", "utf-8")
            reader = open(path)
            threading.Timer(0.03, reader.close).start()
            write_json(path, {"a": 1})
            self.assertEqual(json.loads(path.read_text("utf-8")), {"a": 1})

    def test_what_it_holds_reaches_the_disk_before_its_name(self):
        with tempfile.TemporaryDirectory() as folder:
            path, done = Path(folder) / "state.json", []
            fsync, replace = os.fsync, os.replace
            with mock.patch("os.fsync", lambda file: (done.append(("fsync", os.fstat(file).st_size)), fsync(file))), \
                    mock.patch("os.replace", lambda *names: (done.append("replace"), replace(*names))):
                write_json(path, {"a": 1})
            self.assertEqual(done, [("fsync", path.stat().st_size), "replace"])

    def test_an_older_auto_limit_keeps_meaning_the_users_own_group(self):
        self.write({"auto_limit": ["chrome.exe"]})
        self.assertEqual(Settings(self.runtime).config["auto_limit"], ["chrome.exe"])


class AlertsTest(unittest.TestCase):
    def tell(self, over=(), waited=(), status="holding", notes=(), procs=()):
        alerts = Alerts({"alert_wait_s": 0, "alert_heat_s": 0, "limits": {"cpu_temp": {"max": 90}, "gpu_temp": {"max": 88}}}, lambda name: True)
        state = {"status": status, "reasons": [], "notes": list(notes),
                 "metrics": {n: {"over": n in over, "avg": 95 if n in over else 50} for n in ("cpu", "cpu_temp", "gpu_temp")},
                 "waiting": [{"waited_s": s} for s in waited]}
        return alerts.update(state, Sample(t=0, procs=list(procs)), 0)

    def test_key_and_params_go_with_the_english(self):
        notes = [["settling", {}], ["behind", {}], ["paused", {}]]
        alert = self.tell(waited=[1], notes=notes)
        self.assertEqual((alert.key, alert.title, alert.params),
                         ("stuck_one", "1 job is waiting", {"count": 1, "notes": notes[:2]}))
        alert = self.tell(waited=[1, 2])
        self.assertEqual((alert.key, alert.params["count"]), ("stuck_many", 2))
        alert = self.tell(over=["cpu_temp", "gpu_temp"], procs=[Proc("chrome.exe|agent", 1, 50, 1)])
        self.assertEqual((alert.key, alert.title, alert.program),
                         ("heat", "CPU and GPU too hot", "chrome.exe|agent"))
        self.assertEqual(alert.params, {"metrics": ["cpu_temp", "gpu_temp"], "hot": "CPU and GPU", "notes": []})
        alert = self.tell(status="blind")
        self.assertEqual((alert.key, alert.title, alert.params), ("blind", "No sensor readings", {}))


if __name__ == "__main__":
    unittest.main()
