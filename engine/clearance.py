"""Keeps every app on the screen clear of the strip.

Windows does it by itself only for maximized windows. Full screen ones are
narrowed here, and ordinary ones that overlap the strip are moved or narrowed.
"""
import ctypes
import time
import uuid
from collections import namedtuple
from ctypes import wintypes as w

GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_CAPTION, WS_THICKFRAME = 0xC00000, 0x40000
# Overlays (recorders, frame counters) cover the screen without being an app on it.
OVERLAY_STYLES = 0x20 | 0x80 | 0x08000000  # transparent to clicks, tool window, never active
DESKTOP = ("Progman", "WorkerW")
SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_ASYNCWINDOWPOS = 0x1, 0x4, 0x10, 0x4000
# Browsers put their full screen size back if they are asked before the change.
SWP_NOSENDCHANGING = 0x400
DWMWA_EXTENDED_FRAME_BOUNDS, DWMWA_CLOAKED = 9, 14
RUNNING_D3D_FULL_SCREEN = 3
SW_SHOWMINNOACTIVE, WPF_ASYNC = 7, 4
VK_LBUTTON = 1
SLACK = 2  # Browsers leave a full screen window a pixel short while it is not in front.
GIVE_UP_AFTER = 4
FORGIVE_AFTER_S = 3
SAME_PLACE = 16  # Some windows correct their own size a little after a move.

user32 = ctypes.WinDLL("user32")
shell32 = ctypes.WinDLL("shell32")
dwmapi = ctypes.WinDLL("dwmapi")
WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, w.LPARAM]
user32.GetForegroundWindow.restype = w.HWND
user32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
user32.IsWindowVisible.argtypes = user32.IsIconic.argtypes = user32.IsZoomed.argtypes = [w.HWND]
user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
user32.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user32.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
user32.GetAsyncKeyState.argtypes, user32.GetAsyncKeyState.restype = [ctypes.c_int], ctypes.c_short
user32.SetWindowPos.argtypes = [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]
dwmapi.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]
shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]

CLSID_TASKBAR_LIST = uuid.UUID("56fdf344-fd6d-11d0-958a-006097c9a090")
IID_TASKBAR_LIST_2 = uuid.UUID("602d4995-b13a-429b-a66e-1935e44f4317")
CLSCTX_INPROC = 1
# Places in the taskbar list's table of functions.
HR_INIT, MARK_FULLSCREEN = 3, 8

# rect is the window's own; frame is what is seen of it, without invisible borders.
App = namedtuple("App", "hwnd rect frame is_full can_shrink")


def _edges(rect):
    return rect.left, rect.top, rect.right, rect.bottom


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", w.UINT), ("flags", w.UINT), ("showCmd", w.UINT), ("ptMinPosition", w.POINT),
                ("ptMaxPosition", w.POINT), ("rcNormalPosition", w.RECT)]


