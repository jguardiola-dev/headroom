"""Which windows are moved off the strip, and what happens when it goes."""

import sys
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from clearance import GIVE_UP_AFTER, App, Keeper  # noqa: E402

SCREEN = (2560, 0, 4480, 1080)
STRIP = 4228


class FakeWindows:
    """Windows with an 8 px invisible border at each side, unless full screen."""

    def __init__(self):
        self.rects, self.kinds, self.moves = {}, {}, []
        self.marks = []
        self.stubborn, self.mouse_down, self.exclusive = set(), False, False

    def add(self, hwnd, rect, is_full=False, can_shrink=True):
        self.rects[hwnd], self.kinds[hwnd] = rect, (is_full, can_shrink)

    def rect(self, hwnd):
        return self.rects.get(hwnd)

    def apps(self, _monitor):
        found = []
        for hwnd, rect in self.rects.items():
            is_full = self.kinds[hwnd][0] and rect == SCREEN
            if self.kinds[hwnd][0] and not is_full:
                continue  # Narrowed, it has no frame and is not full screen: the real one skips it.
            edge = 0 if self.kinds[hwnd][0] else 8
            found.append(App(hwnd, rect, (rect[0] + edge, rect[1], rect[2] - edge, rect[3]),
                             is_full, self.kinds[hwnd][1]))
        return found

    def move(self, hwnd, rect, _is_full):
        self.moves.append(hwnd)
        if hwnd not in self.stubborn:
            self.rects[hwnd] = rect

    def mark_full(self, hwnd, is_full):
        self.marks.append((hwnd, is_full))

    def is_mouse_down(self):
        return self.mouse_down

    def is_game_exclusive(self, monitor):
        return self.exclusive

    def owner(self, hwnd):
        return hwnd * 10


