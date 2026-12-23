"""The strip docked to the right edge of the rightmost screen."""
import ctypes
import threading
import tkinter as tk
import tkinter.font
import winsound
from ctypes import wintypes as w

from clearance import MONITORINFO, Keeper
from limiter import SHARES
from taskbar import TaskbarButton

SURFACE, INK, INK_2, RULE = "#191919", "#efefef", "#9c9c9c", "#303030"
BUTTON, BUTTON_HOVER = "#262626", "#333333"
# state -> (fill, unfilled track of the same hue)
FILL = {"ok": ("#338ced", "#1b2f45"), "near": ("#fbb315", "#43351a"), "over": ("#dc3c3d", "#45201f")}
GOOD = "#0aac23"
STATES = {
    "ok": ("New work can start", GOOD),
    "tight": ("Heavy jobs are waiting", FILL["near"][0]),
    "holding": ("Holding new work", FILL["over"][0]),
    "manual": ("Paused by you", FILL["near"][0]),
    "blind": ("No readings: not holding", FILL["near"][0]),
}

WIDTH = 252
PAD = 14
METERS = [
    ("cpu_temp", "CPU temperature", "°C"),
    ("gpu_temp", "GPU temperature", "°C"),
    ("cpu", "CPU", "%"),
    ("gpu", "GPU", "%"),
    ("vram", "GPU memory", "%"),
    ("ram", "Memory", "%"),
]
OPTION_LABELS = {"cpu_temp": "CPU heat", "gpu_temp": "GPU heat", "vram": "GPU mem."}

ABM_NEW, ABM_REMOVE, ABM_QUERYPOS, ABM_SETPOS = 0, 1, 2, 3
ABE_RIGHT = 2
HWND_TOPMOST, HWND_NOTOPMOST, HWND_BOTTOM = -1, -2, 1
SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE = 0x10, 0x2, 0x1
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
user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = [w.POINT], w.HWND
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


