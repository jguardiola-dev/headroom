"""Opening the panel when the user signs in to Windows."""
import os
import sys
import winreg
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Where the Task Manager notes what it turned off: the first byte is odd then.
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
# The plugin's folder carries its version: Windows is given this file, which
# stays where it is, and only what it says changes with an update.
LAUNCHER = """# Written by Headroom: starts the panel from where it is installed now.
import os
import runpy
import sys

MAIN = {main!r}
if os.path.isfile(MAIN):
    sys.path.insert(0, os.path.dirname(MAIN))
    sys.argv[0] = MAIN
    runpy.run_path(MAIN, run_name="__main__")
"""


class Startup:
    """The user's own list of programs that start with Windows is the only record of whether it is on."""

    def __init__(self, script, name="Headroom", key=RUN_KEY, launcher=None, approved_key=APPROVED_KEY):
        self.name, self.key, self.approved_key = name, key, approved_key
        self.launcher = Path(launcher) if launcher else Path.home() / ".headroom" / "start.pyw"
        self.text = LAUNCHER.format(main=str(Path(script).resolve().parent / "main.py"))
        self.command = f'"{Path(sys.executable).with_name("pythonw.exe")}" "{self.launcher}"'

    def _read(self, path=None):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path or self.key) as key:
                return winreg.QueryValueEx(key, self.name)[0]
        except OSError:
            return None

    def is_on(self):
        return self._read() is not None and not self._is_turned_off()

    def _is_turned_off(self):
        note = self._read(self.approved_key)
        return isinstance(note, bytes) and bool(note) and note[0] % 2 == 1

    def _write_launcher(self):
        try:
            if self.launcher.read_text("utf-8") == self.text:
                return
        except (OSError, ValueError):
            pass
        self.launcher.parent.mkdir(parents=True, exist_ok=True)
        draft = self.launcher.with_suffix(".tmp")
        draft.write_text(self.text, "utf-8")
        os.replace(draft, self.launcher)

    def set(self, on):
        if on:
            self._write_launcher()  # Before Windows is told to run it.
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.key) as key:
            if on:
                winreg.SetValueEx(key, self.name, 0, winreg.REG_SZ, self.command)
            elif self._read() is not None:
                winreg.DeleteValue(key, self.name)
        if on and self._is_turned_off():
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.approved_key, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, self.name)
        if not on:
            self.launcher.unlink(missing_ok=True)

    def refresh(self):
        """An update of the plugin moves it to another folder: point the launcher to this one."""
        found = self._read()
        if found is None:
            return
        self._write_launcher()
        if found != self.command:  # Only what it runs: whether it is turned off is the user's.
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.key) as key:
                winreg.SetValueEx(key, self.name, 0, winreg.REG_SZ, self.command)
