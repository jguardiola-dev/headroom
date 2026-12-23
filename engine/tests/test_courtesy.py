"""Making agents' work yield to a game, and giving it all back."""

import ctypes
import json
import os
import subprocess
import sys
import unittest
from ctypes import wintypes as w
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from courtesy import IDLE_PRIORITY as IDLE, NORMAL_PRIORITY as NORMAL, SECOND, Courtesy, Windows, last_quarter  # noqa: E402

BELOW = 0x4000


class FakeWindows:
    def __init__(self):
        self.rows = {}  # pid -> [parent, exe, created, priority, CPU sets]
        self.clock, self.boot, self.closed = 5000, 0, set()
        self.add(1, 0, "claude.exe", 100)
        self.add(10, 1, "node.exe", 1000)
        self.add(11, 10, "esbuild.exe", 1100, BELOW)

    def add(self, pid, parent, exe, created, priority=NORMAL):
        self.rows[pid] = [parent, exe, created, priority, []]

    def now(self):
        return self.clock

    def booted(self):
        return self.boot

    def processes(self):
        return [(pid, row[0], row[1]) for pid, row in self.rows.items()]

    def priority(self, pid):
        if pid in self.closed or pid not in self.rows:
            return None
        return self.rows[pid][2], self.rows[pid][3]

    def set_priority(self, pid, priority):
        self.rows[pid][3] = priority
        return True

    def cpu_sets(self):
        return list(range(256, 272))

    def set_cpu_sets(self, pid, ids):
        self.rows[pid][4] = ids
        return True

    def now_has(self, *pids):
        return [(self.rows[pid][3], len(self.rows[pid][4])) for pid in pids]


