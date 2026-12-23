"""Loopback HTTP front end for a Governor."""

import hmac
import json
import math
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 64 * 1024
MAX_LABEL = 160
MAX_WAIT_S = 25.0
RECHECK_S = 0.2


class _Reject(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _text(body, key, default=""):
    value = body.get(key, default)
    if not isinstance(value, str):
        raise _Reject(400)
    return value


def _wait_s(body):
    value = body.get("wait_s", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _Reject(400)
    return min(max(float(value), 0.0), MAX_WAIT_S)


class _Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, format, *args):
        # Nothing is logged: bodies are private and stderr is None under pythonw.
        pass

    def do_GET(self):
        self._handle(self._get)

    def do_POST(self):
        self._handle(self._post)

    def _handle(self, route):
        try:
            route(self._read_body())
        except _Reject as reject:
            self._send(reject.code, {"error": reject.code})
            if reject.code == 413:
                self._drain()
        except OSError:
            self.close_connection = True

    def _read_body(self):
        """Checks the request and consumes its body; closing with unread data resets the socket."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise _Reject(400)
        if length < 0:
            raise _Reject(400)
        if length > MAX_BODY:
            raise _Reject(413)
        data = self.rfile.read(length) if length else b""
        given = self.headers.get("X-Headroom-Token", "").encode("utf-8", "replace")
        if "Origin" in self.headers or not hmac.compare_digest(given, self.server.token):
            raise _Reject(403)
        return data

    def _drain(self):
        """Lets a client that is still sending an oversize body receive the 413."""
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(0.2)
            end = time.monotonic() + 1.0
            while time.monotonic() < end and self.connection.recv(65536):
                pass
        except OSError:
            pass

    def _send(self, code, payload):
        data = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()
            return True
        except OSError:
            self.close_connection = True
            return False

    def _get(self, _data):
        if self.path != "/state":
            raise _Reject(404)
        with self.server.lock:
            now = time.monotonic()
            self.server.governor.tick(now)
            snapshot = self.server.governor.snapshot(now)
        self._send(200, snapshot)

    def _post(self, data):
        try:
            body = json.loads(data.decode("utf-8")) if data else {}
        except (ValueError, RecursionError):
            raise _Reject(400)
        if not isinstance(body, dict):
            raise _Reject(400)

        server = self.server
        governor = server.governor
        if self.path == "/acquire":
            kind = body.get("kind")
            if kind not in ("normal", "heavy"):
                raise _Reject(400)
            label = _text(body, "label")[:MAX_LABEL]
            session = _text(body, "session")[:MAX_LABEL]
            wait_s = _wait_s(body)
            with server.lock:
                ticket = governor.request(kind, label, session, time.monotonic())
            self._long_poll(ticket, wait_s, new=True)
        elif self.path == "/wait":
            self._long_poll(_text(body, "ticket", None), _wait_s(body))
        elif self.path in ("/release", "/cancel"):
            ticket = _text(body, "ticket", None)
            with server.lock:
                action = governor.release if self.path == "/release" else governor.cancel
                action(ticket, time.monotonic())
            self._send(200, {"ok": True})
        elif self.path == "/renew":
            ticket = _text(body, "ticket", None)
            with server.lock:
                renewed = governor.renew(ticket, time.monotonic())
            self._send(200, {"ok": renewed})
        elif self.path == "/hold":
            if not isinstance(body.get("on"), bool):
                raise _Reject(400)
            with server.lock:
                governor.set_manual_hold(body["on"])
            self._send(200, {"ok": True})
        elif self.path == "/next":
            with server.lock:
                governor.let_next_through(time.monotonic())
            self._send(200, {"ok": True})
        elif self.path == "/quit":
            self._send(200, {"ok": True})
            server.on_quit()
        elif self.path == "/show":
            self._send(200, {"ok": True})
            server.on_show()
        else:
            raise _Reject(404)

    def _long_poll(self, ticket, wait_s, new=False):
        server = self.server
        deadline = time.monotonic() + wait_s
        while True:
            # A client that has left must not be polled for: that could grant it a lease.
            if self._client_gone():
                self.close_connection = True
                # A new ticket's id never reached the client, so nobody else can drop it.
                if new:
                    with server.lock:
                        server.governor.cancel(ticket, time.monotonic())
                return
            with server.lock:
                now = time.monotonic()
                server.governor.tick(now)
                result = server.governor.poll(ticket, now)
            if result["status"] != "queued" or now >= deadline or server.stopping.is_set():
                break
            server.stopping.wait(min(RECHECK_S, deadline - now))

        result["ticket"] = ticket
        granted = result["status"] == "granted"
        if (granted and self._client_gone()) or not self._send(200, result):
            if granted or new:
                with server.lock:
                    server.governor.release(ticket, time.monotonic())
            self.close_connection = True

    def _client_gone(self):
        # Writing to a closed peer usually succeeds, so look for the end of stream instead.
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and not self.connection.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):
            return True


class HeadroomServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows address reuse would let another process take over the port.
    allow_reuse_address = False

    def __init__(self, governor, lock: threading.RLock, token: str, on_quit=lambda: None,
                 on_show=lambda: None):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.governor = governor
        self.lock = lock
        self.token = token.encode("utf-8")
        self.on_quit, self.on_show = on_quit, on_show
        self.port = self.server_address[1]
        self.stopping = threading.Event()
        self._thread = None

    def handle_error(self, request, client_address):
        pass

    def start(self):
        self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.1},
                                        name="headroom-http", daemon=True)
        self._thread.start()

    def stop(self):
        self.stopping.set()
        # shutdown() blocks forever if serve_forever never ran.
        if self._thread is not None:
            self.shutdown()
            self._thread.join()
            self._thread = None
        self.server_close()
