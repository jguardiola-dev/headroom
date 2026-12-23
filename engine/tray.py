"""The icon by the clock: a click opens or hides the strip, and its menu closes the panel."""
import ctypes
import queue
import threading
from ctypes import wintypes as w

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
WM_DESTROY, WM_CLOSE, WM_APP = 0x2, 0x10, 0x8000
WM_LBUTTONUP, WM_RBUTTONUP = 0x202, 0x205
MF_STRING, MF_SEPARATOR = 0, 0x800
TPM_RETURNCMD, TPM_RIGHTBUTTON = 0x100, 0x2
SM_CXSMICON = 49
ICON_VERSION = 0x30000

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", w.HINSTANCE), ("hIcon", w.HANDLE), ("hCursor", w.HANDLE), ("hbrBackground", w.HANDLE),
                ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                ("uCallbackMessage", w.UINT), ("hIcon", w.HANDLE), ("szTip", w.WCHAR * 128), ("dwState", w.DWORD),
                ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256), ("uVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64),
                ("dwInfoFlags", w.DWORD), ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", w.HANDLE)]


user32 = ctypes.WinDLL("user32")
shell32 = ctypes.WinDLL("shell32")
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetModuleHandleW.argtypes, kernel32.GetModuleHandleW.restype = [w.LPCWSTR], w.HMODULE
shell32.Shell_NotifyIconW.argtypes = [w.DWORD, ctypes.POINTER(NOTIFYICONDATA)]
user32.DefWindowProcW.argtypes, user32.DefWindowProcW.restype = [w.HWND, w.UINT, w.WPARAM, w.LPARAM], LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)]
user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4 + [
    w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
user32.CreateWindowExW.restype = w.HWND
user32.CreateIconFromResourceEx.argtypes = [ctypes.c_char_p, w.DWORD, w.BOOL, w.DWORD, ctypes.c_int, ctypes.c_int, w.UINT]
user32.CreateIconFromResourceEx.restype = w.HANDLE
user32.DestroyIcon.argtypes = [w.HANDLE]
user32.CreatePopupMenu.restype = w.HMENU
user32.AppendMenuW.argtypes = [w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR]
user32.TrackPopupMenu.argtypes = [w.HMENU, w.UINT] + [ctypes.c_int] * 3 + [w.HWND, w.LPVOID]
user32.DestroyMenu.argtypes = [w.HMENU]
user32.SetForegroundWindow.argtypes = [w.HWND]
user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.DestroyWindow.argtypes = [w.HWND]


def make_icon(png, size):
    return user32.CreateIconFromResourceEx(png, len(png), True, ICON_VERSION, size, size, 0)


class Tray:
    """Lives in a thread of its own, so that an open menu does not stop the panel.

    What the user does is left in `asked`: "press", or a key of the menu.
    """

    def __init__(self, menu):
        """menu() -> [(key, text)], asked for each time it opens; None is a line between."""
        self.menu, self.asked = menu, queue.SimpleQueue()
        self.size = user32.GetSystemMetrics(SM_CXSMICON)
        self._lock = threading.Lock()
        self._window = None
        self._icon, self._tip = None, ""
        self._picture = None  # what the icon was made from
        self._is_told = False  # Windows may refuse, as when Explorer is busy starting
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def show(self, png, tip):
        """png: the bytes of the picture, the same object while it does not change."""
        with self._lock:
            if png is self._picture and tip == self._tip and self._is_told:
                return
            old = None
            if png is not self._picture:
                old, self._icon = self._icon, make_icon(png, self.size)
                self._picture = png
            self._tip = tip
            self._is_told = bool(self._tell(NIM_MODIFY) or self._tell(NIM_ADD))
            if old:
                user32.DestroyIcon(old)

    def close(self):
        if self._window:
            user32.PostMessageW(self._window, WM_CLOSE, 0, 0)
            self._thread.join(3)

    def _tell(self, what):
        data = NOTIFYICONDATA(cbSize=ctypes.sizeof(NOTIFYICONDATA), hWnd=self._window, uID=1,
                              uFlags=NIF_MESSAGE | NIF_TIP | (NIF_ICON if self._icon else 0),
                              uCallbackMessage=WM_APP, hIcon=self._icon, szTip=self._tip[:127])
        return shell32.Shell_NotifyIconW(what, ctypes.byref(data))

    def _run(self):
        # Explorer says this when it starts again, having forgotten every icon.
        self._explorer_is_back = user32.RegisterWindowMessageW("TaskbarCreated")
        kind = WNDCLASS(lpfnWndProc=WNDPROC(self._heard), hInstance=kernel32.GetModuleHandleW(None),
                        lpszClassName=f"HeadroomTray{id(self)}")
        user32.RegisterClassW(ctypes.byref(kind))
        self._window = user32.CreateWindowExW(0, kind.lpszClassName, "Headroom", 0, 0, 0, 0, 0, None, None, kind.hInstance, None)
        with self._lock:
            self._is_told = bool(self._tell(NIM_ADD))
        self._ready.set()
        message = w.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.DispatchMessageW(ctypes.byref(message))

    def _heard(self, window, message, wparam, lparam):
        if message == WM_APP:
            if lparam == WM_LBUTTONUP:
                self.asked.put("press")
            elif lparam == WM_RBUTTONUP:
                self._open_menu(window)
            return 0
        if message == self._explorer_is_back:
            with self._lock:
                self._is_told = bool(self._tell(NIM_ADD))
            return 0
        if message == WM_CLOSE:
            with self._lock:
                self._tell(NIM_DELETE)
            user32.DestroyWindow(window)
            return 0
        if message == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(window, message, wparam, lparam)

    def _open_menu(self, window):
        rows, point = self.menu(), w.POINT()
        menu = user32.CreatePopupMenu()
        for i, row in enumerate(rows, 1):
            user32.AppendMenuW(menu, MF_STRING if row else MF_SEPARATOR, i if row else 0, row[1] if row else None)
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(window)  # Or it would not close when clicking elsewhere.
        chosen = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, point.x, point.y, 0, window, None)
        user32.DestroyMenu(menu)
        if chosen:
            self.asked.put(rows[chosen - 1][0])
