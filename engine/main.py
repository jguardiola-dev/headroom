"""Headroom: samples the PC, holds new work over its limits, draws the panel.

  python main.py --launch      start it in the background (or find it running)
  python main.py               run it here
  --runtime DIR   where endpoint.json and config.json live (default ~/.headroom)
  --sim FILE      read made-up sensor values from a JSON file, for testing
  --float         do not reserve the screen edge
"""
import argparse
import ctypes
import hashlib
import http.client
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_RUNTIME = Path.home() / ".headroom"
ERROR_ALREADY_EXISTS, ABOVE_NORMAL_PRIORITY = 183, 0x8000
CLOSE_S = 20  # For the usual way out, before the hard one.
ACTIVITY_S = 2
last_error = None


def call(runtime, path, body=None):
    """The panel's answer and what endpoint.json says of it, or None."""
    try:
        at = json.loads((runtime / "endpoint.json").read_text("utf-8"))
        request = urllib.request.Request(
            f"http://127.0.0.1:{at['port']}{path}", body, {"X-Headroom-Token": at["token"]})
        # No proxy: a system proxy must never see a request for this machine.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=3) as reply:
            return (json.load(reply), at) if reply.status == 200 else None
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None


def is_answering(runtime):
    return call(runtime, "/state") is not None


def own_version():
    try:
        manifest = json.loads((HERE.parent / ".claude-plugin" / "plugin.json").read_text("utf-8"))
        return [int(part) for part in manifest["version"].split(".")]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def launch(runtime, passed):
    answer = call(runtime, "/state")
    if answer:
        state, at = answer
        version = at.get("version")
        if not isinstance(version, list) or version >= own_version():
            return 0
        # What it is holding would run unheld while it is replaced: leave it for another time.
        if state["waiting"] or state["running"] or state["status"] == "manual":
            return 0
        # Windows started the one from before an update: this one takes its place.
        call(runtime, "/quit", b"{}")
        deadline = time.monotonic() + 8
        while (runtime / "endpoint.json").exists():
            if time.monotonic() > deadline:
                return 0
            time.sleep(0.1)
    start(passed)
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if is_answering(runtime):
            return 0
        time.sleep(0.15)
    return 1


