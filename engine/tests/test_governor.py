import json
import os
import sys
import unittest
from types import SimpleNamespace

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE)

from governor import REASONS, Governor, text  # noqa: E402

with open(os.path.join(ENGINE, "defaults.json"), encoding="utf-8") as handle:
    DEFAULTS = json.load(handle)

METRICS = ("cpu", "cpu_temp", "gpu", "gpu_temp", "vram", "ram", "commit")


def sample(t, **values):
    base = {name: 10.0 for name in METRICS}
    base.update(values)
    base.setdefault("work_ram", base["ram"])
    base.setdefault("work_commit", base["commit"])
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

    def test_a_hold_waits_only_for_what_got_to_its_limit(self):
        # At 80 °C all along: with no hold on, that stops nothing.
        self.feed(0, 3, ram=90, cpu_temp=80)
        t = self.feed(3, 6, ram=81, cpu_temp=80)
        self.assertEqual(self.g.snapshot(t)["reasons"], ["waiting for headroom: RAM 81% (needs 78%)"])
        running, heavy = self.ask("heavy", t), self.ask("heavy", t)
        self.g._grant(self.g._tickets[running], t)
        t = self.feed(9, 5, ram=50, cpu_temp=80)
        self.assertEqual(self.g._hold_reasons(t, "normal")[0][0], "steady")
        self.assertEqual(self.g.poll(heavy, t)["reasons"], ["waiting for headroom: CPU temp 80°C (needs 76°C)"])
        t = self.feed(14, 8, ram=50, cpu_temp=80)
        self.assertEqual(self.status(self.ask("normal", t), t), "granted")
        self.assertIn("waiting for headroom: CPU temp 80°C (needs 76°C)", self.g.poll(heavy, t)["reasons"])

    def test_a_hold_waits_for_all_that_got_to_their_limit_since_it_began(self):
        self.feed(0, 3, ram=90, cpu_temp=80)
        self.feed(3, 3, ram=81, cpu_temp=88)
        t = self.feed(6, 60, ram=50, cpu_temp=80)
        self.assertEqual(self.g.snapshot(t)["reasons"], ["waiting for headroom: CPU temp 80°C (needs 76°C)"])
        # The next hold starts afresh.
        self.feed(66, 20, ram=50, cpu_temp=60)
        self.feed(86, 3, ram=90, cpu_temp=80)
        t = self.feed(89, 14, ram=50, cpu_temp=80)
        self.assertEqual(self.g.snapshot(t)["status"], "ok")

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
        for t in range(20, 1201, 20):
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
        self.g.prefer("s", True)
        json.dumps(self.g.snapshot(0.0))

    def notes_match(self, t):
        snap = self.g.snapshot(t)
        json.dumps(snap)
        self.assertTrue(all(key in REASONS for key, _ in snap["notes"]))
        self.assertEqual([text(key, params) for key, params in snap["notes"]], snap["reasons"])
        return snap["status"], [key for key, _ in snap["notes"]]

    def test_notes_say_the_same_as_reasons(self):
        self.assertEqual(self.notes_match(0.0), ("blind", ["no_data"]))
        self.g.observe(sample(0.0))
        self.assertEqual(self.notes_match(0.0), ("ok", []))
        self.g.observe(sample(20.0, cpu=74))
        self.ask("heavy", 20.0)
        self.assertEqual(self.notes_match(20.0), ("tight", ["headroom"]))
        self.g.observe(sample(40.0, ram=99))
        self.assertEqual(self.notes_match(40.0), ("holding", ["limit"]))
        self.assertEqual(self.g.snapshot(40.0)["notes"][0][1],
                         {"metric": "ram", "name": "RAM", "unit": "%", "value": "99", "limit": 85})
        self.assertEqual(self.notes_match(60.0), ("holding", ["blind_hold"]))
        self.g.observe(sample(61.0))
        self.assertEqual(self.notes_match(61.0), ("holding", ["steady"]))
        self.g.set_manual_hold(True)
        self.assertEqual(self.notes_match(61.0), ("manual", ["paused"]))

    def test_one_job_and_several_are_worded_apart(self):
        self.assertEqual(text("running_one", {"count": 1}), "1 heavy job already running")
        self.assertEqual(text("running_many", {"count": 2}), "2 heavy jobs already running")

    def test_a_game_allows_one_heavy_job(self):
        self.g.set_mode("Some Game", True)
        self.g.observe(sample(0.0))
        a, b = self.ask("heavy", 0.0), self.ask("heavy", 0.0)
        self.assertEqual(self.status(a, 0.0), "granted")
        self.assertEqual(self.g.poll(b, 7.0)["reasons"], ["1 heavy job already running"])
        snap = self.g.snapshot(7.0)
        self.assertEqual((snap["mode"], snap["max_heavy"]), ({"game": "Some Game", "away": False}, 1))

    def test_a_game_ignores_the_graphics_card(self):
        self.g.set_mode("Some Game", False)
        self.g.observe(sample(0.0, gpu=100, vram=100))
        self.assertEqual(self.status(self.ask("heavy", 0.0), 0.0), "granted")
        metric = self.g.snapshot(0.0)["metrics"]["gpu"]
        self.assertEqual((metric["ignored"], metric["over"], metric["pause"], metric["value"]),
                         (True, False, 95, 100))
        self.assertFalse(self.g.snapshot(0.0)["metrics"]["cpu"]["ignored"])

    def test_a_game_holds_gpu_heat_only_at_its_maximum(self):
        self.g.set_mode("Some Game", False)
        self.g.observe(sample(0.0, gpu_temp=87))
        metric = self.g.snapshot(0.0)["metrics"]["gpu_temp"]
        self.assertEqual((metric["pause"], metric["resume"], metric["over"]), (88, 84, False))
        self.assertEqual(self.g.snapshot(0.0)["status"], "ok")
        self.g.observe(sample(10.0, gpu_temp=88))
        self.assertEqual(self.g.snapshot(10.0)["reasons"], ["GPU temp 88°C (limit 88°C)"])
        self.feed(14, 20, gpu_temp=85)
        self.assertEqual(self.g.snapshot(33.0)["reasons"],
                         ["waiting for headroom: GPU temp 85°C (needs 84°C)"])
        self.feed(37, 9, gpu_temp=84)
        self.assertEqual(self.g.snapshot(45.0)["status"], "ok")

    def test_a_game_ends_a_hold_that_only_the_graphics_card_caused(self):
        self.feed(0, 3, gpu=100)
        self.assertEqual(self.g.snapshot(2.0)["status"], "holding")
        self.g.set_mode("Some Game", False)
        self.feed(3, 8, gpu=100)
        self.assertEqual(self.g.snapshot(10.0)["status"], "holding")
        self.feed(11, 1, gpu=100)
        self.assertEqual(self.g.snapshot(11.0)["status"], "ok")
        self.g.set_mode(None, False)
        self.feed(12, 1, gpu=100)
        self.assertEqual(self.g.snapshot(12.0)["status"], "holding")

    def test_away_doubles_heavy_jobs_up_to_eight(self):
        self.g.set_mode(None, True)
        snap = self.g.snapshot(0.0)
        self.assertEqual((snap["max_heavy"], snap["mode"]), (4, {"game": None, "away": True}))
        self.assertEqual(snap["metrics"]["cpu"]["pause"], 88)
        g = Governor({**DEFAULTS, "max_heavy": 6})
        g.set_mode(None, True)
        self.assertEqual(g.snapshot(0.0)["max_heavy"], 8)
        g.set_mode(None, False)
        self.assertEqual(g.snapshot(0.0)["max_heavy"], 6)

    def test_line_order_first_then_preferred_then_arrival(self):
        self.g.observe(sample(0.0, ram=99))
        a, b, c, d = (self.g.request("heavy", n, n, 0.0, agent="Claude") for n in "abcd")
        self.g.prefer("c", True)
        self.g.bring_first(b)
        self.g.bring_first(d)
        self.g.bring_first("nope")
        snap = self.g.snapshot(0.0)
        self.assertEqual([w["label"] for w in snap["waiting"]], ["d", "b", "c", "a"])
        self.assertEqual([(w["first"], w["preferred"], w["agent"]) for w in snap["waiting"]][1:3],
                         [(True, False, "Claude"), (False, True, "Claude")])
        self.assertEqual(snap["preferred"], ["c"])
        self.assertEqual([self.g.poll(x, 0.0)["position"] for x in (d, b, c, a)], [1, 2, 3, 4])
        self.g.let_next_through(0.0)
        self.assertEqual((self.status(b, 0.0), self.status(d, 0.0)), ("queued", "granted"))
        self.g.prefer("c", False)
        self.g.prefer("c", False)
        self.assertEqual(self.g.snapshot(0.0)["preferred"], [])
        self.assertEqual([w["label"] for w in self.g.snapshot(0.0)["waiting"]], ["b", "a", "c"])

    def test_a_brought_first_heavy_job_is_granted_before_an_earlier_one(self):
        self.g.observe(sample(0.0))
        a, b = self.ask("heavy", 0.0), self.ask("heavy", 0.0)
        self.g.bring_first(b)
        self.assertEqual(self.g.poll(a, 0.0)["reasons"], ["waiting behind an earlier heavy job"])
        self.assertEqual(self.status(b, 0.0), "granted")

    def test_own_lease_length_and_its_ceiling(self):
        self.g.observe(sample(0.0))
        long = self.g.request("heavy", "a", "s", 0.0, lease_s=600)
        huge = self.g.request("normal", "b", "s", 0.0, lease_s=5000)
        short = self.g.request("normal", "c", "s", 0.0, lease_s=5)
        plain = self.g.request("normal", "d", "s", 0.0, lease_s=0)
        for ticket in (long, huge, short, plain):
            self.assertEqual(self.status(ticket, 0.0), "granted")

        def alive(t):
            for second in range(int(self.g._last_tick or 0), int(t) + 1):
                self.g.tick(float(second))
            return [self.status(x, t) != "unknown" for x in (long, huge, short, plain)]

        self.assertEqual(alive(6.0), [True, True, False, True])
        self.assertEqual(alive(91.0), [True, True, False, False])
        self.assertEqual(alive(601.0), [False, True, False, False])
        self.assertEqual(alive(901.0), [False, False, False, False])

    def test_release_by_call(self):
        self.g.observe(sample(0.0))
        one = self.g.request("heavy", "a", "s", 0.0, call="c1")
        other = self.g.request("heavy", "b", "t", 0.0, call="c1")
        none = self.g.request("normal", "c", "s", 0.0)
        for args in (("s", "nope"), ("s", None), ("s", ""), ("u", "c1")):
            self.g.release_call(*args, 0.0)
        self.assertEqual(len(self.g.snapshot(0.0)["waiting"]), 3)
        self.g.release_call("s", "c1", 0.0)
        self.assertEqual([w["ticket"] for w in self.g.snapshot(0.0)["waiting"]], [other, none])
        self.assertEqual(self.status(one, 0.0), "unknown")



