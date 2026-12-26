"""Whether a game is on, and whether the user is away from the PC.

It only looks. Nothing is opened on a game beyond asking which file it runs and
whether it is still there: anti-cheats take anything more for an attack.
"""
import ctypes
import ntpath
import re
import winreg
from ctypes import wintypes as w

from family import AGENTS

# What can be in front, full screen or listed by Windows as a game, and is none.
NEVER = {
    "chrome.exe", "msedge.exe", "chromium.exe", "brave.exe", "firefox.exe", "headless_shell.exe",
    "steam.exe", "steamwebhelper.exe", "epicgameslauncher.exe", "obs64.exe", "wallpaper32.exe",
    "wallpaper64.exe", "explorer.exe", "code.exe", "discord.exe", *AGENTS,
}
STORES = ("\\steamapps\\common\\", "\\epic games\\", "\\gog galaxy\\games\\", "\\gog games\\", "\\riot games\\", "\\xboxgames\\",
          "\\origin games\\", "\\ea games\\", "\\ubisoft game launcher\\games\\")
NOT_THERE = ("\\epic games\\launcher\\", "\\epic games\\epic online services\\", "\\riot games\\riot client\\")
# Full screen video or game, exclusive full screen, presentation.
BUSY_STATES = (2, 3, 4)
# Windows keeps this on while a video plays, even without sound, as not to turn the screen off.
SYSTEM_EXECUTION_STATE, DISPLAY_REQUIRED = 16, 0x2
KNOWN_GAMES_S = 60

PROCESS_QUERY_LIMITED = 0x1000
ERROR_ACCESS_DENIED, STILL_ACTIVE = 5, 259
GAME_STORE = r"System\GameConfigStore\Children"


WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]


def seconds_since(now_ms, then_ms):
    """Between two tick counts, which start again from 0 every 49.7 days."""
    return ((now_ms - then_ms) & 0xFFFFFFFF) / 1000


class Windows:
    def __init__(self):
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        u = self.u = ctypes.WinDLL("user32")
        self.shell, self.power = ctypes.WinDLL("shell32"), ctypes.WinDLL("powrprof")
        self.power.CallNtPowerInformation.argtypes = [ctypes.c_int, w.LPVOID, w.ULONG, w.LPVOID, w.ULONG]
        k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
        k.CloseHandle.argtypes = [w.HANDLE]
        k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        k.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
        k.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
        k.GetTickCount.restype = w.DWORD
        u.GetForegroundWindow.restype = w.HWND
        u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        u.EnumWindows.argtypes = [WNDENUMPROC, w.LPARAM]
        u.IsWindowVisible.argtypes = u.IsIconic.argtypes = u.GetWindowTextLengthW.argtypes = [w.HWND]
        u.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]

    def _created(self, handle):
        times = [w.FILETIME() for _ in range(4)]
        if not self.k.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return None
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def foreground(self):
        """(pid, creation time, exe path) of the window in front, or None."""
        window = self.u.GetForegroundWindow()
        pid = w.DWORD()
        if not window or not self.u.GetWindowThreadProcessId(window, ctypes.byref(pid)):
            return None
        handle = self.k.OpenProcess(PROCESS_QUERY_LIMITED, False, pid.value)
        if not handle:
            return None
        try:
            path, size = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
            created = self._created(handle)
            if created is None or not self.k.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                return None
            return pid.value, created, path.value
        finally:
            self.k.CloseHandle(handle)

    def is_alive(self, pid, created):
        handle = self.k.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED  # There, but not to be looked at.
        try:
            code = w.DWORD()
            if not self.k.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE and self._created(handle) == created
        finally:
            self.k.CloseHandle(handle)

    def idle_s(self):
        last = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
        if not self.u.GetLastInputInfo(ctypes.byref(last)):
            return 0.0
        return seconds_since(self.k.GetTickCount(), last.dwTime)

    def shown(self):
        """The pids that own a window in sight, with a title."""
        found = set()

        def visit(window, _data):
            if self.u.IsWindowVisible(window) and self.u.GetWindowTextLengthW(window) and not self.u.IsIconic(window):
                pid = w.DWORD()
                self.u.GetWindowThreadProcessId(window, ctypes.byref(pid))
                found.add(pid.value)
            return True

        self.u.EnumWindows(WNDENUMPROC(visit), 0)
        return found

    def is_busy(self):
        state = ctypes.c_int()
        return self.shell.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in BUSY_STATES

    def is_watching(self):
        """Whether a video, a stream or a call is asking for the screen to stay on."""
        state = w.ULONG()
        return self.power.CallNtPowerInformation(SYSTEM_EXECUTION_STATE, None, 0, ctypes.byref(state),
                                                 ctypes.sizeof(state)) == 0 and bool(state.value & DISPLAY_REQUIRED)

    def known_games(self):
        """The programs Windows itself has taken for games, as lowercase full paths."""
        found = set()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, GAME_STORE) as children:
                for index in range(winreg.QueryInfoKey(children)[0]):
                    try:
                        with winreg.OpenKey(children, winreg.EnumKey(children, index)) as child:
                            path = winreg.QueryValueEx(child, "MatchedExeFullPath")[0]
                    except OSError:
                        continue
                    if isinstance(path, str) and path:
                        found.add(path.lower())
        except OSError:
            pass
        return found


