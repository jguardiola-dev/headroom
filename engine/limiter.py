"""Keeps programs the user picked to part of the processor, and gives it back.

It only narrows which processor threads a program may use. Nothing is paused or
closed, and a program goes back to what it had when the limit is lifted.
"""
import ctypes
import os
import threading
from ctypes import wintypes as w

from family import AGENT

# Windows itself, its security and what draws the screen: slowing these slows
# or endangers everything else.
PROTECTED = {
    "system", "idle", "registry", "memory compression", "secure system", "csrss.exe", "wininit.exe",
    "winlogon.exe", "services.exe", "lsass.exe", "lsaiso.exe", "smss.exe", "svchost.exe", "dwm.exe",
    "explorer.exe", "fontdrvhost.exe", "sihost.exe", "audiodg.exe", "msmpeng.exe", "nissrv.exe",
}
SHARES = (0.5, 0.25)

PROCESS_SET_INFORMATION, PROCESS_QUERY_LIMITED = 0x0200, 0x1000
TH32CS_SNAPPROCESS = 2
INVALID_HANDLE = ctypes.c_void_p(-1).value


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("base", w.LONG),
                ("flags", w.DWORD), ("name", w.WCHAR * 260)]


def _ticks(filetime):
    return (filetime.dwHighDateTime << 32) | filetime.dwLowDateTime


class Windows:
    """The few process calls the limiter needs. Times are Windows ones, in 100 ns."""

    def __init__(self):
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateToolhelp32Snapshot.argtypes, k.CreateToolhelp32Snapshot.restype = [w.DWORD, w.DWORD], w.HANDLE
        k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
        k.CloseHandle.argtypes = [w.HANDLE]
        size_pointer = ctypes.POINTER(ctypes.c_size_t)
        k.GetProcessAffinityMask.argtypes = [w.HANDLE, size_pointer, size_pointer]
        k.SetProcessAffinityMask.argtypes = [w.HANDLE, ctypes.c_size_t]
        k.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
        k.GetSystemTimeAsFileTime.argtypes = [ctypes.POINTER(w.FILETIME)]
        k.GetTickCount64.restype = ctypes.c_ulonglong

    def now(self):
        now = w.FILETIME()
        self.k.GetSystemTimeAsFileTime(ctypes.byref(now))
        return _ticks(now)

    def booted(self):
        return self.now() - self.k.GetTickCount64() * 10_000

    def processes(self):
        """[(pid, parent pid, exe name)]"""
        found = []
        snapshot = self.k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snapshot in (None, INVALID_HANDLE):
            return found
        try:
            entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
            more = self.k.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                found.append((entry.pid, entry.parent, entry.name))
                more = self.k.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            self.k.CloseHandle(snapshot)
        return found

    def read(self, pid):
        """(creation time, its threads mask, the machine's mask), or None if it may not be read."""
        handle = self.k.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
        if not handle:
            return None
        try:
            times = [w.FILETIME() for _ in range(4)]
            own, machine = ctypes.c_size_t(), ctypes.c_size_t()
            if not (self.k.GetProcessTimes(handle, *map(ctypes.byref, times))
                    and self.k.GetProcessAffinityMask(handle, ctypes.byref(own), ctypes.byref(machine))):
                return None
            return _ticks(times[0]), own.value, machine.value
        finally:
            self.k.CloseHandle(handle)

    def write(self, pid, mask):
        handle = self.k.OpenProcess(PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED, False, pid)
        if not handle:
            return False
        try:
            return bool(self.k.SetProcessAffinityMask(handle, mask))
        finally:
            self.k.CloseHandle(handle)


def program_of(group):
    return group.lower().removesuffix(AGENT)


def part_of(machine, share):
    """The first threads of the machine's mask that make up that share."""
    bits = [1 << i for i in range(machine.bit_length()) if machine >> i & 1]
    return sum(bits[:max(1, round(len(bits) * share))])


