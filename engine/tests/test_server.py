import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE)

import main as main_module  # noqa: E402
import server as server_module  # noqa: E402
from governor import Governor  # noqa: E402

TOKEN = "test-token"
CFG = {"settle_s": 0, "resume_hold_s": 0.1, "max_heavy": 2, "lease_idle_s": 90, "blind_hold_s": 120, "metric_grace_s": 45,
       "ticket_idle_s": 40, "stale_s": 10,
       "limits": {"ram": {"pause": 85, "resume": 78, "avg_s": 0, "max": 98}}, "trickle_s": 10}


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.governor = Governor(CFG)
        self.lock = threading.RLock()
        self.quit, self.show = threading.Event(), threading.Event()
        self.server = server_module.HeadroomServer(self.governor, self.lock, TOKEN,
                                                   on_quit=self.quit.set, on_show=self.show.set)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.feed(10)

    def feed(self, ram):
        with self.lock:
            self.governor.observe(SimpleNamespace(t=time.monotonic(), ram=ram))

    def recover(self):
        self.feed(10)
        time.sleep(0.15)
        self.feed(10)

    def call(self, method, path, body=None, headers=None, raw=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
        try:
            all_headers = {"X-Headroom-Token": TOKEN}
            all_headers.update(headers or {})
            data = raw if raw is not None else (None if body is None else json.dumps(body))
            connection.request(method, path, body=data, headers=all_headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_the_note_about_the_memory(self):
        asked, told, pending = [], [], []
        self.server.take_note = lambda sessions, is_pending: asked.append(sessions) or pending.append(is_pending) or (
            {"session": "b", "note": "too big"} if "b" in sessions else None)
        self.server.confirm_note = told.append
        self.assertEqual(self.call("POST", "/note", {"sessions": ["a", "b"]}), (200, {"session": "b", "note": "too big"}))
        self.assertEqual(self.call("POST", "/note", {"sessions": ["a"]}), (200, {"note": None}))
        self.call("POST", "/note", {"sessions": ["x" * 999] + ["a"] * 30})
        self.assertEqual((len(asked[-1]), len(asked[-1][0])), (20, server_module.MAX_LABEL))
        self.call("POST", "/note", {"sessions": ["a"], "pending": True})
        self.assertEqual(pending, [False, False, False, True])
        self.assertEqual(told, [])
        self.assertEqual(self.call("POST", "/told", {"session": "b"}), (200, {"ok": True}))
        self.assertEqual(told, ["b"])
        for path, body in (("/note", {}), ("/note", {"sessions": "a"}), ("/note", {"sessions": ["a", 1]}),
                           ("/told", {}), ("/told", {"session": 1})):
            self.assertEqual(self.call("POST", path, body)[0], 400, (path, body))
        for path, body in (("/note", {"sessions": ["b"]}), ("/told", {"session": "b"})):
            self.assertEqual(self.call("POST", path, body, headers={"X-Headroom-Token": "wrong"})[0], 403)
        self.assertEqual((len(asked), told), (4, ["b"]))

    def test_the_note_does_not_wait_for_the_queue(self):
        held, done = threading.Event(), threading.Event()

        def hold():
            with self.lock:
                held.set()
                done.wait(10)

        threading.Thread(target=hold, daemon=True).start()
        self.addCleanup(done.set)
        held.wait(5)
        started = time.monotonic()
        self.assertEqual(self.call("POST", "/note", {"sessions": ["a"]}), (200, {"note": None}))
        self.assertEqual(self.call("POST", "/told", {"session": "a"}), (200, {"ok": True}))
        self.assertLess(time.monotonic() - started, 5)

    def acquire(self, kind="heavy", wait_s=0, label="job"):
        return self.call("POST", "/acquire",
                         {"kind": kind, "label": label, "session": "s", "wait_s": wait_s})

    def state(self):
        return self.call("GET", "/state")[1]

    def test_token_and_origin(self):
        self.assertEqual(self.call("GET", "/state")[0], 200)
        self.assertEqual(self.call("GET", "/state", headers={"X-Headroom-Token": "bad"})[0], 403)
        self.assertEqual(self.call("GET", "/state", headers={"X-Headroom-Token": "é"})[0], 403)
        self.assertEqual(self.call("GET", "/state", headers={"Origin": "http://x"})[0], 403)
        status = self.call("POST", "/quit", {}, headers={"X-Headroom-Token": ""})[0]
        self.assertEqual(status, 403)
        self.assertFalse(self.quit.is_set())

    def test_oversize_body(self):
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=10) as sock:
            sock.sendall((f"POST /hold HTTP/1.1\r\nHost: x\r\nX-Headroom-Token: {TOKEN}\r\n"
                          "Content-Length: 70000\r\n\r\n").encode())
            self.assertIn(b"413", sock.recv(200).split(b"\r\n")[0])
        self.assertEqual(self.call("POST", "/hold", raw=b"x" * 200000)[0], 413)

    def test_malformed_requests(self):
        for raw in (b"{", b"[1]", b"\xff"):
            self.assertEqual(self.call("POST", "/hold", raw=raw)[0], 400, raw)
        self.assertEqual(self.call("POST", "/hold", {"on": "yes"})[0], 400)
        self.assertEqual(self.call("POST", "/acquire", {"kind": "huge"})[0], 400)
        self.assertEqual(self.call("POST", "/wait", {})[0], 400)
        self.assertEqual(self.call("POST", "/nothing", {})[0], 404)

    def test_grant_release_and_long_label(self):
        status, answer = self.acquire(label="x" * 500)
        self.assertEqual((status, answer["status"]), (200, "granted"))
        self.assertEqual(len(self.state()["running"][0]["label"]), 400)
        self.assertEqual(self.call("POST", "/release", {"ticket": answer["ticket"]})[1],
                         {"ok": True})
        self.assertEqual(self.state()["running"], [])

    def test_renew(self):
        ticket = self.acquire()[1]["ticket"]
        self.assertEqual(self.call("POST", "/renew", {"ticket": ticket}), (200, {"ok": True}))
        self.assertEqual(self.call("POST", "/renew", {"ticket": "nope"}), (200, {"ok": False}))
        self.assertEqual(self.call("POST", "/renew", {})[0], 400)

    def test_queued_answer_then_cancel(self):
        self.feed(99)
        answer = self.acquire(wait_s=0.3)[1]
        self.assertEqual(answer["status"], "queued")
        self.assertEqual(answer["position"], 1)
        self.call("POST", "/cancel", {"ticket": answer["ticket"]})
        self.assertEqual(self.state()["waiting"], [])

    def test_said_in_the_users_language_and_given_up_late(self):
        self.server.say = lambda key, **params: "<" + key.format(**params) + ">"
        self.governor.set_manual_hold(True)
        answer = self.call("POST", "/acquire", {"kind": "heavy", "label": "x", "session": "s"})[1]
        self.assertEqual((answer["said"], answer["patient"]), ("<queued #1> · <paused by you>", True))
        self.assertIn("<Paused by you> · <paused by you>", self.call("GET", "/state")[1]["said"])
        self.call("POST", "/cancel", {"ticket": answer["ticket"], "late": True})
        self.assertEqual([one["session"] for one in self.call("GET", "/state")[1]["gave_up"]], ["s"])

    def test_queued_acquire_is_granted_on_recovery(self):
        self.feed(99)
        result = {}
        waiter = threading.Thread(
            target=lambda: result.update(self.acquire(wait_s=10)[1]))
        waiter.start()
        time.sleep(0.4)
        self.assertEqual(result, {})
        self.recover()
        waiter.join(5)
        self.assertFalse(waiter.is_alive())
        self.assertEqual(result["status"], "granted")

    def test_disconnected_waiting_client_gets_no_lease(self):
        self.feed(99)
        body = json.dumps({"kind": "heavy", "label": "gone", "session": "s", "wait_s": 10})
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=10) as sock:
            sock.sendall((f"POST /acquire HTTP/1.1\r\nHost: x\r\nX-Headroom-Token: {TOKEN}\r\n"
                          f"Content-Length: {len(body)}\r\n\r\n{body}").encode())
            time.sleep(0.3)
        time.sleep(0.5)
        self.recover()
        time.sleep(0.5)
        state = self.state()
        self.assertEqual(state["running"], [])
        self.assertEqual(state["waiting"], [])
        self.assertEqual(state["granted_total"], 0)

    def test_grant_to_a_client_that_left_is_released(self):
        with mock.patch.object(server_module._Handler, "_client_gone", side_effect=[False, True]):
            with self.assertRaises((http.client.HTTPException, OSError)):
                self.acquire()
        state = self.state()
        self.assertEqual(state["granted_total"], 1)
        self.assertEqual(state["running"], [])

    def test_a_newer_version_takes_the_place_of_an_idle_older_one(self):
        with tempfile.TemporaryDirectory() as folder:
            endpoint = Path(folder) / "endpoint.json"

            def publish(version):
                endpoint.write_text(json.dumps({"port": self.server.port, "token": TOKEN, "version": version}), "utf-8")

            self.server.on_quit = endpoint.unlink
            with mock.patch.object(main_module, "own_version", lambda: [0, 2, 0]), \
                    mock.patch.object(main_module.subprocess, "Popen", side_effect=lambda *_, **__: publish([0, 2, 0])) as opened:
                def launched_over(version):
                    opened.reset_mock()
                    publish(version)
                    self.assertEqual(main_module.launch(Path(folder), []), 0)
                    return opened.called

                self.assertFalse(launched_over([0, 2, 0]))
                self.assertFalse(launched_over([0, 10, 0]))
                self.governor.set_manual_hold(True)
                self.assertFalse(launched_over([0, 1, 0]))
                self.governor.set_manual_hold(False)
                ticket = self.governor.request("normal", "a", "s", time.monotonic())
                self.assertFalse(launched_over([0, 1, 0]))
                self.governor.cancel(ticket, time.monotonic())
                self.assertTrue(launched_over([0, 1, 0]))

    def test_hold_next_and_quit(self):
        self.assertEqual(self.call("POST", "/hold", {"on": True})[1], {"ok": True})
        ticket = self.acquire()[1]["ticket"]
        self.assertEqual(self.state()["status"], "manual")
        self.call("POST", "/next", {})
        self.assertEqual(self.call("POST", "/wait", {"ticket": ticket, "wait_s": 0})[1]["status"],
                         "granted")
        self.assertEqual(self.call("POST", "/show", {})[1], {"ok": True})
        self.assertTrue(self.show.wait(5))
        self.assertEqual(self.call("POST", "/quit", {})[1], {"ok": True})
        self.assertTrue(self.quit.wait(5))

    def post(self, path, **body):
        return self.call("POST", path, body)

    def test_extra_fields_of_acquire_and_release_by_call(self):
        told = []
        self.server.on_session = lambda *args: told.append((args, self.lock._is_owned()))
        status, answer = self.post("/acquire", kind="heavy", label="job", session="one", agent="a" * 99,
                                   call="c1", transcript="t" * 2000, folder="f", lease_s=600)
        self.assertEqual((status, answer["status"]), (200, "granted"))
        self.post("/acquire", kind="normal", session="one")
        nulls = dict.fromkeys(("agent", "call", "transcript", "folder", "lease_s"))
        self.assertEqual(self.post("/acquire", kind="normal", **nulls)[1]["status"], "granted")
        self.assertEqual(told, [(("one", "t" * 1000, "f"), False)])
        running = self.state()["running"][0]
        self.assertEqual(running["agent"], "a" * 40)
        self.assertEqual(self.governor._tickets[answer["ticket"]].lease_s, 600)
        self.assertEqual(self.post("/release", session="one", call="nope"), (200, {"ok": True}))
        self.assertEqual(len(self.state()["running"]), 1)
        self.assertEqual(self.post("/release", session="one", call="c1"), (200, {"ok": True}))
        self.assertEqual(self.state()["running"], [])

    def test_bad_extra_fields(self):
        for extra in ({"agent": 1}, {"call": 0}, {"transcript": []}, {"folder": 2},
                      {"lease_s": "9"}, {"lease_s": True}):
            self.assertEqual(self.post("/acquire", kind="heavy", **extra)[0], 400, extra)
        self.assertEqual(self.post("/release", call="c")[0], 400)
        self.assertEqual(self.post("/release")[0], 400)
        self.assertEqual(self.post("/cancel", session="s", call="c")[0], 400)
        self.assertEqual(self.post("/first")[0], 400)
        self.assertEqual(self.post("/prefer", session="s", on="yes")[0], 400)
        self.assertEqual(self.post("/prefer", on=True)[0], 400)
        self.assertEqual(self.state()["waiting"], [])

    def test_a_failing_session_callback_costs_no_work(self):
        self.server.on_session = mock.Mock(side_effect=RuntimeError)
        self.assertEqual(self.acquire()[1]["status"], "granted")
        self.server.on_session.assert_called_once()

    def test_first_and_prefer(self):
        self.feed(99)
        self.acquire(label="a")
        second = self.post("/acquire", kind="heavy", label="b", session="t")[1]["ticket"]
        third = self.acquire(label="c")[1]["ticket"]
        self.assertEqual(self.post("/prefer", session="t", on=True), (200, {"ok": True}))
        self.assertEqual(self.post("/first", ticket=third), (200, {"ok": True}))
        state = self.state()
        self.assertEqual([w["label"] for w in state["waiting"]], ["c", "b", "a"])
        self.assertEqual(state["preferred"], ["t"])
        self.assertEqual(self.post("/wait", ticket=second)[1]["position"], 2)

    def test_stop_ends_long_polls(self):
        self.feed(99)
        result = {}
        waiter = threading.Thread(target=lambda: result.update(self.acquire(wait_s=25)[1]))
        waiter.start()
        time.sleep(0.3)
        self.server.stop()
        waiter.join(5)
        self.assertFalse(waiter.is_alive())


if __name__ == "__main__":
    unittest.main()
