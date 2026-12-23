import json
import os
import sys
import unittest
from types import SimpleNamespace

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE)

from governor import Governor  # noqa: E402

with open(os.path.join(ENGINE, "defaults.json"), encoding="utf-8") as handle:
    DEFAULTS = json.load(handle)

METRICS = ("cpu", "cpu_temp", "gpu", "gpu_temp", "vram", "ram", "commit")


def sample(t, **values):
    base = {name: 10.0 for name in METRICS}
    base.update(values)
    return SimpleNamespace(t=t, **base)


class GovernorTest(unittest.TestCase):
    def setUp(self):
        self.g = Governor(DEFAULTS)

    def feed(self, start, seconds, **values):
        for t in range(start, start + seconds):
            self.g.observe(sample(float(t), **values))
        return float(start + seconds - 1)

    def ask(self, kind, t, label="job"):
        return self.g.request(kind, label, "s", t)

    def status(self, ticket, t):
        return self.g.poll(ticket, t)["status"]

    def test_averaging_ignores_one_second_spike(self):
        self.feed(0, 10, cpu=50)
        self.g.observe(sample(10.0, cpu=100))
        self.assertEqual(self.g.snapshot(10.0)["status"], "ok")

    def test_first_sample_decides_at_once(self):
        self.g.observe(sample(0.0, gpu_temp=83))
        snap = self.g.snapshot(0.0)
        self.assertEqual(snap["status"], "holding")
        self.assertEqual(snap["reasons"], ["GPU temp 83°C (limit 80°C)"])
        self.assertTrue(snap["metrics"]["gpu_temp"]["over"])

    def test_hold_at_pause_mark(self):
        t = self.feed(0, 3, ram=85)
        ticket = self.ask("normal", t)
        answer = self.g.poll(ticket, t)
        self.assertEqual(answer["status"], "queued")
        self.assertEqual(answer["position"], 1)
        self.assertEqual(answer["reasons"], ["RAM 85% (limit 85%)"])

    def test_no_flapping_between_resume_and_pause(self):
        self.feed(0, 3, ram=90)
        t = self.feed(3, 60, ram=81)
        self.assertEqual(self.g.snapshot(t)["status"], "holding")
        self.assertEqual(self.g.snapshot(t)["reasons"],
                         ["waiting for headroom: RAM 81% (needs 78%)"])

    def test_resume_only_after_hold_time(self):
        self.feed(0, 3, ram=99)
        # The 3 s average is first under the resume mark at t=4, so the hold ends at t=12.
        t = self.feed(3, 9, ram=50)
        self.assertEqual(t, 11.0)
        self.assertEqual(self.g.snapshot(t)["status"], "holding")
        self.g.observe(sample(12.0, ram=50))
        self.assertEqual(self.g.snapshot(12.0)["status"], "ok")

    def test_spike_above_resume_restarts_the_hold_time(self):
        self.feed(0, 1, gpu_temp=90)
        self.feed(5, 5, gpu_temp=50)
        self.g.observe(sample(10.0, gpu_temp=130))
        self.feed(11, 8, gpu_temp=50)
        self.assertEqual(self.g.snapshot(18.0)["status"], "holding")

    def test_heavy_fifo_max_and_settle(self):
        self.g.observe(sample(0.0))
        a, b, c, d = (self.ask("heavy", 0.0, n) for n in "abcd")
        self.assertEqual(self.status(b, 0.0), "queued")
        self.assertEqual(self.status(a, 0.0), "granted")
        answer = self.g.poll(b, 1.0)
        self.assertEqual(answer["reasons"], ["letting the last job settle"])
        self.assertEqual(self.status(c, 7.0), "queued")
        self.assertEqual(self.status(b, 7.0), "granted")
        self.g.observe(sample(14.0))
        answer = self.g.poll(c, 14.0)
        self.assertEqual(answer["reasons"], ["2 heavy jobs already running"])
        self.g.release(a, 14.0)
        self.assertEqual(self.status(d, 14.0), "queued")
        self.assertEqual(self.status(c, 14.0), "granted")
        snap = self.g.snapshot(14.0)
        self.assertEqual([r["label"] for r in snap["running"]], ["b", "c"])
        self.assertEqual([w["label"] for w in snap["waiting"]], ["d"])
        self.assertEqual(snap["granted_total"], 3)
        self.assertEqual(snap["held_total"], 3)

    def test_heavy_needs_headroom_but_normal_does_not(self):
        self.g.observe(sample(0.0, cpu=74))
        heavy = self.ask("heavy", 0.0)
        normal = self.ask("normal", 0.0)
        self.assertEqual(self.g.poll(heavy, 0.0)["reasons"],
                         ["waiting for headroom: CPU 74% (needs 70%)"])
        self.assertEqual(self.status(normal, 0.0), "granted")
        self.assertEqual(self.g.snapshot(0.0)["running"], [])

    def test_normals_staggered_after_a_hold(self):
        self.g.observe(sample(0.0, ram=99))
        first, second, third = (self.ask("normal", 0.0) for _ in range(3))
        for ticket in (first, second, third):
            self.assertEqual(self.status(ticket, 0.0), "queued")
        t = self.feed(4, 9, ram=40)
        self.assertEqual(self.g.snapshot(t)["status"], "ok")
        self.assertEqual(self.status(second, t), "queued")
        self.assertEqual(self.status(first, t), "granted")
        self.assertEqual(self.status(second, t + 0.5), "queued")
        late = self.ask("normal", t + 0.5)
        self.assertEqual(self.status(late, t + 0.5), "queued")
        self.assertEqual(self.status(second, t + 1), "granted")
        self.assertEqual(self.status(third, t + 2), "granted")
        self.assertEqual(self.status(late, t + 3), "granted")
        self.assertEqual(self.status(self.ask("normal", t + 3), t + 3), "granted")

    def test_normals_pass_at_once_when_never_held(self):
        self.g.observe(sample(0.0))
        for _ in range(5):
            self.assertEqual(self.status(self.ask("normal", 0.0), 0.0), "granted")

    def test_missing_metric_is_ignored(self):
        self.g.observe(sample(0.0, cpu_temp=None, gpu=None))
        snap = self.g.snapshot(0.0)
        self.assertEqual(snap["status"], "ok")
        self.assertIsNone(snap["metrics"]["cpu_temp"]["avg"])

    def test_vanished_hot_metric_keeps_counting_for_the_grace_time(self):
        self.feed(0, 3, cpu_temp=97)
        t = self.feed(3, 45, cpu_temp=None)
        self.assertEqual(t, 47.0)
        metric = self.g.snapshot(t)["metrics"]["cpu_temp"]
        self.assertEqual((metric["value"], metric["avg"], metric["over"]), (None, 97.0, True))
        t = self.feed(48, 8, cpu_temp=None)
        self.assertIsNone(self.g.snapshot(48.0)["metrics"]["cpu_temp"]["avg"])
        self.assertEqual(self.g.snapshot(t)["status"], "holding")
        self.g.observe(sample(56.0, cpu_temp=None))
        self.assertEqual(self.g.snapshot(56.0)["status"], "ok")

    def test_vanished_metric_blocks_headroom_only_if_above_resume(self):
        self.g.observe(sample(0.0, cpu_temp=80, ram=78))
        self.g.observe(sample(1.0, cpu_temp=None, ram=None))
        self.assertIsNone(self.g.snapshot(1.0)["metrics"]["ram"]["avg"])
        ticket = self.ask("heavy", 1.0)
        self.assertEqual(self.g.poll(ticket, 1.0)["reasons"],
                         ["waiting for headroom: CPU temp 80°C (needs 76°C)"])

    def test_tight_while_heavy_work_waits_for_headroom(self):
        self.g.observe(sample(0.0, cpu=74))
        self.assertEqual(self.g.snapshot(0.0)["status"], "ok")
        ticket = self.ask("heavy", 0.0)
        snap = self.g.snapshot(0.0)
        self.assertEqual((snap["status"], snap["reasons"]),
                         ("tight", ["waiting for headroom: CPU 74% (needs 70%)"]))
        self.g.cancel(ticket, 0.0)
        self.assertEqual(self.g.snapshot(0.0)["status"], "ok")
        self.ask("normal", 0.0)
        self.assertEqual(self.g.snapshot(0.0)["status"], "ok")

    def run_blind(self, seconds, release):
        """Five heavy jobs queued in a hold, then the readings stop. Returns grant times."""
        self.g.observe(sample(0.0, ram=99))
        waiting = [self.ask("heavy", 0.0) for _ in range(5)]
        grants = []
        for t in range(seconds):
            self.g.tick(float(t))
            for ticket in list(waiting):
                if self.status(ticket, float(t)) == "granted":
                    waiting.remove(ticket)
                    grants.append(t)
                    if release:
                        self.g.release(ticket, float(t))
        return grants

    def test_burst_after_readings_stop_respects_settle(self):
        self.assertEqual(self.run_blind(200, release=True), [121, 127, 133, 139, 145])

    def test_burst_after_readings_stop_respects_max_heavy(self):
        self.assertEqual(self.run_blind(200, release=False), [121, 127])

    def test_hold_survives_stopped_readings_for_a_while(self):
        self.g.observe(sample(0.0, ram=99))
        ticket = self.ask("normal", 0.0)
        answer = self.g.poll(ticket, 120.0)
        self.assertEqual((answer["status"], answer["reasons"]),
                         ("queued", ["sensor readings stopped"]))
        snap = self.g.snapshot(120.0)
        self.assertEqual((snap["status"], snap["reasons"]),
                         ("holding", ["sensor readings stopped"]))
        self.assertEqual(self.g.snapshot(121.0)["status"], "blind")
        self.assertEqual(self.status(ticket, 121.0), "granted")

    def test_blind_passes_but_manual_hold_does_not(self):
        ticket = self.ask("heavy", 0.0)
        answer = self.g.poll(ticket, 0.0)
        self.assertEqual((answer["status"], answer["blind"]), ("granted", True))
        self.g.observe(sample(1.0, ram=99))
        self.assertEqual(self.g.snapshot(121.0)["status"], "holding")
        self.assertEqual(self.g.snapshot(122.0)["status"], "blind")
        self.assertEqual(self.status(self.ask("normal", 122.0), 122.0), "granted")
        self.g.set_manual_hold(True)
        held = self.ask("normal", 122.0)
        answer = self.g.poll(held, 122.0)
        self.assertEqual((answer["status"], answer["reasons"]), ("queued", ["paused by you"]))
        self.assertEqual(self.g.snapshot(122.0)["status"], "manual")
        self.g.set_manual_hold(False)
        self.assertEqual(self.status(held, 122.0), "granted")

    def test_ticket_expiry(self):
        self.g.observe(sample(0.0, ram=99))
        idle = self.ask("heavy", 0.0)
        alive = self.ask("heavy", 0.0)
        self.status(alive, 30.0)
        self.g.tick(41.0)
        self.assertEqual(self.status(idle, 41.0), "unknown")
        self.assertNotEqual(self.status(alive, 41.0), "unknown")

    def test_unrenewed_lease_expires(self):
        self.g.observe(sample(0.0))
        ticket = self.ask("heavy", 0.0)
        self.assertEqual(self.status(ticket, 0.0), "granted")
        self.status(ticket, 60.0)
        self.g.tick(90.0)
        self.assertEqual(len(self.g.snapshot(90.0)["running"]), 1)
        self.g.tick(91.0)
        self.assertEqual(self.g.snapshot(91.0)["running"], [])
        self.assertFalse(self.g.renew(ticket, 91.0))
        self.assertEqual(self.status(ticket, 91.0), "unknown")

    def test_renewed_lease_has_no_maximum_age(self):
        self.g.observe(sample(0.0))
        ticket = self.ask("heavy", 0.0)
        self.assertFalse(self.g.renew(ticket, 0.0))
        self.assertEqual(self.status(ticket, 0.0), "granted")
        for t in range(60, 1201, 60):
            self.assertTrue(self.g.renew(ticket, float(t)))
            self.g.tick(float(t))
        self.assertEqual(self.g.snapshot(1200.0)["running"][0]["ran_s"], 1200.0)
        self.assertFalse(self.g.renew("nope", 1200.0))

    def test_let_next_through(self):
        self.g.observe(sample(0.0, ram=99))
        first = self.ask("heavy", 0.0)
        second = self.ask("heavy", 0.0)
        self.g.set_manual_hold(True)
        self.g.let_next_through(0.0)
        self.assertEqual(self.status(second, 0.0), "queued")
        self.assertEqual(self.status(first, 0.0), "granted")
        self.assertEqual(self.status(second, 1.0), "queued")

    def test_release_cancel_and_grant_are_idempotent(self):
        self.g.observe(sample(0.0))
        ticket = self.ask("heavy", 0.0)
        for t in (0.0, 1.0, 2.0):
            self.assertEqual(self.status(ticket, t), "granted")
        self.assertEqual(self.g.snapshot(2.0)["granted_total"], 1)
        self.g.release(ticket, 2.0)
        self.g.release(ticket, 2.0)
        self.g.cancel(ticket, 2.0)
        self.g.cancel("nope", 2.0)
        self.assertEqual(self.status(ticket, 2.0), "unknown")

    def test_snapshot_is_json_ready(self):
        self.g.observe(sample(0.0))
        self.ask("heavy", 0.0)
        json.dumps(self.g.snapshot(0.0))


if __name__ == "__main__":
    unittest.main()
