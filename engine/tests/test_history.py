import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import history  # noqa: E402
from sensors import Proc, Sample  # noqa: E402

START = 6_000_000.0  # A whole minute.


class HistoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "history.json")
        self.now = START
        self.history = self.open()

    def open(self):
        return history.History(self.path, wall=lambda: self.now)

    def see(self, seconds=1, metric="cpu", value=99, pause=90, program="a.exe", game=None, amount=50):
        top = Proc(program, 1, amount, amount, amount)
        for _ in range(seconds):
            sample = Sample(t=self.now, top={"cpu": top, "gpu": top, "ram": top, "commit": top})
            setattr(sample, metric, value)
            self.history.observe(sample, {"metrics": {metric: {"value": value, "pause": pause}},
                                          "mode": {"game": game, "away": False}})
            self.now += 1

    def calm(self, seconds):
        self.see(seconds, value=10)

    def test_takes_the_path_the_engine_gives(self):
        self.path = pathlib.Path(self.path)
        self.history = self.open()
        self.see(5)
        self.history.close()
        self.assertEqual(len(self.open().peaks()), 1)

    def test_the_clock_set_back(self):
        self.see(5)
        self.now -= 7200
        self.see(70)
        self.assertEqual(len(self.history.peaks()), 2)
        self.assertEqual(len(self.open().peaks()), 2)  # Saved by itself.

    def test_needs_three_in_a_row(self):
        self.see(2)
        self.calm(1)
        self.see(2)
        self.assertEqual(self.history.peaks(), [])

    def test_starts_and_ends(self):
        self.see(1, value=91, game="Some Game")
        self.see(1, value=97)
        self.see(1, value=92)
        self.assertEqual(self.history.peaks(), [{"metric": "cpu", "peak": 97, "start": START, "end": None,
                                                 "program": "a.exe", "game": "Some Game"}])
        self.calm(9)
        self.assertIsNone(self.history.peaks()[0]["end"])
        self.calm(2)
        self.assertEqual(self.history.peaks()[0]["end"], START + 2)

    def test_full_cpu_and_gpu_count_over_a_higher_limit(self):
        self.see(3, value=95, pause=100)
        self.see(3, metric="gpu", value=96, pause=100)
        self.see(3, metric="ram", value=96, pause=100)
        self.assertEqual(sorted(p["metric"] for p in self.history.peaks()), ["cpu", "gpu"])

    def test_blames_the_largest_total(self):
        self.see(3, program="short.exe", amount=80)
        self.see(5, program="long.exe", amount=60)
        self.assertEqual(self.history.peaks()[0]["program"], "long.exe")

    def test_blame_by_metric(self):
        top = {"cpu": Proc("c.exe", 1, 9, 0), "gpu": Proc("g.exe", 1, 0, 0, 9), "ram": Proc("r.exe", 1, 0, 9),
               "commit": Proc("p.exe", 1, 0, 0, 0, 9)}
        state = {"metrics": {name: {"value": 99, "pause": 90} for name in history.PEAK_METRICS}}
        for _ in range(3):
            self.history.observe(Sample(t=0, top=top), state)
            self.now += 1
        self.assertEqual({p["metric"]: p["program"] for p in self.history.peaks()},
                         {"cpu": "c.exe", "cpu_temp": "c.exe", "gpu": "g.exe", "gpu_temp": "g.exe",
                          "vram": "g.exe", "ram": "r.exe", "commit": "p.exe"})

    def test_close_peaks_merge_and_far_ones_do_not(self):
        self.see(3)
        self.calm(40)
        self.see(3, value=100)
        self.assertEqual([(p["start"], p["peak"], p["end"]) for p in self.history.peaks()],
                         [(START, 100, None)])
        self.calm(80)
        self.see(3)
        self.assertEqual([p["start"] for p in self.history.peaks()], [START + 126, START])

    def test_line(self):
        self.see(1, value=10)
        self.see(1, value=40)
        self.now = START + 125
        self.see(1, value=20)
        self.assertEqual(self.history.line("cpu", 4), [None, 40, None, 20])
        self.assertEqual(self.history.line("gpu", 2), [None, None])

    def test_keeps_a_day_and_300(self):
        for _ in range(history.MAX_PEAKS + 2):
            self.see(3)
            self.now += 70
            self.calm(1)
        self.assertEqual(len(self.history.peaks()), history.MAX_PEAKS)
        self.now += history.KEEP_S + 60
        self.calm(1)
        self.assertEqual(self.history.peaks(), [])
        self.assertEqual(len(self.history._minutes), 1)

    def test_saves_once_a_minute_and_on_close(self):
        self.see(59)
        self.assertFalse(os.path.exists(self.path))
        self.see(2)
        self.assertTrue(os.path.exists(self.path))
        with mock.patch.object(self.history, "_save") as save:
            self.see(30)
        save.assert_not_called()
        self.history.close()
        self.assertEqual([name for name in os.listdir(os.path.dirname(self.path)) if name.endswith(".tmp")], [])

    def test_restart(self):
        self.see(5)
        self.history.close()
        self.now += 3600
        again = self.open()
        self.assertEqual(again.peaks()[0]["end"], START + 5)
        line = again.line("cpu", 61)
        self.assertEqual((line[0], set(line[1:])), (99, {None}))
        with open(self.path, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(set(data), {"saved", "peaks", "minutes"})

    def test_merges_with_a_peak_from_before_a_restart(self):
        self.see(3)
        self.history.close()
        self.now += 5
        self.history = self.open()
        self.see(3, program="b.exe")
        self.assertEqual([(p["start"], p["end"], p["program"]) for p in self.history.peaks()],
                         [(START, None, "b.exe")])

    def test_broken_file_starts_empty(self):
        for text in ("{nope", "[]", '{"saved": 1, "peaks": [{}], "minutes": {}}',
                     '{"saved": 1, "peaks": [], "minutes": {"x": {}}}'):
            with open(self.path, "w", encoding="utf-8") as handle:
                handle.write(text)
            self.assertEqual(self.open().peaks(), [], text)

    def test_a_failed_save_is_not_an_error(self):
        with mock.patch.object(history.os, "replace", side_effect=OSError):
            self.see(61)
            self.history.close()

    def test_copies_and_reading_while_writing(self):
        self.see(3)
        self.history.peaks()[0]["program"] = "changed"
        self.assertEqual(self.history.peaks()[0]["program"], "a.exe")
        reader = threading.Thread(target=lambda: [(self.history.peaks(), self.history.line("cpu", 60))
                                                  for _ in range(200)])
        reader.start()
        self.see(200)
        reader.join()


if __name__ == "__main__":
    unittest.main()