user32.GetWindowPlacement.argtypes = user32.SetWindowPlacement.argtypes = [w.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
user32.MonitorFromRect.argtypes, user32.MonitorFromRect.restype = [ctypes.POINTER(w.RECT), w.DWORD], w.HMONITOR
user32.GetMonitorInfoW.argtypes = [w.HMONITOR, ctypes.POINTER(MONITORINFO)]


def shifted(rect, by):
    return rect[0] + by[0], rect[1] + by[1], rect[2] + by[0], rect[3] + by[1]


class Windows:
    """What the keeper asks of the system."""

    def __init__(self):
        self._mark = None

    def rect(self, hwnd):
        """Where it is, or will be once it is no longer minimized; None if it is gone."""
        if user32.IsIconic(hwnd):
            place = self._placement(hwnd)
            return shifted(_edges(place.rcNormalPosition), self._work_offset(place.rcNormalPosition)) if place else None
        rect = w.RECT()
        return _edges(rect) if user32.GetWindowRect(hwnd, ctypes.byref(rect)) else None

    def _work_offset(self, rect):
        """A placement counts from the work area: a taskbar at the top or left shifts it."""
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        if not user32.GetMonitorInfoW(user32.MonitorFromRect(ctypes.byref(rect), 2), ctypes.byref(info)):
            return 0, 0
        return info.rcWork.left - info.rcMonitor.left, info.rcWork.top - info.rcMonitor.top

    def _placement(self, hwnd):
        place = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
        return place if user32.GetWindowPlacement(hwnd, ctypes.byref(place)) else None

    def apps(self, monitor):
        """The windows on this screen that can be moved: maximized ones are left to Windows."""
        found = []

        def visit(hwnd, _data):
            app = self._read(hwnd, monitor)
            if app:
                found.append(app)
            return True

        user32.EnumWindows(WNDENUMPROC(visit), 0)
        return found

    def _read(self, hwnd, monitor):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return None
        rect = self.rect(hwnd)
        if rect is None or rect[0] >= monitor[2] or rect[2] <= monitor[0] \
                or rect[1] >= monitor[3] or rect[3] <= monitor[1]:
            return None
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & OVERLAY_STYLES:
            return None
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        has_frame = style & WS_CAPTION == WS_CAPTION or bool(style & WS_THICKFRAME)
        if has_frame and user32.IsZoomed(hwnd):
            return None
        is_full = all(abs(a - b) <= SLACK for a, b in zip(rect, monitor))
        # Without a frame and not full screen it is a menu, a tip or a splash.
        if not (is_full or has_frame) or self._is_hidden(hwnd):
            return None
        frame = w.RECT()
        if is_full or dwmapi.DwmGetWindowAttribute(
                hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(frame), ctypes.sizeof(frame)):
            return App(hwnd, rect, rect, is_full, is_full or bool(style & WS_THICKFRAME))
        return App(hwnd, rect, _edges(frame), False, bool(style & WS_THICKFRAME))

    def _is_hidden(self, hwnd):
        cloaked = w.DWORD()
        dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        return bool(cloaked.value) or name.value in DESKTOP

    def move(self, hwnd, rect, is_full):
        left, top, right, bottom = rect
        if user32.IsIconic(hwnd):
            place = self._placement(hwnd)
            if place:
                place.flags |= WPF_ASYNC
                across, down = self._work_offset(w.RECT(*rect))
                place.showCmd, place.rcNormalPosition = SW_SHOWMINNOACTIVE, w.RECT(*shifted(rect, (-across, -down)))
                user32.SetWindowPlacement(hwnd, ctypes.byref(place))
            return
        # Asynchronous: a window that hangs must not hang the panel.
        flags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
        if is_full:
            flags |= SWP_NOSENDCHANGING
        now = self.rect(hwnd)
        if now and (now[2] - now[0], now[3] - now[1]) == (right - left, bottom - top):
            flags |= SWP_NOSIZE  # Some windows change size when told the one they have.
        user32.SetWindowPos(hwnd, None, left, top, right - left, bottom - top, flags)

    def mark_full(self, hwnd, is_full):
        """Tells the taskbar to stay under a window that no longer fills the screen, or not to."""
        if self._mark is None:
            self._mark = self._connect_taskbar()
        self._mark(hwnd, is_full)

    def _connect_taskbar(self):
        ole32, found = ctypes.WinDLL("ole32"), ctypes.c_void_p()
        ole32.CoInitialize(None)
        as_guid = lambda value: ctypes.create_string_buffer(value.bytes_le, 16)
        if ole32.CoCreateInstance(as_guid(CLSID_TASKBAR_LIST), None, CLSCTX_INPROC,
                                  as_guid(IID_TASKBAR_LIST_2), ctypes.byref(found)) != 0:
            return lambda hwnd, is_full: None  # The taskbar shows over the window; nothing worse.
        pointers = ctypes.POINTER(ctypes.c_void_p)
        table = ctypes.cast(ctypes.cast(found, pointers)[0], pointers)
        ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(table[HR_INIT])(found)
        mark = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, w.HWND, w.BOOL)(table[MARK_FULLSCREEN])
        return lambda hwnd, is_full: mark(found, hwnd, is_full)

    def is_mouse_down(self):
        return user32.GetAsyncKeyState(VK_LBUTTON) < 0

    def owner(self, hwnd):
        pid = w.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def is_game_exclusive(self, monitor):
        """A game that owns this screen: resizing it would throw it out of full screen."""
        state, rect = ctypes.c_int(), w.RECT()
        # Windows does not say on which screen: the game is the one in front.
        if not user32.GetWindowRect(user32.GetForegroundWindow(), ctypes.byref(rect)) or not (
                rect.left < monitor[2] and rect.right > monitor[0] and rect.top < monitor[3] and rect.bottom > monitor[1]):
            return False
        return (shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0
                and state.value == RUNNING_D3D_FULL_SCREEN)


def fitted(app, monitor, strip_left):
    """Where the window goes to leave the strip clear: beside it, narrower only if it must be."""
    if app.is_full:
        return monitor[0], monitor[1], strip_left, monitor[3]
    left, _, right, _ = app.frame
    new_left = max(monitor[0], strip_left - (right - left))
    new_right = strip_left if app.can_shrink else new_left + right - left
    return (app.rect[0] + new_left - left, app.rect[1],
            app.rect[2] + new_right - right, app.rect[3])


