"""What each Claude Code session is doing now, from the end of its local transcripts.

The format is undocumented: anything unexpected is ignored. Nothing is ever written.
"""
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

RECENT_S = 30 * 60.0
# How long each state is believed with nothing new written.
THINK_S = 15 * 60.0  # Longer, the session was probably closed halfway.
CALL_S = 60 * 60.0   # A command may run, or wait for its turn, for long.
ASK_S = 4 * 3600.0
SCAN_S = 10.0
OLD_S = 24 * 3600.0  # The only age a directory listing is trusted to tell.
BLOCK_BYTES = 256 * 1024
MAX_BYTES = 1024 * 1024
META_BYTES = 64 * 1024
MAX_TEXT = 200
MAX_COMMAND = 400
MAX_TOLD = 200
# A line holding none of these is not parsed.
NEEDLES = (b'"assistant"', b'"user"', b"stop_hook_summary")
INTERRUPTED = "[Request interrupted by user"
# A command of the app's own: no answer follows, and what was running goes on.
LOCAL = ("<local-command-stdout>", "<local-command-stderr>")
RUNNERS = ("Bash", "PowerShell", "Monitor")
ASKERS = ("AskUserQuestion", "ExitPlanMode")


@dataclass(frozen=True)
class Action:
    verb: str    # "run" "edit" "read" "search" "web" "agent" "plan" "ask" "think" "use"
    what: str    # one line, at most MAX_TEXT chars; "" for think
    since: float  # epoch seconds


@dataclass(frozen=True)
class Helper:
    """A subagent."""
    kind: str
    task: str
    action: Action | None


@dataclass(frozen=True)
class Session:
    id: str
    path: str      # transcript, without the \\?\ prefix
    state: str     # "working" | "asking" | "done"
    action: Action | None
    helpers: tuple  # of Helper, most recently active first
    seen: float    # mtime of the newest of its files


@dataclass(frozen=True)
class _Tail:
    """What the end of one transcript says."""
    state: str | None = None  # None: nothing useful found.
    action: Action | None = None
    handed: bool = False      # A subagent that has handed back its result.
    pending: bool = False     # A tool call without its result.
    closed: bool = False      # A turn boundary: nothing earlier matters.
    told: tuple = ()          # of (command, since, description)

    def lasts(self):
        return ASK_S if self.state == "asking" else CALL_S if self.pending else THINK_S


def long_path(path):
    """The form Windows accepts beyond 260 characters."""
    if os.name != "nt" or path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _plain(path):
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


def _stat(path):
    try:
        return os.stat(path)
    except (OSError, ValueError):
        return None


def _list(folder):
    try:
        with os.scandir(folder) as entries:
            return list(entries)
    except (OSError, ValueError):
        return []


def _is_dir(entry):
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _old(entry, now):
    try:
        return now - entry.stat().st_mtime > OLD_S
    except OSError:
        return True


def _clean(text):
    return " ".join(text.split())[:MAX_TEXT].rstrip() if isinstance(text, str) else ""


def _key(command):
    return command.strip()[:MAX_COMMAND].strip()


def _when(stamp, fallback):
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return fallback


def _describe(name, given):
    """(verb, what) for a tool call."""
    def text(field):
        return _clean(given.get(field))

    if name in RUNNERS:
        # Never the command itself, which may hold a password.
        return "run", text("description")
    if name in ("Edit", "Write", "NotebookEdit", "Read"):
        path = given.get("file_path") or given.get("notebook_path")
        path = path.replace("\\", "/").rstrip("/") if isinstance(path, str) else ""
        return "read" if name == "Read" else "edit", _clean(path.rsplit("/", 1)[-1])
    if name in ("Grep", "Glob"):
        return "search", text("pattern")
    if name == "WebSearch":
        return "search", text("query")
    if name == "WebFetch":
        try:
            return "web", _clean(urlsplit(given.get("url")).hostname)
        except (TypeError, ValueError, AttributeError):
            return "web", ""
    if name in ("Agent", "Task"):
        return "agent", text("description")
    if name == "TodoWrite" or name.endswith("__update_plan"):
        return "plan", ""
    if name in ASKERS:
        return "ask", ""
    if name == "Skill":
        return "use", text("skill")
    if name.startswith("mcp__"):
        name = name.split("__", 2)[-1].replace("_", " ")
    return "use", _clean(name)