def _is_in_a_store(path):
    return any(store in path for store in STORES) and not any(place in path for place in NOT_THERE)


def _any_version(path):
    """Blizzard's games keep each version in a folder of its own."""
    return re.sub(r"\\versions\\base\d+", "", path)


class Presence:
    def __init__(self, config, system=None):
        self.config = config
        self.system = system or Windows()
        self.game_pid = self.front_pid = None
        self.seen = set()  # exe names, in lowercase, found to be games
        self._there_at = None  # when something other than the keyboard told of the user
        self.is_open = False  # a game is there, in use or not
        self._open = None  # the last one: (pid, creation time, name)
        self._game = None  # (pid, creation time, name, when last in front)
        self._known, self._known_at = None, None

    def is_game(self, path):
        path = path.lower().replace("/", "\\")
        exe = ntpath.basename(path)
        if exe in self.config["not_games"]:
            return False
        if exe in self.config["games"]:
            return True
        if exe in NEVER:
            return False
        if self._known is None:
            self._known = self.system.known_games()
        return _any_version(path) in {_any_version(known) for known in self._known} or _is_in_a_store(path)

    @property
    def open_pid(self):
        """The game that is there, in use or not, whatever the options say."""
        return self._open[0] if self._open else None

    def shown(self):
        """Pids of the programs with a window in sight, and of the one in front."""
        return self.system.shown() | ({self.front_pid} if self.front_pid else set())

    def update(self, t):
        """(name of the game that is on or None, whether the user is away). Once a second."""
        if self._known_at is None or t - self._known_at >= KNOWN_GAMES_S:
            self._known, self._known_at = self.system.known_games(), t
        game = self._find_game(t)
        # Who watches a stream touches nothing for hours, and is there all the same.
        if game or self.system.is_busy() or self.system.is_watching():
            self._there_at = t
        idle_s = self.system.idle_s()
        if self._there_at is not None:
            idle_s = min(idle_s, t - self._there_at)
        away = bool(self.config["away_boost"] and idle_s >= self.config["away_after_s"])
        if not self.config["game_mode"]:
            game = None
        self.game_pid = game[0] if game else None
        return game[2] if game else None, away

    def _find_game(self, t):
        front = self.system.foreground()
        self.front_pid = front[0] if front else None
        if front and self.is_game(front[2]):
            pid, created, path = front
            name = ntpath.basename(path)
            self.seen.add(name.lower())
            if name.lower().endswith(".exe"):
                name = name[:-4]
            self._game = pid, created, name, t
        if self._game:
            pid, created, name, seen = self._game
            # The list may have changed since it was seen in front.
            if (t - seen > self.config["game_linger_s"] or not self.system.is_alive(pid, created)
                    or f"{name.lower()}.exe" in self.config["not_games"]):
                self._game = None
        if self._game:
            self._open = self._game[:3]
        elif self._open and (not self.system.is_alive(*self._open[:2]) or f"{self._open[2].lower()}.exe" in self.config["not_games"]):
            self._open = None
        self.is_open = self._open is not None and self.config["game_mode"]
        return self._game
