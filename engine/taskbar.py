"""The panel's button in the taskbar: its colour is the state, and it blinks to call the user."""
import ctypes
import tkinter as tk
from ctypes import wintypes as w

FLASH_STOP, FLASH_TRAY, FLASH_UNTIL_SEEN = 0, 0x2, 0xC
ICON_SIZE = 32
ICON_BARS = ((4, 18), (13, 11), (22, 4))  # (left, top) of three rising bars


class FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("hwnd", w.HWND), ("dwFlags", w.DWORD), ("uCount", w.UINT),
                ("dwTimeout", w.DWORD)]


user32 = ctypes.WinDLL("user32")
user32.FlashWindowEx.argtypes = [ctypes.POINTER(FLASHWINFO)]
user32.GetAncestor.argtypes, user32.GetAncestor.restype = [w.HWND, w.UINT], w.HWND


class TaskbarButton:
    """An empty window that is always minimized. Pressing its button only calls on_press."""

    def __init__(self, root, left, top, on_press, on_close):
        """left, top: a point of the screen whose taskbar should show it."""
        self.on_press = on_press
        self.window = tk.Toplevel(root)
        self.window.title("Headroom")
        self.window.attributes("-alpha", 0)  # Never seen, not even while it opens.
        self.window.geometry(f"200x100+{left}+{top}")
        self.window.protocol("WM_DELETE_WINDOW", on_close)
        self.window.iconify()
        self.window.update_idletasks()
        self.window.bind("<Map>", self._pressed)
        self.color = self.icon = None

    def _pressed(self, _event):
        self.window.iconify()
        self.on_press()

    def show(self, color, waiting):
        title = f"Headroom: {waiting} waiting" if waiting else "Headroom"
        if self.window.title() != title:
            self.window.title(title)
        if color != self.color:
            self.color, self.icon = color, tk.PhotoImage(master=self.window, width=ICON_SIZE, height=ICON_SIZE)
            for left, top in ICON_BARS:
                self.icon.put(color, to=(left, top, left + 6, ICON_SIZE - 4))
            self.window.iconphoto(False, self.icon)

    def blink(self, is_on):
        hwnd = user32.GetAncestor(self.window.winfo_id(), 2)
        flags = FLASH_TRAY | FLASH_UNTIL_SEEN if is_on else FLASH_STOP
        user32.FlashWindowEx(ctypes.byref(FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, flags, 5 if is_on else 0, 0)))
