"""A button in the taskbar that is only there while something needs the user."""
import ctypes
import tkinter as tk
from ctypes import wintypes as w

FLASH_TRAY = 0x2


class FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("hwnd", w.HWND), ("dwFlags", w.DWORD), ("uCount", w.UINT),
                ("dwTimeout", w.DWORD)]


user32 = ctypes.WinDLL("user32")
user32.FlashWindowEx.argtypes = [ctypes.POINTER(FLASHWINFO)]
user32.GetAncestor.argtypes, user32.GetAncestor.restype = [w.HWND, w.UINT], w.HWND


class TaskbarButton:
    """An empty window, hidden or minimized. Pressing its button only calls on_press."""

    def __init__(self, root, left, top, on_press, on_close):
        """left, top: a point of the screen whose taskbar should show it."""
        self.on_press = on_press
        self.window = tk.Toplevel(root)
        self.window.title("Headroom")
        self.window.attributes("-alpha", 0)  # Never seen, not even while it opens.
        self.window.geometry(f"200x100+{left}+{top}")
        self.window.protocol("WM_DELETE_WINDOW", on_close)
        self.window.withdraw()
        self.window.update_idletasks()
        self.window.bind("<Map>", self._pressed)
        self.icon = None

    def _pressed(self, _event):
        if self.window.state() == "normal":  # Not when it only appears.
            self.window.withdraw()
            self.on_press()

    def show(self, icon, title):
        if self.window.title() != title:
            self.window.title(title)
        if icon is not self.icon:
            self.icon = icon  # Kept here, or Tk would drop it.
            self.window.iconphoto(False, icon)

    def call(self, is_on):
        """Puts the button there, lit and still, until it is pressed or there is no need."""
        if not is_on:
            if self.window.state() != "withdrawn":
                self.window.withdraw()
            return
        self.window.iconify()
        self.window.update_idletasks()
        hwnd = user32.GetAncestor(self.window.winfo_id(), 2)
        user32.FlashWindowEx(ctypes.byref(FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, FLASH_TRAY, 1, 0)))
