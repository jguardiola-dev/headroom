"""Tells which processes belong together: what agents started, and browsers that a tool opened.

Command lines and environments hold private things: they are read here, turned
into a yes or no, or into the id of the Claude Code session, and the rest is dropped.
"""
import ctypes
import itertools
import os
import re
import struct
from ctypes import wintypes as w

AGENT = "|agent"
AGENTS = ("claude.exe", "opencode.exe", "codex.exe", "antigravity.exe", "agy.exe", "gemini.exe",
          "orca.exe", "cursor.exe")
BROWSERS = ("chrome.exe", "msedge.exe", "chromium.exe", "brave.exe", "firefox.exe",
            "headless_shell.exe")
# Whoever opened these, what is opened from them is the user's: the desktop, and the
# stores that start games, whose processes are not to be looked into nor slowed.
USERS_OWN = ("explorer.exe", "steam.exe", "epicgameslauncher.exe", "riotclientservices.exe", "battle.net.exe",
             "galaxyclient.exe", "upc.exe", "ubisoftconnect.exe", "eadesktop.exe", "ealauncher.exe")
AUTOMATION = {"--headless", "--remote-debugging-port", "--remote-debugging-pipe", "--enable-automation"}
NODE = "node.exe"
# Parts of the script path that make a node.exe an agent installed with npm.
NODE_AGENTS = ("opencode", "@openai/codex", "@google/gemini-cli")
# Node switches whose value is the next argument, so it is not the script.
NODE_VALUE_SWITCHES = {"-r", "--require", "--import", "--loader", "--experimental-loader",
                       "-C", "--conditions", "--env-file", "--title"}
NODE_NO_SCRIPT = {"-e", "--eval", "-p", "--print"}

# What agents leave in the environment of all they start.
SIGNS = ("AI_AGENT", "CLAUDECODE", "OPENCODE", "CODEX_THREAD_ID", "GEMINI_CLI", "ANTIGRAVITY_AGENT")
GIT_BASH = "msys-2.0.dll"

PROCESS_QUERY_LIMITED = 0x1000
PROCESS_QUERY, PROCESS_READ = 0x400, 0x10
MAX_ENVIRONMENT = 1 << 20
# Where 64-bit Windows keeps it: the block's parameters, and in them the environment and its size.
_PARAMETERS, _ENVIRONMENT, _ENVIRONMENT_SIZE = 0x20, 0x80, 0x3F0
PROCESS_COMMAND_LINE = 60
# The answer is a UNICODE_STRING (length, maximum, padding, pointer) and then the text.
_UNICODE_HEADER = 16


def read_command_line(pid):
    """The command line of a process, or None when Windows will not tell."""
    try:
        kernel32 = ctypes.WinDLL("kernel32")
        query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    except (OSError, AttributeError):
        return None
    kernel32.OpenProcess.argtypes, kernel32.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    kernel32.CloseHandle.argtypes = [w.HANDLE]
    query.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG, ctypes.POINTER(w.ULONG)]
    query.restype = w.LONG
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
    if not handle:
        return None
    try:
        needed = w.ULONG()
        query(handle, PROCESS_COMMAND_LINE, None, 0, ctypes.byref(needed))
        if needed.value < _UNICODE_HEADER:
            return None
        buffer = ctypes.create_string_buffer(needed.value)
        if query(handle, PROCESS_COMMAND_LINE, buffer, needed.value, ctypes.byref(needed)) != 0:
            return None
        length = struct.unpack_from("<H", buffer.raw)[0]
        return buffer.raw[_UNICODE_HEADER:_UNICODE_HEADER + length].decode("utf-16-le", "replace")
    finally:
        kernel32.CloseHandle(handle)


class BASIC(ctypes.Structure):
    _fields_ = [("status", ctypes.c_void_p), ("block", ctypes.c_void_p), ("rest", ctypes.c_void_p * 4)]


