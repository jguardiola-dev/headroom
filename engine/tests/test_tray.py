"""The icon's own thread and window, with Windows' answers made up."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

import logo  # noqa: E402
import tray  # noqa: E402

BLUE = ((0, 0, 255), (0, 0, 99))


class TrayTest(unittest.TestCase):
    def open(self, answers):
        """answers: what Windows says to each call; True once they run out."""
        self.calls = []

        def tell(what, _data):
            self.calls.append(what)
            return answers.pop(0) if answers else True

        patch = mock.patch.object(tray.shell32, "Shell_NotifyIconW", tell)
        patch.start()
        self.addCleanup(patch.stop)
        icon = tray.Tray(lambda: [])
        self.addCleanup(icon.close)
        return icon

    def test_windows_takes_the_picture_at_every_size(self):
        for size in (16, 20, 24, 32):
            icon = tray.make_icon(logo.png(size, 0.5, *BLUE), size)
            self.assertTrue(icon, size)
            tray.user32.DestroyIcon(icon)

    def test_a_refused_icon_is_tried_again(self):
        icon, picture = self.open([False, False, False]), logo.png(16, 0.5, *BLUE)
        icon.show(picture, "a")  # Refused twice more.
        icon.show(picture, "a")
        icon.show(picture, "a")
        self.assertEqual(self.calls, [tray.NIM_ADD, tray.NIM_MODIFY, tray.NIM_ADD, tray.NIM_MODIFY])

    def test_only_changes_are_told_and_it_goes_away(self):
        icon, picture = self.open([]), logo.png(16, 0.5, *BLUE)
        icon.show(picture, "a")
        icon.show(picture, "a")
        icon.show(picture, "b")
        icon.close()
        self.assertEqual(self.calls, [tray.NIM_ADD, tray.NIM_MODIFY, tray.NIM_MODIFY, tray.NIM_DELETE])
        self.assertFalse(icon._thread.is_alive())


if __name__ == "__main__":
    unittest.main()
