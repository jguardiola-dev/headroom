"""Telling that a game is on, and that the user is away."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from presence import Presence, Windows, seconds_since  # noqa: E402

GAME = r"D:\Games\Orchard\Orchard.exe"
EDITOR = r"C:\Tools\editor.exe"


class FakePC:
    def __init__(self):
        self.front, self.idle, self.busy, self.known = None, 0, False, set()
        self.alive, self.reads, self.watching = set(), 0, False

    def show(self, path, pid=10):
        self.front = (pid, pid * 100, path)
        self.alive.add((pid, pid * 100))

    def foreground(self):
        return self.front

    def is_alive(self, pid, created):
        return (pid, created) in self.alive

    def idle_s(self):
        return self.idle

    def is_busy(self):
        return self.busy

    def is_watching(self):
        return self.watching

    def known_games(self):
        self.reads += 1
        return set(self.known)


class PresenceTest(unittest.TestCase):
    def setUp(self):
        self.pc = FakePC()
        self.config = {"game_mode": True, "away_boost": True, "away_after_s": 600, "game_linger_s": 300,
                       "games": [], "not_games": []}
        self.presence = Presence(self.config, self.pc)

    def test_what_counts_as_a_game(self):
        self.pc.known = {GAME.lower()}
        for path in (GAME, r"E:\SteamLibrary\steamapps\common\Kite\kite.exe", r"C:\Program Files\Epic Games\Kite\k.exe",
                     r"C:\XboxGames\Kite\Content\k.exe", "C:/GOG Galaxy/Games/Kite/k.exe"):
            self.assertTrue(self.presence.is_game(path), path)
        for path in (EDITOR, r"C:\Program Files\Epic Games\Launcher\Portal\tool.exe",
                     r"E:\steamapps\common\wallpaper_engine\wallpaper64.exe", r"E:\steamapps\common\x\chrome.exe"):
            self.assertFalse(self.presence.is_game(path), path)

    def test_the_users_lists_come_first(self):
        self.config.update(games=["editor.exe", "code.exe"], not_games=["orchard.exe"])
        self.pc.known = {GAME.lower()}
        self.assertTrue(self.presence.is_game(EDITOR))
        self.assertTrue(self.presence.is_game(r"C:\x\Code.exe"))
        self.assertFalse(self.presence.is_game(GAME))

    def test_a_game_stays_on_for_a_while_behind_other_windows(self):
        self.pc.known = {GAME.lower()}
        self.pc.show(GAME)
        self.assertEqual(self.presence.update(0), ("Orchard", False))
        self.assertEqual(self.presence.game_pid, 10)
        self.pc.show(EDITOR, 20)
        self.assertEqual(self.presence.update(300), ("Orchard", False))
        self.assertEqual(self.presence.update(301), (None, False))
        self.assertIsNone(self.presence.game_pid)

    def test_a_closed_game_is_over_at_once(self):
        self.pc.known = {GAME.lower()}
        self.pc.show(GAME)
        self.presence.update(0)
        self.pc.alive.clear()
        self.pc.front = None
        self.assertEqual(self.presence.update(1), (None, False))

    def test_taken_off_the_games_it_is_over(self):
        self.pc.known = {GAME.lower()}
        self.pc.show(GAME)
        self.presence.update(0)
        self.config["not_games"] = ["orchard.exe"]
        self.assertEqual(self.presence.update(1), (None, False))

    def test_windows_list_is_read_once_a_minute(self):
        self.pc.show(GAME)
        self.assertIsNone(self.presence.update(0)[0])
        self.pc.known = {GAME.lower()}
        self.assertIsNone(self.presence.update(59)[0])
        self.assertEqual(self.presence.update(60)[0], "Orchard")
        self.assertEqual(self.pc.reads, 2)

    def test_places_beside_the_games_and_versions_in_folders(self):
        self.pc.known = {r"d:\hots\versions\base94786\hots_x64.exe"}
        self.assertTrue(self.presence.is_game(r"D:\Hots\Versions\Base95000\Hots_x64.exe"))
        self.assertTrue(self.presence.is_game(r"C:\GOG Games\Kite\k.exe"))
        self.assertTrue(self.presence.is_game(r"C:\Riot Games\Kite\k.exe"))
        self.assertFalse(self.presence.is_game(r"C:\Riot Games\Riot Client\ux.exe"))
        self.assertFalse(self.presence.is_game(r"C:\Program Files\Epic Games\Epic Online Services\x.exe"))

    def test_a_game_left_open(self):
        self.pc.known = {GAME.lower()}
        self.pc.show(GAME)
        self.presence.update(0)
        self.pc.show(EDITOR, 11)
        self.assertEqual(self.presence.update(301), (None, False))
        self.assertTrue(self.presence.is_open)
        self.assertEqual((self.presence.game_pid, self.presence.open_pid), (None, 10))
        self.pc.alive.clear()
        self.presence.update(302)
        self.assertFalse(self.presence.is_open)
        self.assertIsNone(self.presence.open_pid)

    def test_away(self):
        self.pc.idle = 599
        self.assertEqual(self.presence.update(0), (None, False))
        self.pc.idle = 600
        self.assertEqual(self.presence.update(1), (None, True))
        self.pc.busy = True  # A film is on.
        self.assertEqual(self.presence.update(2), (None, False))
        self.pc.busy = False
        self.assertEqual(self.presence.update(601), (None, False))  # It has only just ended.
        self.assertEqual(self.presence.update(602), (None, True))
        self.config["away_boost"] = False
        self.assertEqual(self.presence.update(603), (None, False))

    def test_watching_a_stream_is_not_being_away(self):
        self.pc.idle, self.pc.watching = 9000, True
        for t in (0, 700, 5000):
            self.assertEqual(self.presence.update(t), (None, False))
        self.pc.watching = False
        self.assertEqual(self.presence.update(5599), (None, False))
        self.assertEqual(self.presence.update(5600), (None, True))

    def test_a_game_is_not_being_away_even_with_game_mode_off(self):
        self.pc.known, self.pc.idle = {GAME.lower()}, 900
        self.pc.show(GAME)
        self.assertEqual(self.presence.update(0), ("Orchard", False))
        self.config["game_mode"] = False
        self.assertEqual(self.presence.update(1), (None, False))
        self.assertIsNone(self.presence.game_pid)

    def test_ticks_that_start_again(self):
        self.assertEqual(seconds_since(5000, 2000), 3)
        self.assertEqual(seconds_since(1000, 0xFFFFFFFF - 999), 2)

    def test_reading_this_pc(self):
        """Only types: what is in front and which games there are stay here."""
        windows = Windows()
        front = windows.foreground()
        if front:
            self.assertTrue(windows.is_alive(front[0], front[1]))
            self.assertFalse(windows.is_alive(front[0], front[1] + 1))
        self.assertGreaterEqual(windows.idle_s(), 0)
        self.assertIsInstance(windows.is_busy(), bool)
        self.assertIsInstance(windows.is_watching(), bool)
        self.assertTrue(all(isinstance(pid, int) for pid in windows.shown()))
        self.assertTrue(all(isinstance(path, str) and path == path.lower() for path in windows.known_games()))


if __name__ == "__main__":
    unittest.main()