class KeeperTest(unittest.TestCase):
    def setUp(self):
        self.windows = FakeWindows()
        self.now = 0
        self.keeper = Keeper(self.windows, lambda: self.now)

    def keep(self, times=1):
        for _ in range(times):
            self.now += 0.3
            is_behind = self.keeper.keep_clear(SCREEN, STRIP)
        return is_behind

    def test_full_screen_is_narrowed_and_given_back(self):
        self.windows.add(1, SCREEN, is_full=True)
        self.assertFalse(self.keep(3))
        self.assertEqual(self.windows.rects[1], (2560, 0, STRIP, 1080))
        self.assertEqual(self.windows.moves, [1])
        self.keeper.give_back()
        self.assertEqual(self.windows.rects[1], SCREEN)
        self.assertEqual(self.windows.marks, [(1, True), (1, False)])

    def test_one_that_left_full_screen_is_not_put_back_in_it(self):
        self.windows.add(1, SCREEN, is_full=True)
        self.keep(3)
        self.windows.add(1, (2700, 50, 3400, 600))
        self.keep(3)
        self.keeper.give_back()
        self.assertEqual(self.windows.rects[1], (2700, 50, 3400, 600))
        self.assertEqual(self.windows.marks, [(1, True), (1, False)])

    def test_a_window_over_the_strip_moves_beside_it_and_returns(self):
        self.windows.add(1, (3692, 100, 4408, 700))
        self.keep(3)
        # Its visible edge touches the strip, and its size is the same.
        self.assertEqual(self.windows.rects[1], (3520, 100, 4236, 700))
        self.keeper.give_back()
        self.assertEqual(self.windows.rects[1], (3692, 100, 4408, 700))

    def test_one_that_windows_moved_first_returns_too(self):
        self.windows.add(1, (3692, 100, 4408, 700))
        self.keeper.note(SCREEN, STRIP)
        self.windows.rects[1] = (3520, 100, 4236, 700)
        self.keep(3)
        self.keeper.give_back()
        self.assertEqual(self.windows.rects[1], (3692, 100, 4408, 700))

    def test_one_that_corrects_its_size_after_the_move_still_returns(self):
        self.windows.add(1, (3900, 450, 4418, 697), can_shrink=False)
        self.keep(2)
        left, top, right, bottom = self.windows.rects[1]
        self.windows.rects[1] = (left, top, right + 10, bottom + 8)
        self.keep(3)
        self.assertLessEqual(self.windows.rects[1][2] - 8, STRIP)
        self.keeper.give_back()
        self.assertEqual(self.windows.rects[1], (3900, 450, 4418, 697))

    def test_full_screen_in_between_does_not_lose_the_place(self):
        self.windows.add(1, (3692, 100, 4408, 700))
        self.keep(3)
        beside = self.windows.rects[1]
        self.windows.add(1, SCREEN, is_full=True)
        self.keep(3)
        self.windows.add(1, beside)
        self.keep(3)
        self.keeper.give_back()
        self.assertEqual(self.windows.rects[1], (3692, 100, 4408, 700))

    def test_hidden_and_opened_at_once_keeps_the_place(self):
        self.windows.add(1, (3692, 100, 4408, 700))
        self.keep(3)
        beside = self.windows.rects[1]
        self.windows.stubborn.add(1)  # Slow to obey.
        self.keeper.give_back()
        self.keeper.note(SCREEN, STRIP)
        self.windows.stubborn.clear()
        self.assertEqual(self.windows.rects[1], beside)
        self.keep(3)
        self.keeper.give_back()
        self.assertEqual(self.windows.rects[1], (3692, 100, 4408, 700))

    def test_too_wide_is_narrowed_only_if_it_can_be(self):
        self.windows.add(1, (2652, 0, 4488, 900))
        self.windows.add(2, (2652, 0, 4488, 900), can_shrink=False)
        self.keep(GIVE_UP_AFTER + 3)
        self.assertEqual(self.windows.rects[1], (2552, 0, 4236, 900))
        self.assertEqual(self.windows.rects[2], (2552, 0, 4388, 900))
        self.assertEqual(self.windows.moves.count(2), GIVE_UP_AFTER)

    def test_windows_clear_of_the_strip_are_left_alone(self):
        self.windows.add(1, (2600, 0, 4236, 900))
        self.keep(3)
        self.keeper.give_back()
        self.assertEqual(self.windows.moves, [])

    def test_a_window_being_dragged_waits_for_the_mouse(self):
        self.windows.add(1, (3692, 100, 4408, 700))
        self.windows.mouse_down = True
        self.keep(GIVE_UP_AFTER + 3)
        self.assertEqual(self.windows.moves, [])
        self.windows.mouse_down = False
        self.keep()
        self.assertEqual(self.windows.moves, [1])

    def test_one_the_user_placed_since_is_not_given_back(self):
        self.windows.add(1, (3692, 100, 4408, 700))
        self.keep(2)
        self.windows.rects[1] = (2700, 50, 3400, 600)
        self.keep()
        self.keeper.give_back()
        self.assertEqual(self.windows.rects[1], (2700, 50, 3400, 600))

    def test_one_that_insists_is_left_alone_until_it_clears(self):
        self.windows.add(1, SCREEN, is_full=True)
        self.windows.stubborn.add(1)
        self.assertFalse(self.keep(20))
        self.assertEqual(len(self.windows.moves), GIVE_UP_AFTER)
        self.windows.rects[1] = (2600, 0, 3000, 900)
        self.keep(12)
        self.windows.stubborn.clear()
        self.windows.rects[1] = SCREEN
        self.keep(2)
        self.assertEqual(self.windows.rects[1], (2560, 0, STRIP, 1080))

    def test_one_that_keeps_coming_back_is_not_fought_forever(self):
        self.windows.add(1, SCREEN, is_full=True)
        for _ in range(100):
            self.keep()
            self.windows.rects[1] = SCREEN if self.windows.rects[1] != SCREEN else (2560, 0, STRIP, 1080)
        self.assertLessEqual(len(self.windows.moves), GIVE_UP_AFTER)

    def test_a_game_that_owns_the_screen_is_never_resized(self):
        self.windows.add(1, SCREEN, is_full=True)
        self.windows.exclusive = True
        self.assertTrue(self.keep(3))
        self.assertEqual(self.windows.moves, [])

    def test_the_windows_of_a_game_are_never_touched(self):
        self.keeper.game_pid = lambda: 10
        self.windows.add(1, SCREEN, is_full=True)  # Without borders: Windows does not tell it apart.
        self.assertTrue(self.keep(3))
        self.windows.add(1, (2600, 0, STRIP + 50, 900))
        self.windows.add(2, SCREEN, is_full=True)
        self.assertFalse(self.keep())
        self.assertEqual(set(self.windows.moves), {2})

    def test_a_game_moved_before_it_was_known_goes_back(self):
        self.windows.add(1, (4000, 0, STRIP + 50, 900))
        self.keep(2)
        self.assertEqual(len(self.windows.moves), 1)
        self.keeper.game_pid = lambda: 10
        self.keeper.give_back()
        self.assertEqual(self.windows.rects[1], (4000, 0, STRIP + 50, 900))

    def test_a_game_in_a_window_stays_where_the_user_puts_it(self):
        self.keeper.game_pid = lambda: 10
        self.windows.add(1, (4000, 0, STRIP + 50, 900))
        self.keeper.note(SCREEN, STRIP)
        self.keep()
        self.windows.rects[1] = (3000, 0, STRIP + 20, 900)
        self.keeper.give_back()
        self.assertEqual(self.windows.moves, [])


if __name__ == "__main__":
    unittest.main()