def _entry(line, main):
    """The line as a dict if it can say something about the turn, or None."""
    if not any(needle in line for needle in NEEDLES):
        return None
    try:
        entry = json.loads(line.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(entry, dict) or (main and entry.get("isSidechain")):
        return None
    kind = entry.get("type")
    if kind == "system":
        return entry if entry.get("subtype") == "stop_hook_summary" else None
    if kind == "user" and entry.get("isMeta"):
        return None
    if kind not in ("user", "assistant") or not isinstance(entry.get("message"), dict):
        return None
    return entry


def _blocks(entry):
    content = entry["message"].get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [block for block in content if isinstance(block, dict)]
    return []


def _digest(entries, mtime):
    """Walk the entries, oldest first."""
    pending = {}  # tool_use id -> (name, input, since), in call order
    told = []
    state, since, handed, closed = None, mtime, False, False
    for entry in entries:
        stamp = _when(entry.get("timestamp"), mtime)
        if entry["type"] == "system":
            state, closed = "done", True
            pending.clear()
            continue
        blocks = _blocks(entry)
        if not blocks:
            continue
        since = stamp
        if entry["type"] == "user":
            results = [b for b in blocks if b.get("type") == "tool_result"]
            for block in results:
                if isinstance(block.get("tool_use_id"), str):
                    name = pending.pop(block["tool_use_id"], ("",))[0]
                    # How a workflow's agent hands back; refused, it tries again.
                    handed = handed or (name == "StructuredOutput" and not block.get("is_error"))
            texts = [b.get("text") for b in blocks if b.get("type") == "text"]
            if any(isinstance(t, str) and t.startswith(INTERRUPTED) for t in texts):
                state, closed = "done", True
                pending.clear()
            elif any(isinstance(t, str) and t.startswith(LOCAL) for t in texts):
                state = "done"
            elif pending and any(isinstance(t, str) and t.startswith("<command-name>") for t in texts):
                continue  # The one whose output comes next.
            elif results:
                state = "think"
            else:  # A new prompt: earlier calls will never get a result.
                state, closed, handed = "think", True, False
                pending.clear()
            continue
        for block in blocks:
            kind = block.get("type")
            if kind == "tool_use":
                name, call, given = block.get("name"), block.get("id"), block.get("input")
                if not isinstance(name, str) or not isinstance(call, str):
                    continue
                given = given if isinstance(given, dict) else {}
                pending[call] = (name, given, stamp)
                state = "think"
                handed = handed or name == "SubagentHandback"
                command, description = given.get("command"), _clean(given.get("description"))
                if name in RUNNERS and isinstance(command, str) and description:
                    told.append((_key(command), stamp, description))
            elif kind == "text" and (entry["message"].get("stop_reason") == "end_turn" or entry.get("isApiErrorMessage")):
                state, closed = "done", True
                pending.clear()
            elif kind in ("text", "thinking", "redacted_thinking"):
                state = "think"
    action = None
    if pending:
        name, given, started = list(pending.values())[-1]
        state = "asking" if name in ASKERS else "working"
        action = Action(*_describe(name, given), started)
    elif state == "think":
        state, action = "working", Action("think", "", since)
    return _Tail(state, action, handed, bool(pending), closed, tuple(told))


def _read_tail(path, main, mtime):
    """Read backwards until the current turn is understood, at most MAX_BYTES."""
    entries, head, tail = [], b"", _Tail()
    with open(path, "rb") as handle:
        end = start = handle.seek(0, os.SEEK_END)
        while start and end - start < MAX_BYTES and not (tail.pending or tail.closed):
            step = min(BLOCK_BYTES, start)
            start -= step
            handle.seek(start)
            lines = (handle.read(step) + head).split(b"\n")
            head = lines.pop(0) if start else b""  # Cut in the middle.
            entries[:0] = filter(None, (_entry(line, main) for line in lines))
            tail = _digest(entries, mtime)
    return tail


def _read_meta(path):
    """(agentType, description) from a subagent's meta file."""
    with open(path, "rb") as handle:
        raw = handle.read(META_BYTES)
    try:
        meta = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        meta = None
    if not isinstance(meta, dict):
        return "", ""
    return _clean(meta.get("agentType")), _clean(meta.get("description"))


class Activity:
    def __init__(self, root=None, clock=time.time):
        if root is None:
            root = os.path.join(os.path.expanduser("~"), ".claude", "projects")
        self.root = long_path(str(root))
        self.clock = clock
        self._scanned = None
        self._found = {}  # session -> (main transcript, subagent transcripts)
        self._tails = {}  # transcript -> ((size, mtime_ns), _Tail)
        self._metas = {}  # meta file -> ((size, mtime_ns), (kind, task))
        self._pairs = {}  # session -> {command: (since, description)}
        # Replaced whole, never changed: the UI thread reads them without a lock.
        self._sessions = []
        self._told = {}

    def sessions(self):
        return list(self._sessions)

    def clear(self):
        self._sessions = []

    def path(self, session):
        """Its transcript, or None if nothing was written in the last ASK_S."""
        found = self._found.get(session)  # Not only what is shown: that is cleared, and forgets sooner.
        return _plain(found[0]) if found else None

    def told(self, session, command):
        try:
            return self._told.get(session, {}).get(_key(command))
        except (TypeError, AttributeError):
            return None

    def refresh(self):
        try:
            self._refresh()
        except Exception:  # Never worth breaking the panel for.
            pass

    def _refresh(self):
        now = self.clock()
        if self._scanned is None or not 0 <= now - self._scanned < SCAN_S:
            self._found = self._scan(now)
            self._scanned = now
        sessions, found, tails, metas = [], {}, {}, {}
        for session, (main, agents) in self._found.items():
            try:
                snapshot = self._session(session, main, agents, now, tails, metas)
            except Exception:  # One odd file must not hide the other sessions.
                snapshot = None
                found[session] = main, agents
            else:
                if snapshot is False:
                    continue  # No longer recent.
                found[session] = main, agents
            if snapshot:
                sessions.append(snapshot)
        self._found, self._tails, self._metas = found, tails, metas
        self._pairs = {s: pairs for s, pairs in self._pairs.items() if s in found}
        self._told = {s: {c: d for c, (_, d) in pairs.items()} for s, pairs in self._pairs.items()}
        self._sessions = sorted(sessions, key=lambda s: s.seen, reverse=True)

    def _scan(self, now):
        """The sessions with a file changed in the last ASK_S, the longest that any state lasts."""
        found = {}
        newest = {}
        for project in _list(self.root):
            if not _is_dir(project):
                continue
            mains, folders = {}, {}
            for entry in _list(project.path):
                if _is_dir(entry):
                    folders[entry.name] = entry
                elif entry.name.endswith(".jsonl"):
                    mains[entry.name[:-6]] = entry
            for session in mains.keys() | folders.keys():
                main, folder = mains.get(session), folders.get(session)
                times, agents = [], []
                if folder and not self._dormant(session, main, folder, now):
                    for path, mtime in self._agents(os.path.join(folder.path, "subagents"), now):
                        agents.append(path)
                        times.append(mtime)
                if main and (agents or not _old(main, now)):
                    stat = _stat(main.path)
                    if stat:
                        times.append(stat.st_mtime)
                if not times or now - max(times) > ASK_S:
                    continue
                # The same id may sit under two projects: the newest one counts.
                if session not in newest or max(times) > newest[session]:
                    newest[session] = max(times)
                    path = os.path.join(project.path, session + ".jsonl")
                    found[session] = path, tuple(agents)
        return found

    def _dormant(self, session, main, folder, now):
        """Whether the folder can be left unopened. Folder dates alone do not
        move when a file inside is appended to, so the transcript must be old too."""
        if session in self._found or (main and not _old(main, now)) or not _old(folder, now):
            return False
        stat = _stat(os.path.join(folder.path, "subagents"))
        return stat is None or now - stat.st_mtime > OLD_S

    def _agents(self, folder, now):
        """(path, mtime) of the recent subagent transcripts under folder."""
        folders = [folder]
        while folders:
            for entry in _list(folders.pop()):
                if _is_dir(entry):
                    folders.append(entry.path)
                elif (entry.name.startswith("agent-") and entry.name.endswith(".jsonl")
                      and not _old(entry, now)):
                    stat = _stat(entry.path)
                    if stat and now - stat.st_mtime <= CALL_S:
                        yield entry.path, stat.st_mtime

    def _session(self, session, main, agents, now, tails, metas):
        """A Session, None if there is nothing to show, False if no longer recent."""
        stats = {path: stat for path in (main, *agents) if (stat := _stat(path))}
        if not stats:
            return False
        seen = max(stat.st_mtime for stat in stats.values())
        if now - seen > ASK_S:
            return False
        helpers = []
        for path, stat in sorted(stats.items(), key=lambda item: item[1].st_mtime, reverse=True):
            if path == main or now - stat.st_mtime > CALL_S:
                continue
            tail = self._tail(session, path, stat, False, tails)
            if tail is None or tail.handed or tail.state == "done" or now - stat.st_mtime > tail.lasts():
                continue
            kind, task = self._meta(path[:-len(".jsonl")] + ".meta.json", metas)
            helpers.append(Helper(kind, task, tail.action))
        tail = self._tail(session, main, stats[main], True, tails) if main in stats else None
        state, action = (tail.state, tail.action) if tail else (None, None)
        if state is None and not helpers:
            return None
        if state is None or now - seen > tail.lasts():
            state, action = "done", None
        if state == "done" and not helpers and now - seen > RECENT_S:
            return None
        return Session(session, _plain(main), state, action, tuple(helpers), seen)

    def _tail(self, session, path, stat, main, tails):
        """Reads the file only if it changed; None if it never could be read."""
        key = stat.st_size, stat.st_mtime_ns
        cached = self._tails.get(path)
        if cached is None or cached[0] != key:
            try:
                cached = key, _read_tail(path, main, stat.st_mtime)
            except (OSError, ValueError):
                pass  # Keep what was known and try again next time.
            else:
                self._remember(session, cached[1].told)
        if cached is None:
            return None
        tails[path] = cached
        return cached[1]

    def _remember(self, session, told):
        if not told:
            return
        pairs = self._pairs.setdefault(session, {})
        for command, since, description in told:
            if command not in pairs or since >= pairs[command][0]:
                pairs[command] = since, description
        if len(pairs) > MAX_TOLD:
            kept = sorted(pairs.items(), key=lambda item: item[1][0])[-MAX_TOLD:]
            self._pairs[session] = dict(kept)

    def _meta(self, path, metas):
        stat = _stat(path)
        if stat is None:
            return "", ""
        key = stat.st_size, stat.st_mtime_ns
        cached = self._metas.get(path)
        if cached is None or cached[0] != key:
            try:
                cached = key, _read_meta(path)
            except (OSError, ValueError):
                return cached[1] if cached else ("", "")
        metas[path] = cached
        return cached[1]
