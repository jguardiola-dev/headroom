"""The strip docked to the right edge of the rightmost screen."""
import ctypes
import math
import queue
import threading
import time
import tkinter as tk
import winsound
from ctypes import wintypes as w

from alerts import KINDS
from clearance import MONITORINFO, Keeper
from governor import REASONS
from limiter import SHARES
from surface import SURFACE, WIDTH, Surface
from taskbar import TaskbarButton
from views import TABS, Views
from words import Words

ABM_NEW, ABM_REMOVE, ABM_QUERYPOS, ABM_SETPOS = 0, 1, 2, 3
ABE_RIGHT = 2
HWND_TOPMOST, HWND_NOTOPMOST, HWND_BOTTOM = -1, -2, 1
SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE = 0x10, 0x2, 0x1
VK_LBUTTON, VK_RBUTTON = 1, 2
# A press on the icon also counts as clicking elsewhere, and people click icons twice:
# within this, it is one and the same.
SAME_CLICK_S = 0.6
UNDO_S = 20
GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = -20, 0x80, 0x08000000


class APPBARDATA(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uCallbackMessage", w.UINT),
                ("uEdge", w.UINT), ("rc", w.RECT), ("lParam", w.LPARAM)]


user32 = ctypes.WinDLL("user32")
shell32 = ctypes.WinDLL("shell32")
shcore = ctypes.WinDLL("shcore")
MONITORENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HMONITOR, w.HDC, ctypes.POINTER(w.RECT), w.LPARAM)
user32.EnumDisplayMonitors.argtypes = [w.HDC, ctypes.POINTER(w.RECT), MONITORENUMPROC, w.LPARAM]
user32.GetMonitorInfoW.argtypes = [w.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.GetAncestor.argtypes, user32.GetAncestor.restype = [w.HWND, w.UINT], w.HWND
user32.GetForegroundWindow.restype = w.HWND
user32.GetAsyncKeyState.argtypes, user32.GetAsyncKeyState.restype = [ctypes.c_int], ctypes.c_short
user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
user32.SetWindowPos.argtypes = [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]
user32.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
user32.SetWindowLongW.argtypes = [w.HWND, ctypes.c_int, w.LONG]
user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
shell32.SHAppBarMessage.argtypes = [w.DWORD, ctypes.POINTER(APPBARDATA)]
shell32.SHAppBarMessage.restype = ctypes.c_size_t
shcore.GetDpiForMonitor.argtypes = [w.HMONITOR, ctypes.c_int, ctypes.POINTER(w.UINT), ctypes.POINTER(w.UINT)]


def make_dpi_aware():
    """Real pixels on every screen. Must run before Tk creates a window."""
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    # A name of its own, or the taskbar would group it with other Python programs.
    shell32.SetCurrentProcessExplicitAppUserModelID("Headroom.Panel")


def edges(rect):
    return rect.left, rect.top, rect.right, rect.bottom


def rightmost_monitor():
    """(monitor edges, work area edges, scale) of the screen furthest right."""
    found = []

    def visit(handle, _dc, _rect, _data):
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        x, y = w.UINT(96), w.UINT(96)
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            shcore.GetDpiForMonitor(handle, 0, ctypes.byref(x), ctypes.byref(y))
            found.append((edges(info.rcMonitor), edges(info.rcWork), x.value / 96))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(visit), 0)
    return max(found, key=lambda m: m[0][2]) if found else None


def make_quiet_window(window):
    """No taskbar button, and clicking it leaves the keyboard where it was."""
    window.withdraw()
    window.overrideredirect(True)
    window.configure(bg=SURFACE)
    window.update_idletasks()
    hwnd = user32.GetAncestor(window.winfo_id(), 2)
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
    return hwnd


def put(window, hwnd, left, top, right, bottom, is_behind=False):
    window.geometry(f"{right - left}x{bottom - top}+{left}+{top}")
    window.deiconify()
    window.update_idletasks()
    # Showing it brings it up: behind a game it has to be sent back.
    user32.SetWindowPos(hwnd, HWND_BOTTOM if is_behind else HWND_TOPMOST, left, top, right - left, bottom - top, SWP_NOACTIVATE)


