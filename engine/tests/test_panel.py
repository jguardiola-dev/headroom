"""Opens the real panel for a moment and clicks it."""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from alerts import Alerts  # noqa: E402
from autolimit import AutoLimit  # noqa: E402
from governor import Governor  # noqa: E402
from limiter import Limiter  # noqa: E402
from panel import Panel, make_dpi_aware  # noqa: E402
from sensors import Proc, Sample  # noqa: E402
from settings import Settings  # noqa: E402


class NoProcesses:
    def processes(self):
        return []

    def now(self):
        return 0


class PanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        make_dpi_aware()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Settings(Path(folder.name))
        self.settings.config["alert_wait_s"] = 0
        self.governor = Governor(self.settings.config)
        self.sample = Sample(t=time.monotonic(), cpu=99, ram=50, procs=[
            Proc("chrome.exe", 31, 60.0, 4000.0), Proc("explorer.exe", 1, 5.0, 300.0)])
        self.governor.observe(self.sample)
        self.limiter = Limiter(NoProcesses())
        alerts = Alerts(self.settings.config, lambda name: self.limiter.can_limit(name) and not self.limiter.share(name))
        self.panel = Panel(self.governor, threading.RLock(), lambda: self.sample, time.monotonic,
                           self.settings, self.limiter, alerts, dock=False,
                           auto_limit=AutoLimit(self.settings.config, self.limiter))
        self.addCleanup(self.panel.root.destroy)
        self.panel.place()
        self.panel.root.update()
        self.panel.draw()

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
        poll = self.ask()
        self.assertEqual(poll(), "queued")
        self.click("Let the next one through")
        self.assertEqual(poll(), "granted")
        self.click("Pause new work")
        self.assertEqual(self.status(), "manual")
        self.click("Resume new work")
        self.assertEqual(self.status(), "holding")
        self.click("✕")
        self.assertTrue(self.panel.quit_event.is_set())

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

    def test_minimized_leaves_only_the_taskbar_button(self):
        self.click("–")
        self.panel.root.update()
        self.assertEqual(self.panel.root.state(), "withdrawn")
        self.assertEqual(self.panel.button.window.state(), "iconic")
        self.assertIs(Settings(self.settings.state_path.parent).state["minimized"], True)
        self.panel.button.window.deiconify()  # What pressing its button does.
        self.panel.root.update()
        self.assertFalse(self.panel.is_minimized)
        self.assertEqual((self.panel.root.state(), self.panel.button.window.state()), ("normal", "iconic"))

    def test_an_alert_stays_inside_the_strip(self):
        poll = self.ask()
        poll()
        windows = len(self.panel.root.winfo_children())
        self.panel.check_alerts()
        self.panel.draw()
        self.assertIn("1 job is waiting", self.texts())
        self.assertEqual(len(self.panel.root.winfo_children()), windows)
        self.assertEqual(self.panel.button.window.title(), "Headroom: 1 waiting")
        self.click("Limit chrome")
        self.assertEqual(self.limiter.share("chrome.exe"), 0.5)
        self.assertNotIn("1 job is waiting", self.texts())

    def test_options(self):
        self.click("⚙")
        self.click("Sound when")
        self.click("Always visible")
        self.click("Start minimized")
        config = self.settings.config
        self.assertEqual((config["alert_sound"], config["always_visible"], config["start_minimized"]),
                         (False, False, True))
        self.click("−")  # The first one is how long to wait before telling.
        again = Settings(self.settings.state_path.parent).config
        self.assertEqual((again["alert_sound"], again["alert_wait_s"]), (False, 30))
        self.assertFalse(any(text.startswith("Start with") for text in self.texts()))
        self.assertNotIn("explorer", self.texts())  # Windows' own are not offered.
        self.click("chrome")
        self.assertEqual(config["auto_limit"], ["chrome.exe"])
        self.click("chrome")
        self.assertEqual(Settings(self.settings.state_path.parent).config["auto_limit"], [])
        self.click("Restore")
        self.assertEqual((config["alert_sound"], config["alert_wait_s"]), (True, 60))
        self.click("Done")
        self.assertIn("Headroom", self.texts())

    def test_drawing_does_not_pile_up_callbacks(self):
        count = lambda: len(self.panel.sheet.canvas._tclCommands or [])
        self.panel.draw()
        before = count()
        for _ in range(20):
            self.panel.draw()
        self.assertEqual(count(), before)


if __name__ == "__main__":
    unittest.main()