def is_near(a, b):
    return all(abs(x - y) <= SAME_PLACE for x, y in zip(a, b))


class Keeper:
    def __init__(self, windows=None, clock=time.monotonic, game_pid=lambda: None):
        """game_pid() -> the game that is on, whose windows are never touched."""
        self.game_pid = game_pid
        self.windows = windows or Windows()
        self.clock = clock
        self._moved = {}  # hwnd -> [where it was, where it settled or None, is_full, its move before full screen]
        self._returning = {}, 0  # hwnd -> where it was sent back to, and when
        self._marked = set()  # full screen ones the taskbar was told to stay under
        self._tries = {}  # hwnd -> [times it was moved, when it was last over the strip]

    def note(self, monitor, strip_left):
        """Call before the edge is reserved: Windows then moves ordinary windows off it by itself."""
        returning, since = self._returning
        if self.clock() - since < FORGIVE_AFTER_S:  # They may still be on their way.
            for hwnd, before in returning.items():
                self._moved.setdefault(hwnd, [before, None, False, None])
        for app in self.windows.apps(monitor):
            if app.frame[2] > strip_left and not app.is_full and not self._is_game(app.hwnd):
                self._moved.setdefault(app.hwnd, [app.rect, None, False, None])

    def keep_clear(self, monitor, strip_left):
        """Moves what covers the strip. True when the strip must step behind instead."""
        self._follow_full()
        apps = self.windows.apps(monitor)
        of_game = [app for app in apps if self._is_game(app.hwnd)]
        if any(app.is_full for app in of_game) or (
                any(app.is_full for app in apps) and self.windows.is_game_exclusive(monitor)):
            return True
        apps = [app for app in apps if app not in of_game]
        is_mouse_down, now = self.windows.is_mouse_down(), self.clock()
        self._tries = {hwnd: tried for hwnd, tried in self._tries.items() if now - tried[1] < FORGIVE_AFTER_S}
        for app in apps:
            moved = self._moved.get(app.hwnd)
            if app.frame[2] <= strip_left:
                if moved and moved[1] is None:
                    moved[1] = app.rect
                elif moved and not is_near(moved[1], app.rect):
                    del self._moved[app.hwnd]  # The user has placed it since.
                continue
            tried = self._tries.setdefault(app.hwnd, [0, now])
            tried[1] = now
            if is_mouse_down and not app.is_full:
                continue
            if tried[0] >= GIVE_UP_AFTER:
                # One that insists keeps its place, and the strip stays on top of its edge.
                if moved and moved[1] is None:
                    moved[1] = app.rect
                elif moved and not is_near(moved[1], app.rect):
                    del self._moved[app.hwnd]
                continue
            tried[0] += 1
            if not moved or (moved[1] is not None and not is_near(moved[1], app.rect)):
                earlier = moved and (moved[3] if moved[2] else moved)
                self._moved[app.hwnd] = [app.rect, None, app.is_full, earlier if app.is_full else None]
            else:
                moved[1] = None
            target = fitted(app, monitor, strip_left)
            if app.is_full:  # It has no say in where it settles.
                self._moved[app.hwnd][1] = target
            self.windows.move(app.hwnd, target, app.is_full)
        return False

    def _is_game(self, hwnd):
        game = self.game_pid()
        return bool(game) and self.windows.owner(hwnd) == game

    def _follow_full(self):
        """Forgets the ones that left full screen; those that stay keep the taskbar under them."""
        for hwnd, (before, settled, is_full, earlier) in list(self._moved.items()):
            if not is_full:
                continue
            now = self.windows.rect(hwnd)
            if now and is_near(now, settled):
                if hwnd not in self._marked:
                    self._marked.add(hwnd)
                    self.windows.mark_full(hwnd, True)
            elif not now or not is_near(now, before):
                del self._moved[hwnd]
                self._unmark(hwnd)
                if earlier and now:
                    self._moved[hwnd] = earlier

    def _unmark(self, hwnd):
        if hwnd in self._marked:
            self._marked.discard(hwnd)
            self.windows.mark_full(hwnd, False)

    def give_back(self):
        """The strip has gone: what is still where it was put returns to where it was."""
        returning = {}
        for hwnd, (before, settled, is_full, _) in self._moved.items():
            now = self.windows.rect(hwnd)
            # A game not moved from here is left where it is.
            if now is not None and (not self._is_game(hwnd) if settled is None else is_near(settled, now)):
                self.windows.move(hwnd, before, is_full)
                if not is_full:
                    returning[hwnd] = before
            self._unmark(hwnd)
        self._moved, self._tries, self._returning = {}, {}, (returning, self.clock())