def _kernel():
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.argtypes, kernel32.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    kernel32.CloseHandle.argtypes = [w.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel32.ReadProcessMemory.argtypes = [w.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    return kernel32


def is_git_bash(pid):
    """Whether it is one of the programs that come with Git Bash."""
    kernel32 = _kernel()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
    if not handle:
        return False
    try:
        path, size = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
        return bool(kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))
                    and os.path.isfile(os.path.join(os.path.dirname(path.value), GIT_BASH)))
    finally:
        kernel32.CloseHandle(handle)


def read_environment(pid):
    """Its "NAME=value" entries, or [] when Windows will not tell."""
    kernel32, query = _kernel(), ctypes.WinDLL("ntdll").NtQueryInformationProcess
    query.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG, ctypes.c_void_p]
    handle = kernel32.OpenProcess(PROCESS_QUERY | PROCESS_READ, False, pid)
    if not handle:
        return []

    def read(address, size):
        buffer = ctypes.create_string_buffer(size)
        return buffer.raw if kernel32.ReadProcessMemory(handle, address, buffer, size, None) else bytes(size)

    def number(address):
        return struct.unpack("<Q", read(address, 8))[0]

    try:
        basic = BASIC()
        if query(handle, 0, ctypes.byref(basic), ctypes.sizeof(basic), None) != 0 or not basic.block:
            return []
        parameters = number(basic.block + _PARAMETERS)
        if not parameters:
            return []
        address, size = number(parameters + _ENVIRONMENT), number(parameters + _ENVIRONMENT_SIZE)
        if not address or not 0 < size <= MAX_ENVIRONMENT:
            return []
        return read(address, size).decode("utf-16-le", "replace").split("\0")
    finally:
        kernel32.CloseHandle(handle)


def has_sign(pid):
    """Whether an agent's sign is in its environment."""
    return any(entry.partition("=")[0] in SIGNS for entry in read_environment(pid))


def read_session(pid):
    """The id of the Claude Code session it was started from, or ""."""
    for entry in read_environment(pid):
        name, _, value = entry.partition("=")
        if name == "CLAUDE_CODE_SESSION_ID":
            return value
    return ""


def _arguments(line):
    return [part.replace('"', "") for part in re.findall(r'(?:"[^"]*"?|[^\s"])+', line)]


def _is_automated(line):
    return any(a.split("=", 1)[0].lower() in AUTOMATION for a in _arguments(line)[1:])


def _is_node_agent(line):
    arguments = iter(_arguments(line)[1:])
    for argument in arguments:
        if argument in NODE_NO_SCRIPT:
            return False
        if argument in NODE_VALUE_SWITCHES:
            next(arguments, None)
        elif not argument.startswith("-"):
            script = argument.replace("\\", "/").lower()
            return any(part in script for part in NODE_AGENTS)
    return False


