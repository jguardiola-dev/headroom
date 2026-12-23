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
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if is_answering(runtime):
            return 0
        time.sleep(0.15)
    return 1


def take_single_instance(runtime):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    name = hashlib.sha256(str(runtime.resolve()).lower().encode()).hexdigest()[:16]
    deadline = time.monotonic() + 8
    while True:
        handle = kernel32.CreateMutexW(None, False, f"Local\\Headroom-{name}")
        if handle and ctypes.get_last_error() != ERROR_ALREADY_EXISTS:
            return handle
        if handle:
            kernel32.CloseHandle(handle)
        # Without its address file the other one is starting, or on its way out.
        if (runtime / "endpoint.json").exists() or time.monotonic() > deadline:
            return None
        time.sleep(0.2)


def run(args, runtime):
    from alerts import Alerts
    from autolimit import AutoLimit
    from connect import Agents
    from courtesy import BELOW_PRIORITY, IDLE_PRIORITY, Courtesy
    from family import Family
    from governor import Governor
    from history import History
    from limiter import Limiter
    from panel import Panel, make_dpi_aware
    from presence import Presence
    from sensors import Sensors, SimulatedSensors
    from server import HeadroomServer
    from settings import Settings
    from startup import Startup
    from titles import Titles
    from tray import Tray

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
    alerts = Alerts(config, lambda name: limiter.can_limit(name) and limiter.share(name) is None)
    auto_limit = AutoLimit(config, limiter)
    sensors = SimulatedSensors(args.sim) if args.sim else Sensors(family)
    latest = [None]
    stopping = threading.Event()

    def sample_forever():
        while not stopping.is_set():
            started = time.monotonic()
            try:
                sample = sensors.read()
                game, away = presence.update(time.monotonic())
                limiter.game_pid = presence.game_pid
                with lock:
                    governor.set_mode(game, away, presence.is_open)
                    governor.observe(sample)
                    governor.tick(time.monotonic())
                    state = governor.snapshot(time.monotonic())
                latest[0] = sample
                history.observe(sample, state)
                auto_limit.update(state, time.monotonic())
                limiter.apply()
            except Exception:
                # The governor reports itself blind once readings go stale.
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
    titles, sessions = Titles(), {}
    panel = Panel(governor, lock, lambda: latest[0], time.monotonic, settings, limiter, alerts, dock=not args.float,
                  startup=startup, auto_limit=auto_limit, was_game=lambda name: name in presence.seen,
                  game_pid=lambda: presence.game_pid, history=history, agents=agents, make_tray=Tray,
                  title_of=lambda session: titles.name(session, *sessions.get(session, ())))
    panel.root.report_callback_exception = lambda *_: log_error(runtime)
    token = secrets.token_urlsafe(32)
    server = HeadroomServer(governor, lock, token, on_quit=panel.quit_event.set, on_show=panel.show_event.set, say=panel.words,
                            on_session=lambda session, transcript, folder: sessions.update({session: (transcript, folder)}))
    server.start()
    sampler = threading.Thread(target=sample_forever, daemon=True)
    sampler.start()

    endpoint = runtime / "endpoint.json"
    draft = runtime / "endpoint.tmp"
    draft.write_text(json.dumps({"port": server.port, "token": token, "pid": os.getpid(),
                                 "version": own_version()}), "utf-8")
    os.replace(draft, endpoint)
    try:
        panel.run()
    finally:
        stopping.set()
        sampler.join(3)
        # Each on its own: one that fails must not leave the others undone, nor
        # pass a deliberate close for a crash.
        for undo in (limiter.restore_all, courtesy.close, history.close):
            try:
                undo()
            except Exception:
                log_error(runtime)
    # Reached only on a deliberate close; a crash leaves the file, which is how
    # the plugin tells the two apart.
    endpoint.unlink(missing_ok=True)
    server.stop()
    sensors.close()


def log_error(runtime):
    global last_error
    error = traceback.format_exc()
    if error == last_error:  # The same fault every second says nothing new.
        return
    last_error = error
    log = runtime / "error.log"
    try:
        if log.exists() and log.stat().st_size > 200_000:
            log.unlink()
        with log.open("a", encoding="utf-8") as file:
            file.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + error + "\n")
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--runtime", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--sim", type=Path)
    parser.add_argument("--float", action="store_true")
    args = parser.parse_args()
    args.runtime.mkdir(parents=True, exist_ok=True)
    if args.launch:
        return launch(args.runtime, [a for a in sys.argv[1:] if a != "--launch"])
    mutex = take_single_instance(args.runtime)
    if mutex is None:
        return 0
    try:
        run(args, args.runtime)
    except Exception:
        log_error(args.runtime)
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
