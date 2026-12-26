"""Closing on purpose must leave nothing behind, even when a step of it fails."""

import argparse
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

import courtesy  # noqa: E402
import limiter  # noqa: E402
import main  # noqa: E402
import panel  # noqa: E402
import sensors  # noqa: E402
import titles  # noqa: E402
import watchdog  # noqa: E402

Watchdog = watchdog.Watchdog


class CloseTest(unittest.TestCase):
    def run_and_close(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        runtime = Path(folder.name)
        sim = runtime / "sim.json"
        sim.write_text('{"cpu": 10, "ram": 20}', "utf-8")
        with mock.patch.object(panel, "Panel") as fake:
            fake.return_value.run = lambda: self.assertTrue((runtime / "endpoint.json").exists())
            main.run(argparse.Namespace(sim=sim, float=True, again=False), runtime)
        return runtime

    def test_a_clean_close(self):
        runtime = self.run_and_close()
        self.assertFalse((runtime / "endpoint.json").exists())
        self.assertTrue((runtime / "history.json").exists())
        self.assertFalse((runtime / "error.log").exists())

    def test_one_step_that_fails_does_not_stop_the_rest(self):
        with mock.patch.object(limiter.Limiter, "restore_all", side_effect=PermissionError), \
                mock.patch.object(courtesy.Courtesy, "lift") as lift:
            runtime = self.run_and_close()
        lift.assert_called()
        self.assertFalse((runtime / "endpoint.json").exists())
        self.assertTrue((runtime / "history.json").exists())


class HogsTest(unittest.TestCase):
    def test_the_readings_reach_the_note_and_the_panel(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        runtime = Path(folder.name)
        seen, got = [], []
        made = mock.Mock(side_effect=lambda *args: made.hogs)
        made.hogs.told, made.hogs.deaf = ["told"], ["deaf"]

        def update(sample, state, spared, t):
            seen.append((sample, state, spared))
            raise OSError("broken")

        made.hogs.update.side_effect = update
        made.hogs.take.return_value = {"session": "a", "note": "n"}
        reading = sensors.Sample(t=time.monotonic(), ram=20)

        class Sensing:
            def __init__(self, family):
                pass

            def read(self):
                reading.t = time.monotonic()
                return reading

            def close(self):
                pass

        with mock.patch.object(panel, "Panel") as fake, mock.patch("hogs.Hogs", made), \
                mock.patch.object(sensors, "Sensors", Sensing), mock.patch("activity.Activity"), \
                mock.patch("presence.Presence.open_pid", 77), \
                mock.patch("family.Family.spared", lambda self, game, shown: {game, *shown}), \
                mock.patch("courtesy.Courtesy"), mock.patch("limiter.Limiter"):
            def run():
                deadline = time.monotonic() + 5
                while len(seen) < 2 and time.monotonic() < deadline:
                    time.sleep(0.02)
                main.call(runtime, "/note", b'{"sessions": ["a"], "pending": true}')
                got.append((main.call(runtime, "/note", b'{"sessions": ["a"]}')[0],
                            main.call(runtime, "/told", b'{"session": "a"}')[0]))
                wired = fake.call_args.kwargs
                got.append((wired["told"](), wired["deaf"]()))

            fake.return_value.run = run
            main.run(argparse.Namespace(sim=None, float=True, again=False), runtime)
        self.assertEqual(made.call_count, 1)
        self.assertIs(seen[0][0], reading)
        self.assertIn("metrics", seen[0][1])
        self.assertEqual(seen[0][2], {77})
        self.assertGreater(len(seen), 1)  # It broke, and the readings went on.
        self.assertEqual([(call.args[0], call.args[2]) for call in made.hogs.take.call_args_list], [(["a"], True), (["a"], False)])
        self.assertEqual(made.hogs.confirm.call_args.args[0], "a")
        self.assertEqual(got, [({"session": "a", "note": "n"}, {"ok": True}), (["told"], ["deaf"])])


class TitleTest(unittest.TestCase):
    def test_a_session_is_named_even_if_it_did_not_say_where_its_transcript_is(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.jsonl"
            path.write_text('{"type": "ai-title", "aiTitle": "The title"}\n', "utf-8")
            found = mock.Mock(path=lambda session: str(path) if session == "s" else None)
            for told in ({}, {"s": ("", "")}, {"s": ("", "C:/demo")}, {"s": ("C:/gone.jsonl", "C:/demo")}):
                self.assertEqual(main.title_of("s", told, titles.Titles(), found), "The title", told)
            self.assertEqual(main.title_of("s", {"s": (str(path), "")}, titles.Titles(), None), "The title")
            self.assertEqual(main.title_of("x", {"x": ("", "C:/demo")}, titles.Titles(), found), "demo")


class StuckTest(unittest.TestCase):
    """The readings hang inside a library, and so does closing it."""

    def run_stuck(self, closes=True, starts=True, fails=False):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        runtime = Path(folder.name)
        sim = runtime / "sim.json"
        sim.write_text('{"cpu": 10, "ram": 20}', "utf-8")
        free, done = threading.Event(), threading.Event()
        self.addCleanup(free.set)
        calls = []

        def start(passed):
            calls.append(("start", passed, (runtime / "endpoint.json").exists()))
            if not starts:
                raise OSError("no memory")

        def die():
            calls.append(("die",))
            done.set()
            raise SystemExit

        def usual(quit_event):
            fake.call_args[0][0].set_manual_hold(True)
            fake.call_args[0][5].shares["some.exe"] = 0.5
            quit_event.wait(10)
            if not closes:
                done.wait(10)
            if fails:
                raise ValueError("the panel broke")

        with mock.patch.object(panel, "Panel") as fake, mock.patch.object(watchdog, "Watchdog") as made, \
                mock.patch.object(sensors.SimulatedSensors, "read", lambda _: free.wait()), \
                mock.patch.object(sensors.SimulatedSensors, "close", lambda _: free.wait()), \
                mock.patch.object(main, "start", start), mock.patch.object(main, "die", die), \
                mock.patch.object(main, "CLOSE_S", 4 if closes else 0.2), mock.patch.object(sys, "argv", ["main.py", "--float"]):
            made.side_effect = lambda count, on_stuck, first: Watchdog(count, on_stuck, first, every_s=0.05, checks=4, first_checks=4)
            fake.return_value.quit_event = threading.Event()
            fake.return_value.run = lambda: usual(fake.return_value.quit_event)
            with self.assertRaises(SystemExit):
                main.run(argparse.Namespace(sim=sim, float=True, again=False), runtime)
        return calls, runtime

    # Its address has to be there all along: without it the plugin lets go of what waits.
    OVER = [("start", ["--float", "--again"], True), ("die",)]

    def test_another_process_takes_over(self):
        calls, runtime = self.run_stuck()
        self.assertEqual(calls, self.OVER)
        self.assertTrue((runtime / "history.json").exists())
        self.assertIn("stopped", (runtime / "error.log").read_text("utf-8"))

        # The other one goes on with what the user had set.
        with mock.patch.object(panel, "Panel") as fake:
            seen = []
            fake.return_value.run = lambda: seen.append((
                fake.call_args[0][0].snapshot(0)["status"], dict(fake.call_args[0][5].shares)))
            for _ in range(2):  # Only once: afterwards it is a start like any other.
                main.run(argparse.Namespace(sim=runtime / "sim.json", float=True, again=True), runtime)
        self.assertEqual(seen[0], ("manual", {"some.exe": 0.5}))
        self.assertNotEqual(seen[1][0], "manual")

    def test_it_does_even_if_the_panel_will_not_close(self):
        calls, _ = self.run_stuck(closes=False)
        self.assertEqual(calls[:2], self.OVER)

    def test_it_does_even_if_the_panel_breaks(self):
        calls, _ = self.run_stuck(fails=True)
        self.assertEqual(calls, self.OVER)

    def test_it_ends_even_if_the_other_cannot_start(self):
        calls, runtime = self.run_stuck(starts=False)
        self.assertEqual(calls, self.OVER[:1] * 3 + self.OVER[1:])
        self.assertTrue((runtime / "endpoint.json").exists())  # The next command starts it.

    def test_its_address_is_written_even_if_someone_is_reading_the_old_one(self):
        real, tries = main.os.replace, []

        def busy(source, target):
            if str(target).endswith("endpoint.json") and len(tries) < 3:
                tries.append(1)
                raise PermissionError
            real(source, target)

        with mock.patch("os.replace", busy):
            CloseTest.run_and_close(self)
        self.assertEqual(len(tries), 3)

    def test_stuck_while_opening(self):
        free, over = threading.Event(), threading.Event()
        self.addCleanup(free.set)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        made = lambda count, on_stuck, first: Watchdog(count, on_stuck, first, every_s=0.05, first_checks=4)
        with mock.patch.object(sensors, "SimulatedSensors", side_effect=lambda _: free.wait() and sys.exit()), \
                mock.patch.object(watchdog, "Watchdog", side_effect=made), mock.patch.object(main, "CLOSE_S", 0.2), \
                mock.patch.object(main, "start") as start, mock.patch.object(main, "die", side_effect=over.set):
            threading.Thread(target=main.run, daemon=True, args=(
                argparse.Namespace(sim=Path("x"), float=True, again=False), Path(folder.name))).start()
            self.assertTrue(over.wait(10))
        start.assert_called_once()

    def test_quitting_by_hand_does_not_wait_for_it(self):
        free = threading.Event()
        self.addCleanup(free.set)
        with mock.patch.object(sensors.SimulatedSensors, "read", lambda _: free.wait()), \
                mock.patch.object(sensors.SimulatedSensors, "close", lambda _: free.wait()), \
                mock.patch.object(main, "forget", wraps=main.forget) as forget, \
                mock.patch.object(main, "start") as start, mock.patch.object(main, "die", side_effect=SystemExit) as die:
            self.assertRaises(SystemExit, CloseTest.run_and_close, self)
        die.assert_called_once()
        forget.assert_called_once()
        start.assert_not_called()


class WatchdogTest(unittest.TestCase):
    def told(self, count, seconds, first=0.0):
        told = []
        dog = Watchdog(count, lambda: told.append(1), first, every_s=0.02, checks=5, first_checks=15)
        dog.start()
        time.sleep(seconds)
        dog.stop_event.set()
        dog.join(2)
        return told

    def test_it_tells_once_when_nothing_moves(self):
        self.assertEqual(self.told(lambda: 7, 0.5), [1])

    def test_the_first_reading_is_given_longer(self):
        self.assertEqual(self.told(lambda: 0, 0.2), [])
        self.assertEqual(self.told(lambda: 0, 1), [1])

    def test_it_is_quiet_while_readings_go_on(self):
        self.assertEqual(self.told(time.monotonic_ns, 0.5), [])

    def test_a_restart_that_did_not_help_is_not_repeated_at_once(self):
        self.assertEqual(self.told(lambda: 7, 0.5, first=60), [])


if __name__ == "__main__":
    unittest.main()