class Limiter:
    def __init__(self, system=None, save=lambda state: None, saved=None, group_of=None):
        """save(state) keeps what is needed to undo the limits after a crash; saved is the last one kept.
        group_of(pid) says which group a process is in, or None if not known yet; without it, its exe."""
        self.system = system or Windows()
        self.save = save
        self.group_of = group_of
        self.game_pid = None  # not to be touched on a guess
        self.lock = threading.RLock()
        self.threads = os.cpu_count() or 1
        self.shares = {}
        # (pid, creation time) -> (program it was limited for, mask it had)
        self.touched = {}
        # When the oldest limit in force began: a process born later with a
        # limited mask got it from its parent.
        self.since = None
        # Every process a limit in force has reached, and every share it has used.
        self.reached, self.used = set(), set(SHARES)
        self.refused = set()
        self._undo(saved)

    def _undo(self, saved):
        """Lifts what a run that ended badly left limited. Limits never outlive the panel."""
        try:
            touched = {(int(pid), int(created)): (str(name), int(mask))
                       for pid, created, name, mask in saved["touched"]}
            since = saved["since"]
        except (KeyError, TypeError, ValueError):
            return
        if isinstance(since, int) and since > self.system.booted():
            self.touched, self.since = touched, since
            self.reached = {pid for pid, _ in touched}
            try:
                self.restore_all()
            except OSError:
                pass  # The limits are lifted; only the note of them could not be updated.

    def can_limit(self, name):
        return program_of(name) not in PROTECTED

    def share(self, name):
        return self.shares.get(name.lower())

    def threads_for(self, share):
        return max(1, round(self.threads * share))

    def cycle(self, name):
        """No limit, half, a quarter, no limit."""
        now = self.share(name)
        self.set(name, SHARES[0] if now is None else SHARES[1] if now == SHARES[0] else None)

    def set(self, name, share):
        name = name.lower()
        if not self.can_limit(name):
            return
        with self.lock:
            self.refused.discard(name)
            if share is None:
                try:
                    self.apply()  # Reaches what the program has only just started.
                finally:  # Lifted even when the note of it cannot be written.
                    self.shares.pop(name, None)
                    self._restore(name)
                self._save()
            else:
                if self.since is None:
                    self.since, self.used = self.system.now(), set()
                self.used.add(share)
                self.shares[name] = share
                self.apply()

    def restore_all(self):
        with self.lock:
            self.shares.clear()
            self._restore(None)
            self._save()

    def apply(self):
        """Limits processes that appeared since the last call. Cheap when nothing is limited."""
        with self.lock:
            if not self.shares:
                return
            processes = self.system.processes()
            alive = {pid for pid, _, _ in processes}
            self.touched = {key: value for key, value in self.touched.items() if key[0] in alive}
            for name, share in self.shares.items():
                self._apply_to(name, share, processes)
            self._save()

    def _has_inherited(self, created, own, machine):
        return created >= self.since and own in {part_of(machine, share) for share in self.used}

    def _apply_to(self, name, share, processes):
        # What a limited program starts inherits its mask, so its children are
        # part of the group: otherwise lifting the limit would miss them.
        if self.group_of:
            names = {pid: (self.group_of(pid) or "").lower() for pid, _, _ in processes}
        else:
            names = {pid: exe.lower() for pid, _, exe in processes}
        children = {}
        for pid, parent, _ in processes:
            children.setdefault(parent, []).append(pid)

        def is_other(pid):
            # A program and the browser a tool opened of it are never limited as one.
            other = names.get(pid, "")
            return other != name and (other in self.shares or program_of(other) == program_of(name))

        queue = [(pid, 0) for pid, exe in names.items() if exe == name]
        # A child already known stays a member when the parent that led to it ends.
        known = {pid: created for (pid, created), (owner, _) in self.touched.items()
                 if owner == name and not is_other(pid)}
        queue += [(pid, 0) for pid in known]
        done, changed, failed = {os.getpid()}, 0, 0
        while queue:
            pid, parent_created = queue.pop()
            # One with no group yet is left for the next call.
            if pid in done or not names.get(pid):
                continue
            facts = self.system.read(pid)
            if facts is None:
                done.add(pid)
                failed += 1
                continue
            created, own, machine = facts
            # A reused id: not really its child, or not the one that was known.
            if created < parent_created or (known.get(pid, created) != created and names[pid] != name):
                continue
            done.add(pid)
            if not self.can_limit(names.get(pid, "")):
                # Windows' own must not keep, or pass on, what they were born with.
                if self._has_inherited(created, own, machine):
                    self.system.write(pid, machine)
                continue
            target, key = part_of(machine, share), (pid, created)
            entry = self.touched.get(key)
            before = entry[1] if entry else machine if self._has_inherited(created, own, machine) else own
            if own == target or self.system.write(pid, target):
                self.touched[key] = (name, before)
                self.reached.add(pid)
                changed += 1
            else:
                failed += 1
            queue += [(child, created) for child in children.get(pid, []) if not is_other(child)]
        if failed and not changed:
            self.refused.add(name)
        elif changed:
            self.refused.discard(name)

    def _restore(self, name):
        for key, (owner, mask) in list(self.touched.items()):
            if name is None or owner == name:
                facts = self.system.read(key[0])
                if facts is not None and facts[0] == key[1]:
                    self.system.write(key[0], mask)
                del self.touched[key]
        if not self.shares and self.since is not None:
            # Those whose parent ended before they were ever seen. One whose parent
            # is there and was never limited has that mask for a reason of its own.
            processes = self.system.processes()
            alive = {pid for pid, _, _ in processes}
            found = [(facts, pid, parent) for pid, parent, _ in processes
                     if (facts := self.system.read(pid)) and self._has_inherited(*facts)]
            for facts, pid, parent in sorted(found):  # Oldest first: parents before children.
                if parent in self.reached or (parent not in alive and pid != self.game_pid):
                    self.reached.add(pid)
                    self.system.write(pid, facts[2])
            self.since, self.reached = None, set()

    def _save(self):
        self.save({"since": self.since,
                   "touched": [[pid, created, name, mask]
                               for (pid, created), (name, mask) in self.touched.items()]})
