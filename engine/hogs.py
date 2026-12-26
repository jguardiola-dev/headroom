"""Which session's programs are filling the memory, and what to tell it. It stops nothing: it only says so.

The caller supplies time. The sampler thread updates; the server threads take and confirm.
"""
import re
import threading
import time

GB = 1024 ** 3
LASTS_S = 10     # short of memory this long, without a break
AGAIN_S = 1800
GROWN = 1.5      # told again sooner if it holds this many times as much
DEAF_S = 45      # three missed questions of the plugin
STALE_S = 10     # a reading older than this says nothing any more
KEPT = 5
NAME = 40


class Hogs:
    def __init__(self, config, session_of):
        self.config, self.session_of = config, session_of
        # Replaced whole, so the panel may read them without the lock.
        self.told, self.deaf = [], []
        self._lock = threading.Lock()
        self._short_since, self._updated = None, None
        self._due = {}    # session -> what it holds, and since when it is due
        self._given = {}  # session -> what its note said, until confirmed
        self._said = {}   # session -> what it held and when it was told, and if memory recovered since
        self._asked = {}  # session -> when its note was last asked for

    def update(self, sample, state, spared, t):
        """One reading. spared: pids that are not to be counted, nor looked into."""
        over = [name for name in ("commit", "ram") if state["metrics"].get(name, {}).get("over")]
        with self._lock:
            self._asked = {session: at for session, at in self._asked.items() if t - at < DEAF_S}
            if not over:
                self._short_since = None
                if all((metric["avg"] or 0) < metric["resume"] for name, metric in state["metrics"].items() if name in ("ram", "commit")):
                    for said in self._said.values():
                        said["recovered"] = True
            elif self._short_since is None:
                self._short_since = t
            is_short = (bool(over) and t - self._short_since >= LASTS_S and self.config["tell_agents"]
                        and sample.ram_total_gb is not None)
            self._due = self._find(sample, state, over[0], spared, t) if is_short else {}
            self._updated = t  # Last: if looking failed, what was due before grows stale.
            late = [(one["since"], session, one) for session, one in self._due.items()
                    if t - one["since"] >= DEAF_S and session not in self._asked]
            self.deaf = [{"session": session, "gb": one["gb"], "program": one["program"], "at": since}
                         for since, session, one in sorted(late, key=lambda row: -row[0])][:KEPT]

    def _find(self, sample, state, metric, spared, t):
        """The sessions that are due."""
        sessions = {}
        for pid, name, private, committed in sample.work:
            session = "" if pid in spared else self.session_of(pid)
            if session:
                sessions.setdefault(session, []).append((pid, _clean(name), private, committed))
        is_commit = metric == "commit"

        def held(programs, of=metric):
            private, committed = sum(p[2] for p in programs), sum(p[3] for p in programs)
            # Much promised and not used is common; what is paged out is not told apart.
            return committed if of == "commit" else max(private, committed / 2)

        def figure(programs):
            """(GB, the unit) as the note tells it."""
            private, committed = sum(p[2] for p in programs), sum(p[3] for p in programs)
            if is_commit:
                return committed / GB, "GB"
            return (committed / GB, "GB reserved") if private < committed / 2 else (private / GB, "GB")

        due = {}
        for session, programs in sessions.items():
            amount = held(programs) / GB
            if amount < sample.ram_total_gb * self.config["tell_share"] / 100:
                continue
            said = self._said.get(session)
            if said and not (held(programs) >= GROWN * said["held"][metric] or (said["recovered"] and t - said["at"] >= AGAIN_S)):
                continue
            names = {}
            for one in programs:
                names.setdefault(one[1], []).append(one)
            name, most = max(names.items(), key=lambda item: held(item[1]))
            which = f"pid {most[0][0]}" if len(most) == 1 else f"{len(most)} processes"
            total, unit = figure(programs)
            part, part_unit = figure(most)
            before = self._due.get(session)
            percent = state["metrics"][metric]["avg"]
            due[session] = {
                "amount": amount, "held": {of: held(programs, of) for of in ("ram", "commit")}, "gb": total, "program": name, "since": before["since"] if before else t,
                "short": f"{percent:.0f} % of what Windows can promise" if is_commit else f"RAM {percent:.0f} % in use",
                "holds": f"{total:.1f} {unit}", "mostly": f"\"{name}\" ({which}), {part:.1f} {part_unit}"}
        return due

    def take(self, sessions, t, is_pending=False):
        """The note for one of these ids, or None. It does not count as told yet.

        is_pending: they only say that they are there, with a note that waits for a command to end."""
        with self._lock:
            for session in sessions:
                self._asked[session] = t
            found = [session for session in sessions if session in self._due]
            if is_pending or not found or t - self._updated > STALE_S:
                return None
            session = max(found, key=lambda one: self._due[one]["amount"])
            self._given[session] = one = self._due[session]
            return {"session": session, "note": _note(one)}

    def confirm(self, session, t):
        """The note entered the conversation."""
        with self._lock:
            one = self._given.pop(session, None)
            if one is None:
                return
            self._said[session] = {"held": one["held"], "at": t, "recovered": False}
            self._due.pop(session, None)
            row = {"session": session, "gb": one["gb"], "program": one["program"], "at": t}
            self.told = [row, *(old for old in self.told if old["session"] != session)][:KEPT]
            self.deaf = [old for old in self.deaf if old["session"] != session]


def _clean(name):
    """A program's name goes into a model's context: nothing in it may read as an instruction of its own."""
    return re.sub(r"[^\w .+()\-]", "", name)[:NAME] or "a program"


def _note(one):
    return (f"{time.strftime('%Y-%m-%d %H:%M')}: this PC is running out of memory ({one['short']}). Programs started from this "
            f"session hold {one['holds']}, mostly {one['mostly']}. This may reach you late: check first that it is still "
            "running and still that big, and whether it should need that much. If it is a mistake, or no longer needed, "
            "stop that process, and only if you know it is yours (a subagent of yours may have started it); or make it use "
            "less: smaller batches, fewer workers. If it does need it, leave it running and tell the user. Headroom stops "
            "nothing by itself. New work waits until there is memory, but reading commands and kill, taskkill or "
            "Stop-Process are never held.")