class CourtesyTest(unittest.TestCase):
    def setUp(self):
        self.windows = FakeWindows()
        self.saved = None
        self.courtesy = Courtesy(self.windows, self.keep)

    def keep(self, state):
        self.saved = json.loads(json.dumps(state))

    def test_the_last_quarter_at_least_two(self):
        self.assertEqual(last_quarter(list(range(16))), [12, 13, 14, 15])
        self.assertEqual(last_quarter(list(range(4))), [2, 3])
        self.assertEqual(last_quarter([7]), [7])

    def test_yields_and_gives_back(self):
        self.courtesy.apply({10, 11})
        self.assertEqual(self.windows.now_has(10, 11, 1), [(IDLE, 4), (IDLE, 4), (NORMAL, 0)])
        self.courtesy.lift()
        self.assertEqual(self.windows.now_has(10, 11), [(NORMAL, 0), (BELOW, 0)])
        self.assertEqual(self.saved, {"since": None, "levels": [], "touched": []})

    def test_a_step_below_normal_and_back_from_a_game(self):
        self.windows.add(12, 10, "own.exe", 1200, IDLE)
        self.courtesy.apply({10, 11, 12}, BELOW)
        self.assertEqual(self.windows.now_has(10, 11, 12), [(BELOW, 0), (BELOW, 0), (IDLE, 0)])
        self.windows.add(13, 10, "tool.exe", 6000, BELOW)  # Born from one that was lowered.
        self.windows.clock = 7000
        self.courtesy.apply({10, 11, 12, 13}, IDLE)
        self.assertEqual(self.windows.now_has(10, 11, 12, 13), [(IDLE, 4)] * 4)
        self.courtesy.apply({10, 11, 12, 13}, BELOW)
        self.assertEqual(self.windows.now_has(10, 11, 12, 13), [(BELOW, 0), (BELOW, 0), (IDLE, 0), (BELOW, 0)])
        self.courtesy.lift()
        self.assertEqual(self.windows.now_has(10, 11, 12, 13), [(NORMAL, 0), (BELOW, 0), (IDLE, 0), (NORMAL, 0)])

    def test_a_game_born_lowered_is_raised(self):
        self.courtesy.apply({10})
        self.windows.add(12, 10, "game.exe", 6000, IDLE)
        self.windows.add(13, 1, "own.exe", 6000, IDLE)
        self.courtesy.apply({10}, IDLE, {12, 13, 99})
        self.assertEqual(self.windows.now_has(10, 12, 13), [(IDLE, 4), (NORMAL, 0), (IDLE, 0)])
        self.courtesy.lift()
        self.assertEqual(self.windows.now_has(12), [(NORMAL, 0)])

    def test_what_an_agent_opens_for_the_user_is_raised_once(self):
        self.courtesy.apply({10}, BELOW)
        self.windows.clock = 7000
        self.windows.add(20, 99, "chrome.exe", 6000, BELOW)  # `start http://...`: its shell came and went.
        self.windows.add(21, 20, "chrome.exe", 6001, BELOW)
        self.windows.add(22, 10, "explorer.exe", 6002, BELOW)
        self.windows.add(23, 10, "codex.exe", 6003, BELOW)
        self.windows.add(24, 98, "obs.exe", 6004, BELOW)
        self.windows.add(25, 97, "updater.exe", 6005, IDLE)  # Nobody knows whose: left as it is.
        self.courtesy.apply({10}, BELOW)
        self.assertEqual([self.windows.rows[pid][3] for pid in range(20, 26)], [NORMAL] * 4 + [BELOW, IDLE])
        self.courtesy.apply({10}, BELOW, {24})  # Its window has come up.
        self.assertEqual(self.windows.rows[24][3], NORMAL)
        self.windows.rows[21][3] = IDLE  # Its own doing, as browsers do with what is not in sight.
        self.windows.add(26, 20, "chrome.exe", 8000, IDLE)
        self.courtesy.apply({10}, BELOW, {21, 24})
        self.assertEqual([self.windows.rows[pid][3] for pid in (21, 26)], [IDLE] * 2)
        self.courtesy.lift()
        self.assertEqual([self.windows.rows[pid][3] for pid in (10, 21, 25, 26)], [NORMAL, IDLE, IDLE, IDLE])

    def test_a_new_one_is_noted_at_once(self):
        self.courtesy.apply({10}, BELOW)
        self.courtesy.apply({10, 11}, BELOW)
        self.assertEqual([row[0] for row in self.saved["touched"]], [10, 11])

    def test_weeks_of_use_do_not_pile_up(self):
        for pid in range(1000, 1000 + 500):
            self.windows.add(pid, 10, "tool.exe", 6000 + pid)
            self.courtesy.apply({10, pid}, BELOW)
            del self.windows.rows[pid]
        self.assertLessEqual(len(self.courtesy.known), 2)

    def test_one_no_longer_asked_for_is_given_back(self):
        self.courtesy.apply({10, 11})
        self.courtesy.apply({10})
        self.assertEqual(self.windows.now_has(10, 11), [(IDLE, 4), (BELOW, 0)])

    def test_a_child_born_idle_gets_what_its_parent_had(self):
        self.courtesy.apply({11})
        self.windows.add(12, 11, "tool.exe", 6000, IDLE)
        self.courtesy.apply({11, 12})
        self.courtesy.lift()
        self.assertEqual(self.windows.now_has(11, 12), [(BELOW, 0), (BELOW, 0)])

    def test_a_child_never_asked_for_is_freed_at_the_end(self):
        self.courtesy.apply({11})
        self.windows.add(12, 11, "codex.exe", 6000, IDLE)
        self.windows.add(13, 12, "tool.exe", 6100, IDLE)
        self.courtesy.apply({11, 13})  # An agent under a tool is not asked for; its work is.
        del self.windows.rows[11]
        self.courtesy.lift()
        self.assertEqual(self.windows.now_has(12, 13), [(BELOW, 0), (BELOW, 0)])

    def test_one_whose_parent_came_and_went_unseen(self):
        self.courtesy.apply({10})
        self.windows.add(21, 20, "ping.exe", 6000, IDLE)
        self.courtesy.apply({10, 21})
        self.courtesy.lift()
        self.assertEqual(self.windows.now_has(21), [(NORMAL, 0)])

    def test_idle_on_its_own_stays_so(self):
        self.windows.rows[10][3] = IDLE
        self.windows.add(30, 1, "indexer.exe", 6000, IDLE)  # Born later, of a parent we never touched.
        self.courtesy.apply({10, 30})
        self.windows.add(12, 10, "tool.exe", 6000, IDLE)
        self.courtesy.lift()
        self.assertEqual([self.windows.rows[pid][3] for pid in (10, 30, 12)], [IDLE] * 3)

    def test_the_protected_and_this_process_are_left_alone(self):
        self.windows.add(40, 10, "explorer.exe", 1200)
        self.windows.add(os.getpid(), 10, "python.exe", 1300)
        self.courtesy.apply({40, os.getpid(), 999})
        self.assertEqual(self.windows.now_has(40, os.getpid()), [(NORMAL, 0)] * 2)

    def test_refusal_is_skipped(self):
        self.windows.closed.add(10)
        self.courtesy.apply({10, 11})
        self.assertEqual(self.windows.now_has(10, 11), [(NORMAL, 0), (IDLE, 4)])

    def test_a_reused_id_is_left_alone(self):
        self.courtesy.apply({10})
        self.windows.add(10, 1, "other.exe", 9000, IDLE)
        self.windows.add(50, 10, "child.exe", 9100, IDLE)
        self.courtesy.lift()
        self.assertEqual([self.windows.rows[pid][3] for pid in (10, 50)], [IDLE] * 2)

    def later(self, seconds=10):
        self.windows.clock += seconds * SECOND
        return self.windows.clock

    def test_an_id_used_again_is_not_what_it_was(self):
        self.windows.add(50, 10, "git.exe", 1200)
        self.courtesy.apply({10, 50}, BELOW)
        del self.windows.rows[50]
        self.later()
        self.courtesy.apply({10}, BELOW)
        self.windows.add(50, 1, "encoder.exe", self.later())  # The user's, with the same id.
        self.windows.add(51, 50, "worker.exe", self.later(1), BELOW)
        self.windows.add(52, 50, "worker.exe", self.later(1), IDLE)
        self.courtesy.apply({10}, BELOW, {50, 51})
        del self.windows.rows[50]
        self.courtesy.apply({10}, BELOW, {51, 52})
        self.courtesy.lift()
        self.assertEqual([self.windows.rows[pid][3] for pid in (51, 52)], [BELOW, IDLE])

    def test_an_id_used_again_at_once(self):
        self.windows.add(50, 10, "git.exe", 1200)
        self.courtesy.apply({10, 50}, BELOW)
        self.windows.add(50, 1, "encoder.exe", self.later(1))
        self.windows.add(51, 50, "worker.exe", self.later(1), BELOW)
        self.courtesy.apply({10}, BELOW)
        self.assertEqual(self.windows.rows[51][3], BELOW)

    def test_nice_is_kept(self):
        self.courtesy.apply({10}, BELOW)
        self.windows.add(12, 10, "make.exe", self.later(), IDLE)  # nice -n 19: below what it was born with.
        self.windows.add(13, 99, "make.exe", self.later(), IDLE)
        self.courtesy.apply({10, 12, 13}, BELOW)
        self.assertEqual([self.windows.rows[pid][3] for pid in (12, 13)], [IDLE] * 2)
        self.courtesy.lift()
        self.assertEqual([self.windows.rows[pid][3] for pid in (12, 13)], [IDLE] * 2)

    def test_what_it_chooses_later_is_its_own(self):
        self.courtesy.apply({10, 11}, BELOW)
        self.windows.rows[10][3] = IDLE
        self.courtesy.apply({10, 11}, BELOW)
        self.assertEqual(self.windows.rows[10][3], IDLE)
        self.windows.rows[11][3] = IDLE  # Not seen before the end.
        self.courtesy.lift()
        self.assertEqual([self.windows.rows[pid][3] for pid in (10, 11)], [IDLE] * 2)

    def test_what_one_given_back_starts_is_its_own(self):
        self.courtesy.apply({10}, BELOW)
        self.later()
        self.courtesy.apply(set(), BELOW, {10})  # Its window has come up.
        self.windows.add(12, 10, "node.exe", self.later(), BELOW)
        self.courtesy.apply(set(), BELOW, {10})
        self.courtesy.lift()
        self.assertEqual(self.windows.rows[12][3], BELOW)

    def test_after_a_crash_only_what_was_born_lowered_is_raised(self):
        self.courtesy.apply({10}, BELOW)
        self.windows.add(20, 10, "chrome.exe", self.later(), BELOW)
        self.courtesy.apply({10}, BELOW)
        self.windows.add(21, 20, "chrome.exe", self.later(), IDLE)
        self.windows.add(22, 10, "tool.exe", self.later(), BELOW)
        Courtesy(self.windows, self.keep, self.saved)
        self.assertEqual([self.windows.rows[pid][3] for pid in (10, 20, 21, 22)], [NORMAL, NORMAL, IDLE, NORMAL])

    def test_a_crash_during_a_game(self):
        self.courtesy.apply({10}, BELOW)
        self.later(1)
        self.courtesy.apply({10}, IDLE)
        Courtesy(self.windows, self.keep, self.saved)
        self.assertEqual(self.windows.now_has(10), [(NORMAL, 0)])

    def test_one_born_right_before_the_end(self):
        self.courtesy.apply({10}, BELOW)
        self.windows.add(20, 99, "updater.exe", self.later(), BELOW)
        self.later()
        self.courtesy.apply({10}, BELOW)
        self.windows.add(21, 98, "sleep.exe", self.windows.clock, BELOW)  # Its shell has gone already.
        self.courtesy.lift()
        self.assertEqual([self.windows.rows[pid][3] for pid in (20, 21)], [NORMAL] * 2)

    def test_what_an_agent_leaves_loose_yields_too(self):
        self.courtesy.apply({10}, IDLE)
        self.windows.add(20, 99, "node.exe", self.later(), IDLE)  # `(node server &)`
        self.windows.add(21, 98, "own.exe", self.windows.clock, BELOW)  # Not born from these: they were idle.
        self.later(1)
        self.courtesy.apply({10}, IDLE)
        self.windows.add(22, 20, "tool.exe", self.later(1), IDLE)
        self.later(1)
        self.courtesy.apply({10}, IDLE)
        self.later(1)
        self.courtesy.apply({10}, BELOW)
        self.assertEqual(self.windows.now_has(20, 21, 22), [(BELOW, 0)] * 3)
        self.courtesy.apply({10}, BELOW, {20})  # It opens a window.
        self.assertEqual(self.windows.now_has(20, 22), [(NORMAL, 0), (BELOW, 0)])
        Courtesy(self.windows, self.keep, self.saved)  # As after a crash.
        self.assertEqual(self.windows.now_has(10, 20, 21, 22), [(NORMAL, 0), (NORMAL, 0), (BELOW, 0), (NORMAL, 0)])

    def test_a_parent_that_ends_while_it_is_looked_at(self):
        self.courtesy.apply({10}, BELOW)
        self.windows.add(30, 1, "bash.exe", self.later(), BELOW)
        self.windows.add(20, 30, "node.exe", self.windows.clock, BELOW)
        self.windows.closed.add(30)
        self.courtesy.apply({10, 20}, BELOW)
        del self.windows.rows[30]
        self.courtesy.lift()
        self.assertEqual(self.windows.rows[20][3], NORMAL)

    def look(self, pids=(10,), level=BELOW, spared=()):
        self.later(1)
        self.courtesy.apply(set(pids), level, set(spared))

    def of(self, *pids):
        return [self.windows.rows[pid][3] for pid in pids]

    def test_what_a_lowered_program_of_the_user_starts_is_not_work(self):
        self.look()
        self.windows.add(20, 99, "sync.exe", self.later(1))
        self.look()
        self.windows.rows[20][3] = BELOW  # Its own doing.
        self.look()
        self.windows.add(21, 20, "worker.exe", self.later(1), BELOW)
        self.look()
        self.windows.add(22, 20, "worker.exe", self.later(1), BELOW)
        del self.windows.rows[20]  # Gone before the next look, but seen before.
        self.look()
        self.look(level=IDLE)
        self.look()
        self.assertEqual(self.of(21, 22), [BELOW] * 2)
        self.courtesy.lift()
        self.assertEqual(self.of(21, 22), [BELOW] * 2)

    def test_with_nothing_lowered_a_loose_one_is_not_work(self):
        self.look()
        self.look(())
        self.windows.add(20, 99, "chrome.exe", self.later(60), BELOW)
        self.windows.add(21, 99, "own.exe", self.windows.clock, BELOW)
        self.look(())
        self.look(level=IDLE)
        self.assertEqual(self.of(10, 20, 21), [IDLE, BELOW, BELOW])

    def test_a_program_opened_for_the_user_is_let_go_with_its_helpers(self):
        self.look()
        self.windows.add(20, 99, "discord.exe", self.later(1), BELOW)
        self.windows.add(21, 20, "discord.exe", self.windows.clock + 1, BELOW)
        self.windows.add(22, 21, "discord.exe", self.windows.clock + 2, BELOW)
        self.look()
        self.look()
        self.assertEqual(self.of(20, 21, 22), [BELOW] * 3)
        self.look(spared=[20])
        self.assertEqual(self.of(20, 21, 22), [NORMAL] * 3)
        self.look(level=IDLE)  # In the tray, with a game on.
        self.assertEqual(self.windows.now_has(20, 21, 22), [(NORMAL, 0)] * 3)

    def test_nice_right_after_its_shell_starts(self):
        self.look()
        self.windows.add(20, 10, "bash.exe", self.later(1))
        self.windows.add(21, 20, "make.exe", self.later(1) - SECOND // 2, BELOW)
        self.look([10, 20, 21])
        self.courtesy.lift()
        self.assertEqual(self.of(20, 21), [NORMAL, BELOW])

    def test_what_is_above_normal_is_not_handed_down(self):
        self.windows.rows[10][3] = 0x80
        self.look()
        self.windows.add(20, 10, "tool.exe", self.later(1), BELOW)
        self.windows.add(21, 10, "codex.exe", self.windows.clock, BELOW)
        self.look([10, 20])
        self.courtesy.lift()
        self.assertEqual(self.of(10, 20, 21), [0x80, NORMAL, NORMAL])

    def test_an_id_that_becomes_a_browsers_between_two_looks(self):
        self.windows.add(20, 1, "note.exe", 1200)
        self.look()
        self.windows.add(20, 10, "chrome.exe", self.later(1), BELOW)
        self.look()
        self.assertEqual(self.of(20), [NORMAL])

    def test_an_id_taken_at_once_by_the_same_program(self):
        self.windows.add(20, 10, "tool.exe", 1200)
        self.look([10, 20])
        self.windows.add(20, 10, "tool.exe", self.later(1), BELOW)
        self.courtesy.lift()
        self.assertEqual(self.of(20), [NORMAL])

    def test_a_loose_one_that_ends_at_once_leaves_a_trail(self):
        self.look()
        self.windows.add(20, 99, "sh.exe", self.later(1), BELOW)
        self.look()
        self.windows.add(21, 20, "node.exe", self.windows.clock + 1, BELOW)
        del self.windows.rows[20]
        self.look()
        self.courtesy.lift()
        self.assertEqual(self.of(21), [NORMAL])

    def test_loose_ones_of_a_crash(self):
        self.courtesy.apply({10}, BELOW)
        self.windows.add(20, 99, "node.exe", self.later(), BELOW)
        Courtesy(self.windows, self.keep, self.saved)
        self.assertEqual(self.windows.rows[20][3], NORMAL)

    def test_nothing_is_lowered_once_closed(self):
        self.courtesy.apply({10})
        self.courtesy.close()
        self.courtesy.apply({10})
        self.assertEqual(self.windows.now_has(10), [(NORMAL, 0)])

    def test_undone_after_a_crash_only_since_the_last_start(self):
        self.courtesy.apply({10, 11})
        self.windows.boot = 9000
        for saved in (self.saved, None, [], {"touched": 3}, {"touched": [[1]], "since": 1}):
            Courtesy(self.windows, self.keep, saved)
            self.assertEqual(self.windows.rows[10][3], IDLE)
        self.windows.boot = 0
        Courtesy(self.windows, self.keep, {"since": 5000, "levels": [[5000, IDLE]], "touched": [[10, 1000, NORMAL, [[5000, IDLE]]], [11, 1100, BELOW, [[5000, IDLE]]]]})
        self.assertEqual(self.windows.now_has(10, 11), [(NORMAL, 0), (BELOW, 0)])


def state_of(windows, pid):
    """(priority class, default CPU sets, affinity mask) as Windows tells them."""
    k = windows.k
    k.GetProcessDefaultCpuSets.argtypes = [w.HANDLE, ctypes.POINTER(w.ULONG), w.ULONG, ctypes.POINTER(w.ULONG)]
    handle = k.OpenProcess(0x1000, False, pid)
    try:
        ids, count = (w.ULONG * 1024)(), w.ULONG()
        assert k.GetProcessDefaultCpuSets(handle, ids, len(ids), ctypes.byref(count))
        own, machine = ctypes.c_size_t(), ctypes.c_size_t()
        assert k.GetProcessAffinityMask(handle, ctypes.byref(own), ctypes.byref(machine))
        return k.GetPriorityClass(handle), list(ids[:count.value]), own.value
    finally:
        k.CloseHandle(handle)


# Waits for a line, starts a child of its own, then waits to be told to end.
PARENT = """import subprocess, sys
input()
child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
print(child.pid, flush=True)
input()
child.communicate(b"\\n")
"""


class RealProcessTest(unittest.TestCase):
    """Only on processes started here."""

    def test_a_real_process_and_its_child(self):
        windows = Windows()
        parent = subprocess.Popen([sys.executable, "-c", PARENT], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        courtesy = Courtesy(windows)
        try:
            before = state_of(windows, parent.pid)
            courtesy.apply({parent.pid})
            priority, sets, affinity = state_of(windows, parent.pid)
            self.assertEqual((priority, sets, affinity), (IDLE, last_quarter(windows.cpu_sets()), before[2]))
            parent.stdin.write(b"\n")
            parent.stdin.flush()
            child = int(parent.stdout.readline())
            # Born idle, but the CPU sets are not handed down: only those asked for carry them.
            self.assertEqual(state_of(windows, child)[:2], (IDLE, []))
            courtesy.apply({parent.pid, child})
            self.assertEqual(state_of(windows, child)[1], sets)
            courtesy.lift()
            self.assertEqual(state_of(windows, parent.pid), before)
            self.assertEqual(state_of(windows, child), before)
        finally:
            courtesy.lift()
            parent.communicate(b"\n\n")


if __name__ == "__main__":
    unittest.main()