class Panel(Views):
    def __init__(self, governor, lock, latest, clock, settings, limiter, alerts, dock=True, startup=None,
                 auto_limit=None, history=None, agents=None, title_of=lambda session: "", was_game=lambda name: False, game_pid=lambda: None, templates=None, make_tray=None, activity=None,
                 told=lambda: [], deaf=lambda: []):
        """latest() -> last Sample or None; clock() -> the governor's time; title_of(session) -> its name;
        make_tray(menu) -> the icon by the clock; activity -> what each agent is doing; was_game(exe name) -> whether it was taken for a game by itself;
        told() and deaf() -> the sessions told that they fill the memory, and those that could not be."""
        self.governor, self.lock, self.latest, self.clock = governor, lock, latest, clock
        self.settings, self.limiter, self.alerts = settings, limiter, alerts
        self.dock, self.startup, self.auto_limit = dock, startup, auto_limit
        self.history, self.agents, self.title_of, self.was_game = history, agents, title_of, was_game
        self.activity = activity
        self.told, self.deaf = told, deaf
        self.words, self.templates = Words(settings.config), templates or REASONS
        self.page, self.tab = None, TABS[0]  # None shows the readings
        self.scroll = 0  # of the page that tells it all
        self.candidates = []  # programs the options offer to slow, or to take for games
        self.other_agents = []
        self.pictures, self.notice = {}, ""
        self.undo = None  # (what was done, how to undo it, until when it is offered)
        if not settings.is_read:
            def forget():
                self.undo = None

            self.undo = self.say("config.json has an error: these are the original values. Yours are in config.json.bad"), forget, math.inf
        self.is_sure = False  # the reset has been pressed once
        self.order = []  # of the programs, kept while the pointer is over them
        self.is_minimized = settings.config["start_minimized"] or settings.state.get("minimized") is True
        if dock and not settings.config["always_visible"]:
            self.is_minimized = True  # It opens over the other apps: never unasked.
        self.front = None  # the window in front since it opened
        self.changed_at = -SAME_CLICK_S  # when it was last opened or put away
        self.quit_event, self.show_event = threading.Event(), threading.Event()
        self.is_open = threading.Event()  # is_minimized the other way round, to wait for it
        if not self.is_minimized:
            self.is_open.set()
        self.placed = None
        self.is_registered = False
        self.is_behind = False
        self.keeper = Keeper(game_pid=game_pid)
        self.active = {}  # kind -> the alert that is on and has not been dismissed

        self.root = tk.Tk()
        self.root.title("Headroom")
        self.sheet = Surface(self.root)
        self.hwnd = make_quiet_window(self.root)
        left, top = rightmost_monitor()[0][:2]
        self.button = TaskbarButton(self.root, left + 100, top + 100, self.press, self.dismiss)
        self.tray = make_tray(self.menu) if make_tray else None

    # -- placement -------------------------------------------------------

    def place(self):
        screen = rightmost_monitor()
        if screen is None or (self.placed and self.is_in_place(*screen)):
            return
        monitor, work, scale = screen
        self.sheet.scale = scale
        if self.is_minimized:
            self.unreserve()
            self.keeper.give_back()
            self.root.withdraw()
            self.is_behind = False
            self.placed = (monitor, rightmost_monitor()[1], scale, True, None, None)
            return
        if self.is_pinned():
            rect = self.reserve(monitor, round(WIDTH * scale))
        else:
            self.unreserve()
            self.keeper.give_back()
            self.is_behind = False
            work = rightmost_monitor()[1]
            rect = (work[2] - round(WIDTH * scale), work[1], work[2], work[3])
        put(self.root, self.hwnd, *rect, self.is_behind)
        self.placed = (monitor, rightmost_monitor()[1], scale, False, rect, self.is_pinned())

    def is_in_place(self, monitor, work, scale):
        """False once a screen, the taskbar or our own reservation has changed."""
        rect = w.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(rect))
        if self.is_minimized:
            return self.placed == (monitor, work, scale, True, None, None)
        return self.placed == (monitor, work, scale, False, edges(rect), self.is_pinned())

    def is_pinned(self):
        """Always visible: the other apps make room. Otherwise it goes over them until a click elsewhere."""
        return self.dock and self.settings.config["always_visible"]

    def press(self):
        """The icon by the clock, or the taskbar button: opens the strip or hides it."""
        if time.monotonic() - self.changed_at < SAME_CLICK_S:
            return
        self.minimize(not self.is_minimized)

    def reserve(self, monitor, width):
        """Reserve the edge the way the taskbar does, so windows stay clear of it."""
        self.keeper.note(monitor, monitor[2] - width)
        # Made anew each time: if Explorer restarted, it forgot the last one.
        self.unreserve()
        data = APPBARDATA(cbSize=ctypes.sizeof(APPBARDATA), hWnd=self.hwnd, uEdge=ABE_RIGHT)
        self.is_registered = bool(shell32.SHAppBarMessage(ABM_NEW, ctypes.byref(data)))
        data.rc = w.RECT(monitor[2] - width, monitor[1], monitor[2], monitor[3])
        shell32.SHAppBarMessage(ABM_QUERYPOS, ctypes.byref(data))
        data.rc.left = data.rc.right - width
        shell32.SHAppBarMessage(ABM_SETPOS, ctypes.byref(data))
        return edges(data.rc)

    def unreserve(self):
        if self.is_registered:
            data = APPBARDATA(cbSize=ctypes.sizeof(APPBARDATA), hWnd=self.hwnd)
            shell32.SHAppBarMessage(ABM_REMOVE, ctypes.byref(data))
            self.is_registered = False

    def minimize(self, on):
        self.is_minimized, self.changed_at = on, time.monotonic()
        (self.is_open.clear if on else self.is_open.set)()
        self.page = None  # It opens on the readings.
        self.front = None
        self.is_pressed()  # Or a press from before it opened would count.
        self.button.call(False)
        self.settings.remember("minimized", on)
        self.placed = None
        self.place()
        self.draw()

    def share_screen(self):
        """Keep every app clear of the strip."""
        if not self.placed or not self.placed[5]:
            return
        monitor, rect = self.placed[0], self.placed[4]
        is_behind = self.keeper.keep_clear(monitor, rect[0])
        if is_behind != self.is_behind:
            self.is_behind = is_behind
            order = HWND_BOTTOM if is_behind else HWND_TOPMOST
            user32.SetWindowPos(self.hwnd, order, 0, 0, 0, 0, SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE)

    # -- what the user does ------------------------------------------------

    def change(self, action):
        with self.lock:
            action()
        self.draw()

    def by_hand(self, name, act):
        if self.auto_limit:
            self.auto_limit.by_hand(name, act)
        else:
            act()

    def cycle(self, name):
        self.by_hand(name, lambda: self.limiter.cycle(name))
        self.draw()

    def limit(self, name):
        self.by_hand(name, lambda: self.limiter.set(name, SHARES[0]))
        self.dismiss()

    def show_page(self, page):
        self.page, self.notice, self.is_sure, self.scroll = page, "", False, 0
        self.find_agents()
        # Kept as they were when the options opened: a list that moved would be clicked wrong.
        sample, config = self.latest(), self.settings.config
        chosen = sorted({*config["auto_limit"], *config["games"], *config["not_games"]})
        self.candidates = chosen + [p.name.lower() for p in (sample.procs if sample else [])
                                    if self.limiter.can_limit(p.name) and p.name.lower() not in chosen]
        self.draw()

    def show_tab(self, tab):
        self.tab, self.notice, self.is_sure = tab, "", False
        self.find_agents()
        self.draw()

    def find_agents(self):
        """Looks through the PC's folders: too slow for every redraw."""
        self.other_agents = self.agents.found() if self.agents else []

    def pin(self, on):
        self.settings.switch("always_visible", on)
        self.place()

    def not_a_game(self, game):
        name = game.lower() + ".exe"
        was_chosen = name in self.settings.config["games"]

        def undo():
            self.undo = None
            self.settings.switch_name("not_games", name, False)
            if was_chosen:
                self.settings.switch_name("games", name, True)

        self.undo = self.say("{game} is no longer a game. Undo", game=game), undo, self.clock() + UNDO_S
        self.change(lambda: self.settings.switch_name("not_games", name, True))

    def set_game(self, name, on):
        """One taken for a game by itself has to be told not to be."""
        if on or not self.was_game(name):
            self.settings.switch_name("games", name, on)
        if self.was_game(name):
            self.settings.switch_name("not_games", name, not on)

    def reset(self):
        if self.is_sure:
            self.settings.reset_limits()
        self.is_sure = not self.is_sure

    def connect(self, agent, on):
        try:
            self.agents.set(agent.key, on)
            self.find_agents()
        except (OSError, ValueError):
            self.notice = self.say("{name}'s settings file has an error: not changed", name=agent.name)
            return
        self.notice = self.say("In Codex, accept it with /hooks" if on and agent.key == "codex" else "Restart {name} to apply it", name=agent.name)

    def let_next(self):
        self.change(lambda: self.governor.let_next_through(self.clock()))

    # -- alerts ----------------------------------------------------------

    def check_alerts(self):
        with self.lock:
            state = self.governor.snapshot(self.clock())
        new = self.alerts.update(state, self.latest(), self.clock())
        self.active = {kind: alert for kind, alert in self.active.items() if self.alerts.is_on(kind)}
        if new:
            self.active[new.kind] = new
            if self.is_minimized:
                self.button.call(True)
            if self.settings.config["alert_sound"] and not state["mode"]["game"]:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        elif not self.active:
            self.button.call(False)

    @property
    def alert(self):
        """The most pressing of what is on and has not been dismissed."""
        return next((self.active[kind] for kind in KINDS if kind in self.active), None)

    def dismiss(self):
        """What is in sight; another that is still on takes its place."""
        if self.alert:
            if self.alert.kind == "gave_up":
                with self.lock:
                    self.governor.gave_up.clear()
            del self.active[self.alert.kind]
        if self.page == "details":
            self.page = None
        self.button.call(False)
        self.draw()

    # -- running ---------------------------------------------------------

    def run(self):
        self.place()
        self.root.after(0, self.every_second)
        self.root.after(200, self.watch_requests)
        self.root.after(300, self.watch_apps)
        try:
            self.root.mainloop()
        finally:
            self.unreserve()
            self.keeper.give_back()
            if self.tray:
                self.tray.close()

    def every_second(self):
        # Rescheduled first: one failed frame must not freeze the panel.
        self.root.after(1000, self.every_second)
        self.place()
        self.check_alerts()
        self.draw()

    def watch_apps(self):
        self.root.after(300, self.watch_apps)
        self.share_screen()

    def watch_requests(self):
        if self.quit_event.is_set():
            self.root.quit()
            return
        self.root.after(50, self.watch_requests)
        if self.show_event.is_set():
            self.show_event.clear()
            self.show()
        self.hide_if_left()
        while self.tray:
            try:
                asked = self.tray.asked.get_nowait()
            except queue.Empty:
                break
            {"press": self.press, "hold": self.toggle_hold, "options": self.open_options, "quit": self.quit_event.set}[asked]()

    def is_pressed(self):
        """Whether a mouse button is down, or has been since it was last asked."""
        return any([user32.GetAsyncKeyState(key) for key in (VK_LBUTTON, VK_RBUTTON)])

    def hide_if_left(self):
        """Without a place of its own, a click elsewhere puts it away."""
        if self.is_minimized or self.is_pinned() or not self.dock or not self.placed:
            return
        is_pressed = self.is_pressed()
        if time.monotonic() - self.changed_at < SAME_CLICK_S:
            return
        # Some clicks are not told, as those on a program run as administrator; nor is Alt+Tab.
        front = user32.GetForegroundWindow()
        self.front = self.front or front
        if front and front != self.front:
            self.minimize(True)
            return
        if not is_pressed:
            return
        point, (left, top, right, bottom) = w.POINT(), self.placed[4]
        user32.GetCursorPos(ctypes.byref(point))
        if not (left <= point.x < right and top <= point.y < bottom):
            self.minimize(True)

    def menu(self):
        """The icon's menu. Asked for from its own thread: it only reads."""
        with self.lock:
            is_held = self.governor.snapshot(self.clock())["status"] == "manual"
        return [("press", self.say("Open" if self.is_minimized else "Hide")),
                ("options", self.say("Options")),
                ("hold", self.say("Resume new work" if is_held else "Pause new work")), None,
                ("quit", self.say("Close Headroom (stops holding)"))]

    def toggle_hold(self):
        with self.lock:
            is_held = self.governor.snapshot(self.clock())["status"] == "manual"
        self.change(lambda: self.governor.set_manual_hold(not is_held))

    def open_options(self):
        self.show()
        self.show_page("options")

    def show(self):
        if self.is_minimized:
            self.minimize(False)
