"""Opens the real panel for a moment and clicks it."""

import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from alerts import Alert, Alerts  # noqa: E402
from autolimit import AutoLimit  # noqa: E402
from governor import Governor  # noqa: E402
from limiter import Limiter  # noqa: E402
import panel as panel_module  # noqa: E402
from panel import Panel, make_dpi_aware  # noqa: E402
from sensors import Proc, Sample  # noqa: E402
from settings import Settings  # noqa: E402
from views import PREAMBLE  # noqa: E402


class NoProcesses:
    def processes(self):
        return []

    def now(self):
        return 0


class FakeTray:
    size = 16

    def __init__(self, menu):
        self.asked = queue.SimpleQueue()

    def show(self, *shown):
        self.shown = shown


class PanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        make_dpi_aware()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Settings(Path(folder.name))
        self.settings.config["alert_wait_s"] = 0
        self.settings.choose("language", "en")
        self.settings.config.update(start_minimized=False, alert_sound=True, always_visible=True)
        self.governor = Governor(self.settings.config)
        self.sample = Sample(t=time.monotonic(), cpu=99, ram=50, procs=[
            Proc("chrome.exe", 31, 60.0, 4000.0), Proc("explorer.exe", 1, 5.0, 300.0)])
        self.governor.observe(self.sample)
        self.limiter = Limiter(NoProcesses())
        alerts = Alerts(self.settings.config, lambda name: self.limiter.can_limit(name) and not self.limiter.share(name))
        self.panel = Panel(self.governor, threading.RLock(), lambda: self.sample, time.monotonic,
                           self.settings, self.limiter, alerts, dock=False,
                           auto_limit=AutoLimit(self.settings.config, self.limiter), make_tray=FakeTray)
        self.tray = self.panel.tray
        self.addCleanup(self.panel.root.destroy)
        sheet = self.panel.sheet
        self.addCleanup(lambda: [sheet.window.after_cancel(timer) for timer in sheet.window.tk.call("after", "info")])
        self.panel.place()
        self.panel.root.update()
        self.panel.draw()

    def test_the_watts_of_the_card_are_told_even_over_the_limit(self):
        for gpu, watts, told in ((20, (30, 180), "30 of 180 W (17%)"), (99, (172, 180), "172 of 180 W (96%)"), (99, (30, None), "30 W"), (99, (None, None), "▲ over limit")):
            self.sample = Sample(t=time.monotonic(), cpu=5, ram=50, gpu=gpu, gpu_watts=watts[0], gpu_watts_limit=watts[1])
            self.governor = Governor(self.settings.config)
            self.panel.governor = self.governor
            self.governor.observe(self.sample)
            self.panel.draw()
            if self.panel.sheet.height() >= 800:  # On a short screen only the tip tells them.
                self.assertIn(told, self.texts())
            self.assertIn("GPU usage", self.texts())

    def test_whether_the_processor_can_take_more(self):
        for cpu, waiting, told in ((40, 30, "9 of 16 threads free"), (94.9, 3, "1 of 16 threads free"), (97, 4.4, "full, 4 threads wait"),
                                   (100, 16.4, "full, 16 threads wait"), (100, 40, "overloaded, 40 wait"), (100, 1, "full"), (100, None, "full")):
            self.sample = Sample(t=time.monotonic(), cpu=cpu, ram=50, cpu_threads=16, cpu_waiting=waiting)
            self.assertEqual(self.panel.room(self.sample), told)
            self.governor = Governor(self.settings.config)
            self.panel.governor = self.governor
            self.governor.observe(self.sample)
            self.panel.draw()
            if self.panel.sheet.height() >= 800:
                self.assertIn(told, self.texts())

    def click(self, label, surface=None):
        surface = surface or self.panel.sheet
        canvas = surface.canvas
        self.panel.root.update()
        item = next(i for i in canvas.find_all()
                    if canvas.type(i) == "text" and canvas.itemcget(i, "text").startswith(label))
        x0, y0, x1, y1 = canvas.bbox(item)
        for event in ("<Motion>", "<Button-1>", "<ButtonRelease-1>"):
            canvas.event_generate(event, x=(x0 + x1) // 2, y=(y0 + y1) // 2)
            self.panel.root.update()

    def texts(self, surface=None):
        canvas = (surface or self.panel.sheet).canvas
        return [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]

    def status(self):
        return self.governor.snapshot(time.monotonic())["status"]

    def ask(self):
        ticket = self.governor.request("heavy", "npm test", "s", time.monotonic())
        return lambda: self.governor.poll(ticket, time.monotonic())["status"]

    def test_buttons(self):
        self.settings.config["limits"]["ram"].update(pause=40, resume=30)
        self.governor.observe(self.sample)
        poll = self.ask()
        self.assertEqual(poll(), "queued")
        self.click("Let the next one through")
        self.assertEqual(poll(), "granted")
        self.click("Pause new work")
        self.assertEqual(self.status(), "manual")
        self.click("Resume new work")
        self.assertEqual(self.status(), "holding")

    def test_limits_from_the_panel(self):
        self.click("chrome")
        self.assertEqual(self.limiter.share("chrome.exe"), 0.5)
        self.assertTrue(any(text.startswith("limited to") for text in self.texts()))
        self.click("explorer")
        self.assertIsNone(self.limiter.share("explorer.exe"))
        before = self.settings.config["limits"]["cpu_temp"]["pause"]
        self.sample.cpu_temp = 60
        self.governor.observe(self.sample)
        self.panel.draw()
        self.click("−")  # The first one belongs to the first meter.
        self.assertEqual(self.settings.config["limits"]["cpu_temp"]["pause"], before - 1)

    def test_a_short_screen_keeps_the_controls_apart(self):
        sheet = self.panel.sheet
        self.sample.procs = [Proc(f"p{i}.exe", 1, 1.0, 1.0) for i in range(6)] + [Proc("chrome.exe", 1, 1.0, 1.0)]
        self.limiter.shares["chrome.exe"] = 0.5
        for height, least in ((1040, 6), (690, 1), (640, 0)):
            sheet.height = lambda height=height: height
            self.panel.draw()
            buttons = [area for area in sheet.areas if area[3] - area[1] == 30]
            others = [area for area in sheet.areas if area not in buttons]
            self.assertLessEqual(max(area[3] for area in others), min(area[1] for area in buttons), height)
            self.assertIn("chrome", self.texts())
            self.assertGreaterEqual(sum(text.startswith("p") for text in self.texts()), least)

    def test_put_away_only_the_icon_by_the_clock_is_left(self):
        self.click("✕")
        self.assertEqual((self.panel.root.state(), self.panel.button.window.state()), ("withdrawn", "withdrawn"))
        self.assertFalse(self.panel.quit_event.is_set())
        self.assertIs(Settings(self.settings.state_path.parent).state["minimized"], True)
        self.panel.changed_at -= 1
        for _ in range(2):  # Clicked twice, as people do.
            self.tray.asked.put("press")
        self.panel.watch_requests()
        self.assertEqual(self.panel.root.state(), "normal")
        self.tray.asked.put("quit")
        self.panel.watch_requests()
        self.assertTrue(self.panel.quit_event.is_set())

    def test_the_icon_only_changes_to_call(self):
        self.ask()()
        self.panel.draw()
        quiet, told = self.tray.shown
        self.assertEqual(told, "Headroom: Heavy jobs are waiting\nCPU 99% (limit 88%)\n0 running · 1 queued")
        self.panel.minimize(True)
        self.assertEqual(self.tray.shown[0], quiet)
        self.panel.check_alerts()
        self.panel.draw()
        self.assertNotEqual(self.tray.shown[0], quiet)
        self.assertEqual(self.panel.button.window.state(), "iconic")
        self.panel.changed_at -= 1
        self.panel.button.window.deiconify()  # What pressing its button does.
        self.panel.root.update()
        self.assertEqual((self.panel.root.state(), self.panel.button.window.state()), ("normal", "withdrawn"))

    def test_an_alert_comes_back_when_a_more_pressing_one_ends(self):
        kinds = {"stuck"}
        alerts = self.panel.alerts
        alerts.is_on = lambda kind: kind in kinds
        new = [Alert("stuck", "", "")]
        alerts.update = lambda *_: new.pop() if new else None
        self.panel.check_alerts()
        kinds.add("heat")
        new.append(Alert("heat", "", "", params={"hot": "CPU"}))
        self.panel.check_alerts()
        self.assertEqual(self.panel.alert.kind, "heat")
        kinds.remove("heat")
        self.panel.check_alerts()
        self.assertEqual(self.panel.alert.kind, "stuck")
        self.panel.dismiss()
        self.panel.check_alerts()
        self.assertIsNone(self.panel.alert)

    def test_without_a_place_of_its_own_a_click_elsewhere_hides_it(self):
        panel = self.panel
        self.settings.config["always_visible"], panel.dock = False, True
        panel.placed = None
        panel.place()
        left, top = panel.placed[4][:2]
        at, pressed, front = [left + 5, top + 5], [1], [77]

        class Mouse:
            def __getattr__(self, name):
                return getattr(real, name)

            def GetAsyncKeyState(self, key):
                return pressed[0]

            def GetForegroundWindow(self):
                return front[0]

            def GetCursorPos(self, point):
                point._obj.x, point._obj.y = at

        real, panel_module.user32 = panel_module.user32, Mouse()
        try:
            panel.changed_at -= 1
            panel.hide_if_left()
            self.assertFalse(panel.is_minimized)
            panel.changed_at = time.monotonic()
            at[0] = left - 5
            panel.hide_if_left()
            self.assertEqual(panel.is_minimized, False)  # Too soon: the click that opened it.
            panel.changed_at -= 1
            panel.hide_if_left()
            self.assertTrue(panel.is_minimized)
            panel.press()  # The same click, now on the icon.
            self.assertTrue(panel.is_minimized)
            panel.changed_at -= 1
            panel.press()
            self.assertFalse(panel.is_minimized)
            pressed[0], front[0] = 0, 78
            panel.changed_at -= 1
            panel.hide_if_left()
            self.assertFalse(panel.is_minimized)  # What was in front when it settled.
            front[0] = 79  # Alt+Tab, or a click that is not told.
            panel.hide_if_left()
            self.assertTrue(panel.is_minimized)
        finally:
            panel_module.user32 = real

    def test_an_alert_stays_inside_the_strip(self):
        poll = self.ask()
        poll()
        windows = len(self.panel.root.winfo_children())
        self.panel.check_alerts()
        self.panel.draw()
        self.assertIn("1 job is waiting", self.texts())
        self.assertEqual(len(self.panel.root.winfo_children()), windows)
        self.assertEqual(self.panel.button.window.title(), "Headroom: 1 job is waiting")
        self.click("Limit chrome")
        self.assertEqual(self.limiter.share("chrome.exe"), 0.5)
        self.assertNotIn("1 job is waiting", self.texts())

    def test_options(self):
        self.click("⚙")
        self.click("Sound when")
        self.click("Start minimized")
        self.click("Always visible")
        self.assertNotIn("Start minimized", self.texts())
        config = self.settings.config
        self.assertEqual((config["alert_sound"], config["always_visible"], config["start_minimized"]),
                         (False, False, True))
        self.click("−")  # The first one is how long to wait before telling.
        again = Settings(self.settings.state_path.parent).config
        self.assertEqual((again["alert_sound"], again["alert_wait_s"]), (False, 60))
        self.assertFalse(any(text.startswith("Start with") for text in self.texts()))
        self.click("Programs")
        self.assertNotIn("explorer", self.texts())  # Windows' own are not offered.
        self.click("Off")  # The first column is what slows down by itself.
        self.assertEqual((config["auto_limit"], config["games"]), (["chrome.exe"], []))
        self.click("Off")
        self.assertEqual(config["games"], ["chrome.exe"])
        self.click("On")
        self.assertEqual(Settings(self.settings.state_path.parent).config["auto_limit"], [])
        self.click("Limits")
        limit = config["limits"]["cpu"]
        limit["pause"] = 60
        self.click("Restore")
        self.assertEqual(limit["pause"], 60)
        self.click("Click again")
        self.assertEqual(limit["pause"], 88)
        self.assertEqual((config["alert_sound"], config["alert_wait_s"]), (False, 60))  # Only the limits.
        self.click("Done")
        self.assertIn("Headroom", self.texts())

    def test_a_missing_temperature_is_explained(self):
        self.click("CPU temperature")
        self.panel.sheet._show_tip()
        self.assertTrue(any("Core Temp" in text for text in self.texts()))

    def test_a_game_can_be_told_not_to_be_and_back(self):
        config = self.settings.config
        self.panel.not_a_game("Kite")
        self.assertEqual(config["not_games"], ["kite.exe"])
        self.click("Kite is no longer")
        self.assertEqual((config["games"], config["not_games"]), ([], []))
        config["games"] = ["kite.exe"]
        self.panel.not_a_game("Kite")
        self.click("Kite is no longer")
        self.assertEqual((config["games"], config["not_games"]), (["kite.exe"], []))
        config["games"] = []
        self.panel.was_game = lambda name: name == "chrome.exe"
        self.click("⚙")
        self.click("Programs")
        self.assertIn("On", self.texts())  # Taken for a game by itself.
        self.click("On")
        self.assertEqual((config["games"], config["not_games"]), ([], ["chrome.exe"]))

    def test_what_gave_up_stays_until_dismissed(self):
        ticket = self.governor.request("heavy", "npm test", "s", time.monotonic(), agent="opencode")
        self.governor.give_up(ticket, time.monotonic())
        self.panel.check_alerts()
        self.panel.draw()
        self.assertIn("1 job gave up waiting", self.texts())
        self.assertIn("Tell the agent to carry on in: opencode", self.texts())
        self.panel.dismiss()
        self.assertEqual((self.governor.gave_up, self.panel.alert), ({}, None))

    def test_the_top_opens_whole(self):
        now = time.monotonic()
        order = 'S="C:/some/folder"; cd "$S" && ' + "for P in 7801 7802 7805; do curl -s http://127.0.0.1:$P/exit; done; " * 2
        self.settings.config["limits"]["ram"].update(pause=40, resume=30)
        self.governor.observe(self.sample)
        self.governor.give_up(self.governor.request("normal", order, "s", now, agent="opencode"), now)
        self.governor.request("normal", order, "t", now, agent="Codex")
        self.panel.check_alerts()
        self.panel.draw()
        self.assertNotIn(order.strip(), " ".join(self.texts()))
        self.click("Tell the agent to carry on in: opencode")
        self.assertEqual(self.panel.page, "details")
        shown = " ".join(self.texts())
        self.assertEqual(shown.count(order.strip()), 2)  # What was refused, and what waits.
        self.assertIn("0 s ago · RAM", shown)
        self.assertIn("Uses the most memory", shown)
        self.click("Remove the alert")
        self.assertEqual((self.panel.page, self.governor.gave_up), (None, {}))
        self.click("Holding new work")
        self.assertEqual(self.panel.page, "details")
        self.click("Done")
        self.assertIsNone(self.panel.page)

    def test_who_was_told_it_fills_the_memory(self):
        now = time.monotonic()
        self.panel.told = lambda: [{"session": "s1", "gb": 36.04, "program": "python.exe", "at": now - 120},
                                   {"session": "s2", "gb": 20.0, "program": "node.exe", "at": now - 1801}]
        self.panel.title_of = {"s1": "Fixing the parser", "s3": "An old window"}.get
        self.panel.show_page("details")
        shown = self.texts()
        self.assertIn("Told to use less memory", shown)
        self.assertIn("Fixing the parser", shown)
        self.assertIn("36.0 GB · 2 min ago", shown)
        self.assertNotIn("20.0 GB", " ".join(shown))
        self.assertNotIn("Could not be told", shown)
        self.panel.told = lambda: []
        self.panel.deaf = lambda: [{"session": "s3", "gb": 17.0, "program": "a.exe", "at": now - 50}]
        self.panel.draw()
        shown = self.texts()
        self.assertNotIn("Told to use less memory", shown)
        self.assertIn("Could not be told", shown)
        self.assertIn("Its conversation is closed, or was open before Headroom was updated.", shown)
        self.assertIn("An old window", shown)
        self.assertTrue(any(text.startswith("17.0 GB · ") for text in shown))

    def test_the_option_to_tell_agents_fits_one_line(self):
        for language, label in (("en", "Warn agents filling memory"), ("es", "Avisar si llenan la memoria")):
            self.settings.choose("language", language)
            self.panel.show_page("options")
            canvas, scale = self.panel.sheet.canvas, self.panel.sheet.scale
            items = [i for i in canvas.find_all() if canvas.type(i) == "text"]
            item = next(i for i in items if canvas.itemcget(i, "text") == label)
            left, top, right, bottom = canvas.bbox(item)
            beside = next(i for i in items if i != item and canvas.bbox(i)[1] == top)
            self.assertLess(right, canvas.bbox(beside)[0], language)
        self.click(label)
        self.assertFalse(self.settings.config["tell_agents"])

    def test_who_was_promised_the_most_memory(self):
        self.sample = Sample(t=time.monotonic(), cpu=5, ram=50, commit=95, procs=[
            Proc("chrome.exe", 31, 6.0, 4096.0, 0, 5120.0)],
            promised=[Proc("mysqld.exe", 1, 0.0, 1.0, 0, 46080.0), Proc("chrome.exe", 31, 6.0, 4096.0, 0, 5120.0)])
        self.governor.observe(self.sample)
        self.panel.show_page("details")
        shown = self.texts()
        self.assertIn("Commit 95% (limit 90%)", shown)
        self.assertLess(shown.index("45.0 GB"), shown.index("5.0 GB"))
        self.assertNotIn("4.0 GB", shown)

    def test_what_does_not_fit_scrolls(self):
        now = time.monotonic()
        for i in range(8):
            self.governor.give_up(self.governor.request("normal", "a long line\n" * 30, f"s{i}", now), now)
        self.panel.check_alerts()
        self.panel.show_page("details")
        self.click("▼ More")
        self.assertGreater(self.panel.scroll, 0)
        self.panel.sheet.canvas.event_generate("<MouseWheel>", delta=-120000, x=9, y=99)
        self.assertIn("▲ To the top", self.texts())
        for self.panel.sheet.scale in (1.25, 1.5, 1.75):
            self.panel.show_page("details")
            while "▼ More" in self.texts() and self.panel.scroll < 9000:
                before = self.panel.scroll
                self.click("▼ More")
                self.assertGreater(self.panel.scroll, before)
            self.assertIn("▲ To the top", self.texts())
        self.panel.sheet.scale = 1.0
        self.panel.draw()
        self.click("Remove the alert")
        self.panel.show_page("details")
        self.assertEqual(self.panel.scroll, 0)
        self.assertNotIn("▼ More", self.texts())

    def test_what_runs_is_never_left_out(self):
        for order in ('OUT="$(npm run build)"; echo "$OUT"', "a=1&&make;ls", "$out=make; ls", "a=`make`; ls", "cd x; ls"):
            shown = PREAMBLE.sub("", order)
            self.assertEqual("make" in shown or "npm" in shown, "make" in order or "npm" in order, shown)
        self.assertEqual(PREAMBLE.sub("", 'S="C:/a b"; cd "$S/x" && ls'), "ls")

    def test_a_job_that_does_not_fit_is_told_whole(self):
        order = 'cd "C:/some/folder" && npm run build -- --with a lot of things that do not fit in the strip'
        self.governor.request("heavy", order, "s", time.monotonic())
        self.panel.draw()
        self.assertTrue(any(text.startswith("npm run build") for text in self.texts()))
        self.assertTrue(any(tip[4].startswith(order) for tip in self.panel.sheet.tips))

    def test_what_each_agent_is_doing(self):
        now = time.time()
        order = "cd x && npm test"
        ticket = self.governor.request("normal", order, "a", time.monotonic())
        self.governor.observe(Sample(t=time.monotonic(), cpu=5, ram=5))
        self.governor.request("heavy", "npm run build", "a", time.monotonic())
        done = SimpleNamespace(id="e", state="done", action=None, helpers=())
        at = lambda verb, what="", ago=30: SimpleNamespace(verb=verb, what=what, since=now - ago)
        self.panel.activity = SimpleNamespace(
            told=lambda session, command: "Run the tests" if command == order else None,
            sessions=lambda: [
                SimpleNamespace(id="a", state="working", action=at("run", "Run the tests"), helpers=()),
                SimpleNamespace(id="b", state="working", action=at("edit", "views.py"), helpers=(
                    SimpleNamespace(kind="reviewer", task="Review it", action=at("read", "a.py", 200)),
                    SimpleNamespace(kind="", task="", action=None))),
                SimpleNamespace(id="c", state="asking", action=at("ask"), helpers=()), done])
        self.panel.title_of = lambda session: f"Session {session}"
        self.panel.draw()
        texts = self.texts()
        self.assertEqual(texts.count("Run the tests"), 1)  # Not once more as what it is doing.
        for text in ("Session a", "npm run build", "Session b", "Editing views.py", "Review it", "An agent", "Waiting for your answer", "30s", "3m"):
            self.assertIn(text, texts)
        self.assertNotIn("Session e", texts)
        self.assertLess(texts.index("Session a"), texts.index("Session b"))
        tips = [tip[4] for tip in self.panel.sheet.tips]
        self.assertTrue(any(order in tip for tip in tips))
        self.assertTrue(any(tip == "Review it\n\nreviewer\n\nReading a.py" for tip in tips))
        self.click("☆")
        self.assertEqual(self.governor.preferred, {"a"})
        self.governor.release(ticket, time.monotonic())

    def test_a_command_with_no_description_is_told_once_and_not_shown_if_not_held(self):
        action = SimpleNamespace(verb="run", what="", since=time.time())
        self.governor.request("normal", "cd x && npm test", "a", time.monotonic())
        self.panel.activity = SimpleNamespace(told=lambda *_: None, sessions=lambda: [
            SimpleNamespace(id=name, state="working", action=action, helpers=()) for name in "ab"])
        self.panel.draw()
        self.assertEqual([self.texts().count(text) for text in ("npm test", "Running a command")], [1, 1])

    def test_sessions_that_do_nothing_are_not_counted_as_more(self):
        for i in range(80):
            self.governor.cancel(self.governor.request("heavy", "x", str(i), time.monotonic()), 0)
        self.panel.draw()
        self.assertFalse([text for text in self.texts() if text.startswith("and ")])

    def test_agents_that_do_not_fit_are_counted(self):
        action = SimpleNamespace(verb="think", what="", since=time.time())
        for count in range(1, 60):
            self.panel.activity = SimpleNamespace(told=lambda *_: None, sessions=lambda: [
                SimpleNamespace(id=str(i), state="working", action=action, helpers=()) for i in range(count)])
            self.panel.draw()
            texts = self.texts()
            more = next((int(text.split()[1]) for text in texts if text.startswith("and ")), 0)
            self.assertEqual(texts.count("Thinking") + more, count)
            canvas = self.panel.sheet.canvas
            last = max(canvas.bbox(i)[3] for i in canvas.find_all() if canvas.type(i) == "text"
                       and canvas.itemcget(i, "text").startswith(("Thinking", "and ")))
            self.assertLessEqual(last, self.panel.sheet.px(self.panel.sheet.height() - 86))

    def test_a_session_with_nothing_queued_can_go_first(self):
        self.governor.cancel(self.governor.request("heavy", "x", "s", time.monotonic(), agent="opencode"), 0)
        self.panel.draw()
        self.click("opencode")
        self.assertEqual(self.governor.preferred, {"s"})
        self.assertIn("★", self.texts())

    def test_rows_keep_still_under_the_pointer(self):
        def names():
            return [text for text in self.texts() if text in ("chrome", "explorer")]

        before = names()
        self.panel.sheet.pointer = self.panel.sheet.canvas.bbox(next(
            i for i in self.panel.sheet.canvas.find_all() if self.panel.sheet.canvas.type(i) == "text"
            and self.panel.sheet.canvas.itemcget(i, "text") == "chrome"))[:2]
        self.sample.procs.reverse()
        self.panel.draw()
        self.assertEqual(names(), before)
        self.panel.sheet.pointer = None
        self.panel.draw()
        self.assertEqual(names(), before[::-1])

    def test_explanations(self):
        self.sample.cpu_temp = 60
        self.governor.observe(self.sample)
        self.panel.draw()
        self.click("CPU temperature")
        surface = self.panel.sheet
        self.assertIsNotNone(surface._timer)
        surface._show_tip()
        self.assertEqual(sum(text.startswith("How hot the processor") for text in self.texts()), 1)
        self.panel.draw()  # It outlives the redraw of every second.
        self.assertEqual(sum(text.startswith("How hot the processor") for text in self.texts()), 1)
        x0, y0, x1, y1 = surface.canvas.bbox("tip")
        self.assertTrue(0 <= x0 and x1 <= surface.px(252) and y1 <= surface.canvas.winfo_height())
        surface.canvas.event_generate("<Leave>")
        self.panel.root.update()
        self.assertFalse(surface.canvas.find_withtag("tip"))

    def test_priority_from_the_jobs(self):
        self.ask()
        later = self.governor.request("heavy", "npm run build", "other", time.monotonic())
        self.panel.draw()
        self.click("npm run build")
        self.assertEqual(self.governor.snapshot(time.monotonic())["waiting"][0]["ticket"], later)
        self.click("☆")
        self.assertTrue(self.governor.snapshot(time.monotonic())["waiting"][0]["preferred"])

    def test_game_mode_is_shown_and_can_be_denied(self):
        self.governor.set_mode("SomeGame", False)
        self.panel.draw()
        self.click("Playing SomeGame")
        self.assertEqual(self.settings.config["not_games"], ["somegame.exe"])

    def test_every_text_is_in_spanish(self):
        self.settings.config["language"] = "es"
        self.panel.draw()
        self.assertIn("Lo que más gasta", self.texts())
        self.panel.show_page("options")
        self.assertIn("Empezar minimizado", self.texts())

    def test_drawing_does_not_pile_up_callbacks(self):
        count = lambda: len(self.panel.sheet.canvas._tclCommands or [])
        self.panel.draw()
        before = count()
        for _ in range(20):
            self.panel.draw()
        self.assertEqual(count(), before)


if __name__ == "__main__":
    unittest.main()