def start(passed):
    """Another Headroom in a process of its own, which outlives this one."""
    windowless = Path(sys.executable).with_name("pythonw.exe")
    command = [str(windowless if windowless.exists() else sys.executable), str(HERE / "main.py"), *passed]
    # Above normal: it must keep answering when everything else is starved.
    detached = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.ABOVE_NORMAL_PRIORITY_CLASS)
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   close_fds=True, cwd=Path.home())
    try:
        # Outlive the session that started it, where its job object allows.
        subprocess.Popen(command, creationflags=detached | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
    except OSError:
        subprocess.Popen(command, creationflags=detached, **options)


def die():
    """Ends this process at once. A usual exit runs the libraries' own closing
    code, which waits forever for the thread that one of them has stuck."""
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel32.TerminateProcess(kernel32.GetCurrentProcess(), 1)


def take_single_instance(runtime, again=False):
    """The mutex that only one holds, or None. With `again`, the other is on its way out."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    name = hashlib.sha256(str(runtime.resolve()).lower().encode()).hexdigest()[:16]
    deadline = time.monotonic() + (CLOSE_S + 10 if again else 8)
    while True:
        handle = kernel32.CreateMutexW(None, False, f"Local\\Headroom-{name}")
        if handle and ctypes.get_last_error() != ERROR_ALREADY_EXISTS:
            return handle
        if handle:
            kernel32.CloseHandle(handle)
        # Without its address file the other one is starting, or on its way out.
        if (not again and (runtime / "endpoint.json").exists()) or time.monotonic() > deadline:
            return None
        time.sleep(0.2)


def run(args, runtime):
    from activity import Activity
    from alerts import Alerts
    from autolimit import AutoLimit
    from connect import Agents
    from courtesy import BELOW_PRIORITY, IDLE_PRIORITY, Courtesy
    from family import Family
    from governor import Governor
    from history import History
    from hogs import Hogs
    from limiter import Limiter
    from panel import Panel, make_dpi_aware
    from presence import Presence
    from sensors import Sensors, SimulatedSensors
    from server import HeadroomServer
    from settings import Settings, write_json
    from startup import Startup
    from titles import Titles
    from tray import Tray
    from watchdog import AGAIN_AFTER_S, Watchdog

    make_dpi_aware()
    # Or a full PC would starve the very thing that watches it.
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), ABOVE_NORMAL_PRIORITY)
    settings = Settings(runtime)
    config = settings.config
    governor, lock = Governor(config), threading.RLock()
    # Given what an earlier run that crashed left limited, it lifts it.
    family = None if args.sim else Family()
    limiter = Limiter(save=lambda state: settings.remember("limited", state), saved=settings.state.get("limited"),
                      group_of=family.group_of if family else None)
    courtesy = Courtesy(save=lambda state: settings.remember("yielding", state), saved=settings.state.get("yielding"))
    presence, history = Presence(config), History(runtime / "history.json")
    hogs = Hogs(config, family.session_of) if family else None
    alerts = Alerts(config, lambda name: limiter.can_limit(name) and limiter.share(name) is None)
    auto_limit = AutoLimit(config, limiter)
    endpoint = runtime / "endpoint.json"
    readings, panel, is_stuck, is_unwanted, ending = 0, None, False, False, threading.Lock()
    leaving, has_left = threading.Event(), threading.Event()

    def since(moment):
        return time.time() - moment if isinstance(moment, (int, float)) else float("inf")

    # What the user had set, from the one this takes over from.
    handed = settings.state.get("handed")
    handed = handed if isinstance(handed, dict) and 0 <= since(handed.get("at")) < AGAIN_AFTER_S else {}
    if handed:
        settings.remember("handed", None)
    if handed.get("paused") is True:
        governor.set_manual_hold(True)
    for session in handed.get("preferred") or []:
        governor.prefer(session, True)

    def hand_over():
        """The readings are stuck for good: another process takes over from this one."""
        nonlocal is_stuck
        is_stuck = True
        leaving.set()  # From here on it ends, whatever the rest gets stuck in.
        log_text(runtime, "The readings stopped: starting again.\n")
        try:
            with lock:
                state = governor.snapshot(time.monotonic())
            settings.remember("stuck_at", time.time())
            settings.remember("handed", {
                "at": time.time(), "paused": state["status"] == "manual", "preferred": state["preferred"],
                "shares": {name: share for name, share in list(limiter.shares.items()) if name not in auto_limit.applied}})
        except Exception:
            log_error(runtime)
        if panel:
            panel.quit_event.set()

    def end():
        """Leaves for good with the readings stuck, once whoever calls it."""
        if not ending.acquire(blocking=False):
            time.sleep(CLOSE_S)  # The other caller is at it: leaving first would cut it short.
            die()
        has_left.set()
        try:
            if is_stuck and not is_unwanted:
                # Its address stays, or the plugin would take it for closed on purpose and let the whole queue go.
                for _ in range(3):
                    try:
                        start([*(a for a in sys.argv[1:] if a != "--again"), "--again"])
                        break
                    except OSError:
                        log_error(runtime)
                        time.sleep(1)
            else:
                forget(endpoint)
        finally:
            die()

    def close_for_good():
        nonlocal is_unwanted
        is_unwanted = True  # Even while another is about to take over.
        panel.quit_event.set()

    def see_it_out():
        """Whatever closing gets stuck in, it ends."""
        leaving.wait()
        if not has_left.wait(CLOSE_S):
            end()

    # Both before the sensors, which can hang while they open; later a thread may not even start.
    threading.Thread(target=see_it_out, daemon=True).start()
    watchdog = Watchdog(lambda: readings, hand_over,
                        AGAIN_AFTER_S if 0 <= since(settings.state.get("stuck_at")) < AGAIN_AFTER_S else 0)
    watchdog.start()
    sensors = SimulatedSensors(args.sim) if args.sim else Sensors(family)
    latest = [None]
    stopping = threading.Event()

    def sample_forever():
        nonlocal readings
        while not stopping.is_set():
            started = time.monotonic()
            fresh = None
            try:
                sample = sensors.read()
                game, away = presence.update(time.monotonic())
                limiter.game_pid = presence.game_pid
                with lock:
                    governor.set_mode(game, away, presence.is_open)
                    governor.observe(sample)
                    governor.tick(time.monotonic())
                    state = governor.snapshot(time.monotonic())
                fresh = sample, state
                latest[0] = sample
                history.observe(sample, state)
                auto_limit.update(state, time.monotonic())
                limiter.apply()
            except Exception:
                # The governor reports itself blind once readings go stale.
                log_error(runtime)
            try:  # Apart: telling who fills the memory may not stop anything else.
                if hogs and fresh:
                    hogs.update(*fresh, family.spared(presence.open_pid, ()), time.monotonic())
            except Exception:
                log_error(runtime)
            try:  # Apart: nothing above may leave the agents slowed after a game.
                game = presence.game_pid
                if family and (game or config["background"]):
                    # What has a window is being used, whoever opened it.
                    shown = presence.shown()
                    spared = family.spared(presence.game_pid, shown)
                    courtesy.apply(family.agent_work() - spared, IDLE_PRIORITY if game else BELOW_PRIORITY, spared | shown)
                else:
                    courtesy.lift()
            except Exception:
                log_error(runtime)
            readings += 1
            stopping.wait(max(0.05, config["sample_s"] - (time.monotonic() - started)))

    # A trial run in another folder must not change what starts with Windows, nor other agents.
    is_default = runtime == DEFAULT_RUNTIME
    startup = Startup(HERE / "main.py") if is_default else None
    agents = Agents(HERE.parent, runtime=runtime) if is_default else None
    for kept in filter(None, (startup, agents)):
        try:
            kept.refresh()
        except (OSError, ValueError):
            log_error(runtime)  # Not a reason to go without the panel.
    for name, share in (handed.get("shares") or {}).items():
        try:
            limiter.set(name, share)
        except Exception:
            log_error(runtime)
    titles, sessions = Titles(), {}
    activity = None if args.sim else Activity()

    def watch_agents():
        """Only while there is someone to see it."""
        while not stopping.is_set():
            panel.is_open.wait()
            activity.refresh()
            if stopping.wait(ACTIVITY_S):
                return
            if not panel.is_open.is_set():
                activity.clear()  # Or it would open on what they were doing then.

    panel = Panel(governor, lock, lambda: latest[0], time.monotonic, settings, limiter, alerts, dock=not args.float,
                  startup=startup, auto_limit=auto_limit, was_game=lambda name: name in presence.seen,
                  game_pid=lambda: presence.game_pid, history=history, agents=agents, make_tray=Tray,
                  title_of=lambda session: title_of(session, sessions, titles, activity), activity=activity,
                  told=lambda: hogs.told if hogs else [], deaf=lambda: hogs.deaf if hogs else [])
    panel.root.report_callback_exception = lambda *_: log_error(runtime)
    token = secrets.token_urlsafe(32)
    server = HeadroomServer(governor, lock, token, on_quit=close_for_good, on_show=panel.show_event.set, say=panel.words,
                            on_session=lambda session, transcript, folder: sessions.update({session: (transcript, folder)}),
                            take_note=lambda ids, is_pending: hogs.take(ids, time.monotonic(), is_pending) if hogs else None,
                            confirm_note=lambda session: hogs.confirm(session, time.monotonic()) if hogs else None)
    server.start()
    sampler = threading.Thread(target=sample_forever, daemon=True)
    if activity:
        threading.Thread(target=watch_agents, daemon=True).start()

    write_json(endpoint, {"port": server.port, "token": token, "pid": os.getpid(), "version": own_version()})
    sampler.start()  # The last one: if it hangs at once, Windows may start no more threads.
    try:
        panel.run()
    finally:
        watchdog.stop_event.set()
        leaving.set()
        stopping.set()
        sampler.join(3)
        # Each on its own: one that fails must not leave the others undone, nor
        # pass a deliberate close for a crash.
        for undo in (limiter.restore_all, courtesy.close, history.close):
            try:
                undo()
            except Exception:
                log_error(runtime)
        if is_stuck or sampler.is_alive():
            end()
    # Reached only on a deliberate close; a crash leaves the file, which is how
    # the plugin tells the two apart.
    forget(endpoint)
    server.stop()
    sensors.close()
    has_left.set()


def title_of(session, told, titles, activity):
    """Its name, from what it told of itself and from its transcript, wherever that was found."""
    path, folder = told.get(session) or ("", "")
    # Some ask for nothing, or do not say where theirs is.
    return titles.name(session, activity and activity.path(session) or path, folder)


def forget(endpoint):
    for _ in range(20):
        try:
            return endpoint.unlink(missing_ok=True)
        except OSError:  # Someone is reading it.
            time.sleep(0.05)


def log_error(runtime):
    global last_error
    error = traceback.format_exc()
    if error == last_error:  # The same fault every second says nothing new.
        return
    last_error = error
    log_text(runtime, error)


def log_text(runtime, text):
    log = runtime / "error.log"
    try:
        if log.exists() and log.stat().st_size > 200_000:
            log.unlink()
        with log.open("a", encoding="utf-8") as file:
            file.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + text + "\n")
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--runtime", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--sim", type=Path)
    parser.add_argument("--float", action="store_true")
    parser.add_argument("--again", action="store_true", help=argparse.SUPPRESS)  # Started by one that got stuck.
    args = parser.parse_args()
    args.runtime.mkdir(parents=True, exist_ok=True)
    if args.launch:
        return launch(args.runtime, [a for a in sys.argv[1:] if a != "--launch"])
    mutex = take_single_instance(args.runtime, args.again)
    if mutex is None:
        return 0
    try:
        run(args, args.runtime)
    except Exception:
        log_error(args.runtime)
        die()  # The readings may be stuck already.
    return 0


if __name__ == "__main__":
    sys.exit(main())
