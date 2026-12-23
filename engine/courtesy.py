"""Makes the work of agents yield to the user, without touching the agent apps.

It runs a step below normal: enough for the rest of the PC to go as if it was not
there. While a game is on it gets the lowest priority and is asked to stay on the
last part of the processor. Nothing is paused or closed, and what each process had
is given back. The affinity mask, which the limiter uses, is left alone.
"""
import ctypes
import os
import struct
import threading
import time
from ctypes import wintypes as w

import limiter
from family import BROWSERS, USERS_OWN
from limiter import PROTECTED

IDLE_PRIORITY, BELOW_PRIORITY, NORMAL_PRIORITY = 0x40, 0x4000, 0x20
RANK = {priority: rank for rank, priority in enumerate((IDLE_PRIORITY, BELOW_PRIORITY, NORMAL_PRIORITY, 0x8000, 0x80, 0x100))}
# What Windows hands down to the processes that one starts.
HANDED_DOWN = (IDLE_PRIORITY, BELOW_PRIORITY)
SECOND = 10_000_000  # in the ticks of system.now()
SAVE_EVERY = 15 * SECOND
# When something changed is noted right after changing it.
NOTED_LATE = SECOND // 100
UNKNOWN, NOT_YET = object(), object()
PROCESS_SET_INFORMATION, PROCESS_QUERY_LIMITED, PROCESS_SET_LIMITED = 0x0200, 0x1000, 0x2000


