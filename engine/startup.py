"""Opening the panel when the user signs in to Windows."""
import sys
import winreg
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


class Startup:
    """The user's own list of programs that start with Windows is the only record of it."""

    def __init__(self, script, name="Headroom", key=RUN_KEY):
        self.name, self.key = name, key
        self.command = f'"{Path(sys.executable).with_name("pythonw.exe")}" "{script}"'

    def _read(self):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.key) as key:
                return winreg.QueryValueEx(key, self.name)[0]
        except OSError:
            return None

    def is_on(self):
        return self._read() is not None

    def set(self, on):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.key) as key:
            if on:
                winreg.SetValueEx(key, self.name, 0, winreg.REG_SZ, self.command)
            elif self.is_on():
                winreg.DeleteValue(key, self.name)

    def refresh(self):
        """An update of the plugin moves it to another folder: point to this one."""
        if self._read() not in (None, self.command):
            self.set(True)
