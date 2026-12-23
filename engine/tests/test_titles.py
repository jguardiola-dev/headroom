import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import titles  # noqa: E402


class TitlesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "s.jsonl")
        self.now = 1000.0
        self.titles = titles.Titles(clock=lambda: self.now)

    def write(self, *lines, path=None, mode="w"):
        with open(path or self.path, mode, encoding="utf-8") as handle:
            for line in lines:
                handle.write((line if isinstance(line, str) else json.dumps(line)) + "\n")

    def name(self, folder=r"C:\work\demo"):
        return self.titles.name("s1", self.path, folder)

    def test_the_last_title_wins(self):
        self.write({"type": "custom-title", "customTitle": "old"},
                   {"type": "ai-title", "aiTitle": "Añadir panel"},
                   {"type": "user", "message": "an ai-title is mentioned"},
                   '{"type": "custom-title", "customTi')
        self.assertEqual(self.name(), "Añadir panel")

    def test_rereads_once_a_minute_and_keeps_a_title_pushed_out(self):
        self.write({"type": "custom-title", "customTitle": "first"})
        self.assertEqual(self.name(), "first")
        self.write({"type": "custom-title", "customTitle": "second"})
        self.now += 59
        self.assertEqual(self.name(), "first")
        self.now += 1
        self.assertEqual(self.name(), "second")
        self.write("x" * titles.TAIL_BYTES, mode="a")
        self.now += 60
        self.assertEqual(self.name(), "second")

    def test_the_session_alone_is_enough_afterwards(self):
        self.write({"type": "user"})
        self.name()
        self.assertEqual(self.titles.name("s1"), "demo")
        self.write({"type": "ai-title", "aiTitle": "new"})
        self.now += 60
        self.assertEqual(self.titles.name("s1"), "new")

    def test_only_the_tail_is_read(self):
        self.write({"type": "ai-title", "aiTitle": "far back"}, "x" * titles.TAIL_BYTES)
        self.assertEqual(self.name(), "demo")

    def test_folder_fallback(self):
        for folder, wanted in ((r"C:\work\demo" + "\\", "demo"), ("/home/x/demo/", "demo"),
                               (None, ""), ("", "")):
            self.assertEqual(self.titles.name(f"f{folder}", None, folder), wanted, folder)

    def test_never_raises(self):
        self.assertEqual(self.name(), "demo")  # Not there.
        self.write('{"type": "ai-title", "aiTitle": 5}', "[1, \"a-title\"]", '{"type": "x-title"}')
        self.now += 60
        self.assertEqual(self.name(), "demo")
        self.assertEqual(self.titles.name("s2", os.path.dirname(self.path), None), "")
        self.assertEqual(self.titles.name(["not hashable"], self.path), "")

    def test_only_jsonl_files(self):
        other = self.path[:-1]
        self.write({"type": "ai-title", "aiTitle": "no"}, path=other)
        with mock.patch.object(titles, "read_title") as reading:
            self.assertEqual(self.titles.name("s", other, "demo"), "demo")
        reading.assert_not_called()

    def test_several_threads(self):
        self.write({"type": "ai-title", "aiTitle": "shared"})
        results = []
        with mock.patch.object(titles, "read_title", wraps=titles.read_title) as reading:
            threads = [threading.Thread(target=lambda: results.append(self.name())) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(reading.call_count, 1)
        self.assertEqual(self.name(), "shared")
        self.assertTrue(set(results) <= {"shared", "demo"})


if __name__ == "__main__":
    unittest.main()
