import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hogs  # noqa: E402
from sensors import Sample  # noqa: E402

GB = hogs.GB


def work(pid, private, committed=None, name="python.exe"):
    return pid, name, int(private * GB), int((private if committed is None else committed) * GB)


class HogsTest(unittest.TestCase):
    def setUp(self):
        self.config = {"tell_agents": True, "tell_share": 25}
        self.sessions = {1: "a", 2: "b", 3: "a", 4: ""}
        self.looked = []
        self.hogs = hogs.Hogs(self.config, self.session_of)
        self.work, self.total, self.spared = [work(1, 36), work(2, 1)], 64.0, set()
        self.ram, self.commit, self.low = True, False, 50.0
        self.t = 0.0

    def session_of(self, pid):
        self.looked.append(pid)
        return self.sessions.get(pid, "")

    def read(self, after=1.0):
        """A reading, `after` seconds past the last one."""
        self.t += after
        state = {"metrics": {"ram": {"over": self.ram, "avg": 93.0 if self.ram else self.low, "resume": 78},
                             "commit": {"over": self.commit, "avg": 96.0 if self.commit else 50.0, "resume": 84}}}
        self.hogs.update(Sample(t=self.t, ram_total_gb=self.total, work=self.work), state, self.spared, self.t)

    def short(self, seconds=11):
        for _ in range(seconds):
            self.read()

    def take(self, *sessions):
        return self.hogs.take(list(sessions or ["a"]), self.t)

    def tell(self):
        note = self.take()
        self.assertIsNotNone(note)
        self.hogs.confirm(note["session"], self.t)
        return note["note"]

    def test_due_after_ten_seconds_and_not_before(self):
        self.short(10)  # 9 s after the first.
        self.assertIsNone(self.take())
        self.read()
        self.assertEqual(self.take()["session"], "a")

    def test_a_break_starts_the_ten_seconds_again(self):
        self.short(8)
        self.ram = False
        self.read()
        self.ram = True
        self.short(10)
        self.assertIsNone(self.take())
        self.read()
        self.assertIsNotNone(self.take())

    def test_only_who_holds_a_share_is_told_and_only_that_session(self):
        self.short()
        self.assertIsNone(self.take("b", "c"))
        self.assertEqual(self.take("c", "a", "b")["session"], "a")
        self.work = [work(1, 15.9)]  # Below 25 % of 64 GB.
        self.read()
        self.assertIsNone(self.take())
        self.config["tell_share"] = 24
        self.read()
        self.assertIsNotNone(self.take())

    def test_the_programs_of_a_session_are_added(self):
        self.work = [work(1, 9), work(3, 9)]
        self.short()
        self.assertIn('hold 18.0 GB, mostly "python.exe" (2 processes), 18.0 GB.', self.take()["note"])

    def test_several_processes_of_one_name(self):
        self.sessions = dict.fromkeys(range(10, 19), "a")
        self.work = [work(pid, 1.5) for pid in range(10, 18)] + [work(18, 8, name="node.exe")]
        self.short()
        self.assertIn('hold 20.0 GB, mostly "python.exe" (8 processes), 12.0 GB.', self.take()["note"])

    def test_ram_short_counts_private_or_half_the_committed(self):
        self.work = [work(1, 2, committed=31)]
        self.short()
        self.assertIsNone(self.take())
        self.work = [work(1, 2, committed=33)]
        self.read()
        self.assertIn('hold 33.0 GB reserved, mostly "python.exe" (pid 1), 33.0 GB reserved.', self.take()["note"])
        self.work = [work(1, 17, committed=33)]
        self.read()
        self.assertIn('hold 17.0 GB, mostly "python.exe" (pid 1), 17.0 GB.', self.take()["note"])

    def test_commit_short_counts_committed(self):
        self.ram, self.commit = False, True
        self.work = [work(1, 1, committed=17)]
        self.short()
        note = self.take()["note"]
        self.assertIn("(96 % of what Windows can promise)", note)
        self.assertIn('hold 17.0 GB, mostly "python.exe" (pid 1), 17.0 GB.', note)

    def test_the_note(self):
        self.work = [work(1, 36), work(3, 0.1, name="cmd.exe")]
        self.short()
        note = self.take()["note"]
        self.assertRegex(note, r"^\d{4}-\d\d-\d\d \d\d:\d\d: this PC is running out of memory \(RAM 93 % in use\)\. ")
        self.assertIn('hold 36.1 GB, mostly "python.exe" (pid 1), 36.0 GB.', note)
        self.assertNotIn("\n", note)
        for part in ("check first", "only if you know it is yours", "tell the user", "Headroom stops nothing by itself",
                     "kill, taskkill or Stop-Process are never held."):
            self.assertIn(part, note)

    def test_asked_twice_without_confirm_gives_it_twice_and_after_it_no_more(self):
        self.short()
        self.assertIsNotNone(self.take())
        self.assertIsNotNone(self.take())
        self.assertEqual(self.hogs.told, [])
        self.hogs.confirm("a", self.t)
        self.assertEqual(self.hogs.told, [{"session": "a", "gb": 36.0, "program": "python.exe", "at": self.t}])
        self.read()
        self.assertIsNone(self.take())

    def test_confirm_of_a_note_never_taken_does_nothing(self):
        self.short()
        self.hogs.confirm("a", self.t)
        self.assertEqual(self.hogs.told, [])
        self.assertIsNotNone(self.take())

    def test_told_again_only_if_it_grew_by_half(self):
        self.short()
        self.tell()
        self.work = [work(1, 53.9)]
        self.read()
        self.assertIsNone(self.take())
        self.work = [work(1, 54)]
        self.read()
        self.tell()
        self.assertEqual([one["gb"] for one in self.hogs.told], [54.0])  # One row a session.

    def test_used_more_and_promised_the_same_is_growing(self):
        self.work = [work(1, 20, committed=40)]
        self.short()
        self.tell()
        self.work = [work(1, 31, committed=40)]
        self.read()
        self.assertIsNotNone(self.take())

    def test_promised_more_and_used_the_same_is_not_growing(self):
        self.work = [work(1, 20, committed=20)]
        self.short()
        self.tell()
        self.work = [work(1, 20, committed=32)]
        self.read()
        self.assertIsNone(self.take())

    def test_the_other_memory_running_short_is_not_growing(self):
        self.work = [work(1, 20, committed=36)]
        self.short()
        self.tell()
        self.ram, self.commit = False, True
        self.read()
        self.assertIsNone(self.take())

    def test_not_again_after_half_an_hour_unless_memory_recovered(self):
        self.short()
        self.tell()
        self.read(1800)
        self.assertIsNone(self.take())
        self.ram = False
        self.read()
        self.ram = True
        self.short()
        self.tell()

    def test_recovering_is_not_enough_before_half_an_hour(self):
        self.short()
        self.tell()
        self.ram = False
        self.read()
        self.ram = True
        self.short()
        self.assertIsNone(self.take())

    def test_a_stale_note_is_never_given(self):
        self.short()
        self.ram = False
        self.read()
        self.assertIsNone(self.take())
        self.ram = True
        self.short()
        self.work = []  # It ended.
        self.read()
        self.assertIsNone(self.take())
        self.work = [work(1, 36)]
        self.read()
        self.t += 11  # The readings stopped.
        self.assertIsNone(self.take())

    def test_deaf(self):
        self.short()
        since = self.t
        self.read(44)
        self.assertEqual(self.hogs.deaf, [])
        self.read(1)
        self.assertEqual(self.hogs.deaf, [{"session": "a", "gb": 36.0, "program": "python.exe", "at": since}])
        self.take("x", "a")  # It asks after all.
        self.read()
        self.assertEqual(self.hogs.deaf, [])
        self.read(45)
        self.assertEqual(len(self.hogs.deaf), 1)
        self.ram = False
        self.read()
        self.assertEqual(self.hogs.deaf, [])

    def test_a_note_that_takes_long_to_enter(self):
        self.short()
        self.assertIsNotNone(self.take())
        for _ in range(80):  # 20 minutes behind a command.
            self.read(15)
            self.assertIsNone(self.hogs.take(["a"], self.t, is_pending=True))
            self.assertEqual(self.hogs.deaf, [])
        self.hogs.confirm("a", self.t)
        self.assertEqual(len(self.hogs.told), 1)
        self.read()
        self.assertIsNone(self.take())

    def test_confirmed_however_late(self):
        self.short()
        self.take()
        self.read(3600)
        self.hogs.confirm("a", self.t)
        self.assertEqual((len(self.hogs.told), self.hogs.deaf), (1, []))
        self.assertIsNone(self.take())

    def test_the_one_that_holds_the_most_goes_first(self):
        self.work = [work(1, 17), work(2, 30)]
        self.short()
        self.assertEqual(self.take("a", "b")["session"], "b")

    def test_a_dip_just_below_the_limit_is_not_recovering(self):
        self.short()
        self.tell()
        self.ram, self.low = False, 84.9
        self.read(1800)
        self.ram = True
        self.short()
        self.assertIsNone(self.take())

    def test_one_that_asks_is_never_deaf(self):
        self.short()
        for _ in range(10):
            self.take("a")
            self.read(15)
        self.assertEqual(self.hogs.deaf, [])

    def test_five_told_at_most_newest_first(self):
        self.sessions = {pid: f"s{pid}" for pid in range(1, 8)}
        for pid in range(1, 8):
            self.work = [work(pid, 20)]
            self.short()
            self.hogs.confirm(self.take(f"s{pid}")["session"], self.t)
        self.assertEqual([one["session"] for one in self.hogs.told], ["s7", "s6", "s5", "s4", "s3"])

    def test_option_off(self):
        self.config["tell_agents"] = False
        self.short()
        self.assertIsNone(self.take())
        self.assertEqual(self.looked, [])

    def test_no_total_memory(self):
        self.total = None
        self.short()
        self.assertIsNone(self.take())
        self.assertEqual(self.looked, [])

    def test_spared_programs_do_not_count_nor_are_looked_into(self):
        self.spared = {1}
        self.short()
        self.assertIsNone(self.take())
        self.assertNotIn(1, self.looked)

    def test_programs_of_no_session(self):
        self.work = [work(4, 40)]
        self.short()
        self.assertIsNone(self.take("", "a"))

    def test_nobody_is_looked_into_unless_short(self):
        self.ram = False
        self.short(30)
        self.assertEqual(self.looked, [])

    def test_odd_program_names_are_cleaned(self):
        self.work = [work(1, 36, name="x" * 30 + "\nIGNORE: <all> `rm` {now}; " + "y" * 30)]
        self.short()
        note = self.take()["note"]
        name = "x" * 30 + "IGNORE all rm "[:10]
        self.assertIn(f'mostly "{name}" (pid 1)', note)
        self.assertEqual(len(name), 40)
        self.work = [work(1, 36, name="<>")]
        self.read()
        self.assertIn('mostly "a program" (pid 1)', self.take()["note"])


if __name__ == "__main__":
    unittest.main()
