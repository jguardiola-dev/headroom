"""Notices that the readings have stopped for good.

A library they come from can hang with no error: NVIDIA's spins forever inside
a call when its driver is replaced. Nothing in this process can get that thread
back, so whoever is told has to start another process.
"""
import threading

EVERY_S = 5.0
CHECKS = 8
# The first reading comes after opening everything, slow while Windows starts.
FIRST_CHECKS = 24
# After a restart that did not help, before trying another.
AGAIN_AFTER_S = 600.0


class Watchdog(threading.Thread):
    """Calls on_stuck once if count() stays the same for CHECKS checks in a row, FIRST_CHECKS if it is still 0.

    It counts its own checks and not the clock's time, which jumps when the PC
    wakes up before the readings have had a chance to go on.
    """

    def __init__(self, count, on_stuck, first_after_s=0.0, every_s=EVERY_S, checks=CHECKS, first_checks=FIRST_CHECKS):
        super().__init__(name="headroom-watchdog", daemon=True)
        self.count, self.on_stuck = count, on_stuck
        self.first_after_s, self.every_s, self.checks, self.first_checks = first_after_s, every_s, checks, first_checks
        self.stop_event = threading.Event()

    def run(self):
        before, same, spent = None, 0, 0.0
        while not self.stop_event.wait(self.every_s):
            now = self.count()
            same = same + 1 if now == before else 0
            before = now
            spent += self.every_s
            if same >= (self.checks if now else self.first_checks) and spent >= self.first_after_s:
                self.on_stuck()
                return