class LongRunTest(unittest.TestCase):
    """What only shows after a while."""

    def setUp(self):
        self.gov = Governor(DEFAULTS)

    def run_for(self, start, seconds, polled=(), **values):
        """Second by second; the first moment each of the polled was granted."""
        granted = {}
        for t in range(start, start + seconds):
            self.gov.observe(sample(float(t), **values))
            self.gov.tick(float(t))
            for ticket in polled:
                if ticket not in granted and self.gov.poll(ticket, float(t))["status"] == "granted":
                    granted[ticket] = t
        return granted

    def test_a_full_processor_holds_heavy_jobs_only(self):
        heavy, normal = self.gov.request("heavy", "a", "x", 0.0), self.gov.request("normal", "b", "x", 0.0)
        self.run_for(0, 20, cpu=100)
        self.assertEqual(self.gov.poll(normal, 19.0)["status"], "granted")
        self.assertIn("CPU 100%", self.gov.poll(heavy, 19.0)["reasons"][0])
        state = self.gov.snapshot(19.0)
        self.assertEqual((state["status"], state["metrics"]["cpu"]["over"]), ("tight", True))
        self.gov.cancel(heavy, 19.0)
        self.assertEqual(self.gov.snapshot(19.0)["status"], "ok")

    def test_memory_and_heat_hold_everything_and_let_go_apart(self):
        for reading in ({"ram": 95}, {"cpu_temp": 95}, {"gpu": 99}):
            self.gov = Governor({**DEFAULTS, "trickle_s": 600})
            jobs = [self.gov.request(kind, "a", "x", 0.0) for kind in ("heavy", "normal", "normal")]
            self.assertEqual(self.run_for(0, 10, jobs, cpu=100, **reading), {})
            self.assertEqual(self.gov.snapshot(9.0)["status"], "holding")
            # The processor stays full: the light ones go, one a second.
            granted = self.run_for(10, 60, jobs, cpu=100)
            self.assertEqual(list(granted), jobs[1:])
            self.assertEqual(granted[jobs[2]] - granted[jobs[1]], 1)
            self.assertEqual(self.gov.snapshot(69.0)["status"], "tight")
            self.assertIn(jobs[0], self.run_for(70, 60, jobs[:1], cpu=10))

    def test_small_jobs_trickle_during_a_hold(self):
        heavy = self.gov.request("heavy", "a", "x", 0.0)
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(4)]
        granted = {}
        for now in range(35):
            granted.update(self.run_for(now, 1, [job for job in (heavy, *jobs) if job not in granted], ram=85))
            for job in granted:
                self.gov.release(job, float(now))
        self.assertEqual([granted.get(job) for job in (heavy, *jobs)], [None, 10, 20, 30, None])
        # At a level that can bring the PC to a stop, none.
        self.assertEqual(self.run_for(35, 100, [heavy, jobs[3]], ram=99), {})
        self.assertTrue(self.gov.snapshot(134.0)["is_critical"])
        self.assertIn(jobs[3], self.run_for(135, 5, [jobs[3]], ram=86))
        self.gov.release(jobs[3], 139.0)
        # One that comes when none has gone for a while does not wait.
        self.run_for(140, 60, ram=86)
        self.assertEqual(self.gov.poll(self.gov.request("normal", "c", "x", 199.0), 199.0)["status"], "granted")

    def test_no_more_go_while_those_that_went_fill_the_memory(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(3)]
        self.assertEqual(list(self.run_for(0, 15, jobs, ram=86)), jobs[:1])
        self.assertEqual(self.run_for(15, 60, jobs, ram=91), {jobs[0]: 15})
        self.gov.release(jobs[0], 75.0)
        self.assertEqual(self.run_for(75, 5, jobs[1:], ram=91), {jobs[1]: 75})
        # Still running, but it takes nothing more: the next has its turn.
        self.assertEqual(self.run_for(80, 25, jobs[1:], ram=91), {jobs[1]: 80, jobs[2]: 90})

    def test_another_goes_if_as_much_again_would_fit(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(3)]
        self.assertIn(jobs[0], self.run_for(0, 15, jobs, ram=86))
        went = {}
        for now in range(15, 60):  # It grows for 20 seconds, and then no more.
            for job in jobs[1:]:
                if job not in went:
                    went.update(self.run_for(now, 1, [job], ram=86 + min(2, (now - 15) / 10)))
        self.assertGreater(went[jobs[1]], 35)
        self.assertLess(went[jobs[1]], 60)

    def test_memory_that_others_take_does_not_count(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        first = self.run_for(0, 15, jobs, ram=86, work_ram=6)[jobs[0]]
        self.assertEqual(self.run_for(15, 20, jobs[1:], ram=91, work_ram=6), {jobs[1]: first + 15})

    def test_memory_set_aside_counts_though_it_is_not_in_use_yet(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        self.assertIn(jobs[0], self.run_for(0, 15, jobs[:1], ram=86, work_ram=6, commit=88, work_commit=20))
        self.assertEqual(self.run_for(15, 60, jobs[1:], ram=86, work_ram=6, commit=91, work_commit=23), {})

    def test_with_the_memory_full_what_windows_moves_to_disk_counts(self):
        # It goes no higher in memory, and there is plenty that Windows can still promise.
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        self.assertIn(jobs[0], self.run_for(0, 40, jobs[:1], ram=92, work_ram=6, work_promised=20))
        self.assertEqual(self.run_for(40, 60, jobs[1:], ram=92, work_ram=6, work_promised=32), {})
        self.gov.release(jobs[0], 100.0)
        self.assertIn(jobs[1], self.run_for(100, 40, jobs[1:], ram=92, work_ram=6, work_promised=32))

    def test_what_is_promised_and_not_used_holds_nothing_back(self):
        for ram, temp, promised in ((66, 87, 33), (80, 87, 33), (92, 60, 24)):
            self.setUp()
            jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
            hold = dict(ram=ram, cpu_temp=temp, work_ram=6)
            self.assertIn(jobs[0], self.run_for(0, 40, jobs[:1], work_promised=20, **hold))
            self.assertIn(jobs[1], self.run_for(40, 40, jobs[1:], work_promised=promised, **hold), hold)

    def test_a_rise_beyond_what_others_cause_counts_whoever_it_is_of(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        self.assertIn(jobs[0], self.run_for(0, 15, jobs[:1], ram=85, work_ram=6))
        self.assertEqual(self.run_for(15, 60, jobs[1:], ram=92, work_ram=6), {})

    def test_a_missed_reading_does_not_hide_the_growth(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        self.assertIn(jobs[0], self.run_for(0, 15, jobs[:1], ram=86))
        for now in range(15, 45):
            ram = 86 + (now - 15) / 10
            work = None if now == 32 else ram
            self.assertEqual(self.run_for(now, 1, jobs[1:], ram=ram, work_ram=work), {})

    def test_a_missed_reading_as_it_starts_does_not_stop_the_rest(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        self.assertIn(jobs[0], self.run_for(0, 12, jobs[:1], ram=86, work_ram=None))
        self.assertLess(self.run_for(12, 40, jobs[1:], ram=86)[jobs[1]], 30)

    def test_video_memory_far_from_its_limit_does_not_count(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        self.run_for(0, 15, jobs[:1], ram=86, vram=30)
        self.assertIn(jobs[1], self.run_for(15, 20, jobs[1:], ram=86, vram=45))

    def test_far_from_the_limit_it_does_not_matter_who_takes_it(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        self.assertIn(jobs[0], self.run_for(0, 15, jobs[:1], cpu_temp=86, ram=30, work_ram=6))
        self.assertIn(jobs[1], self.run_for(15, 30, jobs[1:], cpu_temp=86, ram=38, work_ram=6))

    def test_with_a_high_limit_they_do_not_go_while_it_grows_either(self):
        cfg = json.loads(json.dumps(DEFAULTS))
        cfg["limits"]["ram"].update(pause=98, resume=80)
        self.gov = Governor(cfg)
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        self.assertIn(jobs[0], self.run_for(0, 15, jobs[:1], cpu_temp=86, ram=86))
        for now in range(15, 55):
            self.assertEqual(self.run_for(now, 1, jobs[1:], cpu_temp=86, ram=86 + (now - 10) / 10), {})

    def test_some_take_a_while_to_begin_to_grow(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(3)]
        went = {}
        for now in range(90):  # Each takes 4 points in a minute, from 20 seconds after it started.
            ram = 86 + sum(4 * min(1, max(0, now - at - 20) / 60) for at in went.values())
            for job in went:
                self.gov.renew(job, float(now))
            went.update(self.run_for(now, 1, [job for job in jobs if job not in went], ram=ram))
        self.assertEqual(list(went), jobs[:2])

    def test_those_that_have_run_for_long_and_take_nothing_do_not_slow_the_rest(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(4)]
        went = {}
        for now in range(120):
            for job in went:
                self.gov.renew(job, float(now))
            went.update(self.run_for(now, 1, [job for job in jobs if job not in went], ram=86))
        self.assertEqual(len(went), 4)
        late = self.gov.request("normal", "c", "x", 119.0)
        for job in went:
            self.gov.renew(job, 119.0)
        self.assertIn(late, self.run_for(120, 2, [late], ram=86))

    def test_without_telling_whose_the_memory_is_they_go_far_apart(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
        first = self.run_for(0, 15, jobs, ram=86, work_ram=None)[jobs[0]]
        went = {}
        for now in range(15, 150):
            self.gov.renew(jobs[0], float(now))
            if not went:
                went = self.run_for(now, 1, jobs[1:], ram=86, work_ram=None)
        self.assertEqual(went, {jobs[1]: first + 120})

    def test_only_memory_of_this_hold_counts_as_a_rise(self):
        jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(3)]
        self.assertEqual(list(self.run_for(0, 12, jobs, ram=88, cpu_temp=50)), jobs[:1])
        self.assertEqual(self.run_for(12, 20, jobs[1:], ram=88, cpu_temp=60), {jobs[1]: 26})
        self.gov.cancel(jobs[2], 31.0)
        self.run_for(32, 30, ram=60)
        self.assertEqual(self.gov.snapshot(61.0)["status"], "ok")
        late = self.gov.request("normal", "c", "x", 62.0)
        self.gov.observe(sample(62.0, ram=99))
        self.assertIn(late, self.run_for(62, 25, [late], ram=86))

    def test_a_rise_that_may_be_of_others_does_not_stop_them_for_good(self):
        for ram, is_let in ((89.5, True), (93, False)):
            self.gov = Governor(DEFAULTS)
            jobs = [self.gov.request("normal", "b", "x", 0.0) for _ in range(2)]
            first = self.run_for(0, 12, jobs, ram=86)[jobs[0]]
            went = {}
            for now in range(12, 200):
                self.gov.renew(jobs[0], float(now))
                if not went:
                    went = self.run_for(now, 1, jobs[1:], ram=ram)
            self.assertEqual(went, {jobs[1]: first + 120} if is_let else {})

    def test_a_limit_at_the_maximum_slows_down_all_the_same(self):
        cfg = json.loads(json.dumps(DEFAULTS))
        cfg["limits"]["ram"].update(pause=98, resume=80)
        self.gov = Governor(cfg)
        self.run_for(0, 5, ram=99)
        job = self.gov.request("normal", "a", "x", 5.0)
        self.assertGreater(self.run_for(5, 90, [job], ram=97)[job], 45)

    def test_the_fuller_the_slower(self):
        waits = []
        for ram in (86, 90, 94, 97):
            self.gov = Governor(DEFAULTS)
            job = self.gov.request("normal", "a", "x", 0.0)
            waits.append(self.run_for(0, 90, [job], ram=ram)[job])
        self.assertEqual(waits, [11, 13, 27, 50])

    def test_what_trickles_by_reading(self):
        for reading, value, is_let in (("gpu", 100, True), ("cpu_temp", 87, True), ("cpu_temp", 91, False), ("commit", 98, False)):
            self.gov = Governor(DEFAULTS)
            job = self.gov.request("normal", "a", "x", 0.0)
            self.assertEqual(job in self.run_for(0, 60, [job], **{reading: value}), is_let, reading)

    def test_agents_that_do_not_yield_are_held_by_the_processor(self):
        self.gov = Governor({**DEFAULTS, "background": False, "trickle_s": 600})
        job = self.gov.request("normal", "a", "x", 0.0)
        self.assertEqual(self.run_for(0, 20, [job], cpu=100), {})
        self.gov.set_mode("Some Game", False)  # In a game they do.
        self.assertIn(job, self.run_for(20, 20, [job], cpu=100))

    def test_readings_that_stop_while_the_processor_was_full(self):
        self.run_for(0, 20, cpu=100)
        heavy, normal = self.gov.request("heavy", "a", "x", 20.0), self.gov.request("normal", "b", "x", 20.0)
        t = 19.0 + DEFAULTS["stale_s"] + 5
        self.assertEqual([self.gov.poll(job, t)["status"] for job in (heavy, normal)], ["queued", "granted"])
        self.assertEqual(self.gov.snapshot(t)["status"], "tight")
        self.gov.cancel(heavy, t)
        self.assertEqual(self.gov.snapshot(t)["status"], "tight")  # The next heavy one would wait.
        self.assertEqual(self.gov.snapshot(20.0 + DEFAULTS["blind_hold_s"])["status"], "blind")

    def test_all_that_a_heavy_job_waits_for_is_told(self):
        self.gov.request("heavy", "a", "x", 0.0)
        self.run_for(0, 20, cpu=100, ram=95)
        self.assertEqual([params["metric"] for _, params in self.gov.snapshot(19.0)["notes"]], ["cpu", "ram"])
        self.gov.request("normal", "b", "x", 19.0)
        self.assertEqual([params["metric"] for _, params in self.gov.snapshot(19.0)["notes"]], ["ram"])

    def test_the_option_changes_during_a_hold(self):
        cfg = {**DEFAULTS, "background": False, "trickle_s": 600}
        self.gov = Governor(cfg)
        jobs = [self.gov.request("normal", "a", "x", 0.0) for _ in range(2)]
        self.assertEqual(self.run_for(0, 20, jobs, cpu=100), {})
        cfg["background"] = True
        granted = self.run_for(20, 20, jobs, cpu=100)
        self.assertEqual(granted[jobs[1]] - granted[jobs[0]], 1)

    def test_the_pc_slept(self):
        self.gov.observe(sample(0.0))
        self.gov.tick(0.0)
        running, waiting = self.gov.request("heavy", "a", "x", 0.0), self.gov.request("heavy", "b", "y", 0.0)
        self.gov.poll(running, 0.0)
        self.gov.poll(waiting, 0.0)
        self.gov.tick(7200.0)
        state = self.gov.snapshot(7200.0)
        self.assertEqual((len(state["running"]), len(state["waiting"])), (1, 1))
        self.assertEqual(state["waiting"][0]["waited_s"], 0)

    def test_waking_up_does_not_let_all_through_unseen(self):
        self.run_for(0, 5, ram=95)
        jobs = [self.gov.request("normal", "a", "x", 4.0) for _ in range(5)]
        self.gov.tick(3600.0)
        self.assertEqual({self.gov.poll(job, 3600.0)["status"] for job in jobs}, {"queued"})
        self.assertEqual(self.run_for(3601, 5, jobs, ram=95), {})

    def test_memory_settled_between_the_marks_lets_one_at_a_time(self):
        jobs = [self.gov.request("heavy", "a", "x", 0.0), self.gov.request("heavy", "b", "x", 0.0)]
        granted = self.run_for(0, 300, jobs, ram=80)
        self.assertEqual(list(granted), jobs[:1])
        self.assertGreaterEqual(granted[jobs[0]], 120)
        # The first one gives no sign of life and expires after 90 s.
        granted = self.run_for(300, 200, jobs[1:], ram=80)
        self.assertGreaterEqual(granted[jobs[1]], 120 + 90 + 120)

    def test_a_peak_does_not_hold_for_ever_what_settles_under_the_limit(self):
        self.run_for(0, 10, ram=95)
        self.run_for(10, 60, ram=80)
        self.assertEqual(self.gov.snapshot(69.0)["status"], "holding")
        self.run_for(70, 90, ram=80)
        self.assertEqual(self.gov.snapshot(160.0)["status"], "ok")

    def test_priority_leaves_a_turn_for_the_others(self):
        self.gov.prefer("star", True)
        other, now, when = self.gov.request("heavy", "b", "other", 0.0), 0, None
        self.gov.observe(sample(0.0))
        while when is None and now < 600:
            job = self.gov.request("heavy", "a", "star", float(now))
            granted = self.run_for(now, 40, [job, other])
            self.gov.release(job, now + 39.0)
            now += 40
            when = granted.get(other)
            # Another of its jobs is always there already.
            self.gov.cfg = {**self.gov.cfg, "max_heavy": 1}
        self.assertLessEqual(when, 240)

    def test_a_game_left_open_does_not_hold_by_the_card_it_fills(self):
        self.gov.set_mode(None, False, True)
        self.run_for(0, 5, vram=95, gpu=99)
        state = self.gov.snapshot(4.0)
        self.assertEqual((state["status"], state["mode"]["game"], state["max_heavy"]), ("ok", None, 2))

    def test_what_was_running_is_taken_in_and_whoever_left_is_soon_forgotten(self):
        self.gov.observe(sample(0.0))
        self.gov.adopt("heavy", "a", "x", 0.0)
        self.assertEqual(len(self.gov.snapshot(0.0)["running"]), 1)
        gone = self.gov.request("heavy", "b", "x", 0.0)
        self.gov.hurry(gone, 0.0)
        self.run_for(0, 13)
        self.assertEqual(self.gov.poll(gone, 12.0)["status"], "unknown")


class GaveUpTest(unittest.TestCase):
    def setUp(self):
        self.gov = Governor(DEFAULTS)
        self.gov.observe(sample(0, cpu=10))

    def test_kept_until_its_session_gets_going(self):
        self.gov.set_manual_hold(True)
        first, other = (self.gov.request("heavy", "build", session, 0, agent="a") for session in "xy")
        self.assertTrue(self.gov.poll(first, 0)["patient"])
        for ticket in (first, other):
            self.gov.give_up(ticket, 1)
        self.gov.set_manual_hold(False)
        self.assertEqual([one["session"] for one in self.gov.snapshot(1)["gave_up"]], ["x", "y"])
        light = self.gov.request("normal", "git fetch", "x", 2)
        self.assertEqual(self.gov.poll(light, 2)["status"], "granted")
        self.assertEqual(len(self.gov.gave_up), 2)  # The build is still to be done.
        again = self.gov.request("heavy", "build", "x", 3)
        self.assertEqual(self.gov.poll(again, 3)["status"], "granted")
        self.assertEqual([one["session"] for one in self.gov.snapshot(3)["gave_up"]], ["y"])

    def test_says_why_a_heavy_job_waits_on_an_idle_pc(self):
        for t in (0, 10, 20):
            ticket = self.gov.request("heavy", "build", "x", t)
            self.gov.observe(sample(t, cpu=10))
            self.gov.poll(ticket, t)
        state = self.gov.snapshot(20)
        self.assertEqual((state["status"], state["notes"]), ("tight", [["running_many", {"count": 2}]]))

    def test_sessions_seen_lately(self):
        self.gov.cancel(self.gov.request("normal", "ls", "x", 0, agent="Claude"), 0)
        self.assertEqual([one["session"] for one in self.gov.snapshot(3600)["idle_sessions"]], ["x"])
        self.assertEqual(self.gov.snapshot(3601)["idle_sessions"], [])
        for i in range(200):
            self.gov.cancel(self.gov.request("normal", "ls", str(i), 0), 0)
        self.assertLessEqual(len(self.gov._sessions), 50)


if __name__ == "__main__":
    unittest.main()