class Family:
    """Processes are keyed by (pid, creation time), because Windows reuses ids.

    Git Bash starts its programs through a process that ends at once, so what an
    agent runs there has no way up to it. Below such a program, and only there, the
    environment is what tells: opening others to read them could trouble a game's
    anti-cheat.
    """

    def __init__(self, command_line=read_command_line, is_git_bash=is_git_bash, has_sign=has_sign, read_session=read_session):
        self.command_line, self.is_git_bash, self.has_sign = command_line, is_git_bash, has_sign
        self.read_session = read_session
        self._sessions = {}  # key -> the session it came from
        self._adrift = {}   # key without a parent -> whether it comes with Git Bash
        self._signed = {}   # key below one of those -> whether an agent's sign is on it
        self._exes = {}     # key -> lowercase exe
        self._parents = {}  # key -> parent key, fixed when the process is first seen
        self._marks = {}    # key -> what its command line said
        self._last = {}     # pid -> key at the previous update
        # Replaced whole by update(), so other threads may read them without a lock.
        self._groups = {}
        self._work = frozenset()

    def update(self, rows):
        """rows: [(pid, parent pid, creation time, exe)] of every process."""
        live = {}
        born = {}
        for pid, parent, created, exe in rows:
            live[pid] = (pid, created)
            born[pid] = parent
        for pid, parent, created, exe in rows:
            key = (pid, created)
            if key in self._exes:
                continue
            self._exes[key] = exe.lower()
            # The parent may have ended since the previous update.
            above = live.get(born[pid]) or self._last.get(born[pid])
            # A "parent" younger than its child only took over the dead one's id.
            if exe.lower() in USERS_OWN:
                continue
            if above is not None and above != key and above[1] <= created:
                self._parents[key] = above
            elif pid > 4:
                self._adrift[key] = self.is_git_bash(pid)
        for key in live.values():
            if key not in self._signed:
                top = key
                for top in self._ancestors(key):
                    pass
                self._signed[key] = top != key and self._adrift.get(top, False) and self.has_sign(key[0])
        self._forget(live.values())
        self._last = live

        for key in live.values():
            if key not in self._marks and self._exes[key] == NODE:
                self._marks[key] = _is_node_agent(self.command_line(key[0]) or "")
        work = {key for key in live.values() if self._is_work(key)}
        groups = {}
        for pid, key in live.items():
            exe = self._exes[key]
            groups[pid] = exe + AGENT if exe in BROWSERS and self._is_tool_browser(key) else exe
        self._groups = groups
        self._work = frozenset(key[0] for key in work)

    def group_of(self, pid):
        return self._groups.get(pid)

    def agent_work(self):
        return set(self._work)

    def session_of(self, pid):
        """The session that started this work of an agent, or "". Only for the thread that calls update()."""
        key = self._last.get(pid)
        if key is None or pid not in self._work:
            return ""
        if key not in self._sessions:
            self._sessions[key] = self.read_session(pid)
        return self._sessions[key]

    def spared(self, game, shown):
        """The work of agents that is to keep its priority: a game with all it started and what
        started it, and programs with a window of their own.

        game: its pid or None; shown: the pids that own a window in sight.
        """
        found, live = set(), self._last
        game = live.get(game)
        if game:
            found.update(key[0] for key in self._ancestors(game))
        shown = {live[pid] for pid in shown if pid in live and not self._is_tool_browser(live[pid])}
        for pid in self._work:
            key = live[pid]
            line = [key, *self._ancestors(key)]
            # A program's helpers are of its same exe. What a terminal in sight runs is not.
            same = list(itertools.takewhile(lambda one: self._exes[one] == self._exes[key], line))
            if game in line or shown.intersection(same):
                found.add(pid)
        return self._work & found

    def _forget(self, live):
        """Keeps the live processes and the ended ones that lead to them."""
        keep = set()
        for key in live:
            while key is not None and key not in keep:
                keep.add(key)
                key = self._parents.get(key)
        for table in (self._exes, self._parents, self._marks, self._adrift, self._signed, self._sessions):
            for key in [k for k in table if k not in keep]:
                del table[key]

    def _ancestors(self, key):
        seen = {key}
        while (key := self._parents.get(key)) is not None and key not in seen:
            seen.add(key)
            yield key

    def _is_agent(self, key):
        exe = self._exes[key]
        return exe in AGENTS or (exe == NODE and self._marks.get(key, False))

    def _is_work(self, key):
        # The agent's own helpers: the same exe, with nothing else in between.
        exe = self._exes[key]
        if self._is_agent(key):
            return False
        for above in self._ancestors(key):
            if self._exes[above] != exe:
                break
            if self._is_agent(above):
                return False
        for one in (key, *self._ancestors(key)):
            # A link clicked in an agent's window opens the user's own browser.
            if self._exes[one] in BROWSERS and not self._is_tool_browser(one):
                return False
            if self._signed.get(one, False) or self._is_agent(one):
                return True
        return False

    def _is_tool_browser(self, key):
        """Whether a tool drives this browser, from what its first process was told."""
        top = key
        for above in self._ancestors(key):
            if self._exes[above] != self._exes[key]:
                break
            top = above
        if top not in self._marks:
            self._marks[top] = _is_automated(self.command_line(top[0]) or "")
        return self._marks[top]