def last_quarter(ids):
    """The CPU sets agents' work is kept to: the last quarter of them, at least 2."""
    return ids[-max(2, len(ids) // 4):]


class Windows(limiter.Windows):
    """Adds priorities and CPU sets to the process calls of the limiter."""

    def __init__(self):
        super().__init__()
        k = self.k
        k.GetPriorityClass.argtypes, k.GetPriorityClass.restype = [w.HANDLE], w.DWORD
        k.SetPriorityClass.argtypes = [w.HANDLE, w.DWORD]
        k.GetSystemCpuSetInformation.argtypes = [ctypes.c_void_p, w.ULONG, ctypes.POINTER(w.ULONG),
                                                 w.HANDLE, w.ULONG]
        k.SetProcessDefaultCpuSets.argtypes = [w.HANDLE, ctypes.POINTER(w.ULONG), w.ULONG]

    def _open(self, access, pid, act, otherwise):
        handle = self.k.OpenProcess(access, False, pid)
        if not handle:
            return otherwise
        try:
            return act(handle)
        finally:
            self.k.CloseHandle(handle)

    def priority(self, pid):
        """(creation time, priority class), or None if it cannot be read."""
        def read(handle):
            times = [w.FILETIME() for _ in range(4)]
            priority = self.k.GetPriorityClass(handle)
            if not priority or not self.k.GetProcessTimes(handle, *map(ctypes.byref, times)):
                return None
            return limiter._ticks(times[0]), priority

        return self._open(PROCESS_QUERY_LIMITED, pid, read, None)

    def set_priority(self, pid, priority):
        return self._open(PROCESS_SET_INFORMATION, pid,
                          lambda handle: bool(self.k.SetPriorityClass(handle, priority)), False)

    def cpu_sets(self):
        """Ids of the machine's CPU sets, in the order of its logical processors."""
        length = w.ULONG()
        self.k.GetSystemCpuSetInformation(None, 0, ctypes.byref(length), None, 0)
        buffer = ctypes.create_string_buffer(length.value)
        if not self.k.GetSystemCpuSetInformation(buffer, length, ctypes.byref(length), None, 0):
            return []
        found, offset = [], 0
        while offset < length.value:
            # Size, Type (0 is a CPU set), Id, Group, LogicalProcessorIndex.
            size, kind, number, group, index = struct.unpack_from("<IIIHB", buffer, offset)
            if kind == 0:
                found.append((group, index, number))
            offset += size
        return [number for _, _, number in sorted(found)]

    def set_cpu_sets(self, pid, ids):
        """No ids: the process may use any again."""
        array = (w.ULONG * len(ids))(*ids) if ids else None
        return self._open(PROCESS_SET_LIMITED, pid,
                          lambda handle: bool(self.k.SetProcessDefaultCpuSets(handle, array, len(ids))), False)


def rank(priority):
    return RANK.get(priority, 2)


def had(levels, priority, when):
    """Whether this was the priority at that moment. levels: [since when, priority], oldest first."""
    ends = [since for since, _ in levels[1:]] + [when]
    return any(one == priority and since - NOTED_LATE <= when <= end for (since, one), end in zip(levels, ends))


class Known:
    """A live process whose priority was changed here."""

    def __init__(self, created, before, levels, is_yielding=False):
        self.created, self.before = created, before
        self.levels = levels  # what it has had, and since when: what it starts is born with it
        self.is_yielding, self.is_narrow = is_yielding, False

    @property
    def level(self):
        return self.levels[-1][1]

    def set(self, now, priority):
        self.levels = [*self.levels, [now, priority]][-8:]


class Courtesy:
    def __init__(self, system=None, save=lambda state: None, saved=None):
        """save(state) keeps what is needed to undo this after a crash; saved is the last one kept."""
        self.system = system or Windows()
        self.save = save
        self.lock = threading.RLock()
        self.known = {}  # pid -> Known, forgotten one look after it ends
        self.since = None
        self.levels = []  # those asked for, as in Known
        self._looked = {}  # those settled at the last look: pid -> (parent, exe)
        # pid -> creation time of what agents left loose, as `(server &)` does: born lowered, of a
        # parent that ended before anyone saw it. It is their work too.
        self._loose = {}
        self._saved_at = None
        self._is_closed = False
        self._ids = None
        self._undo(saved)

    def _undo(self, saved):
        """Gives back what a run that ended badly left lowered."""
        try:
            known = {int(pid): Known(int(created), int(before), [[int(when), int(one)] for when, one in levels], True)
                     for pid, created, before, levels in saved["touched"] if levels}
            since, asked = saved["since"], [[int(when), int(one)] for when, one in saved["levels"]]
        except (KeyError, TypeError, ValueError):
            return
        if isinstance(since, int) and since > self.system.booted():
            self.known, self.since, self.levels = known, since, asked
            for one in known.values():
                one.is_narrow = True
            try:
                self.lift()
            except OSError:
                pass  # All is given back; only the note of it could not be updated.

    def apply(self, pids, level=IDLE_PRIORITY, spared=()):
        """Makes these processes yield, and gives back the ones no longer among them. Once a second.

        level: IDLE_PRIORITY, for a game, or BELOW_PRIORITY. spared: the pids known to be in use,
        which may have been born lowered from one of these.
        """
        with self.lock:
            if self._is_closed:
                return
            rows = self._rows()
            if self.since is None:
                if not pids:
                    return
                self.since = self.system.now()
            if pids and (not self.levels or self.levels[-1][1] != level):
                self.levels = [*self.levels, [self.system.now(), level]][-8:]
            self._loose = {pid: created for pid, created in self._loose.items()
                           if pid in rows and (self.system.priority(pid) or (0,))[0] == created}
            spared = set(spared)
            # A program shows a window: neither it nor its helpers, of its same exe, are agents' work.
            shown = {self._program_of(pid, rows) for pid in self._loose.keys() & spared}
            users = {pid for pid in self._loose if self._program_of(pid, rows) in shown}
            spared |= users
            pids = set(pids) | (self._loose.keys() - spared)
            for pid, one in self.known.items():
                if one.is_yielding and pid not in pids:
                    self._give_back(pid, one)
            found = []
            for pid in pids:
                if pid != os.getpid() and pid in rows and rows[pid][1] not in PROTECTED:
                    facts = self.system.priority(pid)
                    if facts:
                        found.append((facts[0], pid, facts[1]))
            # Oldest first: parents before children. All of them, whatever comes first in the way.
            is_new = any([self._yield(pid, created, priority, rows, level) for created, pid, priority in sorted(found)])
            self._raise_others(rows, pids, spared)
            self._loose = {pid: created for pid, created in self._loose.items() if pid not in users or pid not in self.known}
            # What an ended one started has just been seen: its id may be another's from now on.
            self.known = {pid: one for pid, one in self.known.items() if pid in rows}
            now = self.system.now()
            is_any = any(one.is_yielding for one in self.known.values())
            if not is_any and self.levels and self.levels[-1][1] != NORMAL_PRIORITY:  # None to be born from.
                self.levels = [*self.levels, [now, NORMAL_PRIORITY]][-8:]
            # At once if something was lowered, or a crash would leave it so for good.
            if is_new or self._saved_at is None or now - self._saved_at >= SAVE_EVERY:
                self._saved_at = now
                self._save()

    def _rows(self):
        return {pid: (parent, exe.lower()) for pid, parent, exe in self.system.processes()}

    def _program_of(self, pid, rows):
        """The first of a loose one's line with its same exe."""
        while rows[pid][0] in self._loose and rows[rows[pid][0]][1] == rows[pid][1]:
            pid = rows[pid][0]
        return pid

    def _raise_others(self, rows, pids, spared, is_last=False):
        """What was born lowered and is not agents' work: a browser, a store or the desktop
        that an agent opened, and what they open. Once each: what they do later is their own."""
        fresh = {pid for pid, row in rows.items() if self._looked.get(pid) != row}
        fresh |= self._loose.keys() & set(rows if is_last else spared)
        unread = set()  # to be looked at again
        found = []
        for pid in fresh - set(pids) - {os.getpid()}:
            exe = rows[pid][1]
            facts = self.system.priority(pid) if exe not in PROTECTED or exe in USERS_OWN else None
            if facts is None and exe not in PROTECTED:
                unread.add(pid)
            one = self.known.get(pid)
            if facts and facts[0] >= self.since and facts[1] in HANDED_DOWN and not (one and one.created == facts[0]):
                found.append((facts[0], pid, facts[1], exe))
        for created, pid, priority, exe in sorted(found):  # Oldest first: parents before children.
            before = self._inherited(pid, created, priority, rows)
            if before is NOT_YET:
                unread.add(pid)
                continue
            is_loose = before is UNKNOWN or rows[pid][0] in self._loose
            if before is UNKNOWN:
                before = NORMAL_PRIORITY if had(self.levels, priority, created) else None
            if before is not None and is_loose and not is_last and not (
                    pid in spared or exe in BROWSERS or exe in USERS_OWN):
                self._loose[pid] = created
                continue
            if before not in (None, priority) and self.system.set_priority(pid, before):
                self.known[pid] = Known(created, before, [[created, priority], [self.system.now(), before]])
        unread |= (set(pids) | self._loose.keys()) - self.known.keys()
        self._looked = {pid: row for pid, row in rows.items() if pid not in unread}

    def _inherited(self, pid, created, priority, rows):
        """The priority that a process born lowered would have had: None if it is so on its
        own, UNKNOWN if what started it is no longer there to tell, NOT_YET if it is ending now."""
        while created >= self.since:
            parent = rows[pid][0]
            alive = self.system.priority(parent) if parent in rows else None
            is_reused = alive is not None and alive[0] > created
            known = self.known.get(parent)
            if known and known.created <= created and (alive is None or is_reused or alive[0] == known.created):
                # What is above normal is not handed down.
                before = min(known.before, NORMAL_PRIORITY, key=rank)
                return max(before, priority, key=rank) if had(known.levels, priority, created) else None
            if not known and parent in self._looked and rows.get(parent, self._looked[parent]) == self._looked[parent]:
                return None  # Seen before and never lowered here.
            if parent not in rows or is_reused:
                return UNKNOWN
            # One in between that is not asked for, like an agent a tool started.
            if alive is None:
                return NOT_YET
            if alive[1] != priority:
                return None
            pid, created = parent, alive[0]
        return None

    def _yield(self, pid, created, priority, rows, level):
        """Whether there is something new to undo."""
        one = self.known.get(pid)
        if one is None or one.created != created:
            before = self._inherited(pid, created, priority, rows) if priority in HANDED_DOWN else None
            if before is NOT_YET:
                return False
            if before is UNKNOWN:  # It came and went between two looks, as shells' helpers do.
                before = NORMAL_PRIORITY if had(self.levels, priority, created) else None
            one = Known(created, priority if before is None else before, [[created, priority]])
        elif priority != one.level:  # It has changed it by itself since.
            one.before = priority
            one.set(self.system.now(), priority)
        # One that was lower on its own is never raised.
        wanted = min(one.before, level, key=rank)
        is_new = priority != wanted or not one.is_yielding
        if priority != wanted:
            if not self.system.set_priority(pid, wanted):
                return False  # Protected: left as it is.
            one.set(self.system.now(), wanted)
        one.is_yielding = True
        self.known[pid] = one
        is_narrow = level == IDLE_PRIORITY
        if is_narrow != one.is_narrow:
            if self._ids is None:
                self._ids = last_quarter(self.system.cpu_sets())
            if self._ids:
                self.system.set_cpu_sets(pid, self._ids if is_narrow else [])
                one.is_narrow = is_narrow
        return is_new

    def _give_back(self, pid, one):
        facts = self.system.priority(pid)
        if facts and facts[0] == one.created:
            if facts[1] == one.level:  # Otherwise it has chosen another since.
                self.system.set_priority(pid, one.before)
                one.set(self.system.now(), one.before)
            if one.is_narrow:
                self.system.set_cpu_sets(pid, [])
        else:
            self._looked.pop(pid, None)  # The id may be another's by now.
        one.is_yielding = one.is_narrow = False

    def lift(self):
        """Gives every process back what it had."""
        with self.lock:
            if self.since is None:
                return
            for pid, one in self.known.items():
                if one.is_yielding:
                    self._give_back(pid, one)
            for _ in range(3):  # A shell born lowered may be starting something right now.
                self._raise_others(self._rows(), (), (), True)
                time.sleep(0.05)
            self.known, self.since, self.levels = {}, None, []
            self._looked, self._loose, self._saved_at = {}, {}, None
            self._save()

    def close(self):
        """The same, for good: a look that comes late changes nothing."""
        with self.lock:
            self._is_closed = True
            self.lift()

    def _save(self):
        self.save({"since": self.since, "levels": self.levels,
                   "touched": [[pid, one.created, one.before, one.levels] for pid, one in self.known.items()
                               if one.is_yielding]})