class Surface:
    """A canvas drawn in logical units, with areas that can be clicked.

    It is redrawn every second, so clicks are matched against a list instead of
    bound to the drawn items: Tk never frees a binding's callback.
    """

    def __init__(self, window, background=SURFACE):
        self.scale = 1.0
        self.canvas = tk.Canvas(window, bg=background, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.areas = []  # (x0, y0, x1, y1, action, what the pointer highlights)
        self.pointer = None
        self.canvas.bind("<Motion>", self._move)
        self.canvas.bind("<Leave>", self._leave)
        self.canvas.bind("<ButtonRelease-1>", self._click)

    def clear(self):
        self.canvas.delete("all")
        self.areas = []

    def px(self, value):
        return round(value * self.scale)

    def height(self):
        return self.canvas.winfo_height() / self.scale

    def text(self, x, y, text, size=12, color=INK, weight="normal", anchor="nw", width=None):
        item = self.canvas.create_text(
            self.px(x), self.px(y), text=text, fill=color, anchor=anchor,
            font=("Segoe UI", -self.px(size), weight), width=self.px(width) if width else 0)
        return self.canvas.bbox(item)[3] / self.scale

    def box(self, x0, y0, x1, y1, fill):
        return self.canvas.create_rectangle(
            self.px(x0), self.px(y0), self.px(x1), self.px(y1), fill=fill, outline="")

    def clip(self, text, size, width):
        """Shorten to one line that fits width."""
        text = " ".join(text.split())
        font = tkinter.font.Font(root=self.canvas, font=("Segoe UI", -self.px(size)))
        if font.measure(text) <= self.px(width):
            return text
        while text and font.measure(text + "…") > self.px(width):
            text = text[:-1]
        return text + "…"

    def rule(self, y):
        self.canvas.create_line(self.px(PAD), self.px(y), self.px(WIDTH - PAD), self.px(y), fill=RULE)
        return y + 12

    def area(self, x0, y0, x1, y1, action, fill=None):
        """A clickable area; fill draws it as a button."""
        item = self.box(x0, y0, x1, y1, fill or self.canvas["bg"])
        self.areas.append((x0, y0, x1, y1, action, item, fill or self.canvas["bg"]))
        self._highlight()

    def button(self, x0, y, x1, label, action, height=30, size=12):
        self.area(x0, y, x1, y + height, action, BUTTON)
        self.text((x0 + x1) / 2, y + height / 2, label, size=size, anchor="center")
        return y + height + 8

    def icon(self, x, y, status, color):
        """Pause bars, or a sign, about 14 units square."""
        if status in ("holding", "manual"):
            self.box(x + 1, y + 1, x + 5, y + 14, color)
            self.box(x + 8, y + 1, x + 12, y + 14, color)
        else:
            self.text(x, y - 3, "✓" if status == "ok" else "!", size=15, color=color, weight="bold")

    def _under(self):
        if self.pointer is None:
            return None
        x, y = self.pointer[0] / self.scale, self.pointer[1] / self.scale
        return next((a for a in reversed(self.areas) if a[0] <= x < a[2] and a[1] <= y < a[3]), None)

    def _highlight(self):
        under = self._under()
        for area in self.areas:
            self.canvas.itemconfigure(area[5], fill=BUTTON_HOVER if area is under else area[6])
        self.canvas.configure(cursor="hand2" if under else "")

    def _move(self, event):
        self.pointer = (event.x, event.y)
        self._highlight()

    def _leave(self, _event):
        self.pointer = None
        self._highlight()

    def _click(self, event):
        self.pointer = (event.x, event.y)
        under = self._under()
        if under:
            under[4]()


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
    if not is_behind:
        user32.SetWindowPos(hwnd, HWND_TOPMOST, left, top, right - left, bottom - top, SWP_NOACTIVATE)


class Panel:
    def __init__(self, governor, lock, latest, clock, settings, limiter, alerts, dock=True, startup=None,
                 auto_limit=None):
        """latest() -> last Sample or None; clock() -> the governor's time."""
        self.governor, self.lock, self.latest, self.clock = governor, lock, latest, clock
        self.settings, self.limiter, self.alerts = settings, limiter, alerts
        self.dock, self.startup, self.auto_limit = dock, startup, auto_limit
        self.is_choosing = False  # the options are shown in place of the readings
        self.candidates = []  # programs the options offer to slow by themselves
        self.is_minimized = settings.config["start_minimized"] or settings.state.get("minimized") is True
        self.quit_event, self.show_event = threading.Event(), threading.Event()
        self.placed = None
        self.is_registered = False
        self.is_behind = False
        self.keeper = Keeper()
        self.alert = None

        self.root = tk.Tk()
        self.root.title("Headroom")
        self.sheet = Surface(self.root)
        self.hwnd = make_quiet_window(self.root)
        left, top = rightmost_monitor()[0][:2]
        self.button = TaskbarButton(self.root, left + 100, top + 100,
                                    self.press, self.quit_event.set)
        self.sheet.canvas.bind("<Button-1>", lambda _event: self.is_pinned() or self.bring_forward())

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
        if not self.is_pinned():
            self.bring_forward()
        self.placed = (monitor, rightmost_monitor()[1], scale, False, rect, self.is_pinned())

    def is_in_place(self, monitor, work, scale):
        """False once a screen, the taskbar or our own reservation has changed."""
        rect = w.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(rect))
        if self.is_minimized:
            return self.placed == (monitor, work, scale, True, None, None)
        return self.placed == (monitor, work, scale, False, edges(rect), self.is_pinned())

    def is_pinned(self):
        """Always visible: the other apps make room. Otherwise they may cover the strip."""
        return self.dock and self.settings.config["always_visible"]

    def is_covered(self):
        """Whether another window is over the strip, near its top, middle or bottom."""
        if self.is_minimized or not self.placed:
            return False
        left, top, right, bottom = self.placed[4]
        points = [w.POINT((left + right) // 2, top + (bottom - top) * part // 8) for part in (1, 4, 7)]
        return any(user32.GetAncestor(user32.WindowFromPoint(point), 2) != self.hwnd for point in points)

    def bring_forward(self):
        """Over the other windows for now, without taking the keyboard or staying there."""
        for order in (HWND_TOPMOST, HWND_NOTOPMOST):
            user32.SetWindowPos(self.hwnd, order, 0, 0, 0, 0, SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE)

    def press(self):
        """The taskbar button: opens the strip, hides it, or uncovers it."""
        if self.is_covered() and not self.is_pinned():
            self.button.blink(False)
            self.bring_forward()
        else:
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
        self.is_minimized = on
        self.button.blink(False)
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

    # -- drawing ---------------------------------------------------------

    def meter(self, y, key, label, unit, metric, detail):
        s, right = self.sheet, WIDTH - PAD
        value = metric["value"] if metric else None
        if value is None:
            s.text(PAD, y, label, color=INK_2)
            s.text(right, y, "no sensor", color=INK_2, anchor="ne")
            return y + 26
        level = max(value, metric["avg"] if metric["avg"] is not None else value)
        state = "over" if metric["over"] else "near" if level > metric["resume"] else "ok"
        fill, track = FILL[state]
        note = {"over": "▲ over limit", "near": "near limit", "ok": detail}[state]
        s.text(PAD, y, label)
        s.text(right, y - 2, f"{value:.0f}{unit}", size=14, weight="bold", anchor="ne")
        top, span = y + 21, right - PAD
        s.box(PAD, top, right, top + 6, track)
        if value > 0:
            s.box(PAD, top, PAD + span * min(value, 100) / 100, top + 6, fill)
        mark = PAD + span * metric["pause"] / 100
        s.box(mark, top - 2, mark + 1, top + 8, INK)
        s.text(PAD, top + 9, note, size=11, color=INK_2)
        self.stepper(top + 8, f"limit {metric['pause']:.0f}{unit}", lambda by: self.settings.move_limit(key, by))
        return top + 34

    def stepper(self, y, label, move, right=WIDTH - PAD):
        """label with - and + to its right."""
        s = self.sheet
        for x, sign, by in ((right - 38, "−", -1), (right - 18, "+", 1)):
            s.area(x, y, x + 18, y + 17, lambda by=by: self.change(lambda: move(by)), BUTTON)
            s.text(x + 9, y + 8, sign, size=12, anchor="center")
        s.text(right - 44, y + 1, label, size=11, color=INK_2, anchor="ne")

    def change(self, action):
        with self.lock:
            action()
        self.draw()

    def draw(self):
        with self.lock:
            state = self.governor.snapshot(self.clock())
        self.button.show(STATES[state["status"]][1], len(state["waiting"]))
        if self.is_choosing:
            self.draw_options()
        elif not self.is_minimized:
            self.draw_strip(state)

    def draw_strip(self, state):
        sample = self.latest()
        s, right = self.sheet, WIDTH - PAD
        s.clear()

        s.text(PAD, 12, "Headroom", size=14, weight="bold")
        s.area(right - 72, 9, right - 48, 33, lambda: self.choose(True))
        s.text(right - 60, 21, "⚙", size=14, color=INK_2, anchor="center")
        s.area(right - 46, 9, right - 22, 33, lambda: self.minimize(True))
        s.text(right - 34, 20, "–", size=15, color=INK_2, anchor="center")
        s.area(right - 20, 9, right + 4, 33, self.quit_event.set)
        s.text(right - 8, 21, "✕", size=13, color=INK_2, anchor="center")

        title, color = STATES[state["status"]]
        s.icon(PAD, 44, state["status"], color)
        y = s.text(PAD + 22, 43, title, size=13, weight="bold") + 2
        for reason in state["reasons"][:3 if s.height() > 800 else 1]:
            y = s.text(PAD + 22, y, reason, size=11, color=INK_2, width=right - PAD - 22)
        y = self.draw_alert(y + 8, state) if self.alert else y
        y = s.rule(y + 10)

        def gb(used, total):
            return f"{used:.1f} of {total:.0f} GB" if used is not None and total else ""

        details = {}
        if sample:
            details = {"ram": gb(sample.ram_used_gb, sample.ram_total_gb),
                       "vram": gb(sample.vram_used_gb, sample.vram_total_gb)}
        meters = METERS
        commit = state["metrics"].get("commit")
        if commit and commit["over"]:
            meters = METERS + [("commit", "Committed memory", "%")]
        for key, label, unit in meters:
            y = self.meter(y, key, label, unit, state["metrics"].get(key), details.get(key, ""))
        y = s.rule(y)

        y = self.draw_programs(y, sample.procs if sample else [])
        y = s.rule(y + 6)
        self.draw_jobs(y, state)

    def draw_programs(self, y, procs):
        s, right = self.sheet, WIDTH - PAD
        rows = [(p.name, p.count, p.cpu, p.ram_mb) for p in procs[:6]]
        shown = {row[0].lower() for row in rows}
        # A limited program stays in sight, or there would be no way to undo it.
        rows += [(name, 0, None, None) for name in list(self.limiter.shares) if name not in shown]
        # On a short screen the rest give way to the jobs and the buttons.
        room = s.height() - 88 - 38 - 80 - (y + 38) - 15 * sum(self.limiter.share(row[0]) is not None for row in rows)
        while rows and len(rows) * 19 > room:
            free = [row for row in rows if self.limiter.share(row[0]) is None]
            if not free:
                break
            rows.remove(free[-1])
        if not rows:
            return y - 18

        s.text(PAD, y, "Heaviest programs", weight="bold")
        s.text(right - 52, y, "CPU", size=11, color=INK_2, anchor="ne")
        s.text(right, y, "Memory", size=11, color=INK_2, anchor="ne")
        y = s.text(PAD, y + 17, "Click one to limit its CPU", size=11, color=INK_2) + 4

        for name, count, cpu, ram in rows:
            share = self.limiter.share(name)
            height = 34 if share else 19
            if self.limiter.can_limit(name):
                s.area(PAD - 6, y - 1, right + 6, y + height - 2, lambda name=name: self.cycle(name))
            label = name[:-4] if name.lower().endswith(".exe") else name
            s.text(PAD, y, s.clip(label + (f" ×{count}" if count > 1 else ""), 12, 118))
            if cpu is not None:
                memory = f"{ram / 1024:.1f} GB" if ram >= 1000 else f"{ram:.0f} MB"
                s.text(right - 52, y, f"{cpu:.0f}%", anchor="ne")
                s.text(right, y, memory, anchor="ne")
            if share:
                note = f"limited to {self.limiter.threads_for(share)} of {self.limiter.threads} threads"
                if self.auto_limit and name.lower() in self.auto_limit.applied and share == SHARES[0]:
                    note = f"slowed for now: {self.limiter.threads_for(share)} of {self.limiter.threads} threads"
                if name.lower() in self.limiter.refused:
                    note = "Windows does not allow limiting it"
                s.text(PAD, y + 15, note, size=11, color=FILL["near"][0])
            y += height
        return y

    def draw_jobs(self, y, state):
        s, right = self.sheet, WIDTH - PAD
        waiting, running = state["waiting"], state["running"]
        s.text(PAD, y, "Claude's jobs", weight="bold")
        s.text(right, y + 1, f"{len(running)} running · {len(waiting)} queued", size=11, color=INK_2, anchor="ne")
        self.stepper(y + 19, f"heavy jobs at once: {self.settings.config['max_heavy']:.0f}", self.settings.move_max_heavy)
        y += 42
        rows = [("▶", job["label"], job["ran_s"]) for job in running]
        rows += [(f"{i}.", job["label"], job["waited_s"]) for i, job in enumerate(waiting, 1)]
        room = max(0, int((s.height() - 96 - y) // 19))
        for mark, label, seconds in rows[:room]:
            s.text(PAD, y, mark, size=11, color=INK_2)
            s.text(PAD + 18, y, s.clip(label, 12, 150))
            s.text(right, y, f"{seconds:.0f}s" if seconds < 100 else f"{seconds / 60:.0f}m", color=INK_2, anchor="ne")
            y += 19
        if not rows:
            s.text(PAD, y, "Nothing running or queued", color=INK_2)

        y = s.height() - 88
        is_held = state["status"] == "manual"
        y = s.button(PAD, y, right, "Resume new work" if is_held else "Pause new work",
                     lambda: self.change(lambda: self.governor.set_manual_hold(not is_held)))
        s.button(PAD, y, right, "Let the next one through", self.let_next)

    def draw_alert(self, y, state):
        """What needs the user, inside the strip."""
        s, right = self.sheet, WIDTH - PAD
        name, count = self.alert.program, len(state["waiting"])
        title = self.alert.title
        if self.alert.kind == "stuck":
            title = "1 job is waiting" if count == 1 else f"{count} jobs are waiting"
        height = 64 if name else 30
        s.box(PAD, y, right, y + height, BUTTON)
        s.box(PAD, y, PAD + 3, y + height, FILL["over" if self.alert.kind == "heat" else "near"][0])
        s.text(PAD + 12, y + 7, title, weight="bold")
        s.area(right - 26, y + 4, right - 4, y + 26, self.dismiss, BUTTON)
        s.text(right - 15, y + 15, "✕", color=INK_2, anchor="center")
        if name:
            label = name[:-4] if name.lower().endswith(".exe") else name
            s.area(PAD + 12, y + 32, right - 8, y + 57, lambda: self.limit(name), BUTTON_HOVER)
            s.text((PAD + 12 + right - 8) / 2, y + 44, f"Limit {s.clip(label, 12, 140)}", anchor="center")
        return y + height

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

    def choose(self, on):
        self.is_choosing = on
        # Kept as they were when the options opened: a list that moved would be clicked wrong.
        sample = self.latest()
        chosen = self.settings.config["auto_limit"]
        self.candidates = chosen + [p.name.lower() for p in (sample.procs if sample else [])
                                    if self.limiter.can_limit(p.name) and p.name.lower() not in chosen]
        self.draw()

    def draw_options(self):
        s, right, settings = self.sheet, WIDTH - PAD, self.settings
        s.clear()
        s.text(PAD, 12, "Options", size=14, weight="bold")
        y = s.rule(44)

        switches = [("Sound when it needs you", settings.config["alert_sound"],
                     lambda on: settings.switch("alert_sound", on)),
                    ("Always visible", settings.config["always_visible"], self.pin),
                    ("Start minimized", settings.config["start_minimized"],
                     lambda on: settings.switch("start_minimized", on))]
        if self.startup:
            switches.insert(0, ("Start with Windows", self.startup.is_on(), self.startup.set))
        for label, is_on, switch in switches:
            s.area(PAD - 6, y - 4, right + 6, y + 22, lambda switch=switch, on=is_on: self.change(lambda: switch(not on)))
            s.text(PAD, y, label)
            s.text(right, y, "On" if is_on else "Off", weight="bold", color=GOOD if is_on else INK_2, anchor="ne")
            y += 28
        for label, value, move in (
                ("Tell me after waiting", f"{settings.config['alert_wait_s']:.0f} s", settings.move_alert_wait),
                ("Heavy jobs at once", f"{settings.config['max_heavy']:.0f}", settings.move_max_heavy)):
            s.text(PAD, y, label)
            self.stepper(y, value, move)
            y += 28
        y = s.rule(y + 4)

        middle = right - 76
        s.text(PAD, y, "Limits", weight="bold")
        s.text(middle, y + 1, "Hold at", size=11, color=INK_2, anchor="ne")
        s.text(right, y + 1, "Release at", size=11, color=INK_2, anchor="ne")
        y += 26
        for key, label, unit in METERS:
            limit = settings.config["limits"][key]
            s.text(PAD, y, OPTION_LABELS.get(key, label))
            self.stepper(y, f"{limit['pause']:.0f}{unit}", lambda by, key=key: settings.move_limit(key, by), middle)
            self.stepper(y, f"{limit['resume']:.0f}{unit}", lambda by, key=key: settings.move_resume(key, by))
            y += 26

        room = int((s.height() - 88 - (y + 48)) // 22)
        if self.auto_limit and room > 0:
            y = s.rule(y + 4)
            s.text(PAD, y, "Slow down when the CPU is full", weight="bold")
            y += 24
            for name in self.candidates[:min(room, 8)]:
                is_on = name in settings.config["auto_limit"]
                s.area(PAD - 6, y - 2, right + 6, y + 19, lambda name=name, on=is_on: self.change(
                    lambda: settings.switch_auto_limit(name, not on)))
                s.text(PAD, y, s.clip(name.removesuffix(".exe"), 12, 160))
                s.text(right, y, "On" if is_on else "Off", weight="bold", color=GOOD if is_on else INK_2, anchor="ne")
                y += 22

        y = s.height() - 88
        y = s.button(PAD, y, right, "Restore the original values", lambda: self.change(settings.reset))
        s.button(PAD, y, right, "Done", lambda: self.choose(False))

    def pin(self, on):
        self.settings.switch("always_visible", on)
        self.place()

    def let_next(self):
        self.change(lambda: self.governor.let_next_through(self.clock()))

    # -- alerts ----------------------------------------------------------

    def check_alerts(self):
        with self.lock:
            state = self.governor.snapshot(self.clock())
        new = self.alerts.update(state, self.latest(), self.clock())
        if new:
            self.alert = new
            if self.is_minimized or self.is_covered():
                self.button.blink(True)
            if self.settings.config["alert_sound"]:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        elif self.alert and not self.alerts.is_on(self.alert.kind):
            self.dismiss()

    def dismiss(self):
        self.alert = None
        self.button.blink(False)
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
        self.root.after(200, self.watch_requests)
        if self.show_event.is_set():
            self.show_event.clear()
            self.show()

    def show(self):
        if self.is_minimized:
            self.minimize(False)
        elif not self.is_pinned():
            self.bring_forward()
